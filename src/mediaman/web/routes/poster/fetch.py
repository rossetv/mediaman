"""Outbound poster fetch logic and pure URL/mime helpers.

Threat model: SSRF. An attacker who can influence the stored Plex URL, or a poster URL taken
from outside, could point the proxy at an internal metadata endpoint, loopback
or a cloud credential service. The first line of defence is here:

* is_valid_rating_key rejects non-numeric and oversized keys before any URL construction or
  DB lookup.
* safe_mime stops a hostile CDN injecting Content-Type: text/html through the proxy (stored
  XSS).
* is_allowed_poster_host does exact hostname matching plus a DNS-resolved public-IP check
  via is_safe_outbound_url.
* sanitise_plex_url re-validates the stored plex_url on every request, since a
  settings-write compromise could otherwise swap it for a hostile target.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from time import monotonic
from typing import NamedTuple
from urllib.parse import urlencode, urlparse

import requests
from fastapi.responses import Response

from mediaman.config import Config
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.platform.crypto import decrypt_value
from mediaman.platform.http import (
    SafeHTTPClient,
    SafeHTTPError,
    allowed_outbound_hosts,
    is_safe_outbound_url,
    no_answer,
)
from mediaman.shared.format import log_snippet
from mediaman.web.repository.poster import PosterIds, fetch_plex_credentials, fetch_poster_ids
from mediaman.web.routes.poster.cache import ALLOWED_IMAGE_MIMES, is_filled

logger = logging.getLogger(__name__)

# Remote poster fetches get a tight 3 s read timeout and 4 MiB cap — a
# poster that doesn't download in 3 s is broken, and real posters run
# well under 1 MiB. The session is module-level so the connection pool
# is shared across requests; the per-request client wraps it with the
# SSRF allowlist derived from the current settings on every request so a
# just-saved integration host is honoured without a restart.
_POSTER_SESSION = requests.Session()
# The default client when a caller passes none; requests with an allowlist use _make_poster_client.
_POSTER_HTTP = SafeHTTPClient(
    session=_POSTER_SESSION,
    default_timeout=(3.0, 3.0),
    default_max_bytes=4 * 1024 * 1024,
)

# A poster no source could supply is not asked for again for a few minutes: failures are
# never written to the disk cache, so without this every page load would refetch it.
# rating_key -> monotonic time the pause ends.
_MISSING_POSTER_PAUSE_SECONDS = 180.0
_MISSING_POSTERS_MAX = 1024
_MISSING_POSTERS: dict[str, float] = {}

# The widths a poster is served at: about twice the CSS width of what draws it, so a retina
# screen stays sharp, from a storage thumbnail (100) up to the TV card (360), a card on a 3x
# phone (480) and the title page (600). Asking Plex for a set size also keeps an original of
# many megabytes under the body cap. A poster asked for with no width is the 600 one it always was.
POSTER_WIDTHS = (100, 200, 300, 360, 480, 600)
POSTER_WIDTH = 600
# A backdrop for a thumbnail, one for a dense phone's thumbnail or a small window, one for a
# phone or the home's lead, and one for a full screen.
ART_WIDTHS = (640, 960, 1280, 1920)
ART_WIDTH = 1920

# A picture asked while Plex cannot be reached is asked for again after this many seconds.
_UNREACHABLE_RETRY_SECONDS = 30

# TMDB's poster sizes, narrowest first; "original" is whatever was uploaded.
_TMDB_POSTER_SIZES = (92, 154, 185, 342, 500, 780)
_TMDB_IMAGE_RE = re.compile(r"(https://image\.tmdb\.org/t/p/)[a-z0-9]+(/[^/?#]+)")

# How long a poster lookup of TMDB waits: the picture is a fallback, and the page asks for many.
_TMDB_TIMEOUT_SECONDS = 3.0

_WIDTH_RE = re.compile(r"[0-9]{1,5}")
_RATING_KEY_RE = re.compile(r"[0-9]{1,12}")


def snap_width[D](asked: str | None, widths: tuple[int, ...], default: D) -> int | D:
    """The narrowest of *widths* at least *asked* wide, the widest for a wider ask, and
    *default* when *asked* is missing or no positive number of ASCII digits."""
    if not asked or not _WIDTH_RE.fullmatch(asked) or int(asked) == 0:
        return default
    return next((w for w in widths if w >= int(asked)), widths[-1])


class PlexUnreachable(Exception):
    """Plex could not be reached, or failed, when asked for a picture it may well hold."""


def unreachable_response() -> Response:
    """The answer for a picture asked while Plex cannot be reached: try again shortly."""
    return Response(
        status_code=503,
        headers={"Retry-After": str(_UNREACHABLE_RETRY_SECONDS), "Cache-Control": "no-store"},
    )


def _make_poster_client(conn: sqlite3.Connection) -> SafeHTTPClient:
    """Return a SafeHTTPClient bound to conn's SSRF allowlist.

    The allowlist (PINNED_EXTERNAL_HOSTS plus the integration hosts in settings) is rebuilt
    on every request so a just-saved host is honoured without a restart; the session is
    shared with _POSTER_HTTP so the connection pool persists.
    """
    return SafeHTTPClient(
        session=_POSTER_SESSION,
        default_timeout=(3.0, 3.0),
        default_max_bytes=4 * 1024 * 1024,
        allowed_hosts=allowed_outbound_hosts(conn),
    )


# Only HTTPS poster URLs on the default port are accepted. The set of
# *which* hosts may be reached is owned entirely by the SafeHTTPClient
# allowlist (``allowed_outbound_hosts`` composed from
# ``PINNED_EXTERNAL_HOSTS``, the single canonical list of poster-CDN hosts:
# image.tmdb.org, m.media-amazon.com, images.amazon.com). This module keeps no
# second host table, since a duplicate allowlist could drift out of sync with
# the pinned set.
_POSTER_ALLOWED_PORT = 443


def is_valid_rating_key(rating_key: str) -> bool:
    """Return True only for a non-empty string of ASCII digits up to 12 characters, rejecting
    path-traversal sequences and long keys before they touch a URL template or filesystem
    path.
    """
    return _RATING_KEY_RE.fullmatch(rating_key) is not None


def safe_mime(remote_type: str | None) -> str:
    """Coerce a remote Content-Type into a safe served mime type: values in ALLOWED_IMAGE_MIMES
    pass through, everything else (missing, malformed, text/html) becomes image/jpeg. The
    primary defence against a malicious CDN using the proxy for stored XSS.
    """
    if not remote_type:
        return "image/jpeg"
    base = remote_type.split(";", 1)[0].strip().lower()
    if base in ALLOWED_IMAGE_MIMES:
        return base
    return "image/jpeg"


def is_allowed_poster_host(url: str, *, allowed_hosts: frozenset[str]) -> bool:
    """Return True only for HTTPS poster URLs on an allowlisted host.

    The scheme/port guard for the fallback poster fetch: HTTPS only, port 443 only
    (parsed.port is None for the implicit port), and a DNS-resolving public-IP check via
    is_safe_outbound_url with strict egress, which catches a rebind returning a private IP
    at request time.

    Host policy is not decided here: allowed_hosts is the SafeHTTPClient allowlist (which
    already merges PINNED_EXTERNAL_HOSTS), so there is one source of truth and a refused
    host fails before the transport call.
    """
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    # Port must be the implicit/explicit HTTPS default; ``parsed.port`` is
    # None when the URL omits the port.
    if port is not None and port != _POSTER_ALLOWED_PORT:
        return False
    # Delegate host policy to the canonical allowlist (pinned CDNs +
    # configured integrations) instead of a bespoke second table.
    return bool(is_safe_outbound_url(url, strict_egress=True, allowed_hosts=allowed_hosts))


def sanitise_plex_url(raw: str | None) -> str | None:
    """Return scheme://host[:port] if raw passes the SSRF and scheme checks. Runs on every
    poster request, since an attacker with settings-write access could rotate the stored
    plex_url after startup. Userinfo, non-http(s) schemes and anything the SSRF guard
    refuses give None.
    """
    if not raw or not isinstance(raw, str):
        return None
    try:
        parsed = urlparse(raw.strip())
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    if "@" in (parsed.netloc or ""):
        return None
    if not parsed.hostname:
        return None
    # Run the central SSRF check before we use the URL. This re-resolves
    # DNS, so a rebind answer would be caught here.
    if not is_safe_outbound_url(raw):
        return None
    authority = parsed.hostname
    if port is not None:
        authority = f"{authority}:{port}"
    return f"{parsed.scheme.lower()}://{authority}"


def load_plex_credentials(
    conn: sqlite3.Connection, secret_key: str
) -> tuple[str | None, str | None, Response | None]:
    """Load and decrypt the Plex URL and token. Returns (plex_base, plex_token, None), or
    (None, None, error_response) when a field is absent or the URL fails the per-request
    SSRF re-check.
    """
    creds = fetch_plex_credentials(conn)
    if creds is None or creds.url is None or creds.token_ciphertext is None:
        return None, None, Response(status_code=404)
    plex_url = creds.url
    plex_token = creds.token_ciphertext
    if creds.token_encrypted:
        plex_token = decrypt_value(plex_token, secret_key, conn=conn, aad=b"plex_token")
    # Re-validate plex_url on every call — it sits in the DB for weeks
    # and an attacker who lands a settings write could have swapped it
    # for something hostile.  Strip back to scheme://host[:port]/ so
    # path-traversal smuggling via the stored URL cannot reach a
    # different endpoint than the templated thumb URL we expect.
    plex_base = sanitise_plex_url(plex_url)
    if plex_base is None:
        logger.warning("Refusing Plex poster fetch — plex_url failed per-request safety check")
        return None, None, Response(status_code=502)
    return plex_base, plex_token, None


def _log_snippet(snippet: str, token: str | None = None, limit: int = 200) -> str:
    """An upstream body snippet for the log, its token redacted before the cut to *limit*."""
    if token:
        snippet = snippet.replace(token, "***")
    return log_snippet(snippet, limit)


class Unresized(NamedTuple):
    """Plex's original, got because its resizer would not give a copy at the size asked: it
    stands in for one and is not kept as one."""

    content: bytes
    content_type: str


class Stumbled(NamedTuple):
    """No picture, as Plex refused the original after its resizer met a server error, which
    may pass."""

    content: None
    content_type: str


def _is_no_picture(declared: str) -> bool:
    """True for a declared type that is plainly text, JSON or XML. Anything else may be a
    picture: a real one can be declared as plain bytes."""
    base = declared.split(";", 1)[0].strip().lower()
    return base.startswith("text/") or (
        not base.startswith("image/") and base.endswith(("/json", "+json", "/xml", "+xml"))
    )


def _is_refusal(exc: SafeHTTPError) -> bool:
    """True when the server answered that it will not give this: a 4xx that does not ask to try
    later, or a body over the size cap."""
    if 400 <= exc.status_code < 500:
        return exc.status_code not in (408, 429)
    return exc.body_snippet.startswith("response body")


def _fetch_plex_image(
    plex_base: str,
    plex_token: str,
    rating_key: str,
    *,
    image: str,
    width: int,
    height: int,
    http_client: SafeHTTPClient | None,
) -> tuple[bytes | None, str]:
    """Fetch one of an item's Plex images (``thumb`` or ``art``); (content, content_type), an
    Unresized one when only the original could be had, or (None, 'image/jpeg') when Plex has
    none. Raises PlexUnreachable when no picture came and an ask could not reach Plex, timed
    out, met a server error or was answered with text, so an outage is not taken for a
    missing picture; an original Plex says it does not have settles that it is missing, as does one it refuses after
    the resizer met a server error.

    Asks Plex's photo transcoder for a copy at the size shown first, so an original over the
    body cap still shows, and falls back to the original when the transcoder answers with an
    HTTP error or a rejected body. No answer from Plex, or none in time, ends the fetch: the
    original would fail the same way, after the same retries. Both are GETs.
    """
    client = http_client if http_client is not None else _POSTER_HTTP
    image_path = f"/library/metadata/{rating_key}/{image}"
    query = urlencode(
        {"width": width, "height": height, "minSize": 1, "upscale": 0, "url": image_path}
    )
    unreachable = resizer_broke = False
    original = f"{plex_base}{image_path}"
    for url in (f"{plex_base}/photo/:/transcode?{query}", original):
        try:
            response = client.get(url, headers={"X-Plex-Token": plex_token})
            declared = response.headers.get("Content-Type")
            if (declared and _is_no_picture(declared)) or not is_filled(response.content):
                logger.warning("Plex %s for rating_key=%s is no picture", image, rating_key)
                # After the resizer's server error, this is Plex answering for the picture.
                unreachable = not (url == original and resizer_broke)
                continue
            found = response.content, safe_mime(declared)
            return found if url != original else Unresized(*found)
        except SafeHTTPError as exc:
            unreachable = (
                unreachable
                or exc.status_code >= 500
                or (exc.status_code == 0 and exc.body_snippet.startswith("transport error"))
            )
            if url != original:
                resizer_broke = exc.status_code >= 500
            elif resizer_broke and _is_refusal(exc):
                unreachable = False
            if exc.status_code == 404:
                # A stale key is normal; the transcoder's 404 is not worth a line of its own.
                if url == original:
                    unreachable = resizer_broke = False
                    logger.info("Plex %s not found for rating_key=%s", image, rating_key)
            else:
                logger.warning(
                    "Plex %s fetch failed for rating_key=%s (%s): %s",
                    image,
                    rating_key,
                    exc.status_code,
                    _log_snippet(exc.body_snippet, plex_token),
                )
            if no_answer(exc):
                break
        except requests.RequestException as exc:
            logger.warning(
                "Failed to fetch Plex %s for rating_key=%s", image, rating_key, exc_info=True
            )
            unreachable = True
            if no_answer(exc):
                break
    if unreachable:
        raise PlexUnreachable(rating_key)
    return Stumbled(None, "image/jpeg") if resizer_broke else (None, "image/jpeg")


def fetch_plex_poster(
    plex_base: str,
    plex_token: str,
    rating_key: str,
    *,
    width: int = POSTER_WIDTH,
    http_client: SafeHTTPClient | None = None,
) -> tuple[bytes | None, str]:
    """Fetch a poster from Plex at *width*; returns (content, content_type), Unresized for an
    original standing in, or (None, 'image/jpeg'), and raises PlexUnreachable when Plex cannot be
    reached.

    http_client defaults to _POSTER_HTTP; callers that need the SSRF allowlist pass one from
    _make_poster_client.
    """
    return _fetch_plex_image(
        plex_base,
        plex_token,
        rating_key,
        image="thumb",
        width=width,
        height=width * 3 // 2,
        http_client=http_client,
    )


def fetch_plex_art(
    conn: sqlite3.Connection,
    rating_key: str,
    plex_base: str,
    plex_token: str,
    width: int = ART_WIDTH,
) -> tuple[bytes, str] | None:
    """Fetch the wide backdrop Plex holds for an item at *width*, Unresized for an original
    standing in; None when it has none.

    An item with no backdrop is not asked for again for a few minutes, as with a poster; one
    asked while Plex cannot be reached raises PlexUnreachable and is not marked as missing.
    """
    pause_key = f"{rating_key}:art"
    now = monotonic()
    if _MISSING_POSTERS.get(pause_key, 0.0) > now:
        return None
    found = _fetch_plex_image(
        plex_base,
        plex_token,
        rating_key,
        image="art",
        width=width,
        height=width * 9 // 16,
        http_client=_make_poster_client(conn),
    )
    content, content_type = found
    if content is None:
        if len(_MISSING_POSTERS) >= _MISSING_POSTERS_MAX:
            _MISSING_POSTERS.clear()
        _MISSING_POSTERS[pause_key] = now + _MISSING_POSTER_PAUSE_SECONDS
        return None
    return found if isinstance(found, Unresized) else (content, content_type)


def _resolve_tmdb_poster_url(
    conn: sqlite3.Connection, row: PosterIds, config: Config
) -> str | None:
    """Look up the TMDB poster URL of a stored media row, by its TMDB id or else its TVDB id;
    None when it has neither, TMDB has no poster for it or TMDB cannot be reached.
    """
    client = TmdbClient.from_db(conn, config.secret_key, timeout=_TMDB_TIMEOUT_SECONDS, retry=False)
    if client is None:
        return None
    kind = "movie" if row.media_type == "movie" else "tv"
    try:
        tmdb_id = row.tmdb_id
        if not tmdb_id and kind == "tv" and row.tvdb_id:
            tmdb_id = client.find_by_tvdb(row.tvdb_id)
        path = client.poster_path(kind, tmdb_id) if tmdb_id else None
    except (requests.RequestException, SafeHTTPError, ValueError):
        logger.warning("Failed to look up the TMDB poster for title=%r", row.title, exc_info=True)
        return None
    if not path or not path.startswith("/"):
        return None
    return f"https://image.tmdb.org/t/p/original{path}"


def _fetch_allowed_poster_bytes(
    poster_url: str,
    *,
    allowed_hosts: frozenset[str],
    http_client: SafeHTTPClient | None = None,
) -> tuple[bytes | None, str | None]:
    """Fetch poster bytes after the scheme/host guard; (None, None) when the host is disallowed
    or the fetch fails. allowed_hosts is the SafeHTTPClient allowlist; http_client defaults
    to _POSTER_HTTP.
    """
    if not is_allowed_poster_host(poster_url, allowed_hosts=allowed_hosts):
        logger.warning("Refusing poster fetch for disallowed host: %s", poster_url)
        return None, None
    client = http_client if http_client is not None else _POSTER_HTTP
    try:
        response = client.get(poster_url)
        if is_filled(response.content):
            return response.content, safe_mime(response.headers.get("Content-Type"))
        logger.warning("Poster from %s is empty", poster_url)
    except SafeHTTPError as exc:
        logger.warning(
            "Poster fetch refused/failed: %s (%s): %s",
            poster_url,
            exc.status_code,
            _log_snippet(exc.body_snippet),
        )
    except requests.RequestException:
        logger.warning("Failed to fetch poster from %s", poster_url, exc_info=True)
    return None, None


def _tmdb_sized(url: str, width: int) -> str | None:
    """*url*, a TMDB image address, at the narrowest TMDB poster size covering *width*; None
    for an address that is not TMDB's."""
    found = _TMDB_IMAGE_RE.fullmatch(url)
    if found is None:
        return None
    size = next((f"w{w}" for w in _TMDB_POSTER_SIZES if w >= width), "original")
    return f"{found.group(1)}{size}{found.group(2)}"


