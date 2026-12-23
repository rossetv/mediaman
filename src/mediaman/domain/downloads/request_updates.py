"""What a requester is told while a title is not there.

One mail, "still looking", goes to the people waiting on a request row once the title has been
searched for an hour and the row is an hour old, or at once when the engine has given it up for
a while, or all it finds is of release groups that are left out. It is still looked for, and the
row stays open, for the ready mail.

A person hears of every row due in one pass in one mail. It goes once per row: ``looking_sent_at``
is stamped before the send, and the stamp is taken back when the send fails so a later pass tries
again; a crash between the two loses the mail rather than sending it twice.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from mediaman.domain.downloads._notification_claims import (
    STILL_LIVE,
    ClaimedNotificationRow,
    _row_to_claimed,
    live_since,
)
from mediaman.domain.downloads._notification_email import Desk, News, build_request_mail
from mediaman.domain.downloads._notification_send import (
    Addressee,
    PersonMail,
    addressee,
    by_person,
    send_request_mail,
)
from mediaman.domain.downloads.notifications import _fetch_suggestions_batch, _give_up
from mediaman.domain.downloads.queue.from_engine import not_out_yet
from mediaman.domain.downloads.titles import IN_LINE
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    Engine,
    EngineUnavailable,
    QueueStatus,
    SeasonState,
    TitleKey,
)
from mediaman.domain.mail.sending import MailSender
from mediaman.shared.time import now_iso, now_utc

logger = logging.getLogger(__name__)

#: How long a title is searched for, and a request waits, before its requester hears it is
#: still being looked for: one not found within the hour rarely is.
STILL_LOOKING_AFTER_SECONDS = 3600
#: How long before its request row is written the search of a press may have started.
_PRESS_LEAD_SECONDS = 60


@dataclass(frozen=True, slots=True)
class Sought:
    """A film, or one season of a show, that the engine searches for."""

    key: TitleKey
    since: float
    season: int | None = None
    tvdb_id: int | None = None
    gave_up: bool = False
    #: When the last search started, where all it found is of release groups that are left out.
    left_out_at: float | None = None
    #: Of a show, its wanted seasons, and those with a download under way.
    seasons: tuple[SeasonState, ...] = ()
    coming: frozenset[int] = frozenset()


def sought(engine: Engine, today: date) -> list[Sought]:
    """What the engine still searches for on *today*. A title nothing of which is out yet is not
    looked for in vain, so is left out."""
    queue = engine.queue()
    not_out = not_out_yet(engine, queue, today)
    searches = [
        q
        for q in queue
        if q.status is QueueStatus.SEARCHING
        and q.searching_since
        and q.key not in not_out
        # Found, and only waits its turn behind the title's other downloads.
        and q.outcome != IN_LINE
    ]
    shows = {q.key for q in searches if q.key.kind == "tv"}
    states = engine.states(shows)
    ids = {key: engine.title_for("tv", tmdb_id=key.tmdb_id) for key in shows}
    coming: dict[TitleKey, set[int]] = {key: set() for key in shows}
    for q in queue:
        if q.status is not QueueStatus.SEARCHING and q.key in shows:
            coming[q.key] |= {e.season for e in q.episodes}
    found = []
    for q in searches:
        assert q.searching_since is not None  # asked above
        since = q.searching_since.timestamp()
        searched = q.last_searched_at if q.all_left_out and not q.looking else None
        left_out_at = searched.timestamp() if searched else None
        if q.key.kind == "movie":
            found.append(Sought(q.key, since, gave_up=q.gave_up, left_out_at=left_out_at))
            continue
        title, state = ids[q.key], states.get(q.key)
        found += [
            Sought(
                q.key,
                since,
                season,
                title.tvdb_id if title else None,
                q.gave_up,
                left_out_at,
                tuple(s for s in state.seasons if s.wanted) if state else (),
                frozenset(coming[q.key]),
            )
            for season in sorted({e.season for e in q.episodes})
        ]
    return found


def _is_for(one: Sought, row: ClaimedNotificationRow) -> bool:
    """Whether *one* is part of what *row* asked for, matched as the ready mail matches it."""
    if (one.key.kind == "movie") != (row.service == "radarr"):
        return False
    if row.tmdb_id != one.key.tmdb_id and (one.tvdb_id is None or row.tvdb_id != one.tvdb_id):
        return False
    # Specials are no part of a show asked for whole.
    return one.season != 0 if row.season_number is None else one.season == row.season_number


def _due(conn: sqlite3.Connection, searched: Sequence[Sought], now: float) -> list[News]:
    """What to say of each waiting row that is due its mail. A show some of which is still on its
    way waits for that, so that the mail says all that is there."""
    rows = conn.execute(
        "SELECT id, email, title, media_type, tmdb_id, tvdb_id, service, season_number, username,"
        " created_at, unread_ask FROM download_notifications WHERE notified = 0 AND looking_sent_at IS NULL"
        f" AND (email LIKE '%@%' OR username IS NOT NULL) AND {STILL_LIVE}",
        (live_since(),),
    ).fetchall()
    due = []
    for found in rows:
        row = _row_to_claimed(found, "")
        seasons = () if row.season_number is None else (row.season_number,)
        mine = [one for one in searched if _is_for(one, row)]
        waited = datetime.fromisoformat(found["created_at"]).timestamp()
        if found["unread_ask"] is not None and not mine:
            # The engine has yet to take the ask, which is tried again and again.
            if now - waited >= STILL_LOOKING_AFTER_SECONDS:
                due.append(News(row, seasons=seasons, searched=False))
            continue
        # With only posts that never arrive on offer there is no hour to wait out, once a
        # search made for this ask has found so.
        if not any(
            one.gave_up
            or (one.left_out_at or 0) >= waited - _PRESS_LEAD_SECONDS
            or now - max(one.since, waited) >= STILL_LOOKING_AFTER_SECONDS
            for one in mine
        ):
            continue
        asked = [
            s
            for s in mine[0].seasons
            if (s.number if row.season_number is None else s.number == row.season_number)
        ]
        if mine[0].coming & {s.number for s in asked}:
            continue
        here, out = sum(s.with_file for s in asked), sum(s.aired - s.stopped for s in asked)
        due.append(News(row, seasons=seasons, part=(here, out) if here else None))
    return due


def close_given_up(conn: sqlite3.Connection, card: Mapping[str, object], seasons: object) -> None:
    """Note on the waiting rows of *card*'s title that the engine gave it up for a while. They
    stay open, and nothing here reads that: ``sought`` asks the engine itself."""
    kind = "movie" if card.get("kind") == "movie" else "tv"
    numbers = json.dumps(seasons) if isinstance(seasons, list) else None
    with conn:
        conn.execute(
            "UPDATE download_notifications SET gave_up_at = COALESCE(gave_up_at, ?)"
            " WHERE notified != 1 AND (media_type = 'movie') = (? = 'movie')"
            " AND (tmdb_id = ? OR tvdb_id = ?) AND (season_number IS NULL OR ? IS NULL"
            " OR season_number IN (SELECT value FROM json_each(?)))",
            (now_iso(), kind, card.get("tmdb_id"), card.get("tvdb_id"), numbers, numbers),
        )


def _claim(conn: sqlite3.Connection, rows: list[ClaimedNotificationRow]) -> tuple[str, set[int]]:
    """Stamp the rows the mail is still due for; the stamp, and the ids of those rows. Not one
    another pass has, or whose account has been deleted since the row was read."""
    stamp = now_iso()
    taken = set()
    with conn:
        for row in rows:
            cur = conn.execute(
                "UPDATE download_notifications SET looking_sent_at = ?"
                " WHERE id = ? AND looking_sent_at IS NULL AND notified = 0"
                " AND (email != '' OR username IS NOT NULL)",
                (stamp, row.id),
            )
            if cur.rowcount:
                taken.add(row.id)
    return stamp, taken


def _unclaim(conn: sqlite3.Connection, ids: set[int], stamp: str) -> None:
    try:
        with conn:
            conn.executemany(
                "UPDATE download_notifications SET looking_sent_at = NULL"
                " WHERE id = ? AND looking_sent_at = ?",
                [(row_id, stamp) for row_id in sorted(ids)],
            )
    except sqlite3.Error:
        logger.warning("request updates: could not free row(s) %s for a retry", sorted(ids))


def _deliver(conn: sqlite3.Connection, mailer: MailSender, desk: Desk, mail: PersonMail) -> None:
    """Claim the rows of one person's mail, send it, and free them when the send fails.

    An address the provider refuses for good is given up as the ready mail gives it up.
    """
    to = mail.to

    def build(news: list[News]) -> tuple[str, str, str]:
        return build_request_mail("looking", news, desk, email=to.email, username=to.username)

    # Made before the rows are taken, as TMDB may be asked for its words.
    subject, html, stop = build(mail.news)
    stamp, taken = _claim(conn, [n.row for n in mail.news])
    if not taken:
        return
    if len(taken) < len(mail.news):
        try:
            subject, html, stop = build([n for n in mail.news if n.row.id in taken])
        except Exception:
            _unclaim(conn, taken, stamp)
            raise
    outcome = send_request_mail(
        mailer, to=to.email, subject=subject, html=html, stop_url=stop, ids=sorted(taken)
    )
    if outcome == "again":
        _unclaim(conn, taken, stamp)
    elif outcome == "never":
        for news in mail.news:
            if news.row.id in taken:
                _give_up(conn, news.row)


def send_request_updates(
    conn: sqlite3.Connection, secret_key: str, searched: Sequence[Sought], *, now: float
) -> None:
    """Send the "still looking" mails due at *now* for what is *searched* for, through the mail
    provider chosen: one to a person. Nothing is sent, or claimed, when it is not set up.

    Each goes to the current address of the user who asked; one whose user has turned updates
    off, or has no email, is marked done unsent.
    """
    from mediaman.domain.mail.provider import load_mailer
    from mediaman.shared.settings_reader import get_string_setting

    due = _due(conn, searched, now)
    if not due:
        return
    mailer = load_mailer(conn, secret_key)
    if mailer is None:
        logger.debug("Request updates skipped — mail not configured")
        return
    desk = Desk(
        conn,
        get_string_setting(conn, "base_url", secret_key=secret_key),
        secret_key,
        _fetch_suggestions_batch(conn, [news.row for news in due]),
    )
    said: list[tuple[Addressee, News]] = []
    for news in due:
        to = addressee(conn, news.row, "updates")
        if to.wanted and "@" in to.email:
            said.append((to, news))
        else:
            # Turned off, or no address: the update is done with, unsent, since mailed once
            # one is added it would no longer be news. A ready mail may still come.
            _claim(conn, [news.row])
    for mail in by_person(said):
        try:
            _deliver(conn, mailer, desk, mail)
        except Exception:  # rationale: one person's mail must not stop every pass for the rest
            logger.warning(
                "request updates: the mail of row(s) %s could not be made",
                [news.row.id for news in mail.news],
                exc_info=True,
            )


def mail_request_updates(conn: sqlite3.Connection, secret_key: str) -> None:
    """Mail the people waiting on what the engine still searches for; nobody while the engine
    cannot be asked, as it cannot tell then."""
    try:
        engine = current.engine()
    except EngineUnavailable:
        return
    try:
        searched = sought(engine, now_utc().date())
        send_request_updates(conn, secret_key, searched, now=time.time())
    # rationale: the mails are tried again at the next run, whatever failed in this one
    except Exception:
        logger.warning("request updates: pass failed", exc_info=True)
