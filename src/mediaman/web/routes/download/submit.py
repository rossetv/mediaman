# rationale: not split further. This is one concept, the POST /download/{token} flow, already
# decomposed into small private helpers: token validation, the two-phase claim, the submit,
# the success epilogue and the already-there answer.

from __future__ import annotations

import logging
import math
import sqlite3
from datetime import timedelta
from typing import Literal, NotRequired, TypedDict

import requests
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_optional_user_from_token
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.downloads import requested
from mediaman.domain.downloads.notifications import (
    has_unsent_notification,
    record_download_notification,
    remember_tvdb_id,
)
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    AddOutcome,
    Engine,
    EngineError,
    EngineUnavailable,
    HeldUnder,
    TitleKey,
    TitleStatus,
    UnknownTitle,
)
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.mail.choices import goes_to
from mediaman.domain.media_actions.requests import (
    ASKING_OFF,
    being_read,
    engine_refusal,
    held_show,
    keep_if_read_fails,
    leaving_film_refusal,
    may_ask,
    noted_while_read,
    on_its_way,
    refusal_setup,
    removed_film_refusal,
    unread_show,
    with_note,
)
from mediaman.domain.media_actions.seasons import lacks_nothing, want_missing, want_whole_show
from mediaman.domain.setup.progress import setup_note
from mediaman.platform.crypto import generate_poll_token, validate_download_token
from mediaman.platform.crypto.tokens import DownloadTokenPayload
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import DeletedMedia, fill_show_tvdb_id
from mediaman.shared.evicted import still_evicted
from mediaman.shared.format import mask_email
from mediaman.shared.time import now_utc, parse_iso_utc
from mediaman.shared.title_states import ACTION_IN_LIBRARY, ACTION_QUEUED
from mediaman.web.cookies import read_session_token
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.responses import respond_failure
from mediaman.web.routes.library_api._redownload_match import _redownload_audit_id

from ._season import (
    already_there,
    deleted_season,
    season_name,
    show_media_id,
)
from ._tokens import _mark_token_used, _unmark_token_used, token_account
from .confirm import library_lists, read_download_state, why_no_play

logger = logging.getLogger(__name__)

router = APIRouter()

# Rate-limiter is process-scoped: per-IP attempt counters must survive across
# requests in the same worker process to be effective.
_DOWNLOAD_LIMITER_POST = RateLimiter(max_attempts=10, window_seconds=60)

#: A request is of one wait for a title for as long as an emailed link lives.
_SAME_WAIT = timedelta(days=14)


class DownloadPayload(TypedDict):
    """Validated parameters for one download submission. conn is passed separately: TypedDicts
    model serialisable data, not execution contexts.
    """

    token: str
    exp: int
    title: str
    #: The id the title is held under, once that is known.
    tmdb_id: int | None
    #: The id the link carries.
    linked_id: int | None
    email: str | None
    #: The account the link names; None for an older link, which names only an address.
    username: str | None
    audit_action: str
    audit_detail: str
    actor: str | None
    secret_key: str
    season: DeletedMedia | None
    #: Set once the engine took it: this press is what made the title wanted, of a show the
    #: seasons in ``started_seasons``, None for the whole title.
    started: NotRequired[bool]
    started_seasons: NotRequired[frozenset[int] | None]
    #: Somebody else's ask was having the title read as this one came.
    reading: NotRequired[bool]


