# rationale: this file is the orchestration layer for download notifications;
# the three private submodules (_notification_backoff, _notification_claims,
# _notification_email) already hold the decomposed helpers, leaving only glue
# code here — a further split would distribute a single pipeline across four or
# more files with no cohesive concept to name the extra module.
"""Download completion notifications.

Asks the engine whether each requested title is there and emails the requester a "ready to
watch" notification through the mail provider. Designed to be called frequently (once per
library sync) so users get timely alerts.
"""

from __future__ import annotations

import logging
import re
import smtplib
import sqlite3
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Literal

import requests

from mediaman.domain.engine import current
from mediaman.domain.engine.api import Engine, EngineError, EngineUnavailable, Kind
from mediaman.domain.library.catalog import ready_note
from mediaman.domain.mail.sending import MailTransportError, describe_refusal
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.format import mask_email
from mediaman.shared.time import now_utc

if TYPE_CHECKING:
    from jinja2 import Template

    from mediaman.domain.mail.sending import MailSender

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
    live_since,
    note_sent,
    reconcile_stranded_notifications,
    record_sent,
    restamp_claim,
)
from mediaman.domain.downloads._notification_email import (
    SuggestionsMeta,
)
from mediaman.domain.downloads._notification_email import (
    build_email_payload as _build_email_payload,
)
from mediaman.domain.downloads._notification_email import (
    get_notification_template as _get_notification_template,
)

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


# Mailgun's 400 for a recipient it cannot parse. Every other refusal (the from-address, the
# domain, the key) is about the setup, so it is retried rather than lose every waiting email.
# Amazon SES gives no answer that is surely about the recipient alone, so its are all retried.
_MAILGUN_BAD_RECIPIENT = "'to' parameter is not a valid address"

# An SMTP server's enhanced status code. Only 5.1.x (bad mailbox, address or domain) says the
# address itself is the trouble; a bare 550, a full mailbox (5.2.x), a block or a policy
# refusal (5.7.x) may pass on a later try.
_ENHANCED_CODE = re.compile(r"\b5\.(\d)\.\d+\b")


def _smtp_refuses_address(code: int, reply: bytes | str) -> bool:
    """True for a 5xx reply that carries an explicit 5.1.x code: the address will not be taken."""
    if not 500 <= code <= 599:
        return False
    text = reply.decode("utf-8", "replace") if isinstance(reply, bytes) else reply
    found = _ENHANCED_CODE.search(text)
    return found is not None and found.group(1) == "1"


def _refused_for_good(exc: BaseException, email: str) -> bool:
    """True when the provider turned the recipient address down in a way no later try would
    change: Mailgun's bad-address 400, or an SMTP server's permanent refusal of the recipient.
    """
    if "@" not in email:
        return False
    if isinstance(exc, SafeHTTPError):
        return exc.status_code == 400 and _MAILGUN_BAD_RECIPIENT in exc.body_snippet.lower()
    cause = exc.__cause__ if isinstance(exc, MailTransportError) else None
    if isinstance(cause, smtplib.SMTPRecipientsRefused):
        return all(_smtp_refuses_address(code, reply) for code, reply in cause.recipients.values())
    if isinstance(cause, smtplib.SMTPDataError):
        found = _ENHANCED_CODE.search(_said_by(cause))
        return found is not None and found.group(1) == "1" and cause.smtp_code >= 500
    return False


def _said_by(exc: smtplib.SMTPResponseException) -> str:
    reply = exc.smtp_error
    return reply.decode("utf-8", "replace") if isinstance(reply, bytes) else str(reply)


def addressee(
    conn: sqlite3.Connection, row: ClaimedNotificationRow, kind: Literal["ready", "updates"]
) -> tuple[str, bool]:
    """Where *row*'s mail of *kind* goes now, and whether it is to go at all: the current email
    and choice of the user who asked, "" while they have no email. A row that names nobody,
    or a user no longer there, keeps the address it was stored with.
    """
    if row.username is None:
        return row.email, True
    found = conn.execute(
        f"SELECT email, notify_{kind} AS wanted FROM admin_users WHERE username = ?",
        (row.username,),
    ).fetchone()
    if found is None:
        return row.email, True
    return found["email"] or "", bool(found["wanted"])


