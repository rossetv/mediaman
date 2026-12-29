"""TMDB's pictures as mediaman keeps them on disk, and what is made of a stored poster: a grey
copy, and the dark colour of the band it stands on in a mail.

Both are made from the stored picture the first time they are asked for, then kept with it.
"""

from __future__ import annotations

import colorsys
import hashlib
import io
import logging
import sqlite3
from pathlib import Path

import requests
from PIL import Image, UnidentifiedImageError

from mediaman.platform.http import SafeHTTPClient, SafeHTTPError
from mediaman.platform.storage import disk_cache

logger = logging.getLogger(__name__)

#: The only types a stored picture is served as.
IMAGE_MIMES = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"})

# TMDB never changes the image behind a path.
_FRESH_S = 90 * 86400
_STALE_S = 365 * 86400
# Plex may give a title another poster; its stored copy is fetched again as often.
_LIBRARY_BAND_FRESH_S = 30 * 86400

_TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p"
_TMDB_HTTP = SafeHTTPClient(
    default_timeout=(3.0, 5.0),
    default_max_bytes=4 * 1024 * 1024,
    allowed_hosts=frozenset({"image.tmdb.org"}),
)

#: The band where no colour could be worked out: the app's dark grey.
PLAIN_BAND = "#1d1d1f"
# As bright as white words stay easy to read on, and as strong as leaves the poster the hero.
_BAND_LIGHTNESS = 0.16
_BAND_SATURATION = (0.12, 0.42)

# What Pillow raises for a file it cannot read whole, or one that unpacks to a huge picture.
_UNREADABLE = (
    UnidentifiedImageError,
    Image.DecompressionBombError,
    OSError,
    SyntaxError,
    ValueError,
)


def fetch_tmdb_image(size: str, name: str) -> tuple[bytes, str]:
    """Fetch one TMDB image; raises SafeHTTPError when it fails or is not an allowed image."""
    url = f"{_TMDB_IMAGE_BASE}/{size}/{name}"
    response = _TMDB_HTTP.get(url, expected_content_type="image/")
    mime = (response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if mime not in IMAGE_MIMES:
        raise SafeHTTPError(415, f"unexpected content type {mime[:40]}", url)
    return response.content, mime


def tmdb_picture(
    size: str,
    name: str,
    *,
    grey: bool = False,
    may_fetch: bool = True,
) -> disk_cache.Image:
    """One TMDB picture from the disk, fetched on a miss unless *may_fetch* is off, when a miss
    raises ``disk_cache.Refused``. With *grey* its grey copy, or the picture itself where none
    can be made of it. Raises what the fetch raised.
    """

    def fetch() -> disk_cache.Image:
        content, mime = fetch_tmdb_image(size, name)
        return content, {"mime": mime}

    def stored() -> disk_cache.Image:
        return disk_cache.img().get_or_fetch(
            f"img:tmdb:{size}:{name}",
            _FRESH_S,
            _STALE_S,
            fetch,
            allow_fetch=lambda: may_fetch,
        )

    if not grey:
        return stored()

    def made() -> disk_cache.Image:
        picture = stored()
        try:
            return _greyed(picture[0]), {"mime": "image/jpeg"}
        except _UNREADABLE:
            logger.warning("No grey copy could be made of the picture %s/%s", size, name)
            return picture

    return disk_cache.img().get_or_fetch(
        f"img:tmdb-grey:{size}:{name}", _STALE_S, _STALE_S, made, allow_fetch=lambda: may_fetch
    )


def _greyed(content: bytes) -> bytes:
    """The picture as a grey JPEG, its darks and lights drawn in a little so that it recedes."""
    with Image.open(io.BytesIO(content)) as picture:
        grey = picture.convert("RGB").convert("L").point([round(29 + 0.72 * v) for v in range(256)])
    out = io.BytesIO()
    grey.save(out, "JPEG", quality=82, optimize=True)
    return out.getvalue()


def _band(content: bytes) -> str:
    """The one dark colour of the picture: the hue of its colourful parts, at a set darkness."""
    with Image.open(io.BytesIO(content)) as picture:
        # A JPEG is decoded no larger than this needs.
        picture.draft("RGB", (48, 72))
        small = picture.convert("RGB").resize((24, 36)).tobytes()
    red = green = blue = total = 0
    for r, g, b in zip(small[::3], small[1::3], small[2::3], strict=True):
        weight = max(r, g, b) - min(r, g, b) + 4
        red, green, blue, total = (
            red + r * weight,
            green + g * weight,
            blue + b * weight,
            total + weight,
        )
    hue, _, strength = colorsys.rgb_to_hls(*(c / total / 255 for c in (red, green, blue)))
    least, most = _BAND_SATURATION
    shade = colorsys.hls_to_rgb(hue, _BAND_LIGHTNESS, min(max(strength, least), most))
    return "#" + "".join(f"{round(c * 255):02x}" for c in shade)


def tmdb_band(size: str, name: str) -> str:
    """The band's colour for a TMDB poster, fetched now if it is not stored; PLAIN_BAND when it
    cannot be had."""
    try:
        band: str = disk_cache.meta().get_or_fetch(
            f"band:tmdb:{name}", _STALE_S, _STALE_S, lambda: _band(tmdb_picture(size, name)[0])
        )
    except (SafeHTTPError, requests.RequestException, disk_cache.StillFetching, *_UNREADABLE):
        logger.info("No band colour for the poster %s", name)
        return PLAIN_BAND
    return band


def stored_poster(folder: Path, name: str) -> Path:
    """Where the Plex poster *name* is kept: its rating key and ``:w<width>`` or
    ``:original``. The hash keeps every name safe as a file's."""
    return folder / f"{hashlib.sha256(name.encode()).hexdigest()}.jpg"


def poster_folder(conn: sqlite3.Connection) -> Path | None:
    """The folder of the kept Plex posters, beside *conn*'s database; None for one in memory."""
    return next(
        (
            Path(path).parent / "poster_cache"
            for _seq, name, path in conn.execute("PRAGMA database_list")
            if name == "main" and path
        ),
        None,
    )


def library_band(conn: sqlite3.Connection, rating_key: str) -> str:
    """The band's colour for a library title's Plex poster, from whichever size of it is stored
    beside the database; PLAIN_BAND when none is, as Plex is not asked for one."""
    folder = poster_folder(conn)

    def made() -> str:
        for name in ("", ":w600", ":w480", ":w360", ":w300", ":w200", ":original"):
            path = stored_poster(folder or Path(), f"{rating_key}{name}")
            if folder and path.is_file():
                return _band(path.read_bytes())
        raise FileNotFoundError(rating_key)

    try:
        band: str = disk_cache.meta().get_or_fetch(
            f"band:plex:{rating_key}", _LIBRARY_BAND_FRESH_S, _LIBRARY_BAND_FRESH_S, made
        )
    except (disk_cache.StillFetching, *_UNREADABLE):
        return PLAIN_BAND
    return band


__all__ = [
    "IMAGE_MIMES",
    "PLAIN_BAND",
    "fetch_tmdb_image",
    "library_band",
    "poster_folder",
    "stored_poster",
    "tmdb_band",
    "tmdb_picture",
]
