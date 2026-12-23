"""What a requester is told before a title is there.

Two mails go to the people waiting on a request row: "still looking", once the title has
been searched for an hour and the row is an hour old, and "couldn't find it", once
auto-abandon has stopped looking for it, which also closes the row so no ready mail follows,
unless the row asked for a whole show of which more stays monitored.

A person hears of every row due in one pass in one mail of each kind. Each goes once per row.
Its column is stamped before the send, and the stamp is taken back when the send fails so a
later pass tries again; a crash between the two loses the mail rather than sending it twice.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from mediaman.domain.downloads._notification_claims import (
    STILL_LIVE,
    ClaimedNotificationRow,
    _row_to_claimed,
    live_since,
)
from mediaman.domain.downloads._notification_email import (
    Desk,
    MailKind,
    News,
    build_request_mail,
)
from mediaman.domain.downloads._notification_send import (
    Addressee,
    PersonMail,
    addressee,
    by_person,
    send_request_mail,
)
from mediaman.domain.downloads.notifications import _fetch_suggestions_batch, _give_up
from mediaman.domain.downloads.queue.from_engine import not_out_yet
from mediaman.domain.engine import current
from mediaman.domain.engine.api import Engine, EngineUnavailable, QueueStatus
from mediaman.domain.mail.sending import MailSender
from mediaman.shared.time import now_iso, now_utc

logger = logging.getLogger(__name__)

#: How long a title is searched for, and a request waits, before its requester hears it is
#: still being looked for: one not found within the hour rarely is.
STILL_LOOKING_AFTER_SECONDS = 3600

#: A "couldn't find it" mail of a closed row that could not go out is tried again for this long.
_NOT_FOUND_TRIED_FOR = timedelta(days=7)

_COLUMNS = "id, email, title, media_type, tmdb_id, tvdb_id, service, season_number, username"

#: SQL true of a row owed its "couldn't find it" mail: one a give-up closed, which alone
#: carries gave_up_at, or a whole-show row left open with seasons given up and not yet mailed
#: ready.
_GIVEN_UP = "(gave_up_at IS NOT NULL OR (gave_up_seasons IS NOT NULL AND notified = 0))"


@dataclass(frozen=True, slots=True)
class _Update:
    """One of the two mails: the column its stamp is in, and the SQL true of a row it may
    still go for."""

    mail: MailKind
    column: str
    guard: str


_LOOKING = _Update("looking", "looking_sent_at", "notified = 0 AND gave_up_seasons IS NULL")
_NOT_FOUND = _Update("not_found", "gave_up_sent_at", _GIVEN_UP)


def _title_match(card: Mapping[str, object]) -> tuple[str, list[object]] | None:
    """SQL true of the request rows of *card*'s title, with its parameters, matched as the
    ready mail matches them; None when the card carries no id to match by."""
    tmdb_id = card.get("tmdb_id")
    if card.get("kind") == "movie":
        return ("service = 'radarr' AND tmdb_id = ?", [tmdb_id]) if tmdb_id else None
    tvdb_id = card.get("tvdb_id")
    if not (tvdb_id or tmdb_id):
        return None
    return "service = 'sonarr' AND (tvdb_id = ? OR tmdb_id = ?)", [tvdb_id, tmdb_id]


def _season_match(seasons: Sequence[int]) -> tuple[str, list[object]]:
    """SQL true of a whole-show row, or a row of one of *seasons*."""
    if not seasons:
        return " AND season_number IS NULL", []
    marks = ",".join("?" * len(seasons))
    return f" AND (season_number IS NULL OR season_number IN ({marks}))", list(seasons)


def _more_stays_monitored(card: Mapping[str, object], seasons: Sequence[int]) -> bool:
    """Whether a season of the show other than Specials and *seasons* stays monitored, so a
    whole-show request may still get its ready mail; True when the card does not say."""
    stuck = card.get("stuck_seasons")
    if not isinstance(stuck, list):
        return True
    return any(
        isinstance(s, dict)
        and s.get("monitored")
        and isinstance(s.get("number"), int)
        and s["number"] > 0
        and s["number"] not in seasons
        for s in stuck
    )


def close_given_up(
    conn: sqlite3.Connection, card: Mapping[str, object], seasons: Sequence[int] | None
) -> None:
    """Owe the waiting request rows of *card*'s title, which auto-abandon has just stopped
    looking for, their "couldn't find it" mail, and close them. Of a show, only the rows of
    *seasons* and the whole-show rows; *seasons* is None for a film. A whole-show row stays
    open while more of the show stays monitored, so its ready mail can still come.

    A row a ready-mail tick has claimed is closed too: the title has no file to send it for.
    A database error is logged, never raised, so the abandon stands.
    """
    match = _title_match(card)
    if match is None:
        return
    where, params = match
    season_sql, season_params = ("", []) if seasons is None else _season_match(seasons)
    keep_whole = bool(seasons and _more_stays_monitored(card, seasons))
    keep = "(season_number IS NULL AND ?)"
    try:
        with conn:
            cur = conn.execute(
                "UPDATE download_notifications SET "
                f"notified = CASE WHEN {keep} THEN notified ELSE 1 END, "
                f"claimed_at = CASE WHEN {keep} THEN claimed_at END, "
                f"gave_up_at = CASE WHEN {keep} THEN gave_up_at ELSE ? END, "
                "gave_up_seasons = (SELECT NULLIF(json_group_array(value), '[]') FROM ("
                "SELECT value FROM json_each(COALESCE(download_notifications.gave_up_seasons, '[]')) "
                "UNION SELECT value FROM json_each(?) ORDER BY value)) "
                f"WHERE notified != 1 AND {STILL_LIVE} AND {where}{season_sql}",
                (
                    keep_whole,
                    keep_whole,
                    keep_whole,
                    now_iso(),
                    json.dumps(sorted(seasons or [])),
                    live_since(),
                    *params,
                    *season_params,
                ),
            )
    except sqlite3.Error:
        logger.warning(
            "request updates: could not close the requests of an abandoned title", exc_info=True
        )
        return
    if cur.rowcount:
        logger.info("request updates: gave up %d request(s) of an abandoned title", cur.rowcount)


def _seasons_looked_for(card: Mapping[str, object]) -> list[int]:
    """The seasons of a show's card that have aired and miss an episode."""
    stuck = card.get("stuck_seasons")
    return sorted(
        s["number"]
        for s in (stuck if isinstance(stuck, list) else [])
        if isinstance(s, dict)
        and isinstance(s.get("number"), int)
        and s.get("aired")
        and s.get("missing_episodes", 0) > 0
    )


