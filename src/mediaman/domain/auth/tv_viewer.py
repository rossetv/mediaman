"""A TV's own credential: the token it holds, the TV it names, and the person chosen on it.

A device route gets a person in one way only: `device_viewer`, which reads the TV's chosen person
from its row and checks they are still one of its people on every request. That person acts with
their own rights, and on routes a viewer may reach alone: every route that takes them has a twin
on the viewer allowlist, named in `VIEWER_TWINS`.

A token that names no paired TV is answered with the same 404 as any other refusal (429 once an
address fails too often). A good token whose TV has nobody chosen, or whose chosen person is no
longer one of its people, is a 409: only the poll's 404 tells a TV it is unpaired.
"""

from __future__ import annotations

import hmac
import re
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Annotated, Any

from fastapi import Header, Request
from starlette.responses import Response

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.shared.audit import security_event
from mediaman.web.repository import tv as repo
from mediaman.web.responses import respond_err

_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")

# The TVs of a home share an address.
FAILURE_LIMITER = RateLimiter(max_attempts=60, window_seconds=60)
# Per TV token, over every device route of each kind; pictures per TV.
READS = RateLimiter(max_attempts=240, window_seconds=60, key="actor")
PLAYS = RateLimiter(max_attempts=30, window_seconds=60, key="actor")
REQUESTS = RateLimiter(max_attempts=10, window_seconds=60, key="actor")
IMAGES = RateLimiter(max_attempts=900, window_seconds=60, key="actor")

#: The kinds of picture a TV is given addresses for, and what names one: a Plex rating key (its
#: poster, or with "plex-art" its wide backdrop), or a TMDB file name at the size the kind says.
IMG_KINDS = frozenset(
    {"plex", "plex-art", "tmdb-w185", "tmdb-w342", "tmdb-w500", "tmdb-w780", "tmdb-w1280"}
)

#: Device routes that act as the TV alone, with no person's rights.
TV_ONLY: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/tv/device/code"),
        ("POST", "/api/tv/device/code/drop"),
        ("POST", "/api/tv/device/poll"),
        ("POST", "/api/tv/device/ask"),
        ("POST", "/api/tv/device/unpair"),
        ("POST", "/api/tv/device/check"),
        ("GET", "/api/tv/device/art/{play_id}"),
        ("GET", "/api/tv/device/avatar/{tv_id}/{user_id}"),
        ("GET", "/api/tv/device/me"),
        ("POST", "/api/tv/device/viewer"),
        ("POST", "/api/tv/device/step"),
    }
)

#: Every other device route, and the viewer-allowlisted routes it does the work of. A device route
#: missing from both lists fails the tests.
VIEWER_TWINS: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {
    ("POST", "/api/tv/device/play"): (("POST", "/api/tvs/{tv_id}/play"),),
    ("POST", "/api/tv/device/tracks"): (
        ("PUT", "/api/watch/tracks/{rating_key}"),
        ("POST", "/api/tvs/{tv_id}/commands"),
    ),
    ("POST", "/api/tv/device/settings"): (("PUT", "/api/account/playback"),),
    ("POST", "/api/tv/device/search-ask"): (("POST", "/api/tvs/{tv_id}/search"),),
    ("GET", "/api/tv/device/img/{tv_id}/{kind}/{ref}"): (
        ("GET", "/api/watch/thumb/{rating_key}"),
        ("GET", "/api/poster/{rating_key}"),
        ("GET", "/api/watch/img/tmdb/{size}/{name}"),
    ),
    ("GET", "/api/tv/device/app/home"): (
        ("GET", "/"),
        ("GET", "/api/watch/next"),
        ("GET", "/api/watch/recommended"),
        ("GET", "/api/downloads/strip"),
        ("GET", "/api/watch/library/{kind}/row"),
        ("GET", "/api/watch/asked"),
    ),
    ("GET", "/api/tv/device/app/asked"): (
        ("GET", "/api/watch/asked"),
        ("GET", "/api/downloads"),
    ),
    ("GET", "/api/tv/device/app/arrived"): (("GET", "/api/watch/asked"),),
    ("GET", "/api/tv/device/app/row/{kind}"): (
        ("GET", "/api/watch/library/{kind}/row"),
        ("GET", "/api/watch/next"),
    ),
    ("GET", "/api/tv/device/app/search"): (
        ("GET", "/api/watch/search"),
        ("GET", "/api/watch/search/tmdb"),
    ),
    ("POST", "/api/tv/device/app/ask"): (("POST", "/api/search/assist/ask"),),
    ("GET", "/api/tv/device/app/ask/{run_id}"): (("GET", "/api/search/assist/runs/{run_id}"),),
    ("GET", "/api/tv/device/app/title/{ref}"): (("GET", "/api/watch/title/{ref}"),),
    ("GET", "/api/tv/device/app/title/{ref}/now"): (("GET", "/api/watch/title/{ref}/now"),),
    ("GET", "/api/tv/device/app/title/{ref}/season/{number}"): (
        ("GET", "/api/watch/title/{ref}/season/{number}"),
    ),
    ("GET", "/api/tv/device/app/person/{person_id}"): (("GET", "/api/watch/person/{person_id}"),),
    ("POST", "/api/tv/device/app/keep"): (("POST", "/api/watch/keep"),),
    ("POST", "/api/tv/device/app/unkeep"): (("POST", "/api/watch/unkeep"),),
    ("POST", "/api/tv/device/app/request"): (("POST", "/api/search/download"),),
    ("POST", "/api/tv/device/app/stop"): (("POST", "/api/downloads/{key}/forget"),),
    ("POST", "/api/tv/device/app/redownload"): (("POST", "/api/media/redownload"),),
    ("POST", "/api/tv/device/app/another-copy/{rating_key}"): (
        ("POST", "/api/watch/another-copy/{rating_key}"),
    ),
    ("GET", "/api/tv/device/app/another-copy/{rating_key}"): (
        ("GET", "/api/watch/another-copy/{rating_key}"),
    ),
}

