"""Sign in with Plex during setup: a plex.tv PIN, then the account's own server.

With more than one the person chooses. The PIN, the token and the server addresses stay here, in
memory, bound to the session that started the sign-in. The page is told the state and the
servers' names and versions, nothing else.
"""

from __future__ import annotations

import json
import logging
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Literal

import defusedxml.ElementTree as ET
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import Response

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.auth.reauth import has_recent_reauth
from mediaman.domain.library.plex_link.attempts import create_pin
from mediaman.domain.library.plex_link.bounded import PLEX_SERVER, PLEX_TV, TooBusy, TookTooLong
from mediaman.domain.library.plex_link.plex_tv import (
    Pin,
    PinExpired,
    PlexTv,
    PlexTvUnavailable,
    SignInToken,
)
from mediaman.domain.setup import plex_servers
from mediaman.domain.setup.plex_servers import Server
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_iso
from mediaman.web.cookies import read_session_token
from mediaman.web.repository.settings import write_settings
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.settings.core import validate_url_fields
from mediaman.web.routes.settings.secrets import ALL_KEYS
from mediaman.web.routes.settings.testers import invalidate_test_cache_for_keys, test_plex

logger = logging.getLogger(__name__)

router = APIRouter()

POLL_SECONDS = 2.0
_PLEX_TV_SECONDS = 20.0
#: One address may not use up the time all of a server's addresses share.
_TRY_SECONDS = 10.0
_ASK_SECONDS = 30.0
_CHOOSE_SECONDS = 600.0
_MAX_SIGN_INS = 50

_PIN_LIMITER = RateLimiter(max_attempts=10, window_seconds=3600, key="actor")
_POLL_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")

State = Literal["waiting", "choose", "testing", "picked", "ok", "failed"]


@dataclass
class _SignIn:
    username: str
    plex_tv: PlexTv = field(repr=False)
    pin: Pin = field(repr=False)
    expires_at: float
    id: str = field(default_factory=lambda: secrets.token_urlsafe(16))
    state: State = "waiting"
    reason: str | None = None
    tried: str | None = None
    listed: list[dict[str, object]] = field(default_factory=list)
    connected: str | None = None
    version: str | None = None
    servers: list[Server] = field(default_factory=list, repr=False)
    picked: tuple[Server, str] | None = field(default=None, repr=False)
    next_poll: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def fail(self, reason: str) -> None:
        self.state, self.reason, self.tried = "failed", reason, None
        self.servers, self.picked = [], None

    def offer(self) -> None:
        """Wait, for a limited time, for the person to choose one of the servers."""
        self.expires_at = time.monotonic() + _CHOOSE_SECONDS
        self.state = "choose"

    def drop_if_left(self) -> None:
        """Let go of the tokens of a choice nobody made."""
        if self.state == "choose" and self.expires_at <= time.monotonic():
            self.fail("expired")


_sign_ins: dict[str, _SignIn] = {}
_sign_ins_lock = threading.Lock()


def _keep(session: str, sign_in: _SignIn) -> bool:
    """Hold *sign_in* for *session* in place of any before it; False when there is no room."""
    now = time.monotonic()
    with _sign_ins_lock:
        for key in [k for k, s in _sign_ins.items() if s.expires_at <= now and k != session]:
            del _sign_ins[key]
        if session not in _sign_ins and len(_sign_ins) >= _MAX_SIGN_INS:
            return False
        _sign_ins[session] = sign_in
    return True


def _find(session: str, username: str, sign_in_id: str) -> _SignIn | None:
    with _sign_ins_lock:
        sign_in = _sign_ins.get(session)
    if sign_in is None or sign_in.username != username or sign_in.id != sign_in_id:
        return None
    return sign_in


def _reauth_required() -> JSONResponse:
    return respond_err(
        "reauth_required",
        status=403,
        message="Recent password re-authentication required",
        reauth_required=True,
    )


def _identity(uri: str) -> str | None:
    """The machine identifier of the Plex server at *uri*, asked without a token."""
    answer = SafeHTTPClient().get(f"{uri.rstrip('/')}/identity", retry=False, max_bytes=64 * 1024)
    found: str | None = ET.fromstring(answer.content).get("machineIdentifier")
    return found