def _still_looking_due(
    conn: sqlite3.Connection, cards: Sequence[Mapping[str, object]], now: float
) -> list[ClaimedNotificationRow]:
    """The waiting rows, an hour old and not given up, of the titles searched for an hour and
    not yet out."""
    asked_by = datetime.fromtimestamp(now - STILL_LOOKING_AFTER_SECONDS, UTC).isoformat()
    due: dict[int, ClaimedNotificationRow] = {}
    for card in cards:
        since = card.get("searching_since")
        if card.get("is_upcoming") or not isinstance(since, (int, float)):
            continue
        if now - since < STILL_LOOKING_AFTER_SECONDS:
            continue
        match = _title_match(card)
        if match is None:
            continue
        where, params = match
        season_sql, season_params = (
            ("", []) if card.get("kind") == "movie" else _season_match(_seasons_looked_for(card))
        )
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM download_notifications WHERE notified = 0 "
            f"AND {_LOOKING.column} IS NULL AND gave_up_seasons IS NULL AND gave_up_at IS NULL "
            f"AND (email LIKE '%@%' OR username IS NOT NULL) AND {STILL_LIVE} "
            f"AND julianday(created_at) <= julianday(?) AND {where}{season_sql}",
            (live_since(), asked_by, *params, *season_params),
        ).fetchall()
        for row in rows:
            due[int(row["id"])] = _row_to_claimed(row, "")
    return list(due.values())