def _record_and_respond(
    *,
    conn: sqlite3.Connection,
    email: str | None,
    title: str,
    media_type: str,
    tmdb_id: int,
    service: str,
    audit_action: str,
    audit_detail: str,
    secret_key: str,
    actor: str | None = None,
    username: str | None = None,
    tvdb_id: int | None = None,
    season_number: int | None = None,
    audit_id: str | None = None,
    kept_out: str = "",
    linked_id: int | None = None,
) -> JSONResponse:
    """Audit, notify, commit, mint a poll token and return the success response.

    email is None when an admin minted the token with no notification email: no notification
    row is recorded then.
    """
    audit_id = audit_id or title
    if season_number is not None:
        audit_id = _redownload_audit_id(
            media_type=media_type, tmdb_id=None, tvdb_id=tvdb_id, season_number=season_number
        )
    with conn:
        log_audit(conn, audit_id, audit_action, audit_detail, actor=actor)
        if season_number is not None and tvdb_id is not None:
            for listing in {tmdb_id, linked_id or tmdb_id}:
                fill_show_tvdb_id(conn, tmdb_id=listing, tvdb_id=tvdb_id)
        if email:
            record_download_notification(
                conn,
                email=email,
                title=title,
                media_type=media_type,
                tmdb_id=tmdb_id,
                tvdb_id=tvdb_id,
                service=service,
                season_number=season_number,
                username=username,
            )
        if tvdb_id is not None:
            _remember(conn, tvdb_id, tmdb_id, linked_id)

    poll_token = generate_poll_token(
        media_item_id=(
            show_media_id(title, season_number) if service == "sonarr" else f"radarr:{title}"
        ),
        service=service,
        tmdb_id=tmdb_id,
        secret_key=secret_key,
    )
    what = f"'{title}'"
    if season_number is not None:
        what = f"{season_name(season_number).lower()} of '{title}'"
    note = setup_note(conn, get_user_role(conn, username or ""))
    message = (
        with_note(f"Added {what}", note) if note else f"Added {what} — download starting shortly"
    )
    return JSONResponse(
        {
            "ok": True,
            "message": with_note(message, kept_out) if kept_out else message,
            **({"kept_out": kept_out} if kept_out else {}),
            **({"setup": note} if note else {}),
            "service": service,
            "tmdb_id": tmdb_id,
            "poll_token": poll_token,
        }
    )


def _remember(conn: sqlite3.Connection, tvdb_id: int, tmdb_id: int, linked_id: int | None) -> None:
    """Keep the show's TVDB id for its link's own listing too, so that the page, opened again,
    finds the one held. Does not commit."""
    for listing in {tmdb_id, linked_id or tmdb_id}:
        remember_tvdb_id(conn, tmdb_id=listing, tvdb_id=tvdb_id)


class _AlreadyThere(Exception):
    """A title the engine has already: what the emailed page says it is doing, whether an email
    about it is to come, and whether the link is given back, nothing having been started."""

    def __init__(self, state: str | None, *, mail_to_come: bool, releases_link: bool) -> None:
        super().__init__(state)
        self.state = state
        self.mail_to_come = mail_to_come
        self.releases_link = releases_link
        #: The seasons of a whole show that stayed out, and why.
        self.kept_out = ""
        #: Why one that is here cannot be played, where the library does not list it.
        self.unplayable: dict[str, str] | None = None


def _ask_for_mail(
    conn: sqlite3.Connection,
    payload: DownloadPayload,
    *,
    media_type: str,
    service: str,
    tmdb_id: int,
    tvdb_id: int | None,
) -> bool:
    """Ask for the email of a title somebody finds on its way, and say whether one is to come.
    No second one is asked for a wait that was mailed about already. Does not commit."""
    email = payload["email"] or ""
    season = payload["season"]
    season_number = season.season_number if season else None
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
    began = (now_utc() - _SAME_WAIT, parse_iso_utc(deleted))
    # What was closed because they took the request back was never sent to them.
    asker = payload["username"] or requested.owner_of(conn, email)
    took_back = asker and requested.took_back(
        conn, asker, "movie" if service == "radarr" else "tv", tmdb_id
    )
    waiting_since = max(when for when in (*began, took_back) if when)
    mailed_at = parse_iso_utc(mailed)
    if not (mailed_at and mailed_at >= waiting_since):
        record_download_notification(
            conn,
            email=email,
            title=payload["title"],
            media_type=media_type,
            service=service,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            season_number=season_number,
            username=payload["username"],
        )
    return goes_to(conn, email, "ready") and has_unsent_notification(
        conn,
        email=email,
        service=service,
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        season_number=season_number,
        username=payload["username"],
    )


