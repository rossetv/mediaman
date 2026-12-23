"""Notifications of titles asked for: the rows people wait on, and the "ready" mail.

Each library sync asks the engine whether each requested title is there. When it has gone
through them all, every person whose titles are ready gets one mail about them. Its rows are
written down as mailed before it goes and freed again when the provider turns it down, so a
crash or a provider that does not answer never has one sent twice.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Collection
from datetime import datetime

from mediaman.domain.downloads._notification_backoff import (
    _clear_backoff,
    _is_backed_off,
    _record_failure,
    _record_poll_attempt,
)
from mediaman.domain.downloads._notification_claims import (
    STILL_LIVE,
    STRANDED_CLAIM_GRACE_SECONDS,
    ClaimedNotificationRow,
    _claim_pending_notifications,
    _release_claim,
    _release_claims_bulk,
    begin_send,
    end_send,
    live_since,
    reconcile_stranded_notifications,
)
from mediaman.domain.downloads._notification_email import (
    Desk,
    News,
    SuggestionsMeta,
    build_request_mail,
)
from mediaman.domain.downloads._notification_send import (
    Addressee,
    PersonMail,
    addressee,
    by_person,
    send_request_mail,
)
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    Engine,
    EngineError,
    EngineUnavailable,
    Kind,
    TitleKey,
    TitleState,
    TitleStatus,
)
from mediaman.domain.library.catalog import ready_note
from mediaman.domain.mail.sending import MailSender
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)


def record_download_notification(
    conn: sqlite3.Connection,
    *,
    email: str,
    title: str,
    media_type: str,
    service: str,
    tmdb_id: int | None = None,
    tvdb_id: int | None = None,
    season_number: int | None = None,
    username: str | None = None,
) -> int | None:
    """Insert a pending notification; the library sync sends it once the item is all there.
    Returns the new row's id, None where one waits already.

    A request carries a TMDB id, a TVDB id or both, each in its own column. With a
    *season_number* the notification waits for that season alone. A request that
    already has an unsent notification gets no second one. *username* is the signed-in
    person asking, whose address at send time the mail goes to, so their *email* may be "";
    an emailed link has none. One unsent for so long it expired counts for nothing. Does not
    commit; the caller owns the transaction.
    """
    from mediaman.shared.time import now_iso

    now = now_iso()
    cur = conn.execute(
        "INSERT INTO download_notifications "
        "(email, title, media_type, tmdb_id, tvdb_id, service, season_number, notified, "
        "created_at, username) SELECT ?, ?, ?, ?, ?, ?, ?, 0, ?, ? WHERE NOT EXISTS ("
        "SELECT 1 FROM download_notifications "
        "WHERE service = ? AND notified != 1 "
        "AND season_number IS ? AND (tmdb_id = ? OR tvdb_id = ?) "
        "AND (username = ? OR (email != '' AND email = ? COLLATE NOCASE "
        f"AND (username IS NULL OR ? IS NULL))) AND {STILL_LIVE})",
        (
            *(email, title, media_type, tmdb_id, tvdb_id, service, season_number, now, username),
            *(service, season_number, tmdb_id, tvdb_id, username, email, username, live_since()),
        ),
    )
    return cur.lastrowid if cur.rowcount else None


def requested_tvdb_id(conn: sqlite3.Connection, tmdb_id: int) -> int | None:
    """The TVDB id a show was last asked for under."""
    row = conn.execute(
        "SELECT tvdb_id FROM download_notifications WHERE service = 'sonarr' AND tmdb_id = ? "
        "AND tvdb_id IS NOT NULL ORDER BY id DESC LIMIT 1",
        (tmdb_id,),
    ).fetchone()
    return row[0] if row else None


def remember_tvdb_id(conn: sqlite3.Connection, *, tmdb_id: int, tvdb_id: int) -> None:
    """Keep the TVDB id of a show asked for with nobody to mail, for requested_tvdb_id. Does
    not commit.

    The row has no address, nothing to send and no title, so that it is no request for one.
    """
    from mediaman.shared.time import now_iso

    if requested_tvdb_id(conn, tmdb_id) != tvdb_id:
        conn.execute(
            "INSERT INTO download_notifications "
            "(email, title, media_type, tmdb_id, tvdb_id, service, notified, created_at) "
            "VALUES ('', '', 'tv', ?, ?, 'sonarr', 1, ?)",
            (tmdb_id, tvdb_id, now_iso()),
        )


def has_unsent_notification(
    conn: sqlite3.Connection,
    *,
    email: str,
    service: str,
    tmdb_id: int,
    tvdb_id: int | None = None,
    season_number: int | None = None,
    username: str | None = None,
) -> bool:
    """Whether a notification for the title is still to be sent to *email*. A show's row
    may carry only its TVDB id. Without *season_number* only a whole-show row counts, so a
    pending notice for one season does not read as covering the show.

    With *username* it is that person's own: one that names nobody is theirs only while
    no other user has the address.
    """
    row = conn.execute(
        "SELECT 1 FROM download_notifications "
        "WHERE service = ? AND notified != 1 "
        "AND season_number IS ? AND (tmdb_id = ? OR tvdb_id = ?) "
        "AND (username = ? OR (email = ? COLLATE NOCASE AND (? IS NULL OR (username IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM admin_users u "
        f"WHERE u.email = ? COLLATE NOCASE AND u.username != ?))))) AND {STILL_LIVE} LIMIT 1",
        (
            *(service, season_number, tmdb_id, tvdb_id),
            *(username, email, username, email, username, live_since()),
        ),
    ).fetchone()
    return row is not None


def _ended(
    found: TitleState | None, season_number: int | None, mine: bool, pressed: Collection[int] | None
) -> bool:
    """Whether the stop just made of the seasons *pressed*, None for all, ends a row: nothing of
    what it asked for is here or still to come, or it is the ask of whoever pressed (*mine*) and
    no more of it comes. Anybody else is told what is here."""
    if found is None:
        return True
    if found.key.kind == "movie":
        return found.status is not TitleStatus.IN_LIBRARY
    asked = [
        s
        for s in found.seasons
        if (s.number if season_number is None else s.number == season_number)
    ]
    if any(s.missing for s in asked):
        return False
    if ready_note(found, season_number) is None:
        return not any(s.active for s in asked)
    # With nothing missing stopped, only another copy was, and what is all here is still news.
    return mine and any(
        s.stopped or (not s.wanted and s.with_file < s.aired)
        for s in asked
        if pressed is None or s.number in pressed
    )


def close_stopped(
    conn: sqlite3.Connection,
    engine: Engine,
    key: TitleKey,
    user: str | None,
    seasons: Collection[int] | None,
) -> None:
    """*user* has just stopped the title, or these *seasons* of it: close each ask of it that this
    ended (``_ended``), so that no mail follows. One of the whole show that stays open keeps in
    ``gave_up_seasons`` what was stopped of it, for its mail to count. An error is logged, never
    raised, as the stop stands."""
    try:
        title = engine.title_for(key.kind, tmdb_id=key.tmdb_id)
        found = engine.states([key]).get(key)
        rows = conn.execute(
            "SELECT id, season_number, username IS :user OR (username IS NULL AND EXISTS ("
            "SELECT 1 FROM admin_users u WHERE u.username = :user"
            " AND u.email = download_notifications.email COLLATE NOCASE)) AS mine"
            " FROM download_notifications WHERE notified != 1"
            " AND ready_sent_at IS NULL AND (media_type = 'movie') = (:kind = 'movie')"
            " AND (tmdb_id = :tmdb OR (tmdb_id IS NULL AND tvdb_id = :tvdb))",
            {
                "user": user,
                "kind": key.kind,
                "tmdb": key.tmdb_id,
                "tvdb": title.tvdb_id if title else None,
            },
        ).fetchall()
        stamp = now_utc().isoformat()
        with conn:
            # claimed_at with no ready_sent_at is what reopen_stopped knows such a row by.
            conn.executemany(
                "UPDATE download_notifications SET notified = 1, claimed_at = ?, tmdb_id = ?"
                " WHERE id = ? AND ready_sent_at IS NULL",
                [
                    (stamp, key.tmdb_id, row["id"])
                    for row in rows
                    if _ended(
                        found, row["season_number"], user is not None and bool(row["mine"]), seasons
                    )
                ],
            )
            conn.executemany(
                "UPDATE download_notifications SET gave_up_seasons = (SELECT json_group_array(value)"
                " FROM (SELECT value FROM json_each(COALESCE(gave_up_seasons, '[]'))"
                " UNION SELECT value FROM json_each(?)))"
                " WHERE id = ? AND notified != 1 AND season_number IS NULL",
                [(json.dumps(sorted(seasons or [])), row["id"]) for row in rows],
            )
    except (EngineError, sqlite3.Error):
        logger.exception("The asks of %s could not be closed after a stop", key)


def reopen_stopped(
    conn: sqlite3.Connection, kind: str, tmdb_id: int, seasons: Collection[int] | None
) -> None:
    """What was stopped of the title, or of these *seasons*, is wanted again: open the asks the
    last stop of it closed, but for those their person has made again since. Does not commit."""
    stopped = (
        "notified = 1 AND claimed_at IS NOT NULL AND ready_sent_at IS NULL"
        " AND (media_type = 'movie') = (:kind = 'movie') AND tmdb_id = :tmdb"
        " AND (:seasons IS NULL OR season_number IS NULL"
        " OR season_number IN (SELECT value FROM json_each(:seasons)))"
    )
    conn.execute(
        "UPDATE download_notifications AS d SET notified = 0, claimed_at = NULL"
        f" WHERE {stopped} AND {STILL_LIVE.replace('?', ':live')}"
        f" AND claimed_at = (SELECT MAX(claimed_at) FROM download_notifications WHERE {stopped})"
        " AND NOT EXISTS (SELECT 1 FROM download_notifications n WHERE n.id > d.id"
        " AND n.service = d.service AND n.tmdb_id = d.tmdb_id"
        " AND n.season_number IS d.season_number AND n.username IS d.username"
        " AND n.email = d.email COLLATE NOCASE)",
        {
            "kind": kind,
            "tmdb": tmdb_id,
            "seasons": None if seasons is None else json.dumps(sorted(seasons)),
            "live": live_since(),
        },
    )


def release_notifications(conn: sqlite3.Connection, username: str) -> None:
    """Take the account of *username*, about to be deleted, off its notifications, so that
    nobody is mailed for it and no later account takes them over. Does not commit.

    One made from an emailed link names no account: it is this one's by the address it was
    sent to, if no other account has that. The rows stay, for requested_tvdb_id.
    """
    conn.execute(
        "UPDATE download_notifications SET username = NULL, email = '', notified = 1, "
        "claimed_at = NULL WHERE username = :name OR (username IS NULL AND EXISTS ("
        "SELECT 1 FROM admin_users a WHERE a.username = :name "
        "AND a.email = download_notifications.email COLLATE NOCASE "
        "AND julianday(download_notifications.created_at) >= julianday(a.created_at) "
        "AND NOT EXISTS (SELECT 1 FROM admin_users o "
        "WHERE o.email = a.email COLLATE NOCASE AND o.id != a.id)))",
        {"name": username},
    )


def _build_mailer(
    conn: sqlite3.Connection,
    secret_key: str,
    pending: list[ClaimedNotificationRow],
) -> MailSender | None:
    """Build the mail provider's client, or None (releasing all pending claims in bulk) when
    email is not set up. An empty from-address counts as misconfigured because most MTAs
    reject an empty From header.
    """
    from mediaman.domain.mail.provider import load_mailer

    client = load_mailer(conn, secret_key)
    if client is None:
        logger.debug("Download notifications skipped — email not configured")
        # Single bulk UPDATE + single commit instead of N round-trips.
        # On a backlog of dozens of pending rows the per-row path used
        # to issue one fsync each.
        _release_claims_bulk(conn, pending)
    return client


def _give_up(conn: sqlite3.Connection, row: ClaimedNotificationRow) -> bool:
    """Mark *row* done without a mail; on a database error, free its claim instead.

    The error stays with the row, so the rest of the batch still goes out this tick.
    """
    try:
        with conn:
            conn.execute(
                "UPDATE download_notifications SET notified=1, claimed_at=NULL, ready_sent_at=NULL"
                " WHERE id=?",
                (row.id,),
            )
    except sqlite3.Error:
        logger.exception("Download notification id=%s could not be given up", row.id)
        _release_claim(conn, row)
        return False
    _clear_backoff(row.id)
    return True


def _partition_runnable(
    conn: sqlite3.Connection,
    pending: list[ClaimedNotificationRow],
    now_dt: datetime,
) -> list[ClaimedNotificationRow]:
    """Split *pending* into deferred (backed-off) and runnable rows, releasing the deferred
    ones in bulk.
    """
    # Filter out rows currently in backoff so a sticky outage does
    # not turn into N claim/release cycles per tick. Released back to
    # ``notified=0`` in bulk so the next tick can pick them up if their
    # backoff has elapsed.
    deferred: list[ClaimedNotificationRow] = []
    runnable: list[ClaimedNotificationRow] = []
    for row in pending:
        if row.username is None and "@" not in row.email:
            # Queued with a username instead of an address: it can never be delivered.
            logger.warning(
                "Download notification id=%s has no email address — marking as notified", row.id
            )
            _give_up(conn, row)
        elif _is_backed_off(row.id, now_dt):
            deferred.append(row)
        else:
            runnable.append(row)
    _release_claims_bulk(conn, deferred)
    return runnable


def _fetch_suggestions_batch(
    conn: sqlite3.Connection,
    runnable: list[ClaimedNotificationRow],
) -> dict[int, SuggestionsMeta]:
    """Return a tmdb_id to SuggestionsMeta map from one query, skipped when no row has a
    tmdb_id (an empty IN () is a SQLite syntax error).
    """
    tmdb_ids = sorted({r.tmdb_id for r in runnable if r.tmdb_id is not None})
    if not tmdb_ids:
        return {}
    # rationale: placeholder list built from integer TMDB IDs only; no user input reaches the SQL string
    placeholders = ",".join("?" * len(tmdb_ids))
    rows = conn.execute(
        "SELECT tmdb_id, year, runtime, description, rating, imdb_rating, rt_rating, poster_url "
        f"FROM suggestions WHERE tmdb_id IN ({placeholders}) "
        "ORDER BY COALESCE(poster_url, '') = '', created_at DESC",
        tmdb_ids,
    ).fetchall()
    found: dict[int, SuggestionsMeta] = {}
    for row in rows:
        # A title may be in several batches: the newest that has a poster, else the newest.
        if (tmdb_id := int(row["tmdb_id"])) not in found:
            found[tmdb_id] = SuggestionsMeta(
                tmdb_id=tmdb_id,
                **{k: str(row[k] or "") for k in row.keys() if k != "tmdb_id"},  # noqa: SIM118
            )
    return found


def _part_of(
    conn: sqlite3.Connection, row: ClaimedNotificationRow, state: TitleState
) -> tuple[int, int] | None:
    """How many of the episodes *row* asked for are here, and of how many that are out; None where
    all are, and of a film. Of a whole show a season never wanted is no part of the ask, one
    stopped since is."""
    season = row.season_number
    if season is not None:
        asked = [s for s in state.seasons if s.number == season]
    else:
        (said,) = conn.execute(
            "SELECT gave_up_seasons FROM download_notifications WHERE id = ?", (row.id,)
        ).fetchone() or (None,)
        stopped = json.loads(said or "[]")
        asked = [
            s
            for s in state.seasons
            if s.number and (s.wanted or s.with_file or s.number in stopped)
        ]
    # One whose number is in doubt is out and not here, and is counted apart.
    out = sum(s.aired + s.held for s in asked)
    here = sum(
        s.aired - s.stopped - s.missing if s.wanted else min(s.with_file, s.aired) for s in asked
    )
    return (here, out) if 0 < here < out else None


def _ready_news(
    row: ClaimedNotificationRow, engine: Engine, conn: sqlite3.Connection, now_dt: datetime
) -> News | None:
    """What to say of *row* when its title, or its season, is ready, as ``ready_note`` tells; None
    when it is not. One the engine does not track is not there yet. A row that is not ready, or
    of which the engine cannot tell, is freed for a later tick."""
    kind: Kind = "movie" if row.service == "radarr" else "tv"
    try:
        title = engine.title_for(kind, tmdb_id=row.tmdb_id, tvdb_id=row.tvdb_id)
        state = engine.states([title.key]).get(title.key) if title else None
    except EngineError:
        logger.warning("Engine lookup failed for notification id=%s", row.id, exc_info=True)
        _record_failure(row.id, now_dt)
        _release_claim(conn, row)
        return None
    season = row.season_number if kind == "tv" else None
    if state is None or ready_note(state, season) is None:
        # The short poll throttle, not the failure backoff: a download that takes hours is
        # no failure.
        _record_poll_attempt(row.id, now_dt)
        _release_claim(conn, row)
        return None
    return News(
        row,
        seasons=() if season is None else (season,),
        part=_part_of(conn, row, state),
        episodes=sum(s.with_file for s in state.seasons if s.number == season),
    )


def _ready_for(
    conn: sqlite3.Connection, row: ClaimedNotificationRow, engine: Engine, now_dt: datetime
) -> tuple[Addressee, News] | None:
    """Whom to tell that the title of *row* is ready, or None. One that is ready while its user
    has no address, or has turned ready emails off, is closed unsent; one still downloading
    waits."""
    # The two names are what rows were recorded with; any other is damaged data, which
    # would wait for ever.
    if row.service not in ("radarr", "sonarr"):
        logger.warning(
            "Download notification id=%s has unknown service=%r — marking as notified "
            "to drain the queue rather than spinning indefinitely",
            row.id,
            row.service,
        )
        _give_up(conn, row)
        return None
    try:
        news = _ready_news(row, engine, conn, now_dt)
        if news is None:
            return None
        to = addressee(conn, row, "ready")
    except sqlite3.Error:
        logger.exception("Failed to check download notification id=%s", row.id)
        _record_failure(row.id, now_dt)
        _release_claim(conn, row)
        return None
    if "@" not in to.email or not to.wanted:
        # Mailed later, when an address is added or the mails are on again, it would no longer
        # be news.
        why = "ready emails are off" if "@" in to.email else "no email address"
        logger.info("Download notification id=%s closed unsent: %s", row.id, why)
        _give_up(conn, row)
        return None
    return to, news


def _send_ready(
    conn: sqlite3.Connection, mail: PersonMail, desk: Desk, mailer: MailSender, now_dt: datetime
) -> None:
    """Send one person's ready mail. On a failure that a later try may mend its rows are freed,
    with a backoff so that a provider that is down is not asked every minute."""
    rows = [n.row for n in mail.news]
    to = mail.to

    def build(news: list[News]) -> tuple[str, str, str]:
        return build_request_mail("ready", news, desk, email=to.email, username=to.username)

    def try_later() -> None:
        for row in rows:
            _record_failure(row.id, now_dt)

    taken: list[ClaimedNotificationRow] = []
    try:
        # Made before the rows are taken, as TMDB may be asked for its words.
        subject, html, stop = build(mail.news)
        taken = begin_send(conn, rows)
        still = {row.id for row in taken}
        if still and len(taken) < len(rows):
            subject, html, stop = build([n for n in mail.news if n.row.id in still])
    # rationale: one person's mail must not stop the others'; nothing of it has gone out.
    except Exception:
        logger.exception(
            "The ready mail of notification(s) %s could not be made", [r.id for r in rows]
        )
        try_later()
        _release_claims_bulk(conn, [*rows, *taken])
        return
    if not taken:
        logger.info("The ready mail's notifications were claimed by another tick")
        return
    outcome = send_request_mail(
        mailer,
        to=to.email,
        subject=subject,
        html=html,
        stop_url=stop,
        ids=[row.id for row in taken],
    )
    if outcome == "never":
        for row in taken:
            _give_up(conn, row)
        return
    end_send(conn, taken, outcome)
    if outcome == "again":
        try_later()
    else:
        for row in taken:
            _clear_backoff(row.id)


def check_download_notifications(conn: sqlite3.Connection, secret_key: str) -> None:
    """Mail each person who asked for titles that are now ready, once about them all.

    Per tick: free or close what a crashed worker left, atomically claim the waiting rows, ask
    the engine for each, then send one mail a person and close its rows, or free them when it is
    not ready or the send fails. While the engine cannot be asked (switched off or starting)
    nothing is claimed. Called from the library sync job.
    """
    try:
        engine = current.engine()
    except EngineUnavailable:
        # Nothing can tell whether a title is there, so nothing is claimed.
        return
    # Imported here: that module imports this one.
    from mediaman.domain.media_actions.requests import finish_unread_asks

    finish_unread_asks(conn, engine, secret_key)
    pending = _claim_pending_notifications(conn)
    if not pending:
        return
    try:
        _send_claimed(conn, secret_key, pending, engine)
    except BaseException:
        # A row still at the batch's stamp has not begun to send (begin_send restamps it), so it
        # is freed now rather than an hour on; the others keep their claims.
        _release_claims_bulk(conn, pending)
        raise


def _send_claimed(
    conn: sqlite3.Connection,
    secret_key: str,
    pending: list[ClaimedNotificationRow],
    engine: Engine,
) -> None:
    """Check each of the rows the tick has claimed, then send and mark them, person by person."""
    from mediaman.shared.settings_reader import get_string_setting

    mailer = _build_mailer(conn, secret_key, pending)
    if mailer is None:
        return
    now_dt = now_utc()
    runnable = _partition_runnable(conn, pending, now_dt)
    ready = [said for row in runnable if (said := _ready_for(conn, row, engine, now_dt))]
    if not ready:
        return
    desk = Desk(
        conn,
        get_string_setting(conn, "base_url", secret_key=secret_key),
        secret_key,
        _fetch_suggestions_batch(conn, [news.row for _, news in ready]),
    )
    for mail in by_person(ready):
        _send_ready(conn, mail, desk, mailer, now_dt)


__all__ = [
    "STRANDED_CLAIM_GRACE_SECONDS",
    "check_download_notifications",
    "close_stopped",
    "has_unsent_notification",
    "reconcile_stranded_notifications",
    "record_download_notification",
    "release_notifications",
    "reopen_stopped",
]