def fetch_tmdb_poster(
    conn: sqlite3.Connection,
    rating_key: str,
    config: Config,
    *,
    width: int = POSTER_WIDTH,
    http_client: SafeHTTPClient | None = None,
) -> tuple[bytes | None, str | None, bool]:
    """Try to fetch a media item's poster from TMDB, at *width*.

    Uses the stored TMDB or TVDB id on the media_items row rather than the title:
    matching by title would let two items sharing a title poison each other's cached poster.
    Returns (content_bytes, content_type, sized) or (None, None, False), and the caller
    responds 404 rather than guess a replacement. *sized* is False for a poster whose address
    takes no size, which comes at whatever size it was uploaded.
    """
    row = fetch_poster_ids(conn, rating_key)
    if not row:
        return None, None, False

    poster_url = _resolve_tmdb_poster_url(conn, row, config)
    if not poster_url:
        return None, None, False
    sized_url = _tmdb_sized(poster_url, width)
    content, content_type = _fetch_allowed_poster_bytes(
        sized_url or poster_url,
        allowed_hosts=allowed_outbound_hosts(conn),
        http_client=http_client,
    )
    return content, content_type, sized_url is not None


def resolve_poster_content(
    conn: sqlite3.Connection,
    rating_key: str,
    plex_base: str,
    plex_token: str,
    config: Config,
    width: int = POSTER_WIDTH,
    *,
    fallback_when_unreachable: bool = True,
) -> tuple[bytes | None, str, Response | None, bool, bool, bool]:
    """Fetch poster bytes from Plex at *width*, with TMDB as the fallback.

    Returns (content, content_type, None, sized, outage, from_plex), *sized* False for a poster
    that came at its uploaded size rather than *width*, *outage* True for one only standing in,
    from the fallback while Plex could not be reached or its resizer failed, or Plex's
    original while its resizer would not serve; (None, '', 404_response, False, False, False) when no source has a
    poster, or a 503 one when Plex cannot be reached and the fallback has none, or is not
    asked as *fallback_when_unreachable* is False.

    One SafeHTTPClient is built per request and threaded through both Plex and the
    fallback, so the freshly composed SSRF allowlist reaches every fetch and a
    misconfigured plex_url cannot mask an allowlist gap.
    """
    now = monotonic()
    if _MISSING_POSTERS.get(rating_key, 0.0) > now:
        return None, "", Response(status_code=404), False, False, False
    poster_client = _make_poster_client(conn)
    unreachable = False
    try:
        found = fetch_plex_poster(
            plex_base, plex_token, rating_key, width=width, http_client=poster_client
        )
    except PlexUnreachable:
        found, unreachable = (None, "image/jpeg"), True
    content, content_type = found
    if content is not None:
        stand_in = isinstance(found, Unresized)
        return content, content_type, None, not stand_in, stand_in, True
    if unreachable and not fallback_when_unreachable:
        return None, "", unreachable_response(), False, False, False
    content, fallback_type, sized = fetch_tmdb_poster(
        conn, rating_key, config, width=width, http_client=poster_client
    )
    if content is not None:
        outage = unreachable or isinstance(found, Stumbled)
        return content, fallback_type or "image/jpeg", None, sized, outage, False
    if unreachable:
        return None, "", unreachable_response(), False, False, False
    logger.info("Poster unavailable for rating_key=%s — returning 404", rating_key)
    if len(_MISSING_POSTERS) >= _MISSING_POSTERS_MAX:
        _MISSING_POSTERS.clear()
    _MISSING_POSTERS[rating_key] = now + _MISSING_POSTER_PAUSE_SECONDS
    return None, "", Response(status_code=404), False, False, False