def _already_there(
    payload: DownloadPayload,
    conn: sqlite3.Connection,
    *,
    media_type: str,
    service: str,
    tmdb_id: int,
    tvdb_id: int | None,
    fetched: bool,
) -> _AlreadyThere:
    """What the title the engine has already is doing: one on its way is mailed to the person
    when it is ready, as if their request had gone through. *fetched* is whether the engine
    has it or wants it."""
    season = payload["season"]
    state, title = read_download_state(
        media_type,
        tmdb_id=tmdb_id,
        season_number=season.season_number if season else None,
        tvdb_id=tvdb_id,
    )
    mail_to_come = False
    if state == ACTION_QUEUED and payload["email"]:
        with conn:
            mail_to_come = _ask_for_mail(
                conn,
                payload,
                media_type=media_type,
                service=service,
                tmdb_id=tmdb_id,
                tvdb_id=tvdb_id,
            )
    if title is not None and tvdb_id is not None:
        with conn:
            _remember(conn, tvdb_id, tmdb_id, payload["linked_id"])
    there = _AlreadyThere(state, mail_to_come=mail_to_come, releases_link=not fetched)
    if state == ACTION_IN_LIBRARY and not library_lists(
        conn, payload["secret_key"], media_type, tmdb_id, title, payload["title"]
    ):
        there.unplayable = why_no_play(conn, title, season.season_number if season else None)
    return there


def _submit_to_engine(
    payload: DownloadPayload, conn: sqlite3.Connection, engine: Engine, media_type: str
) -> JSONResponse:
    """Ask the engine for the title, or the one season, and return the poll-token response.
    Raises ``_AlreadyThere`` for what it has already, and the engine's own errors."""
    tmdb_id = payload["tmdb_id"]
    if not tmdb_id:
        # Never resolve a public download link by title alone: an ambiguous or remade title
        # can fetch the wrong one. The token is released so a corrected link can be issued.
        _unmark_token_used(payload["token"])
        return respond_failure(
            "Missing stable media identifier — this download link cannot "
            "be used.  Ask the admin to re-issue it with a TMDB ID.",
            status=422,
        )
    movie = media_type == "movie"
    asker = _asker(conn, payload["actor"], payload)
    role = get_user_role(conn, asker or "")
    season = payload["season"]
    if not movie:
        view = watch_catalog.download_view()
        tmdb_id, known = held_show(
            conn, view, tmdb_id, payload["title"], season.tvdb_id if season else None
        )
        if unread := unread_show(view, known):
            raise unread
        # All that is recorded, mailed and polled from here goes by the id held.
        payload["tmdb_id"] = tmdb_id
    payload["reading"] = being_read("movie" if movie else "tv", tmdb_id)
    if movie and (refused := removed_film_refusal(conn, engine, payload["title"], tmdb_id, role)):
        _unmark_token_used(payload["token"])
        return respond_failure(refused, status=403, why=refused)
    if movie and (refused := leaving_film_refusal(conn, payload["title"], tmdb_id)):
        _unmark_token_used(payload["token"])
        return respond_failure(refused, status=409, why=refused)
    season_number = season.season_number if season else None
    tracked = engine.title_for("movie" if movie else "tv", tmdb_id=tmdb_id)
    tvdb_id = (season.tvdb_id if season else None) or (tracked.tvdb_id if tracked else None)
    service = "radarr" if movie else "sonarr"
    # What this press switches on: the whole title, or these seasons.
    started = None if season_number is None else frozenset({season_number})
    audit_id, kept_out = None, ""

    def already_there(fetched: bool) -> _AlreadyThere:
        there = _already_there(
            payload,
            conn,
            media_type=media_type,
            service=service,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            fetched=fetched,
        )
        return there

    if tracked is not None:
        key = tracked.key
        found = engine.states([key]).get(key)
        # A film wanted or there: the link adds nothing to it.
        fetched = found is not None and found.status is not TitleStatus.NOT_WANTED
        if season_number is None and movie and fetched:
            raise already_there(True)
        if season_number is None and not movie:
            whole = want_whole_show(conn, engine, tracked, actor=asker or "")
            payload["started"] = bool(whole.started)
            payload["started_seasons"] = whole.started
            if not whole.added:
                if whole.kept_out and not on_its_way(engine, key):
                    _unmark_token_used(payload["token"])
                    return respond_failure(whole.kept_out, status=whole.status, why=whole.kept_out)
                there = already_there(True)
                there.kept_out = whole.kept_out
                raise there
            kept_out, started = whole.kept_out, whole.started
            if whole.restored and tvdb_id:
                audit_id = f"tvdb:{tvdb_id}"
        elif season_number is not None:
            held = (
                next((s for s in found.seasons if s.number == season_number), None)
                if found
                else None
            )
            if (
                held is not None
                and watch_catalog.season_held(held)
                and lacks_nothing(engine, key, held)
            ):
                raise already_there(True)
            if held is not None and held.wanted and not held.evicted:
                started = frozenset()
            if role != "admin" and held is not None and held.with_file and not held.evicted:
                want_missing(engine, key, frozenset({season_number}))
            else:
                engine.set_wanted(key, True, frozenset({season_number}))
        elif engine.add_title(key).outcome is AddOutcome.EVICTED:
            # A film left unwanted is wanted again by this press.
            engine.set_wanted(key, True)
    else:
        key = TitleKey("movie" if movie else "tv", tmdb_id)
        seasons = None if season_number is None else frozenset({season_number})
        with noted_while_read(
            conn,
            engine,
            key.kind,
            tmdb_id,
            payload["title"],
            payload["email"],
            payload["username"],
            seasons,
        ):
            added = engine.add_title(key) if movie else engine.add_title(key, seasons)
        tvdb_id = tvdb_id or added.title.tvdb_id
    payload["started"] = started != frozenset()
    payload["started_seasons"] = started
    logger.info(
        "Download token: asked the engine for '%s' (tmdb:%s season:%s) for %s",
        payload["title"],
        tmdb_id,
        "all" if season_number is None else season_number,
        mask_email(payload["email"]),
    )
    return _record_and_respond(
        conn=conn,
        email=payload["email"],
        username=payload["username"],
        title=payload["title"],
        media_type=media_type,
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        service=service,
        audit_action=payload["audit_action"],
        audit_detail=payload["audit_detail"],
        actor=payload["actor"],
        secret_key=payload["secret_key"],
        season_number=season_number,
        audit_id=audit_id,
        kept_out=kept_out,
        linked_id=payload["linked_id"],
    )


