"""Proxy Plex poster images with on-disk caching, keeping the Plex token out of the frontend.

Package layout: cache.py holds the filesystem cache, fetch.py the outbound fetch logic, SSRF
guards and URL/mime helpers, and this module the route handler, rate limiters, auth gate and
re-exports of the names tests patch at mediaman.web.routes.poster.<name>.

Access control: anyone logged in, admin or viewer, can fetch the poster of an item in the
scanned libraries (or of its show, or of an item recorded as deleted); any other key is a 404. Email clients have no
session cookie, so email-embedded posters use a signed URL from sign_poster_url, whose
signature carries an expiry (default 180 days) and is domain-separated via a dedicated HMAC
sub-key. Unauthenticated callers get a uniform 401 whether or not the rating_key exists, so
the endpoint cannot serve as an existence oracle for the library.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections.abc import Callable
from email.utils import formatdate, parsedate_to_datetime
from pathlib import Path
from typing import cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response

from mediaman.config import Config
from mediaman.domain.auth.middleware import get_optional_user
from mediaman.domain.library.catalog import tmdb_image_url
from mediaman.domain.library.pictures import stored_poster
from mediaman.platform.crypto import (
    sign_poster_url,
    validate_poster_token,
)
from mediaman.platform.db import get_db
from mediaman.platform.idle_pool import IdlePool
from mediaman.platform.rate_limit import get_client_ip
from mediaman.platform.rate_limit.instances import (
    POSTER_PUBLIC_LIMITER as _POSTER_PUBLIC_LIMITER,
)
from mediaman.platform.rate_limit.instances import (
    POSTER_SIGNED_LIMITER as _POSTER_SIGNED_LIMITER,
)
from mediaman.web.repository.watch_library import is_poster_key_allowed, scanned_library_ids
from mediaman.web.routes.poster.cache import (
    CACHE_MAX_AGE_SECONDS as _CACHE_MAX_AGE_SECONDS,
)
from mediaman.web.routes.poster.cache import (
    CACHE_REFRESH_SECONDS as _CACHE_REFRESH_SECONDS,
)
from mediaman.web.routes.poster.cache import (
    drop_cache_entry as _drop_cache_entry,
)
from mediaman.web.routes.poster.cache import (
    fetched_at as _fetched_at,
)
from mediaman.web.routes.poster.cache import (
    get_cache_dir as _get_cache_dir,
)
from mediaman.web.routes.poster.cache import (
    is_filled as _is_filled,
)
from mediaman.web.routes.poster.cache import (
    is_stand_in as _is_stand_in,
)
from mediaman.web.routes.poster.cache import (
    read_sidecar_mime as _read_sidecar_mime,
)
from mediaman.web.routes.poster.cache import (
    touch_cache_entry as _touch_cache_entry,
)
from mediaman.web.routes.poster.cache import (
    write_poster_cache as _write_poster_cache,
)

# These names are imported for test patching purposes only — tests that
# need to mock poster-fetch internals patch them via the absolute path
# ``mediaman.web.routes.poster.<name>``.  They are not re-exported in
# ``__all__`` (private names must not be in a public surface) but must
# be importable from this module for the test suite to patch them.
from mediaman.web.routes.poster.fetch import ART_WIDTH as _ART_WIDTH
from mediaman.web.routes.poster.fetch import ART_WIDTHS as _ART_WIDTHS
from mediaman.web.routes.poster.fetch import POSTER_WIDTH as _POSTER_WIDTH
from mediaman.web.routes.poster.fetch import POSTER_WIDTHS as _POSTER_WIDTHS
from mediaman.web.routes.poster.fetch import PlexUnreachable as _PlexUnreachable
from mediaman.web.routes.poster.fetch import Unresized as _Unresized
from mediaman.web.routes.poster.fetch import fetch_plex_art as _fetch_plex_art
from mediaman.web.routes.poster.fetch import (
    is_allowed_poster_host as _is_allowed_poster_host,  # noqa: F401
)
from mediaman.web.routes.poster.fetch import (
    is_valid_rating_key as _validate_rating_key,
)
from mediaman.web.routes.poster.fetch import load_plex_credentials as _load_plex_credentials
from mediaman.web.routes.poster.fetch import resolve_poster_content as _resolve_poster_content
from mediaman.web.routes.poster.fetch import safe_mime as _safe_mime  # noqa: F401
from mediaman.web.routes.poster.fetch import snap_width as _snap_width
from mediaman.web.routes.poster.fetch import unreachable_response as _unreachable_response
from mediaman.web.routes.poster.title_art import tmdb_backdrop_url

_ART_FALLBACK_MAX_AGE_SECONDS = 300
# A fallback poster got while Plex could not be reached is refreshed this soon, and
# a browser keeps a picture this long when it is due for refresh, so Plex's own, once it is
# back, is not hidden for a month.
_SOON_SECONDS = 5 * 60
# A picture Plex would not give again is asked for at most this often.
_RETRY_AFTER_SECONDS = 24 * 60 * 60

# A picture past its refresh age is served at once and fetched again here, one per cache file
# at a time, so nobody waits on Plex for a picture already held.
# What has not begun is dropped at exit, and a fetch hanging on Plex is waited for no longer
# than one ask of it takes.
_REFRESHES = IdlePool(2, "poster-refresh", exit_wait=3.0)
_refreshing: set[Path] = set()
# When a refresh of each cache file last failed, for _RETRY_AFTER_SECONDS; it is not tried
# again for that long.
_refresh_failed: dict[Path, float] = {}
_refreshing_lock = threading.Lock()

__all__ = [
    # Public names this barrel re-exports for callers.
    # Private names (_is_allowed_poster_host, etc.) are patched by
    # tests via their absolute module paths, so they stay out of __all__.
    "is_not_modified",
    "proxy_poster",
    "router",
    "sign_poster_url",
]

logger = logging.getLogger(__name__)

router = APIRouter()


def _authenticate_poster_request(
    request: Request,
    rating_key: str,
    sig: str | None,
    username: str | None,
    secret_key: str,
) -> Response | None:
    """Authenticate a poster request; return an error Response, or None on success.

    Auth comes first: any unauthenticated caller gets 401 whether or not the rating_key is
    well-formed or exists, which closes the enumeration oracle. Admin sessions skip the IP
    cap since the auth layer already bounds them.
    """
    if username is None:
        signed = False
        if sig and len(sig) <= 4096 and _validate_rating_key(rating_key):
            poster_payload = validate_poster_token(sig, secret_key)
            signed = poster_payload is not None and poster_payload.get("rk") == rating_key
        limiter = _POSTER_SIGNED_LIMITER if signed else _POSTER_PUBLIC_LIMITER
        if not limiter.check(get_client_ip(request)):
            return Response(status_code=429)
        if not signed:
            return Response(status_code=401)
    else:
        if not _validate_rating_key(rating_key):
            return Response(status_code=404)
    return None


@router.get("/api/poster/{rating_key}")
def proxy_poster(
    request: Request,
    rating_key: str,
    sig: str | None = None,
    kind: str = "poster",
    source: str = "",
    w: str | None = None,
    username: str | None = Depends(get_optional_user),
) -> Response:
    """Serve a poster image, fetching from Plex only on cache miss; one cached over a month
    ago is served as it is and fetched again in the background.

    ?kind=art asks for the item's wide backdrop instead: Plex's, else (with a session) a
    redirect to TMDB's, else 404, or 503 while Plex cannot be reached. A poster never stands in
    for it. &source=tmdb leaves Plex's
    out, for a page that found it to be no wide picture; any other value changes nothing.

    ?w= asks for a width in CSS pixels times the screen's pixel ratio: the poster comes at the
    narrowest of 100, 200, 300, 360, 480 and 600 that covers it (600 without one), a backdrop at
    640, 960, 1280 or 1920 (1920 without one; TMDB's stand-in at w780 for 640, else w1280). A width
    that is no number is taken as none.

    Needs a signed-in session or a valid HMAC signature in ?sig=. The 401 comes before any
    rating_key validity or existence check, so the endpoint is no oracle for enumerating
    rating keys. Unauthenticated callers are also rate-limited per /24 (IPv4) or /64 (IPv6):
    60 req/min without a valid signature, 600 with one, so a mail opened again and again
    keeps its posters and a leaked URL still cannot amplify bandwidth.
    """
    config = request.app.state.config
    auth_err = _authenticate_poster_request(request, rating_key, sig, username, config.secret_key)
    if auth_err is not None:
        return auth_err

    # A signed URL was issued by mediaman for that key; a session, admin or viewer, may only
    # reach posters of items in the scanned libraries (or recorded as deleted).
    if username is not None:
        db = get_db()
        if not is_poster_key_allowed(db, scanned_library_ids(db), rating_key):
            return Response(status_code=404)

    # What a session may see is for that browser alone, never for a cache between it and mediaman.
    scope = "public" if username is None else "private"
    if kind == "art":
        width = _snap_width(w, _ART_WIDTHS, _ART_WIDTH)
        art = None if source == "tmdb" else _serve_art(config, rating_key, scope, width, request)
        if art is not None and art.status_code != 503:
            return art
        # The TMDB image proxy needs a session, so a signed-URL caller is not sent there.
        fallback = (
            tmdb_backdrop_url(get_db(), config.secret_key, rating_key)
            if username is not None
            else None
        )
        if fallback and width <= 780:
            fallback = tmdb_image_url(fallback, "w780")
        if not fallback and art is not None:
            return art
        answer = RedirectResponse(fallback, 302) if fallback else Response(status_code=404)
        # Plex's own backdrop may only be missing for now, so this is kept for minutes.
        answer.headers["Cache-Control"] = f"private, max-age={_ART_FALLBACK_MAX_AGE_SECONDS}"
        return answer
    width = _snap_width(w, _POSTER_WIDTHS, _POSTER_WIDTH)
    return _serve_poster(config, rating_key, scope, width, request)


def is_not_modified(request: Request | None, etag: str, mtime: float | None = None) -> bool:
    """True when *request* already holds the picture: If-None-Match names *etag*, or, with no
    If-None-Match, If-Modified-Since is no earlier than *mtime*."""
    if request is None:
        return False
    if_none_match = request.headers.get("if-none-match")
    if if_none_match is not None:
        tags = {tag.strip().removeprefix("W/") for tag in if_none_match.split(",")}
        return etag in tags or "*" in tags
    if_modified_since = request.headers.get("if-modified-since")
    if mtime is None or not if_modified_since:
        return False
    try:
        since = parsedate_to_datetime(if_modified_since).timestamp()
    except (TypeError, ValueError, IndexError):
        return False
    return int(mtime) <= since


def _read_cached(path: Path) -> tuple[bytes, os.stat_result] | None:
    """The cached picture at *path* and its stat, read whole now, since a refresh may replace
    the file, or a sweep delete it, before a response streamed from it is sent; None when it
    is not there or holds no picture."""
    try:
        with path.open("rb") as held:
            content, stat = held.read(), os.fstat(held.fileno())
    except OSError:
        return None
    return (content, stat) if _is_filled(content) else None


def _refresh_later(path: Path, refresh: Callable[[], bool | None]) -> None:
    """Run *refresh* in the background unless one for *path* is already under way, or one
    failed within _RETRY_AFTER_SECONDS. *refresh* says whether it stored the picture, None
    when Plex could not be reached, which is no failure: the next hit tries again."""
    with _refreshing_lock:
        if path in _refreshing or time.time() - _refresh_failed.get(path, 0) < _RETRY_AFTER_SECONDS:
            return
        _refreshing.add(path)

    def run() -> None:
        got: bool | None = False
        try:
            got = refresh()
        except Exception:
            logger.warning("Refreshing a cached poster failed", exc_info=True)
        finally:
            with _refreshing_lock:
                _refreshing.discard(path)
                if got:
                    _refresh_failed.pop(path, None)
                elif got is False:
                    now = time.time()
                    for old in [
                        p for p, at in _refresh_failed.items() if now - at >= _RETRY_AFTER_SECONDS
                    ]:
                        del _refresh_failed[old]
                    _refresh_failed[path] = now

    try:
        _REFRESHES.submit(run)
    except RuntimeError:  # the pool is shut down (interpreter exit)
        with _refreshing_lock:
            _refreshing.discard(path)


def _cached_response(
    path: Path,
    held: tuple[bytes, os.stat_result],
    fetched: float | None,
    scope: str,
    request: Request | None,
) -> Response:
    """The cached picture *held* read from *path*, fetched at *fetched*, or a 304 to a browser
    that holds it.

    Its Last-Modified is the fetch time, which marking it as served leaves alone.
    """
    content, stat = held
    _touch_cache_entry(path, stat)
    return _picture_response(
        content, _read_sidecar_mime(path), fetched or stat.st_mtime, scope, request, fetched
    )


def _picture_response(
    content: bytes,
    mime: str,
    fetched: float,
    scope: str,
    request: Request | None,
    kept: float | None,
) -> Response:
    """*content* with its validators, or a 304 to a browser that holds it.

    The ETag is of the bytes, so that it changes with them even in the moment between a
    picture's write and its fetch time's. One whose kept fetch time, *kept*, is unknown or
    due for refresh within _SOON_SECONDS, as one got during a Plex outage is, a browser keeps
    only that long, so it does not hold on to what the refresh replaces.
    """
    etag = f'"{hashlib.blake2b(content, digest_size=16).hexdigest()}"'
    due = kept is None or time.time() - kept >= _CACHE_REFRESH_SECONDS - _SOON_SECONDS
    headers = {
        "Cache-Control": f"{scope}, max-age={_SOON_SECONDS if due else _CACHE_MAX_AGE_SECONDS}",
        "ETag": etag,
        "Last-Modified": formatdate(fetched, usegmt=True),
    }
    if is_not_modified(request, etag, fetched):
        return Response(status_code=304, headers=headers)
    return Response(content=content, media_type=mime, headers=headers)


def _fresh_response(
    cache_dir: Path,
    path: Path,
    rating_key: str,
    picture: tuple[bytes, str],
    scope: str,
    request: Request | None,
    fetched: float | None = None,
    from_plex: bool = True,
) -> Response:
    """*picture*, just fetched, written to the cache at *path* and served as a hit would be;
    *fetched* is the fetch time it is kept with, now without."""
    content, content_type = picture
    _write_poster_cache(
        cache_dir, path, rating_key, content, content_type, fetched, from_plex=from_plex
    )
    kept = _fetched_at(path) or fetched or time.time()
    return _picture_response(content, content_type, kept, scope, request, kept)


def _soon() -> float:
    """The fetch time that has a picture only standing in refreshed within _SOON_SECONDS."""
    return time.time() - _CACHE_REFRESH_SECONDS + _SOON_SECONDS


def _is_stale(fetched: float | None) -> bool:
    return fetched is None or time.time() - fetched >= _CACHE_REFRESH_SECONDS


def _fetch_art(config: Config, rating_key: str, width: int) -> tuple[bytes, str] | None:
    """The item's backdrop at *width* from Plex; None when it has none or Plex is not set up.
    Raises PlexUnreachable when Plex cannot be reached."""
    conn = get_db()
    plex_base, plex_token, cred_err = _load_plex_credentials(conn, config.secret_key)
    if cred_err is not None:
        return None
    base, token = cast(str, plex_base), cast(str, plex_token)
    if width == _ART_WIDTH:
        return _fetch_plex_art(conn, rating_key, base, token)
    return _fetch_plex_art(conn, rating_key, base, token, width)


def _fetch_poster(
    config: Config, rating_key: str, width: int, *, refresh: bool = False
) -> tuple[bytes, str, bool, bool, bool] | Response:
    """The poster at *width* from Plex, else TMDB, whether it is at *width* rather
    than at the size it was uploaded, whether it is the fallback's while Plex could not be
    reached, and whether it is Plex's; the error response when none can give it. A
    *refresh* asks no fallback while Plex cannot be reached, so the poster held stays."""
    conn = get_db()
    plex_base, plex_token, failed = _load_plex_credentials(conn, config.secret_key)
    if failed is None:
        content, content_type, failed, sized, outage, from_plex = _resolve_poster_content(
            conn,
            rating_key,
            cast(str, plex_base),
            cast(str, plex_token),
            config,
            width,
            fallback_when_unreachable=not refresh,
        )
    if failed is not None:
        return failed
    return cast(bytes, content), content_type, sized, outage, from_plex


def _serve_art(
    config: Config,
    rating_key: str,
    scope: str,
    width: int = _ART_WIDTH,
    request: Request | None = None,
) -> Response | None:
    """The item's backdrop at *width* from the disk cache or Plex; None when it has none, a 503
    with Retry-After when Plex cannot be reached."""
    cache_dir = _get_cache_dir(config.data_dir)
    # The full-screen backdrop keeps the cache name it had before there were two widths.
    name = f"{rating_key}:art" if width == _ART_WIDTH else f"{rating_key}:art:w{width}"
    cached_path = stored_poster(cache_dir, name)
    # The fetch time is read before the picture, which a refresh replaces before it.
    fetched = _fetched_at(cached_path)
    held = _read_cached(cached_path)
    if held is not None:
        if _is_stale(fetched):

            def refresh() -> bool | None:
                try:
                    art = _fetch_art(config, rating_key, width)
                except _PlexUnreachable:
                    return None
                if art is None or isinstance(art, _Unresized):
                    return False
                return _write_poster_cache(cache_dir, cached_path, rating_key, *art)

            _refresh_later(cached_path, refresh)
        return _cached_response(cached_path, held, fetched, scope, request)

    try:
        art = _fetch_art(config, rating_key, width)
    except _PlexUnreachable:
        return _unreachable_response()
    if art is None:
        return None
    fetched = _soon() if isinstance(art, _Unresized) else None
    return _fresh_response(cache_dir, cached_path, rating_key, art, scope, request, fetched)


def _serve_poster(
    config: Config,
    rating_key: str,
    scope: str,
    width: int = _POSTER_WIDTH,
    request: Request | None = None,
) -> Response:
    """The poster at *width* from the disk cache, Plex or TMDB; a 404 when none has
    it, a 503 with Retry-After when Plex cannot be reached and nothing else has it.

    One that came at its uploaded size, not at a width, is kept once for every width."""
    cache_dir = _get_cache_dir(config.data_dir)
    cached_path = stored_poster(cache_dir, f"{rating_key}:w{width}")
    # Under the bare key an older cache holds originals: shown only until a copy is stored,
    # and kept until that copy is Plex's.
    bare = stored_poster(cache_dir, rating_key)
    original = stored_poster(cache_dir, f"{rating_key}:original")
    path = cached_path
    # The fetch time is read before the picture, which a refresh replaces before it.
    fetched = _fetched_at(cached_path)
    held = _read_cached(cached_path)
    if held is None:
        path = original
        fetched = _fetched_at(original)
        held = _read_cached(original)
    if held is None and width == _POSTER_WIDTH:
        path, fetched = bare, None
        held = _read_cached(bare)
    if held is not None:
        if _is_stale(fetched):

            def refresh() -> bool | None:
                poster = _fetch_poster(config, rating_key, width, refresh=True)
                if isinstance(poster, Response):
                    return None if poster.status_code == 503 else False
                content, mime, sized, outage, from_plex = poster
                # Plex's original, for want of a resized copy, replaces only another's, and so
                # does another's picture, save over a bare-key one.
                worse = outage if from_plex else path != bare
                if worse and not _is_stand_in(path):
                    return False
                stored = _write_poster_cache(
                    cache_dir,
                    cached_path if sized else original,
                    rating_key,
                    content,
                    mime,
                    _soon() if outage else None,
                    from_plex=from_plex,
                )
                if not stored:
                    return False
                if from_plex and width == _POSTER_WIDTH:
                    _drop_cache_entry(bare)
                # A width's copy Plex no longer gives would be refreshed again on every hit,
                # and a copy at upload size, once there is one at a width, would be served
                # again at the other widths.
                if path == (original if sized else cached_path):
                    _drop_cache_entry(path)
                return True

            _refresh_later(path, refresh)
        return _cached_response(path, held, fetched, scope, request)

    poster = _fetch_poster(config, rating_key, width)
    if isinstance(poster, Response):
        return poster
    content, mime, sized, outage, from_plex = poster
    return _fresh_response(
        cache_dir,
        cached_path if sized else original,
        rating_key,
        (content, mime),
        scope,
        request,
        _soon() if outage else None,
        from_plex,
    )
