# rationale: this file is the orchestration layer for download notifications;
# the three private submodules (_notification_backoff, _notification_claims,
# _notification_email) already hold the decomposed helpers, leaving only glue
# code here — a further split would distribute a single pipeline across four or
# more files with no cohesive concept to name the extra module.
"""Download completion notifications.

Polls Radarr/Sonarr for download requests that now have files and emails
the requester a "ready to watch" notification through the mail provider. Designed to be
called frequently (once per library sync) so users get timely alerts.
"""

from __future__ import annotations

import enum
import logging
import re
import smtplib
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal, cast

import requests

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition._types import RadarrMovie
from mediaman.domain.acquisition.base import ArrError
from mediaman.domain.acquisition.state import series_ready
from mediaman.domain.engine.api import Engine, EngineError, EngineUnavailable, Kind, TitleStatus
from mediaman.domain.mail.sending import MailTransportError, describe_refusal
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.format import mask_email
from mediaman.shared.time import now_utc, parse_iso_utc

if TYPE_CHECKING:
    from jinja2 import Template

    from mediaman.domain.acquisition._types import SonarrSeries
    from mediaman.domain.acquisition.base import ArrClient
    from mediaman.domain.acquisition.state import LazyArrClients
    from mediaman.domain.mail.sending import MailSender