def _submit(
    payload: DownloadPayload, conn: sqlite3.Connection, engine: Engine, media_type: str
) -> JSONResponse:
    """``_submit_to_engine``, begun again where only TMDB could tell, as the show was about to be
    added, that it is held under its other listing."""
    try:
        return _submit_to_engine(payload, conn, engine, media_type)
    except HeldUnder as held:
        payload["tmdb_id"] = held.tmdb_id
        return _submit_to_engine(payload, conn, engine, media_type)


def _validate_token_request(
    request: Request, token: str, secret_key: str
) -> tuple[DownloadTokenPayload | None, JSONResponse | None]:
    """Pre-flight checks (rate limit, token length, HMAC, exp). Returns (payload, None) on
    success or (None, error_response).
    """
    address = get_client_ip(request)
    if not _DOWNLOAD_LIMITER_POST.check(address):
        limited = respond_failure(refusal(_DOWNLOAD_LIMITER_POST, address), status=429)
        limited.headers["Retry-After"] = "60"
        return None, limited
    if len(token) > 4096:
        return None, respond_failure("Token expired or invalid", status=410)
    payload = validate_download_token(token, secret_key)
    if payload is None:
        return None, respond_failure("Token expired or invalid", status=410)
    exp_value = payload.get("exp", 0)
    # ``int(float('inf'))`` raises OverflowError. Guard against a
    # signer-controlled non-finite ``exp`` so a malformed token can never
    # crash the handler — treat it as expired/invalid.
    if not isinstance(exp_value, (int, float)) or not math.isfinite(exp_value):
        return None, respond_failure("Token expired or invalid", status=410)
    return payload, None


def _claim_token(token: str, exp_value: float) -> JSONResponse | None:
    """Mark the token used in the DB (phase 1 reservation). Returns None on success, or an
    error response for a DB failure (503) or replay (409).
    """
    try:
        claimed = _mark_token_used(token, int(exp_value))
    except sqlite3.Error:
        logger.critical("download token claim failed; refusing the link", exc_info=True)
        return respond_failure("Service temporarily unavailable, please retry", status=503)
    if not claimed:
        return respond_failure("This download link has already been used", status=409)
    return None