Token = Annotated[str, Header(alias="X-TV-Token")]


@dataclass(frozen=True, slots=True)
class Viewer:
    """The person chosen on a TV, and the TV as theirs: what is started is their stream."""

    tv: repo.Tv
    username: str
    user_id: int

    @property
    def key(self) -> str:
        return self.tv.token_hash or ""


def too_many(retry_after: int, error: str = "rate_limited") -> Response:
    response = respond_err(error, status=429)
    response.headers["Retry-After"] = str(retry_after)
    return response


def refused(request: Request) -> Response:
    """The one answer to whatever a TV's credential is refused for."""
    address = get_client_ip(request)
    if not FAILURE_LIMITER.check(address):
        return too_many(FAILURE_LIMITER.retry_after(address))
    return respond_err("not_found", status=404)


def paired(token: str) -> repo.Tv | None:
    if not _TOKEN_RE.fullmatch(token):
        return None
    return repo.find_by_token(get_db(), hash_token(token))


def limited(limiter: RateLimiter, key: str) -> Response | None:
    return None if limiter.check(key) else too_many(limiter.retry_after(key))


def device_tv(request: Request, x_tv_token: Token = "") -> repo.Tv | Response:
    """The paired TV that holds the token; the refusal otherwise."""
    held = paired(x_tv_token)
    return held if held is not None else refused(request)


def device_viewer(request: Request, x_tv_token: Token = "") -> Viewer | Response:
    """The person chosen on the TV that holds the token, still one of its people; the refusal
    otherwise."""
    held = device_tv(request, x_tv_token)
    if isinstance(held, Response):
        return held
    chosen = repo.viewer(get_db(), held.id)
    if chosen is None:
        gone = repo.viewer_gone(get_db(), held.id)
        return respond_err("viewer_gone" if gone else "no_viewer", status=409)
    user_id, username = chosen
    return Viewer(replace(held, owner=username, owner_id=user_id), username, user_id)


def audit(request: Request, viewer: Viewer, event: str, **detail: Any) -> None:
    """Put what the TV did as its chosen person in the security log, as ``tv.app.<event>``."""
    security_event(
        get_db(),
        event=f"tv.app.{event}",
        actor=viewer.username,
        ip=get_client_ip(request),
        detail={"device": viewer.tv.name, "user": viewer.username, **detail},
    )


def img_key(secret_key: str, token_hash: str, kind: str, ref: str) -> str:
    """Names one picture for one TV; it dies as the TV is unpaired or paired anew."""
    tv_key = hmac.new(secret_key.encode(), f"tv-img:{token_hash}".encode(), sha256).digest()
    return hmac.new(tv_key, f"{kind}:{ref}".encode(), sha256).hexdigest()[:32]


def img_url(request: Request, held: repo.Tv, kind: str, ref: str) -> str:
    """The address the TV *held* shows one picture at."""
    secret = request.app.state.config.secret_key
    key = img_key(secret, held.token_hash or "", kind, ref)
    return f"/api/tv/device/img/{held.id}/{kind}/{ref}?k={key}"