def engine_cards(engine: Engine, today: date) -> list[dict[str, object]]:
    """What the engine still searches for on *today*, as the cards ``send_request_updates``
    reads: one a film, and one each season of a show it searches for, so each season's requesters hear of it by how long that season has been
    looked for. A title nothing of which is out yet is not looked for in vain, so has none."""
    cards: list[dict[str, object]] = []
    tvdb: dict[int, int | None] = {}
    queue = engine.queue()
    coming = not_out_yet(engine, queue, today)
    for item in queue:
        if item.status is not QueueStatus.SEARCHING or item.searching_since is None:
            continue
        if item.key in coming:
            continue
        card: dict[str, object] = {
            "kind": "movie" if item.key.kind == "movie" else "series",
            "tmdb_id": item.key.tmdb_id,
            "searching_since": item.searching_since.timestamp(),
        }
        if item.key.kind == "tv":
            if item.key.tmdb_id not in tvdb:
                title = engine.title_for("tv", tmdb_id=item.key.tmdb_id)
                tvdb[item.key.tmdb_id] = title.tvdb_id if title else None
            card["tvdb_id"] = tvdb[item.key.tmdb_id]
            # Each episode searched for has aired, is wanted and has no file.
            missing: dict[int, int] = {}
            for episode in item.episodes:
                missing[episode.season] = missing.get(episode.season, 0) + 1
            card["stuck_seasons"] = [
                {"number": n, "aired": count, "missing_episodes": count, "monitored": True}
                for n, count in sorted(missing.items())
            ]
        cards.append(card)
    return cards


def _not_found_due(conn: sqlite3.Connection) -> list[News]:
    """What is still owed a "couldn't find it" mail, each row with its seasons: a closed one
    for a week, a whole-show one left open for as long as it waits."""
    since = (now_utc() - _NOT_FOUND_TRIED_FOR).isoformat()
    rows = conn.execute(
        f"SELECT {_COLUMNS}, gave_up_seasons, gave_up_at FROM download_notifications "
        f"WHERE {_GIVEN_UP} AND {_NOT_FOUND.column} IS NULL AND (email LIKE '%@%' OR username IS NOT NULL) "
        f"AND (julianday(gave_up_at) >= julianday(?) OR (gave_up_at IS NULL AND {STILL_LIVE}))",
        (since, live_since()),
    ).fetchall()
    owed = []
    for row in rows:
        try:
            seasons = json.loads(row["gave_up_seasons"] or "[]")
        except ValueError:
            seasons = []
        numbers = [n for n in seasons if isinstance(n, int)] if isinstance(seasons, list) else []
        if row["season_number"] is not None:
            numbers = [row["season_number"]]
        owed.append(
            News(
                _row_to_claimed(row, ""),
                seasons=tuple(numbers),
                others_carry_on=row["gave_up_at"] is None,
            )
        )
    return owed


def _claim(
    conn: sqlite3.Connection, rows: list[ClaimedNotificationRow], of: _Update
) -> tuple[str, set[int]]:
    """Stamp the mail *of* the rows it is still due for; the stamp, and the ids of those rows. Not
    one another pass has, or whose account has been deleted since the row was read."""
    stamp = now_iso()
    taken = set()
    with conn:
        for row in rows:
            cur = conn.execute(
                f"UPDATE download_notifications SET {of.column} = ? "
                f"WHERE id = ? AND {of.column} IS NULL AND (email != '' OR username IS NOT NULL) "
                f"AND {of.guard}",
                (stamp, row.id),
            )
            if cur.rowcount:
                taken.add(row.id)
    return stamp, taken


def _unclaim(conn: sqlite3.Connection, ids: set[int], of: _Update, stamp: str) -> None:
    try:
        with conn:
            conn.executemany(
                f"UPDATE download_notifications SET {of.column} = NULL "
                f"WHERE id = ? AND {of.column} = ?",
                [(row_id, stamp) for row_id in sorted(ids)],
            )
    except sqlite3.Error:
        logger.warning("request updates: could not free row(s) %s for a retry", sorted(ids))