def _still_evicted(conn: sqlite3.Connection, payload: DownloadTokenPayload) -> bool:
    """Whether the title a Download-again link names is one mediaman evicted and nobody
    removed since; the link may be with someone who may not fetch anything else."""
    tmdb_id = payload.get("tmdb")
    if not isinstance(tmdb_id, int):
        return False
    season = deleted_season(conn, payload)
    return still_evicted(
        conn,
        movie=payload.get("mt") == "movie",
        tmdb_id=tmdb_id,
        season_number=season.season_number if season else None,
    )


def _build_dl_payload(
    conn: sqlite3.Connection,
    token: str,
    payload: DownloadTokenPayload,
    secret_key: str,
    actor: str | None,
) -> tuple[DownloadPayload, str, bool]:
    """Build a DownloadPayload from the token payload. Returns (dl_payload, media_type,
    is_redownload); the connection is not in it, so the payload stays purely data.
    """
    title = payload.get("title", "")
    media_type = payload.get("mt", "")
    tmdb_id = payload.get("tmdb")
    email, username = token_account(conn, payload)
    action = payload.get("act", "download")
    is_redownload = action == "redownload"
    audit_action = "re_downloaded" if is_redownload else "downloaded"
    by_clause = f" by {email}" if email else ""
    season = deleted_season(conn, payload)
    season_clause = ""
    if season and season.season_number is not None:
        season_clause = f" {season_name(season.season_number).lower()} of '{title}'"
    audit_detail = (
        f"Re-downloaded{season_clause}{by_clause}"
        if is_redownload
        else f"Downloaded '{title}'{by_clause}"
    )
    dl_payload: DownloadPayload = {
        "token": token,
        "exp": int(payload.get("exp", 0)),
        "title": title,
        "tmdb_id": tmdb_id,
        "linked_id": tmdb_id,
        "email": email,
        "username": username,
        "audit_action": audit_action,
        "audit_detail": audit_detail,
        "actor": actor,
        "secret_key": secret_key,
        "season": season,
    }
    return dl_payload, media_type, is_redownload


def _answer_already_there(
    there: _AlreadyThere,
    payload: DownloadPayload,
    media_type: str,
    is_redownload: bool,
    note: str | None,
) -> JSONResponse:
    """The 409 naming the state of a title the engine has already, with a poll token for the
    page to follow it.

    A re-download link is given back, so it can be pressed again; so is any link for a title
    the engine will not fetch. A fresh link for one on its way or there stays used.
    """
    if is_redownload or there.releases_link:
        _unmark_token_used(payload["token"])
    title, tmdb_id = payload["title"], payload["tmdb_id"]
    season = payload["season"]
    season_number = season.season_number if season else None
    service = "radarr" if media_type == "movie" else "sonarr"
    extra: dict[str, object] = {}
    if tmdb_id:
        extra["tmdb_id"] = tmdb_id
        extra["poll_token"] = generate_poll_token(
            media_item_id=(
                show_media_id(title, season_number) if service == "sonarr" else f"radarr:{title}"
            ),
            service=service,
            tmdb_id=tmdb_id,
            secret_key=payload["secret_key"],
        )
    if there.state:
        extra["download_state"] = there.state
        extra["notify_by_email"] = there.mail_to_come
    if there.unplayable:
        extra["unplayable"] = there.unplayable
    said = f"'{title}' has already been added"
    if season_number is not None:
        said = already_there(season_number, title)
    if there.kept_out:
        extra["kept_out"] = there.kept_out
    if there.kept_out:
        said = with_note(said, there.kept_out)
    if note:
        said, extra["setup"] = with_note(said, note), note
    return respond_failure(said, status=409, **extra)


def _asker(conn: sqlite3.Connection, actor: str | None, dl_payload: DownloadPayload) -> str | None:
    """Who presses the link: whoever is signed in, else the person it was sent to, where one is
    known."""
    return actor or dl_payload["username"] or requested.owner_of(conn, dl_payload["email"])