def _answers(uri: str, server: Server, seconds: float) -> bool:
    """Whether *server* itself answers at *uri* with its token within *seconds*."""
    if seconds <= 0:
        return False

    def ask() -> JSONResponse | None:
        # In here since it looks the name up, which can hang too.
        if validate_url_fields({"plex_url": uri}) is not None:
            return None
        # Before the token is sent: an address may by now be another server's.
        if _identity(uri) != server.machine_id:
            return None
        return test_plex({"plex_url": uri, "plex_token": server.token})

    try:
        result = PLEX_SERVER.within(seconds, ask)
    except (TookTooLong, TooBusy):
        return False
    except Exception as exc:  # rationale: one address failing oddly must not stop the others.
        logger.warning("setup_plex.try_failed error=%s", type(exc).__name__)
        return False
    if result is None:
        return False
    try:
        return json.loads(bytes(result.body)).get("ok") is True
    except (ValueError, AttributeError):
        return False


def _pick(sign_in: _SignIn, server: Server) -> None:
    deadline = time.monotonic() + _ASK_SECONDS
    uri = plex_servers.answering_address(
        server,
        lambda uri, _token: _answers(uri, server, min(_TRY_SECONDS, deadline - time.monotonic())),
    )
    with sign_in.lock:
        if uri is not None:
            sign_in.state, sign_in.picked = "picked", (server, uri)
        elif len(sign_in.servers) > 1:
            sign_in.reason, sign_in.tried = "unreachable", server.name
            sign_in.offer()
        else:
            sign_in.fail("unreachable")


def _in_background(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="setup-plex-pick", daemon=True).start()


def _try(sign_in: _SignIn, server: Server) -> None:
    sign_in.state, sign_in.reason, sign_in.tried = "testing", None, None
    _in_background(lambda: _pick(sign_in, server))


def _poll_plex_tv(sign_in: _SignIn) -> None:
    """Ask plex.tv once whether the person approved and, once they have, for their servers."""
    now = time.monotonic()
    if sign_in.expires_at <= now:
        sign_in.fail("expired")
        return
    if now < sign_in.next_poll:
        return
    sign_in.next_poll = now + POLL_SECONDS
    try:
        token = PLEX_TV.within(_PLEX_TV_SECONDS, lambda: sign_in.plex_tv.poll_pin(sign_in.pin))
    except PinExpired:
        sign_in.fail("expired")
        return
    except (PlexTvUnavailable, TooBusy, TookTooLong):
        return
    if token is None:
        return
    _find_servers(sign_in, token)


def _find_servers(sign_in: _SignIn, token: SignInToken) -> None:
    try:
        resources = PLEX_TV.within(_PLEX_TV_SECONDS, lambda: sign_in.plex_tv.resources(token))
    except SafeHTTPError:
        sign_in.fail("signin_rejected")
        return
    except (PlexTvUnavailable, TooBusy, TookTooLong):
        sign_in.fail("plex_unavailable")
        return
    servers = plex_servers.owned_servers(resources)
    if not servers:
        sign_in.fail("no_server")
        return
    sign_in.servers = servers
    sign_in.listed = [
        {"n": n, "name": s.name, "version": s.version or None} for n, s in enumerate(servers)
    ]
    if len(servers) > 1:
        sign_in.offer()
    else:
        _try(sign_in, servers[0])


def _note_saved_server(conn: sqlite3.Connection, admin: str, ip: str) -> None:
    """Learn which server the saved address is, where that was not yet noted, so that signing
    in to another is told apart. One that does not answer stays unknown."""
    from mediaman.domain.setup import adopt_run

    url = get_string_setting(conn, "plex_url")
    if not url or adopt_run.knows_server(conn):
        return
    try:
        found = PLEX_SERVER.within(_TRY_SECONDS, lambda: _identity(url))
    except Exception as exc:  # rationale: an old server that is gone must not stop the new one.
        logger.info("setup_plex.old_server_unread error=%s", type(exc).__name__)
        return
    adopt_run.note_server(conn, found or "", actor=admin, ip=ip)


def _save(request: Request, sign_in: _SignIn) -> None:
    """Save the server picked. Another than before waits while the one before is being read."""
    from mediaman.domain.setup import adopt_run
    from mediaman.web.routes import setup_import

    assert sign_in.picked is not None
    server, uri = sign_in.picked
    keys = ["plex_token", "plex_url"]
    ip = get_client_ip(request)
    try:
        conn = get_db()
        _note_saved_server(conn, sign_in.username, ip)
        with setup_import.held_off() as free:
            if not free and adopt_run.is_other_server(conn, server.machine_id):
                return  # picked still, so a later poll saves it
            write_settings(
                conn,
                body_dict={"plex_url": uri, "plex_token": server.token},
                allowed_keys=ALL_KEYS,
                secret_key=request.app.state.config.secret_key,
                now=now_iso(),
                audit={
                    "event": "settings.write",
                    "actor": sign_in.username,
                    "ip": ip,
                    "detail": {"keys": keys, "sensitive_keys": keys, "via": "plex_sign_in"},
                },
            )
            if adopt_run.note_server(conn, server.machine_id, actor=sign_in.username, ip=ip):
                setup_import.forget_readings()
    except Exception as exc:  # rationale: the page must hear that the save failed.
        logger.error("setup_plex.save_failed error=%s", type(exc).__name__)
        sign_in.fail("save_failed")
        return
    invalidate_test_cache_for_keys(set(keys))
    sign_in.state, sign_in.connected = "ok", server.name
    sign_in.version = server.version or None
    sign_in.servers, sign_in.picked = [], None