def _deliver(
    conn: sqlite3.Connection, mailer: MailSender, desk: Desk, mail: PersonMail, of: _Update
) -> None:
    """Claim the rows of one person's mail, send it, and free them when the send fails.

    An address the provider refuses for good is given up as the ready mail gives it up.
    """
    to = mail.to

    def build(news: list[News]) -> tuple[str, str, str]:
        return build_request_mail(of.mail, news, desk, email=to.email, username=to.username)

    # Made before the rows are taken, as TMDB may be asked for its words.
    subject, html, stop = build(mail.news)
    stamp, taken = _claim(conn, [n.row for n in mail.news], of)
    if not taken:
        return
    if len(taken) < len(mail.news):
        try:
            subject, html, stop = build([n for n in mail.news if n.row.id in taken])
        except Exception:
            _unclaim(conn, taken, of, stamp)
            raise
    outcome = send_request_mail(
        mailer, to=to.email, subject=subject, html=html, stop_url=stop, ids=sorted(taken)
    )
    if outcome == "again":
        _unclaim(conn, taken, of, stamp)
    elif outcome == "never" and of is _LOOKING:
        for news in mail.news:
            if news.row.id in taken:
                _give_up(conn, news.row)


def send_request_updates(
    conn: sqlite3.Connection,
    secret_key: str,
    cards: Sequence[Mapping[str, object]],
    *,
    now: float,
) -> None:
    """Send the "couldn't find it" mails owed and the "still looking" mails due, for the
    titles *cards* show searching at *now*, through the mail provider chosen: one of each to a
    person. Nothing is sent, or claimed, when it is not set up.

    Each goes to the current address of the user who asked; one whose user has turned updates
    off, or has no email, is marked done unsent.
    """
    from mediaman.domain.mail.provider import load_mailer
    from mediaman.shared.settings_reader import get_string_setting

    not_found = _not_found_due(conn)
    looking = [
        News(row, seasons=() if row.season_number is None else (row.season_number,))
        for row in _still_looking_due(conn, cards, now)
    ]
    if not (not_found or looking):
        return
    mailer = load_mailer(conn, secret_key)
    if mailer is None:
        logger.debug("Request updates skipped — mail not configured")
        return
    desk = Desk(
        conn,
        get_string_setting(conn, "base_url", secret_key=secret_key),
        secret_key,
        _fetch_suggestions_batch(conn, [news.row for news in not_found + looking]),
    )
    for of, due in ((_NOT_FOUND, not_found), (_LOOKING, looking)):
        said: list[tuple[Addressee, News]] = []
        for news in due:
            to = addressee(conn, news.row, "updates")
            if to.wanted and "@" in to.email:
                said.append((to, news))
            else:
                # Turned off, or no address: the update is done with, unsent, since mailed once
                # one is added it would no longer be news. A ready mail may still come.
                _claim(conn, [news.row], of)
        for mail in by_person(said):
            try:
                _deliver(conn, mailer, desk, mail, of)
            except Exception:  # rationale: one person's mail must not stop every pass for the rest
                logger.warning(
                    "request updates: the mail of row(s) %s could not be made",
                    [news.row.id for news in mail.news],
                    exc_info=True,
                )


def mail_request_updates(conn: sqlite3.Connection, secret_key: str) -> None:
    """Mail the people waiting on what the engine still searches for, and on what it gave up
    on; nobody while the engine cannot be asked, as it cannot tell then."""
    try:
        engine = current.engine()
    except EngineUnavailable:
        return
    try:
        cards = engine_cards(engine, now_utc().date())
        send_request_updates(conn, secret_key, cards, now=time.time())
    # rationale: the mails are tried again at the next run, whatever failed in this one
    except Exception:
        logger.warning("request updates: pass failed", exc_info=True)