from mediaman.domain.downloads._notification_backoff import (
    _clear_backoff,
    _is_backed_off,
    _record_arr_failure,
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
) -> None:
    """Insert a pending notification; the library sync sends it once the item is all there.

    Radarr uses TMDB ids and Sonarr TVDB ids, so each goes in its own column. With a
    *season_number* the notification waits for that season alone. A request that
    already has an unsent notification gets no second one. *username* is the signed-in
    person asking, whose address at send time the mail goes to, so their *email* may be "";
    an emailed link has none. One unsent for so long it expired counts for nothing. Does not
    commit; the caller owns the transaction.
    """
    from mediaman.shared.time import now_iso

    now = now_iso()
    conn.execute(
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


#: A request is of one wait for a title for as long as an emailed link lives.
_SAME_WAIT = timedelta(days=14)


def record_notification_on_its_way(
    conn: sqlite3.Connection,
    held: RadarrMovie | SonarrSeries,
    *,
    email: str,
    title: str,
    media_type: str,
    service: str,
    tmdb_id: int,
    tvdb_id: int | None = None,
    season_number: int | None = None,
    username: str | None = None,
) -> bool:
    """Ask for the email of a title somebody finds on its way, *held* being its entry there,
    and say whether one is to come; *username* is the account asking, when known. Does not
    commit.

    None is asked for while what there is of the title would have it sent at once, nor a
    second one for a wait that was mailed about already.
    """
    mailed = conn.execute(
        "SELECT MAX(created_at) FROM download_notifications "
        "WHERE email = ? COLLATE NOCASE AND service = ? AND notified = 1 AND gave_up_at IS NULL "
        "AND season_number IS ? AND (tmdb_id = ? OR tvdb_id = ?)",
        (email, service, season_number, tmdb_id, tvdb_id),
    ).fetchone()[0]
    deleted = conn.execute(
        "SELECT MAX(a.created_at) FROM deleted_media d JOIN audit_log a ON a.id = d.audit_id "
        "WHERE (d.media_type = 'movie') = ? AND (d.tmdb_id = ? OR d.tvdb_id = ?) "
        "AND (? IS NULL OR d.season_number IS NULL OR d.season_number = ?)",
        (service == "radarr", tmdb_id, tvdb_id, season_number, season_number),
    ).fetchone()[0]
    began = (now_utc() - _SAME_WAIT, parse_iso_utc(held.get("added")), parse_iso_utc(deleted))
    waiting_since = max(when for when in began if when)
    mailed_at = parse_iso_utc(mailed)
    ready = (
        bool(cast("RadarrMovie", held).get("hasFile"))
        if service == "radarr"
        else series_ready(cast("SonarrSeries", held), season_number)
    )
    if not ready and not (mailed_at and mailed_at >= waiting_since):
        record_download_notification(
            conn,
            email=email,
            title=title,
            media_type=media_type,
            service=service,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            season_number=season_number,
            username=username,
        )
    return has_unsent_notification(
        conn,
        email=email,
        service=service,
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        season_number=season_number,
        username=username,
    )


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
    """Whether a notification for the title is still to be sent to *email*. A Sonarr row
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


def _build_sonarr_index(client: ArrClient) -> list[SonarrSeries]:
    """Fetch the full Sonarr library once per tick; every pending row reuses it instead of
    making its own HTTP call.
    """
    return client.get_series()


def _build_radarr_index(client: ArrClient) -> dict[int, RadarrMovie]:
    """Fetch the full Radarr library once per tick as a {tmdbId: movie} index, avoiding a
    per-row HTTP round-trip.
    """
    index: dict[int, RadarrMovie] = {}
    for movie in client.get_movies():
        tid = movie.get("tmdbId")
        if tid:
            index[int(tid)] = movie
    return index


def _find_series(
    series_index: list[SonarrSeries], *, tvdb_id: int | None, tmdb_id: int | None
) -> SonarrSeries | None:
    """The series of *series_index* with the TVDB id, or else the TMDB id; None for none."""
    for s in series_index:
        if (tvdb_id and s.get("tvdbId") == tvdb_id) or (tmdb_id and s.get("tmdbId") == tmdb_id):
            return s
    return None


def _sonarr_ready(
    series_index: list[SonarrSeries],
    *,
    tvdb_id: int | None,
    tmdb_id: int | None,
    season_number: int | None = None,
) -> bool:
    """Return True if the series, or its *season_number* when given, is all there, matching
    by TVDB id first and then TMDB id. *series_index* is pre-fetched once per tick.
    """
    found = _find_series(series_index, tvdb_id=tvdb_id, tmdb_id=tmdb_id)
    return found is not None and series_ready(found, season_number)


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
    # Filter out rows currently in backoff so a sticky *arr outage does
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


class _ArrProbeOutcome(enum.Enum):
    """Sentinel outcomes of _check_arr_availability; an enum so identity checks type
    correctly.
    """

    UNREACHABLE = "unreachable"  # arr lookup failed; claim released, backoff applied
    UNKNOWN_SERVICE = "unknown_service"  # service field not "radarr"/"sonarr"; row drained


_ARR_UNREACHABLE = _ArrProbeOutcome.UNREACHABLE
_ARR_UNKNOWN_SERVICE = _ArrProbeOutcome.UNKNOWN_SERVICE


@dataclass(frozen=True, slots=True)
class RadarrProbeResult:
    ready: bool
    movie: RadarrMovie | None
    arr_unreachable: bool


def _check_radarr_movie(
    arr: LazyArrClients,
    row_id: int,
    tmdb_id: int | None,
    radarr_index: dict[int, RadarrMovie] | None = None,
) -> RadarrProbeResult:
    """Probe Radarr for one movie's file availability.

    Network and HTTP errors surface as arr_unreachable=True so the caller can back off
    and release the claim. With *radarr_index* the lookup is a dict access, and None in
    the index means Radarr does not know the movie. Without an index it falls back to a
    per-row HTTP call.
    """
    radarr_client = arr.radarr()
    if not (radarr_client and tmdb_id):
        return RadarrProbeResult(ready=False, movie=None, arr_unreachable=False)

    if radarr_index is not None:
        # O(1) index lookup — no HTTP round-trip.
        movie = radarr_index.get(tmdb_id)
        return RadarrProbeResult(
            ready=bool(movie and movie.get("hasFile")), movie=movie, arr_unreachable=False
        )

    try:
        movie = radarr_client.get_movie_by_tmdb(tmdb_id)
    # rationale: transient outage / backoff — network blips, 5xx responses,
    # malformed JSON, and Radarr-specific errors must all surface as
    # arr_unreachable=True so the caller releases the claim and applies backoff.
    except (SafeHTTPError, requests.RequestException, ArrError):
        logger.warning(
            "Radarr lookup failed for notification id=%s tmdb=%s",
            row_id,
            tmdb_id,
            exc_info=True,
        )
        return RadarrProbeResult(ready=False, movie=None, arr_unreachable=True)
    return RadarrProbeResult(
        ready=bool(movie and movie.get("hasFile")), movie=movie, arr_unreachable=False
    )


def _check_sonarr_series(
    arr: LazyArrClients,
    row_id: int,
    tvdb_id: int | None,
    tmdb_id: int | None,
    sonarr_series_index: list[SonarrSeries] | None,
    season_number: int | None = None,
) -> tuple[bool, bool]:
    """Probe Sonarr for a series' or season's episode-file availability, returning (ready,
    arr_unreachable). *sonarr_series_index* is the library list pre-fetched once per
    tick.
    """
    sonarr_client = arr.sonarr()
    # Match on TVDB id first (authoritative for Sonarr); fall back
    # to TMDB for series added via TMDB lookup where the Sonarr
    # record happens to carry both.
    if not (sonarr_client and (tvdb_id or tmdb_id)):
        return False, False
    # rationale: transient outage / backoff — symmetric with the Radarr path;
    # network blips, 5xx responses, malformed JSON, and Sonarr-specific errors
    # become arr_unreachable=True so the caller releases the claim and applies backoff.
    try:
        index = (
            sonarr_series_index
            if sonarr_series_index is not None
            else _build_sonarr_index(sonarr_client)
        )
        ready = _sonarr_ready(index, tvdb_id=tvdb_id, tmdb_id=tmdb_id, season_number=season_number)
    except (SafeHTTPError, requests.RequestException, ArrError):
        logger.warning(
            "Sonarr lookup failed for notification id=%s",
            row_id,
            exc_info=True,
        )
        return False, True
    return ready, False


def _check_arr_availability(
    row: ClaimedNotificationRow,
    arr: LazyArrClients,
    now_dt: datetime,
    conn: sqlite3.Connection,
    sonarr_series_index: list[SonarrSeries] | None = None,
    radarr_index: dict[int, RadarrMovie] | None = None,
) -> tuple[bool, RadarrMovie | _ArrProbeOutcome | None]:
    """Check Radarr/Sonarr for file availability, returning (ready, movie_obj).

    movie_obj is a RadarrMovie (Radarr branch), None (no Radarr match, or Sonarr),
    _ArrProbeOutcome.UNREACHABLE (lookup failed; claim released, backoff applied) or
    UNKNOWN_SERVICE (service is neither radarr nor sonarr; row drained).

    Pre-fetch the indexes once per tick to avoid O(N x library) HTTP calls. The radarr
    and sonarr branches each have their own try/except; splitting further would separate
    an except from its try.
    """
    row_id = row.id
    service = row.service

    if service == "radarr":
        result = _check_radarr_movie(arr, row_id, row.tmdb_id, radarr_index)
        ready, movie, arr_unreachable = result.ready, result.movie, result.arr_unreachable
    elif service == "sonarr":
        ready, arr_unreachable = _check_sonarr_series(
            arr, row_id, row.tvdb_id, row.tmdb_id, sonarr_series_index, row.season_number
        )
        movie = None
    else:
        # Unknown service value — drain the row so the scheduler doesn't spin
        # forever on an unrecognisable service string (e.g. DB corruption or
        # a future service type this version doesn't know about).
        logger.warning(
            "Download notification id=%s has unknown service=%r — marking as notified "
            "to drain the queue rather than spinning indefinitely",
            row_id,
            service,
        )
        with conn:
            conn.execute(
                "UPDATE download_notifications SET notified=1 WHERE id=?",
                (row_id,),
            )
        return False, _ARR_UNKNOWN_SERVICE

    if arr_unreachable:
        _record_arr_failure(row_id, now_dt)
        _release_claim(conn, row)
        return False, _ARR_UNREACHABLE

    return ready, movie


def _engine_ready(
    row: ClaimedNotificationRow, engine: Engine, now_dt: datetime, conn: sqlite3.Connection
) -> tuple[bool, _ArrProbeOutcome | None]:
    """Whether the engine has the title of *row* there, as Radarr's file or Sonarr's episodes
    say it of the arr code: a film in the library; a show's season with files and none missing;
    a whole show in the library. One the engine does not track is not there yet. When the engine
    cannot tell, the claim is released and the row backs off, as when Radarr or Sonarr do not
    answer."""
    kind: Kind = "movie" if row.service == "radarr" else "tv"
    try:
        title = engine.title_for(kind, tmdb_id=row.tmdb_id, tvdb_id=row.tvdb_id)
        state = engine.states([title.key]).get(title.key) if title else None
    except EngineError:
        logger.warning("Engine lookup failed for notification id=%s", row.id, exc_info=True)
        _record_arr_failure(int(row.id), now_dt)
        _release_claim(conn, row)
        return False, _ARR_UNREACHABLE
    if state is None:
        return False, None
    if kind == "tv" and row.season_number is not None:
        seasons = [s for s in state.seasons if s.number == row.season_number]
        return bool(seasons) and seasons[0].with_file > 0 and seasons[0].missing == 0, None
    return state.status is TitleStatus.IN_LIBRARY, None


def _process_one_notification(
    conn: sqlite3.Connection,
    row: ClaimedNotificationRow,
    arr: LazyArrClients,
    mailer: MailSender,
    template: Template,
    suggestions_by_tmdb: dict[int, SuggestionsMeta],
    now_dt: datetime,
    sonarr_series_index: list[SonarrSeries] | None = None,
    radarr_index: dict[int, RadarrMovie] | None = None,
    base_url: str = "",
    secret_key: str = "",
    engine: Engine | None = None,
) -> None:
    """Check availability, send the email to the current address of whoever asked, and mark
    one claimed row. One that is ready while its user has no address, or has turned ready
    emails off, is closed unsent; one still downloading waits.

    Releases the claim back to notified=0 on any failure so a later tick retries.
    Genuine arr failures get exponential backoff; items still downloading get the short
    poll throttle. With *engine*, it is asked in place of Radarr and Sonarr.
    """
    row_id = row.id
    email = row.email
    title = row.title

    try:
        email, wanted = addressee(conn, row, "ready")
        row = replace(row, email=email)
        ready, movie = (
            _engine_ready(row, engine, now_dt, conn)
            if engine is not None and row.service in ("radarr", "sonarr")
            else _check_arr_availability(
                row,
                arr,
                now_dt,
                conn,
                sonarr_series_index=sonarr_series_index,
                radarr_index=radarr_index,
            )
        )

        if movie is _ARR_UNREACHABLE:
            # _check_arr_availability already recorded the failure and
            # released the claim — nothing left to do for this row.
            return

        if movie is _ARR_UNKNOWN_SERVICE:
            # _check_arr_availability already drained the row.
            return

        if not ready:
            # Item still downloading — release the claim so the next
            # tick of the scheduler can re-evaluate it.  Use a short
            # poll throttle (not the *arr-failure backoff) so a long
            # download doesn't accumulate exponential delay on a healthy
            # connection.  The backoff counter is deliberately NOT bumped
            # here; it is reserved for genuine *arr reachability failures.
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

        # Sentinels are exhausted above; cast narrows the union for mypy
        # without touching runtime behaviour.
        movie_typed = cast("RadarrMovie | None", movie)
        series = (
            _find_series(sonarr_series_index, tvdb_id=row.tvdb_id, tmdb_id=row.tmdb_id)
            if row.service == "sonarr" and sonarr_series_index
            else None
        )
        subject, html = _build_email_payload(
            row,
            movie_typed,
            suggestions_by_tmdb,
            template,
            base_url,
            secret_key,
            conn,
            series,
        )
        # The claim may be old by now (a long batch, slow Arr lookups): refresh it so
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
            raise MailTransportError(f"HTTP {exc.status_code}") from exc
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
        ArrError,
        sqlite3.Error,
    ) as exc:
        # rationale: outer boundary — scheduler must survive a single bad row;
        # covers mail transport failures (SafeHTTPError, RequestException, MailTransportError),
        # Radarr/Sonarr errors (ArrError) and DB write failures (sqlite3.Error).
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
        # The mail provider (or another downstream) failed — apply genuine *arr backoff
        # so a provider-down period doesn't burn N tries per minute.
        _record_arr_failure(int(row_id), now_dt)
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
    atomically claim un-notified rows, check Radarr/Sonarr (the engine, while it is on) for a
    file and send by email, then mark notified=1, or release the claim back to notified=0 if the
    item is not ready or the send fails. While the engine is starting nothing is claimed. Called
    from the library sync job.
    """
    if not record_sent(conn):
        return
    try:
        engine = arr_or_engine.engine_or_none()
    except EngineUnavailable:
        # Starting: nothing can tell whether a title is there yet, so nothing is claimed.
        return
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
    engine: Engine | None = None,
) -> None:
    """Check, send and mark each of the rows the tick has claimed; with *engine*, asking it in
    place of Radarr and Sonarr."""
    from mediaman.domain.acquisition.state import LazyArrClients
    from mediaman.shared.settings_reader import get_string_setting

    mailer = _build_mailer(conn, secret_key, pending)
    if mailer is None:
        return

    # Build *arr clients once, lazily — avoid paying the HTTP cost when the
    # queue only contains movies (or only TV).
    arr = LazyArrClients(conn, secret_key)

    # Reuse the module-cached Jinja env + compiled template so a tick
    # with many pending rows doesn't pay the FS-walk + parse cost on
    # every invocation.
    template = _get_notification_template()

    now_dt = now_utc()
    runnable = _partition_runnable(conn, pending, now_dt)
    if not runnable:
        return

    suggestions_by_tmdb = _fetch_suggestions_batch(conn, runnable)

    # Build the Sonarr series index once per tick so _sonarr_ready is O(1)
    # per row instead of O(N × library).  Fetch only when at least one
    # runnable row needs Sonarr; Radarr rows pay nothing.
    sonarr_series_index: list[SonarrSeries] | None = None
    if engine is None and any(r.service == "sonarr" for r in runnable):
        sonarr_client = arr.sonarr()
        if sonarr_client:
            try:
                sonarr_series_index = _build_sonarr_index(sonarr_client)
            except (SafeHTTPError, requests.RequestException, ArrError):
                logger.warning("Failed to pre-fetch Sonarr series index", exc_info=True)
                # sonarr_series_index stays None; _check_sonarr_series will
                # call _build_sonarr_index per-row as a safe fallback.

    # Build the Radarr movie index once per tick — avoids one HTTP round-trip
    # per Radarr row (the same N+1 fix as the Sonarr index above).
    radarr_index: dict[int, RadarrMovie] | None = None
    if engine is None and any(r.service == "radarr" for r in runnable):
        radarr_client = arr.radarr()
        if radarr_client:
            try:
                radarr_index = _build_radarr_index(radarr_client)
            except (SafeHTTPError, requests.RequestException, ArrError):
                logger.warning("Failed to pre-fetch Radarr movie index", exc_info=True)
                # radarr_index stays None; _check_radarr_movie falls back to
                # per-row get_movie_by_tmdb as a safe fallback.

    base_url = get_string_setting(conn, "base_url", secret_key=secret_key)
    for row in runnable:
        _process_one_notification(
            conn,
            row,
            arr,
            mailer,
            template,
            suggestions_by_tmdb,
            now_dt,
            sonarr_series_index=sonarr_series_index,
            radarr_index=radarr_index,
            base_url=base_url,
            secret_key=secret_key,
            engine=engine,
        )


__all__ = [
    "STRANDED_CLAIM_GRACE_SECONDS",
    "check_download_notifications",
    "has_unsent_notification",
    "reconcile_stranded_notifications",
    "record_download_notification",
]
