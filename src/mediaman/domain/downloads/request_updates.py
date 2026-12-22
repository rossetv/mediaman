"""What a requester is told before a title is there.

Two mails go to the people waiting on a request row: "still looking", once the title has
been searched for an hour and the row is an hour old, and "couldn't find it", once
auto-abandon has stopped looking for it, which also closes the row so no ready mail follows,
unless the row asked for a whole show of which more stays monitored.

Each goes once per row. Its column is stamped before the send, and the stamp is taken back
when the send fails so a later pass tries again; a crash between the two loses the mail
rather than sending it twice.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import requests

from mediaman.domain.downloads._notification_claims import (
    STILL_LIVE,
    ClaimedNotificationRow,
    _row_to_claimed,
    live_since,
)
from mediaman.domain.downloads._notification_email import (
    build_update_payload,
    season_label,
    seasons_label,
)
from mediaman.domain.downloads.notifications import (
    _fetch_suggestions_batch,
    _give_up,
    _refused_for_good,
    addressee,
)
from mediaman.domain.downloads.queue.from_engine import not_out_yet
from mediaman.domain.engine import current
from mediaman.domain.engine.api import Engine, EngineUnavailable, QueueStatus
from mediaman.domain.mail.sending import MailTransportError, describe_refusal
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.format import mask_email
from mediaman.shared.time import now_iso, now_utc

if TYPE_CHECKING:
    from mediaman.domain.mail.sending import MailSender

logger = logging.getLogger(__name__)

#: How long a title is searched for, and a request waits, before its requester hears it is
#: still being looked for: one not found within the hour rarely is.
STILL_LOOKING_AFTER_SECONDS = 3600

#: A "couldn't find it" mail of a closed row that could not go out is tried again for this long.
_NOT_FOUND_TRIED_FOR = timedelta(days=7)

_COLUMNS = "id, email, title, media_type, tmdb_id, tvdb_id, service, season_number, username"

_LOOKING = "looking_sent_at"
_NOT_FOUND = "gave_up_sent_at"

#: SQL true of a row owed its "couldn't find it" mail: one a give-up closed, which alone
#: carries gave_up_at, or a whole-show row left open with seasons given up and not yet mailed
#: ready.
_GIVEN_UP = "(gave_up_at IS NOT NULL OR (gave_up_seasons IS NOT NULL AND notified = 0))"

#: SQL true of a row whose "still looking" mail may still go.
_LOOKING_GUARD = "notified = 0 AND gave_up_seasons IS NULL"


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
            f"AND {_LOOKING} IS NULL AND gave_up_seasons IS NULL AND gave_up_at IS NULL "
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


def _not_found_due(conn: sqlite3.Connection) -> list[tuple[ClaimedNotificationRow, list[int]]]:
    """The rows still owed their "couldn't find it" mail, each with its seasons: a closed one
    for a week, a whole-show one left open for as long as it waits."""
    since = (now_utc() - _NOT_FOUND_TRIED_FOR).isoformat()
    rows = conn.execute(
        f"SELECT {_COLUMNS}, gave_up_seasons FROM download_notifications "
        f"WHERE {_GIVEN_UP} AND {_NOT_FOUND} IS NULL AND (email LIKE '%@%' OR username IS NOT NULL) "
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
        owed.append((_row_to_claimed(row, ""), numbers))
    return owed


def _claim(conn: sqlite3.Connection, row_id: int, column: str, guard: str) -> str | None:
    """Stamp *column* of the row, while it is unset and *guard* holds; the stamp, or None when
    another pass has it or its account has been deleted since the row was read."""
    stamp = now_iso()
    with conn:
        cur = conn.execute(
            f"UPDATE download_notifications SET {column} = ? "
            f"WHERE id = ? AND {column} IS NULL AND (email != '' OR username IS NOT NULL) "
            f"AND {guard}",
            (stamp, row_id),
        )
    return stamp if cur.rowcount else None


def _unclaim(conn: sqlite3.Connection, row_id: int, column: str, stamp: str) -> None:
    try:
        with conn:
            conn.execute(
                f"UPDATE download_notifications SET {column} = NULL WHERE id = ? AND {column} = ?",
                (row_id, stamp),
            )
    except sqlite3.Error:
        logger.warning("request updates: could not free row id=%s for a retry", row_id)


def _deliver(
    conn: sqlite3.Connection,
    mailer: MailSender,
    row: ClaimedNotificationRow,
    column: str,
    payload: tuple[str, str],
) -> None:
    """Claim *row*'s mail by *column*, send it, and free the claim when the send fails.

    An address Mailgun refuses for good is given up as the ready mail gives it up. A
    provider's refusal is logged as one line with every address in it masked.
    """
    guard = _LOOKING_GUARD if column == _LOOKING else _GIVEN_UP
    try:
        stamp = _claim(conn, row.id, column, guard)
    except sqlite3.Error:
        logger.warning("request updates: could not claim row id=%s", row.id, exc_info=True)
        return
    if stamp is None:
        return
    subject, html = payload
    try:
        mailer.send(to=row.email, subject=subject, html=html)
    except SafeHTTPError as exc:
        if _refused_for_good(exc, row.email):
            logger.warning(
                "Request update id=%s to %s for '%s' cannot be sent — giving it up: %s",
                row.id,
                mask_email(row.email),
                row.title,
                describe_refusal(exc),
            )
            if column == _LOOKING:
                _give_up(conn, row)
            return
        _failed(conn, row, column, stamp, describe_refusal(exc))
        return
    except MailTransportError as exc:
        if _refused_for_good(exc, row.email):
            logger.warning(
                "Request update id=%s to %s for '%s' cannot be sent — giving it up: %s",
                row.id,
                mask_email(row.email),
                row.title,
                describe_refusal(exc),
            )
            if column == _LOOKING:
                _give_up(conn, row)
            return
        _failed(conn, row, column, stamp, describe_refusal(exc))
        return
    except requests.RequestException:
        _failed(conn, row, column, stamp)
        return
    except ValueError:
        # The client turns down an address or subject no try would change.
        logger.warning(
            "Request update id=%s to %s for '%s' cannot be sent — giving it up",
            row.id,
            mask_email(row.email),
            row.title,
        )
        return
    except Exception:  # rationale: an unforeseen failure frees the claim for a later pass
        _failed(conn, row, column, stamp)
        return
    logger.info("Request update sent to %s for '%s'", mask_email(row.email), row.title)


def _failed(
    conn: sqlite3.Connection,
    row: ClaimedNotificationRow,
    column: str,
    stamp: str,
    reply: str | None = None,
) -> None:
    """Log the failure and free the claim. With the provider's *reply*, already masked, the
    line says it instead of a traceback, which would hold the reply unmasked.
    """
    if reply is None:
        logger.warning(
            "Request update id=%s to %s for '%s' failed; trying again later",
            row.id,
            mask_email(row.email),
            row.title,
            exc_info=True,
        )
    else:
        logger.warning(
            "Request update id=%s to %s for '%s' failed; trying again later: %s",
            row.id,
            mask_email(row.email),
            row.title,
            reply,
        )
    _unclaim(conn, row.id, column, stamp)


def send_request_updates(
    conn: sqlite3.Connection,
    secret_key: str,
    cards: Sequence[Mapping[str, object]],
    *,
    now: float,
) -> None:
    """Send the "couldn't find it" mails owed and the "still looking" mails due, for the
    titles *cards* show searching at *now*, through the mail provider chosen. Nothing is
    sent, or claimed, when it is not set up.

    Each goes to the current address of the user who asked; one whose user has turned updates
    off, or has no email, is marked done unsent.
    """
    from mediaman.domain.mail.provider import load_mailer
    from mediaman.shared.settings_reader import get_string_setting

    not_found = _not_found_due(conn)
    looking = _still_looking_due(conn, cards, now)
    if not (not_found or looking):
        return
    mailer = load_mailer(conn, secret_key)
    if mailer is None:
        logger.debug("Request updates skipped — mail not configured")
        return
    base_url = get_string_setting(conn, "base_url", secret_key=secret_key)
    suggestions = _fetch_suggestions_batch(conn, [row for row, _ in not_found] + looking)

    def payload(row: ClaimedNotificationRow, template: str, label: str) -> tuple[str, str]:
        return build_update_payload(
            row, template, label, suggestions, base_url=base_url, secret_key=secret_key, conn=conn
        )

    jobs = [
        (row, _NOT_FOUND, "not_found.html", season_label(row.season_number) or seasons_label(n))
        for row, n in not_found
    ]
    jobs += [
        (row, _LOOKING, "still_looking.html", season_label(row.season_number)) for row in looking
    ]
    for row, column, template, label in jobs:
        try:
            address, wanted = addressee(conn, row, "updates")
            if not wanted or "@" not in address:
                # Turned off, or no address: the update is done with, unsent, since mailed once
                # one is added it would no longer be news. A ready mail may still come.
                guard = _LOOKING_GUARD if column == _LOOKING else _GIVEN_UP
                _claim(conn, row.id, column, guard)
                continue
            row = replace(row, email=address)
            _deliver(conn, mailer, row, column, payload(row, template, label))
        except Exception:  # rationale: one row's mail must not stop every pass for the rest
            logger.warning(
                "Request update id=%s to %s for '%s' could not be built",
                row.id,
                mask_email(row.email),
                row.title,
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
