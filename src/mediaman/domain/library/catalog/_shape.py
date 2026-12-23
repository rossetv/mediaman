"""The card every Watch row and search group shows for a title, and the proxied TMDB
image addresses it uses."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

from mediaman.domain.library.metadata.tmdb import vote_of
from mediaman.shared.title_path import title_path
from mediaman.shared.title_states import ACTION_DOWNLOADING, ACTION_QUEUED

if TYPE_CHECKING:
    from mediaman.domain.downloads.card_words import Says

_TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/"
_PROXY_IMAGE_BASE = "/api/watch/img/tmdb/"
# A ref has at most ten digits.
_ID_END = 10**10
_IMAGE_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\.(?:jpg|jpeg|png|webp)")


def tmdb_image_url(path: object, size: str) -> str | None:
    """The Watch image-proxy address for a TMDB image, given its path ("/abc.jpg") or its
    full image.tmdb.org URL or an address this proxy already made; None for anything else."""
    if not isinstance(path, str):
        return None
    for base in (_TMDB_IMAGE_BASE, _PROXY_IMAGE_BASE):
        if path.startswith(base):
            _size, sep, name = path[len(base) :].partition("/")
            path = sep + name
            break
    name = path[1:] if path.startswith("/") else ""
    return f"/api/watch/img/tmdb/{size}/{name}" if _IMAGE_NAME_RE.fullmatch(name) else None


def library_href(
    library_ref: str | None, title: str = "", *, year: int | None = None, season: int | None = None
) -> str | None:
    """The address of a library title ref ("movie-<key>" or "show-<key>"), named by *title*."""
    if library_ref is None or not library_ref.startswith(("movie-", "show-")):
        return None
    path = title_path(library_ref, title, year=year, season=season)
    return None if path == "/" else path


def discover_card(
    *,
    ref: str,
    kind: Literal["movie", "show"],
    title: str,
    year: int | None,
    poster_url: str | None,
    rating: float | None,
    library_ref: str | None,
    download_state: str | None,
    download_pct: int | None,
    says: Says | None = None,
) -> dict[str, object]:
    """One card of a discover row, a TMDB search result or a recommendation."""
    path = title_path(ref, title, year=year, kind=kind)
    card: dict[str, object] = {
        "ref": ref,
        "kind": kind,
        "title": title,
        "year": year,
        "poster_url": poster_url,
        "rating": rating,
        "in_library": library_ref is not None,
        "library_ref": library_ref,
        "href": library_href(library_ref, title, year=year) or (None if path == "/" else path),
        "download_state": download_state,
        "download_pct": (
            download_pct if download_state in (ACTION_QUEUED, ACTION_DOWNLOADING) else None
        ),
    }
    if says is not None and not (says["arriving"] and library_ref is not None):
        card["download_says"] = says
    return card


def tmdb_rating(value: object) -> float | None:
    """TMDB's vote average to one decimal; None when it has no votes."""
    return vote_of(value) or None


def tmdb_kind(item: Mapping[str, Any]) -> Literal["movie", "tv"] | None:
    media_type = item.get("media_type")
    return media_type if media_type in ("movie", "tv") else None


def tmdb_id_of(item: Mapping[str, Any]) -> int | None:
    value = item.get("id")
    valid = isinstance(value, int) and not isinstance(value, bool) and 0 < value < _ID_END
    return value if valid else None