def _give_up(conn: sqlite3.Connection, row: ClaimedNotificationRow) -> bool:
    """Mark *row* done without sending it; on a database error, free its claim instead.

    The error stays with the row, so the rest of the batch still goes out this tick.
    """
    try:
        with conn:
            conn.execute("UPDATE download_notifications SET notified=1 WHERE id=?", (row.id,))
    except sqlite3.Error:
        logger.exception("Download notification id=%s could not be given up", row.id)
        _release_claim(conn, row)
        return False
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
    # Batch the suggestions lookup so an N-row tick only fires one query
    # instead of N. Skips when no row has a tmdb_id so we don't run a
    # ``WHERE tmdb_id IN ()`` (which is a syntax error in SQLite).
    tmdb_ids = sorted({r.tmdb_id for r in runnable if r.tmdb_id is not None})
    suggestions_by_tmdb: dict[int, SuggestionsMeta] = {}
    if tmdb_ids:
        # rationale: placeholder list built from integer TMDB IDs only; no user input reaches the SQL string
        placeholders = ",".join("?" * len(tmdb_ids))
        sugg_rows = conn.execute(
            f"SELECT tmdb_id, year, runtime, director, description, rating, "
            f"imdb_rating, rt_rating, poster_url, backdrop_url "
            f"FROM suggestions WHERE tmdb_id IN ({placeholders}) "
            f"ORDER BY backdrop_url IS NULL, created_at DESC",
            tmdb_ids,
        ).fetchall()
        for sr in sugg_rows:
            # Multiple suggestion rows may exist for the same tmdb_id
            # across batches — keep the first hit: the newest row that has a backdrop (an
            # older batch may have none), else the newest row.
            tid = int(sr["tmdb_id"])
            if tid not in suggestions_by_tmdb:
                suggestions_by_tmdb[tid] = SuggestionsMeta(
                    tmdb_id=tid,
                    year=str(sr["year"]) if sr["year"] else "",
                    runtime=str(sr["runtime"]) if sr["runtime"] else "",
                    director=str(sr["director"]) if sr["director"] else "",
                    description=str(sr["description"]) if sr["description"] else "",
                    rating=str(sr["rating"]) if sr["rating"] else "",
                    imdb_rating=str(sr["imdb_rating"]) if sr["imdb_rating"] else "",
                    rt_rating=str(sr["rt_rating"]) if sr["rt_rating"] else "",
                    poster_url=str(sr["poster_url"]) if sr["poster_url"] else "",
                    backdrop_url=str(sr["backdrop_url"]) if sr["backdrop_url"] else "",
                )
    return suggestions_by_tmdb


def _engine_ready(
    row: ClaimedNotificationRow, engine: Engine, now_dt: datetime, conn: sqlite3.Connection
) -> str | Literal[False] | None:
    """Whether the title of *row*, or its season, is ready, as ``ready_note`` says: the note
    when it is ("" where nothing was stopped), else False. One the engine does not track is
    not there yet. None when the engine cannot tell: the claim is then released and the row
    backs off."""
    kind: Kind = "movie" if row.service == "radarr" else "tv"
    try:
        title = engine.title_for(kind, tmdb_id=row.tmdb_id, tvdb_id=row.tvdb_id)
        state = engine.states([title.key]).get(title.key) if title else None
    except EngineError:
        logger.warning("Engine lookup failed for notification id=%s", row.id, exc_info=True)
        _record_failure(int(row.id), now_dt)
        _release_claim(conn, row)
        return None
    if state is None:
        return False
    note = ready_note(state, row.season_number if kind == "tv" else None)
    return False if note is None else note