def _view(sign_in: _SignIn) -> dict[str, object]:
    state = "testing" if sign_in.state == "picked" else sign_in.state
    return {
        "id": sign_in.id,
        "state": state,
        "servers": list(sign_in.listed),
        "server": sign_in.connected,
        "version": sign_in.version,
        "reason": sign_in.reason,
        "tried": sign_in.tried,
    }


def _gone() -> JSONResponse:
    """The answer for a sign-in this session does not hold."""
    return respond_ok(
        {
            "id": None,
            "state": "failed",
            "servers": [],
            "server": None,
            "version": None,
            "reason": "expired",
            "tried": None,
        }
    )


@router.post("/api/setup/plex/pin")
def start_plex_sign_in(
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Start a sign-in at plex.tv: the page opens ``url`` in a new tab and polls ``id``."""
    conn = get_db()
    if not has_recent_reauth(conn, session_token, admin):
        return _reauth_required()
    if not _PIN_LIMITER.check(admin):
        return respond_err("too_many_requests", status=429)
    plex_tv = PlexTv(plex_servers.client_id(conn), "mediaman")
    try:
        pin = create_pin(plex_tv)
    except PlexTvUnavailable:
        return respond_err("plex_unavailable", status=503)
    sign_in = _SignIn(
        username=admin,
        plex_tv=plex_tv,
        pin=pin,
        expires_at=time.monotonic() + pin.expires_in_s,
    )
    if not _keep(hash_token(session_token or ""), sign_in):
        return respond_err("too_many_requests", status=429)
    return respond_ok(
        {"id": sign_in.id, "url": plex_tv.approval_url(pin), "expires_in": pin.expires_in_s}
    )


@router.get("/api/setup/plex/pin/{sign_in_id}")
def poll_plex_sign_in(
    request: Request,
    sign_in_id: str,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """How the sign-in is going: ``waiting``, ``choose``, ``testing``, ``ok`` or ``failed``.

    ``failed`` has a ``reason``. So has ``choose`` when the server chosen before did not answer,
    and ``tried`` then names it.

    A GET that saves the server it found is safe here: only an admin who re-entered the password
    recently gets this far, and only with an unguessable id held for their own session.
    """
    if not has_recent_reauth(get_db(), session_token, admin):
        return _reauth_required()
    if not _POLL_LIMITER.check(admin):
        return respond_err("too_many_requests", status=429)
    sign_in = _find(hash_token(session_token or ""), admin, sign_in_id[:64])
    if sign_in is None:
        return _gone()
    # A poll that finds another under way answers with what is known so far.
    if sign_in.lock.acquire(blocking=False):
        try:
            if sign_in.state == "waiting":
                _poll_plex_tv(sign_in)
            elif sign_in.state == "picked":
                _save(request, sign_in)
            else:
                sign_in.drop_if_left()
        finally:
            sign_in.lock.release()
    return respond_ok(_view(sign_in))


class _ServerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The ``n`` of one of the servers offered.
    server: Annotated[int, Field(ge=0, strict=True)]


@router.post("/api/setup/plex/pin/{sign_in_id}/server")
def choose_plex_server(
    sign_in_id: str,
    body: _ServerBody,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Try the server the person chose; the GET then says how it went."""
    if not has_recent_reauth(get_db(), session_token, admin):
        return _reauth_required()
    if not _POLL_LIMITER.check(admin):
        return respond_err("too_many_requests", status=429)
    sign_in = _find(hash_token(session_token or ""), admin, sign_in_id[:64])
    if sign_in is None:
        return _gone()
    # One press at a time: the first leaves ``choose``, so a second finds nothing to do.
    with sign_in.lock:
        sign_in.drop_if_left()
        if sign_in.state == "choose":
            if body.server >= len(sign_in.servers):
                return respond_err("no_such_server", status=400)
            _try(sign_in, sign_in.servers[body.server])
        elif sign_in.reason != "expired":
            return respond_err("not_choosing", status=409)
        return respond_ok(_view(sign_in))
