"""Sign in with Plex during setup: a plex.tv PIN, then the first owned server that answers.

The PIN, the token and the server addresses stay here, in memory, bound to the session that
started the sign-in. The page is told the state and the server names, nothing else.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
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
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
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
_TRY_SECONDS = 20.0
_MAX_SIGN_INS = 50

_PIN_LIMITER = RateLimiter(max_attempts=10, window_seconds=3600, key="actor")
_POLL_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")

State = Literal["waiting", "testing", "picked", "ok", "failed"]


@dataclass
class _SignIn:
    username: str
    plex_tv: PlexTv = field(repr=False)
    pin: Pin = field(repr=False)
    expires_at: float
    id: str = field(default_factory=lambda: secrets.token_urlsafe(16))
    state: State = "waiting"
    reason: str | None = None
    names: list[str] = field(default_factory=list)
    connected: str | None = None
    version: str | None = None
    servers: list[Server] = field(default_factory=list, repr=False)
    picked: tuple[Server, str] | None = field(default=None, repr=False)
    next_poll: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def fail(self, reason: str) -> None:
        self.state, self.reason = "failed", reason
        self.servers, self.picked = [], None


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


def _answers(uri: str, token: str) -> bool:
    """Whether a Plex server answers at *uri* with *token*."""
    if validate_url_fields({"plex_url": uri}) is not None:
        return False
    try:
        result = PLEX_SERVER.within(
            _TRY_SECONDS, lambda: test_plex({"plex_url": uri, "plex_token": token})
        )
    except (TookTooLong, TooBusy):
        return False
    except Exception:  # rationale: one address failing oddly must not stop the others.
        logger.warning("setup_plex.try_failed", exc_info=True)
        return False
    try:
        return json.loads(bytes(result.body)).get("ok") is True
    except (ValueError, AttributeError):
        return False


def _pick(sign_in: _SignIn) -> None:
    found = plex_servers.first_answering(sign_in.servers, _answers)
    with sign_in.lock:
        if found is None:
            sign_in.fail("unreachable")
        else:
            sign_in.state, sign_in.picked = "picked", found


def _in_background(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="setup-plex-pick", daemon=True).start()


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
    sign_in.state, sign_in.servers = "testing", servers
    sign_in.names = [s.name for s in servers]
    _in_background(lambda: _pick(sign_in))


def _save(request: Request, sign_in: _SignIn) -> None:
    assert sign_in.picked is not None
    server, uri = sign_in.picked
    keys = ["plex_token", "plex_url"]
    try:
        write_settings(
            get_db(),
            body_dict={"plex_url": uri, "plex_token": server.token},
            allowed_keys=ALL_KEYS,
            secret_key=request.app.state.config.secret_key,
            now=now_iso(),
            audit={
                "event": "settings.write",
                "actor": sign_in.username,
                "ip": get_client_ip(request),
                "detail": {"keys": keys, "sensitive_keys": keys, "via": "plex_sign_in"},
            },
        )
    except Exception:  # rationale: the page must hear that the save failed, whatever the cause.
        logger.exception("setup_plex.save_failed")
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
        "servers": list(sign_in.names),
        "server": sign_in.connected,
        "version": sign_in.version,
        "reason": sign_in.reason,
    }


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
    """How the sign-in is going: ``waiting``, ``testing``, ``ok`` or ``failed`` with a reason.

    A GET that saves the server it found is safe here: only an admin who re-entered the password
    recently gets this far, and only with an unguessable id held for their own session.
    """
    if not has_recent_reauth(get_db(), session_token, admin):
        return _reauth_required()
    if not _POLL_LIMITER.check(admin):
        return respond_err("too_many_requests", status=429)
    sign_in = _find(hash_token(session_token or ""), admin, sign_in_id[:64])
    if sign_in is None:
        return respond_ok(
            {
                "id": None,
                "state": "failed",
                "servers": [],
                "server": None,
                "version": None,
                "reason": "expired",
            }
        )
    # A poll that finds another under way answers with what is known so far.
    if sign_in.lock.acquire(blocking=False):
        try:
            if sign_in.state == "waiting":
                _poll_plex_tv(sign_in)
            elif sign_in.state == "picked":
                _save(request, sign_in)
        finally:
            sign_in.lock.release()
    return respond_ok(_view(sign_in))