def _process_one_notification(
    conn: sqlite3.Connection,
    row: ClaimedNotificationRow,
    engine: Engine,
    mailer: MailSender,
    template: Template,
    suggestions_by_tmdb: dict[int, SuggestionsMeta],
    now_dt: datetime,
    base_url: str = "",
    secret_key: str = "",
) -> None:
    """Check availability, send the email to the current address of whoever asked, and mark
    one claimed row. One that is ready while its user has no address, or has turned ready
    emails off, is closed unsent; one still downloading waits.

    Releases the claim back to notified=0 on any failure so a later tick retries.
    Genuine failures get exponential backoff; items still downloading get the short
    poll throttle.
    """
    row_id = row.id
    email = row.email
    title = row.title

    try:
        email, wanted = addressee(conn, row, "ready")
        row = replace(row, email=email)
        # The two names are what rows were recorded with; any other is damaged data, which
        # would wait for ever.
        if row.service not in ("radarr", "sonarr"):
            logger.warning(
                "Download notification id=%s has unknown service=%r — marking as notified "
                "to drain the queue rather than spinning indefinitely",
                row_id,
                row.service,
            )
            _give_up(conn, row)
            return

        ready = _engine_ready(row, engine, now_dt, conn)
        if ready is None:
            return

        if ready is False:
            # Item still downloading — release the claim so the next
            # tick of the scheduler can re-evaluate it.  Use a short
            # poll throttle (not the failure backoff) so a long
            # download doesn't accumulate exponential delay.
            _record_poll_attempt(int(row_id), now_dt)
            _release_claim(conn, row)
            return

        if "@" not in email:
            # Mailed later, when an address is added, it would no longer be news.
            logger.info("Download notification id=%s closed unsent: no email address", row_id)
            if _give_up(conn, row):
                _clear_backoff(int(row_id))
            return

        if not wanted:
            logger.info("Download notification id=%s closed unsent: ready emails are off", row_id)
            if _give_up(conn, row):
                _clear_backoff(int(row_id))
            return

        subject, html = _build_email_payload(
            row,
            suggestions_by_tmdb,
            template,
            base_url,
            secret_key,
            conn,
            ready_note=ready,
        )
        # The claim may be old by now (a long batch, slow lookups): refresh it so
        # reconcile does not free a row whose email is going out.
        restamped = restamp_claim(conn, row)
        if restamped is None:
            logger.info("Download notification id=%s was claimed by another tick", row_id)
            return
        row = restamped
        try:
            mailer.send(to=email, subject=subject, html=html)
        except SafeHTTPError as exc:
            if _refused_for_good(exc, email):
                raise ValueError(
                    f"The mail provider refused the address: HTTP {exc.status_code}"
                ) from exc
            # The provider's reply may name an address, so it is logged masked, not in a traceback.
            raise MailTransportError(exc.status_words) from exc
        except MailTransportError as exc:
            if _refused_for_good(exc, email):
                raise ValueError("The mail server refused the address") from exc
            raise
        # A failed write must not release the claim, or the email would go out again.
        note_sent(row)
        record_sent(conn)
        # Successful send — drop any backoff/poll-throttle state we may
        # have built up for this row during a previous outage or wait.
        _clear_backoff(int(row_id))
        logger.info("Download notification sent to %s for '%s'", mask_email(email), title)

    except (
        SafeHTTPError,
        requests.RequestException,
        MailTransportError,
        sqlite3.Error,
    ) as exc:
        # rationale: outer boundary — scheduler must survive a single bad row;
        # covers mail transport failures (SafeHTTPError, RequestException, MailTransportError),
        # and DB write failures (sqlite3.Error).
        if isinstance(exc, MailTransportError):
            # No traceback: the provider's reply and smtplib's errors name addresses.
            logger.warning(
                "Download notification id=%s to %s for '%s' failed, to be tried again: %s",
                row_id,
                mask_email(email),
                title,
                describe_refusal(exc),
            )
        else:
            logger.exception(
                "Failed to process download notification id=%s to %s for '%s'",
                row_id,
                mask_email(email),
                title,
            )
        # The mail provider (or another downstream) failed — apply the failure backoff
        # so a provider-down period doesn't burn N tries per minute.
        _record_failure(int(row_id), now_dt)
        # Release the claim so a later scheduler tick can retry —
        # otherwise a transient mail outage strands the row at
        # ``notified=2`` forever.
        _release_claim(conn, row)
    except ValueError as exc:
        # Data no try can send, such as a malformed address (requests' own ValueErrors go above).
        refusal = exc.__cause__
        # The provider's own words, one line, with every address in them masked.
        why = f": {describe_refusal(refusal)}" if refusal is not None else ""
        logger.warning(
            "Download notification id=%s to %s for '%s' cannot be sent — giving it up%s",
            row_id,
            mask_email(email),
            title,
            why,
        )
        if _give_up(conn, row):
            _clear_backoff(int(row_id))


def check_download_notifications(conn: sqlite3.Connection, secret_key: str) -> None:
    """Send completion emails for downloads now available in Plex.

    Per tick: record what an earlier tick sent but could not, reset stranded notified=2 rows,
    atomically claim un-notified rows, ask the engine for each and send by email, then mark
    notified=1, or release the claim back to notified=0 if the item is not ready or the send
    fails. While the engine cannot be asked (switched off or starting) nothing is claimed.
    Called from the library sync job.
    """
    if not record_sent(conn):
        return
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
        # A row still at the batch's stamp has not begun to send (a send restamps it first),
        # so it is freed now rather than an hour on; the others keep their claims.
        _release_claims_bulk(conn, pending)
        raise


def _send_claimed(
    conn: sqlite3.Connection,
    secret_key: str,
    pending: list[ClaimedNotificationRow],
    engine: Engine,
) -> None:
    """Check, send and mark each of the rows the tick has claimed."""
    from mediaman.shared.settings_reader import get_string_setting

    mailer = _build_mailer(conn, secret_key, pending)
    if mailer is None:
        return

    # Reuse the module-cached Jinja env + compiled template so a tick
    # with many pending rows doesn't pay the FS-walk + parse cost on
    # every invocation.
    template = _get_notification_template()

    now_dt = now_utc()
    runnable = _partition_runnable(conn, pending, now_dt)
    if not runnable:
        return

    suggestions_by_tmdb = _fetch_suggestions_batch(conn, runnable)
    base_url = get_string_setting(conn, "base_url", secret_key=secret_key)
    for row in runnable:
        _process_one_notification(
            conn,
            row,
            engine,
            mailer,
            template,
            suggestions_by_tmdb,
            now_dt,
            base_url=base_url,
            secret_key=secret_key,
        )


__all__ = [
    "STRANDED_CLAIM_GRACE_SECONDS",
    "check_download_notifications",
    "has_unsent_notification",
    "reconcile_stranded_notifications",
    "record_download_notification",
    "release_notifications",
]