def _note_asker(
    conn: sqlite3.Connection, actor: str | None, dl_payload: DownloadPayload, media_type: str
) -> None:
    """Note the title as asked for by whoever presses the link."""
    asker = _asker(conn, actor, dl_payload)
    tmdb_id = dl_payload["tmdb_id"]
    if asker and tmdb_id:
        kind = "movie" if media_type == "movie" else "tv"
        season = dl_payload["season"]
        number = season.season_number if season else None
        requested.record_ask(
            conn,
            asker,
            kind,
            tmdb_id,
            now_utc(),
            started=dl_payload.get("started", False),
            seasons=dl_payload.get("started_seasons"),
            asked_for=None if number is None else frozenset({number}),
        )
    forget_built()


@router.post("/download/{token}")
def download_submit(request: Request, token: str) -> JSONResponse:
    """Trigger a download from an emailed link.

    CSRF-exempt: the route is HMAC-token-authenticated and clicked from email clients, where
    the browser's Origin is whichever webmail host the recipient uses. The exemption is
    opt-in via _CSRF_EXEMPT_ROUTES in mediaman.web, so a sibling POST /download/... route
    does not inherit it.
    """
    config = request.app.state.config
    conn = get_db()

    payload, pre_err = _validate_token_request(request, token, config.secret_key)
    if pre_err is not None:
        return pre_err

    if payload is None:  # _validate_token_request guarantees one or the other
        raise RuntimeError("payload is None after validate_token_request — invariant violated")
    exp_value = payload.get("exp", 0)
    if payload.get("act") == "redownload" and not _still_evicted(conn, payload):
        return respond_failure("This title can’t be fetched from this link any more", status=410)
    # Before the claim: a failed read must not leave the link used.
    actor = get_optional_user_from_token(read_session_token(request), request=request)
    dl_payload, media_type, is_redownload = _build_dl_payload(
        conn, token, payload, config.secret_key, actor
    )
    asker = _asker(conn, actor, dl_payload)
    if asker and may_ask(conn, asker) is None:
        return respond_failure(ASKING_OFF, status=403, why=ASKING_OFF, reason="asking_off")
    # Phase 1 of the 2-phase reservation: claim the token in the DB
    # *before* asking the engine for anything.
    claim_err = _claim_token(token, exp_value)
    if claim_err is not None:
        return claim_err

    title = dl_payload["title"]
    kind: Literal["movie", "tv"] = "movie" if media_type == "movie" else "tv"

    def keep_ask() -> None:
        tmdb_id = dl_payload["tmdb_id"] or 0
        if dl_payload.get("reading") or being_read(kind, tmdb_id):
            season = dl_payload["season"]
            seasons = None
            if season and season.season_number is not None:
                seasons = [season.season_number]
            email, username = dl_payload["email"], dl_payload["username"]
            keep_if_read_fails(conn, kind, tmdb_id, email, username, seasons)

    try:
        result = _submit(dl_payload, conn, current.engine(), media_type)
        # Phase 2 (success): the reservation row stays, so the token cannot be replayed.
        if result.status_code < 400:
            _note_asker(conn, actor, dl_payload, media_type)
            keep_ask()
        return result

    except _AlreadyThere as there:
        note = None
        if there.state == ACTION_QUEUED:
            note = setup_note(conn, get_user_role(conn, actor or ""))
        answer = _answer_already_there(there, dl_payload, media_type, is_redownload, note)
        # Added already: the title is on its way, and theirs to follow too.
        _note_asker(conn, actor, dl_payload, media_type)
        keep_ask()
        return answer
    except EngineUnavailable as exc:
        _unmark_token_used(token)
        note = refusal_setup(conn, None, exc)
        told: dict[str, object] = {"setup": note} if note else {}
        return respond_failure(engine_refusal(conn, None, exc), status=503, **told)
    except UnknownTitle:
        _unmark_token_used(token)
        return respond_failure("The download service doesn’t know this title.", status=404)
    except (
        EngineError,
        requests.RequestException,
        SafeHTTPError,
        ValueError,
        sqlite3.Error,
    ) as exc:
        # Whatever stopped the ask, a used link would be lost to the person: give it back.
        _unmark_token_used(token)
        logger.warning("Download token submit failed for '%s': %s", title, exc, exc_info=True)
        return respond_failure("The download service didn’t take it", status=502)
