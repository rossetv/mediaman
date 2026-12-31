"""Read-only Plex metadata for the Watch pages and player.

Every call is a GET with the token in the ``X-Plex-Token`` header. Nothing here
writes to Plex (no timeline, scrobble or rating calls). Failures surface as the
three domain errors below, whose messages never carry a URL or a token.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from typing import Any, Literal
from urllib.parse import parse_qs, urlencode
from xml.etree.ElementTree import Element, ParseError

import defusedxml.ElementTree as ET
import requests

from mediaman.domain.library.metadata import plex_files
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError, no_answer
from mediaman.shared.format import log_snippet
from mediaman.shared.time import iso_date

logger = logging.getLogger(__name__)

ItemType = Literal["movie", "episode", "show", "season"]
_ITEM_TYPES = frozenset({"movie", "episode", "show", "season"})

PREVIEW_INTERVAL_S = 5

_XML_MAX_BYTES = 4 * 1024 * 1024
_IMAGE_MAX_BYTES = 8 * 1024 * 1024
_PREVIEW_MAX_BYTES = 256 * 1024
# A day of frames, so a nonsense duration cannot ask for more.
_PREVIEW_MAX_COUNT = 17280
_JPEG_MAGIC = b"\xff\xd8\xff"
_TIMEOUT: tuple[float, float] = (5.0, 15.0)
_IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"})
_RATING_KEY_RE = re.compile(r"[0-9]{1,18}")
# Plex image paths are plain: no query, fragment, percent-escapes or dot segments.
_IMAGE_PATH_RE = re.compile(r"/library/[A-Za-z0-9_\-/]+")
_PHOTO_TRANSCODE = "/photo/:/transcode"
_PHOTO_SIZE_RE = re.compile(r"[0-9]{1,4}")

_MAX_MARKERS = 20
_MAX_CHAPTERS = 200
_CHAPTER_TITLE_MAX = 120
_MARKER_KINDS: dict[str, Literal["intro", "credits"]] = {
    "intro": "intro",
    "credit": "credits",
    "credits": "credits",
}
_HDR_TRANSFERS = frozenset({"smpte2084", "arib-std-b67"})
_LANGUAGE_RE = re.compile(r"[a-z]{2,3}")
_SUBTITLE_KEY_MAX = 512
_SUBTITLE_TEXT_MAX = 200
_SUBTITLES_FOUND_MAX = 40


class PlexError(Exception):
    """Base class for the errors raised by this module."""


class PlexNotConfigured(PlexError):
    """No Plex URL or token is set."""


class PlexUnavailable(PlexError):
    """Plex cannot be reached, answered 5xx, or sent something unreadable."""


class PlexUnreachable(PlexUnavailable):
    """Plex did not answer at all: the connection was refused or timed out, or no answer came
    in time."""


class PlexItemNotFound(PlexError):
    """Plex has no such item (or it is not a kind Watch can show)."""


@dataclass(frozen=True)
class PlexMedia:
    """The version Watch plays: the first whose file is there."""

    width: int | None = None
    height: int | None = None
    resolution: str = ""  # Plex's own class: "4k", "1080", "sd", ...
    bitrate_kbps: int | None = None
    plain_h264: bool = False  # 8-bit SDR progressive H.264, which every browser plays
    part_id: str | None = None  # never send it to a browser
    part_size: str = ""
    has_previews: bool = False
    part_duration_ms: int | None = None
    #: Of the first video track, as Plex names them: "h264", "hevc", ...
    video_codec: str = ""
    bit_depth: int | None = None
    #: An HDR10 or HLG transfer.
    hdr: bool = False
    #: Dolby Vision's profile, where the video has it.
    dovi_profile: int | None = None
    #: The video's level as Plex gives it; of H.264, ten times the level: 41 for 4.1.
    video_level: int | None = None


@dataclass(frozen=True)
class PlexMarker:
    kind: Literal["intro", "credits"]
    start_s: float
    end_s: float
    final: bool


@dataclass(frozen=True)
class PlexChapter:
    title: str
    start_s: float
    end_s: float
    has_thumb: bool = False  # the image path stays in PlexItem.chapter_thumbs, off the wire


@dataclass(frozen=True)
class PlexItem:
    type: ItemType
    rating_key: str
    title: str
    summary: str
    year: int | None
    duration_s: int
    library_section_id: str
    thumb: str | None  # Plex-relative path; never send it to a browser
    index: int | None = None
    parent_index: int | None = None
    parent_rating_key: str | None = None
    grandparent_rating_key: str | None = None
    grandparent_title: str | None = None
    media: PlexMedia | None = None
    markers: tuple[PlexMarker, ...] = ()
    chapters: tuple[PlexChapter, ...] = ()
    # Plex-relative image path of each chapter, "" for none; never send it to a browser
    chapter_thumbs: tuple[str, ...] = ()

    @property
    def preview_count(self) -> int:
        """How many preview frames, one every ``PREVIEW_INTERVAL_S``, the player can ask for."""
        if self.media is None or self.media.part_id is None or not self.media.has_previews:
            return 0
        duration_ms = self.duration_s * 1000
        if self.media.part_duration_ms:
            duration_ms = min(duration_ms, self.media.part_duration_ms)
        if duration_ms <= 0:
            return 0
        # Plex often has no frame in the last moments of a file, so only whole intervals count.
        return min(max(duration_ms // (PREVIEW_INTERVAL_S * 1000), 1), _PREVIEW_MAX_COUNT)


@dataclass(frozen=True)
class SubtitleFound:
    """A subtitle Plex's on-demand search found, which a PUT of its *key* adds to the item."""

    key: str
    file: str
    provider: str
    score: float
    hearing_impaired: bool
    forced: bool


@dataclass(frozen=True)
class PlexSeason:
    rating_key: str
    index: int
    title: str
    summary: str = ""
    episode_count: int | None = None


@dataclass(frozen=True)
class PlexShow:
    rating_key: str
    title: str
    summary: str
    year_first: int | None
    year_last: int | None
    genre: str | None
    library_section_id: str
    thumb: str | None
    seasons: list[PlexSeason]
    # The last season's episodes, read for the year it last aired; None without a season.
    last_episodes: list[PlexEpisode] | None = None
    # Its season 0, which is in no order with *seasons*.
    specials: PlexSeason | None = None

    @property
    def every_season(self) -> list[PlexSeason]:
        """The seasons in order, then the specials."""
        return [*self.seasons, *([self.specials] if self.specials else [])]


@dataclass(frozen=True)
class PlexEpisode:
    rating_key: str
    index: int
    title: str
    duration_s: int
    thumb: str | None
    season_index: int | None = None
    summary: str = ""
    aired: str | None = None  # ISO date


def is_in_libraries(item: PlexItem | PlexShow, allowed_section_ids: Collection[str | int]) -> bool:
    """True when *item* sits in one of the libraries mediaman scans."""
    allowed = {str(s) for s in allowed_section_ids}
    return bool(item.library_section_id) and item.library_section_id in allowed


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


def _score(value: str | None) -> float:
    try:
        return float(value or 0)
    except ValueError:
        return 0.0


def _seconds(ms: str | None) -> int:
    return round((_int(ms) or 0) / 1000)


def sized_image_path(thumb_path: str, width: int) -> str:
    """The path of Plex's copy of *thumb_path* fitted to *width* and half as tall again: a 2:3
    poster fills it, a 16:9 still keeps the width, and a smaller original is not enlarged.
    ``PlexWatch.fetch_image`` fetches it."""
    return _sized_path(str(width), str(width * 3 // 2), thumb_path)


def _sized_path(width: str, height: str, url: str) -> str:
    query = urlencode({"width": width, "height": height, "upscale": 0, "url": url})
    return f"{_PHOTO_TRANSCODE}?{query}"


def _image_paths(path: str) -> tuple[str, str | None]:
    """(original, sized) for an image path: a plain library path has no sized one. Raises
    PlexItemNotFound for anything else, so no caller text reaches Plex but a library path."""
    original, sized = path, None
    if path.startswith(f"{_PHOTO_TRANSCODE}?"):
        asked = parse_qs(path.removeprefix(f"{_PHOTO_TRANSCODE}?"), keep_blank_values=True)
        if asked.keys() != {"width", "height", "upscale", "url"} or any(
            len(v) != 1 for v in asked.values()
        ):
            raise PlexItemNotFound("Image not found in Plex")
        width, height, original = asked["width"][0], asked["height"][0], asked["url"][0]
        if not (
            _PHOTO_SIZE_RE.fullmatch(width)
            and _PHOTO_SIZE_RE.fullmatch(height)
            and asked["upscale"] == ["0"]
        ):
            raise PlexItemNotFound("Image not found in Plex")
        sized = _sized_path(width, height, original)
    if not _IMAGE_PATH_RE.fullmatch(original) or "//" in original:
        raise PlexItemNotFound("Image not found in Plex")
    return original, sized


def _check_key(rating_key: str) -> str:
    key = str(rating_key)
    if not _RATING_KEY_RE.fullmatch(key):
        raise PlexItemNotFound("Item not found in Plex")
    return key


def _plain_h264(video: Element) -> bool:
    return (
        (video.get("codec") or "").lower() == "h264"
        and video.get("bitDepth") == "8"
        and video.get("chromaSubsampling", "4:2:0") == "4:2:0"
        and video.get("scanType", "progressive") == "progressive"
        and (video.get("colorTrc") or "").lower() not in _HDR_TRANSFERS
        and video.get("DOVIPresent", "0") != "1"
    )


def _media(node: Element) -> PlexMedia | None:
    found = plex_files.there(node)
    if found is None:
        return None
    media = found[1]
    part = media.find("Part")
    part_id = part.get("id", "") if part is not None else ""
    videos = [s for s in media.findall("Part/Stream") if s.get("streamType") == "1"]
    return PlexMedia(
        width=_int(media.get("width")),
        height=_int(media.get("height")),
        resolution=(media.get("videoResolution") or "").lower(),
        bitrate_kbps=_int(media.get("bitrate")),
        plain_h264=bool(videos) and all(_plain_h264(v) for v in videos),
        part_id=part_id if _RATING_KEY_RE.fullmatch(part_id) else None,
        part_size=(part.get("size") or "") if part is not None else "",
        has_previews=part is not None and "sd" in (part.get("indexes") or "").split(","),
        part_duration_ms=_int(part.get("duration")) if part is not None else None,
        **_video_traits(videos[0] if videos else None),
    )


def _video_traits(video: Element | None) -> dict[str, Any]:
    if video is None:
        return {}
    return {
        "video_codec": (video.get("codec") or "").lower(),
        "bit_depth": _int(video.get("bitDepth")),
        "hdr": (video.get("colorTrc") or "").lower() in _HDR_TRANSFERS,
        "dovi_profile": _int(video.get("DOVIProfile")) if video.get("DOVIPresent") == "1" else None,
        "video_level": _int(video.get("level")),
    }


def _span(node: Element, duration_s: int) -> tuple[float, float] | None:
    """(start, end) in seconds inside the item, or None for one that cannot be drawn."""
    start, end = _int(node.get("startTimeOffset")), _int(node.get("endTimeOffset"))
    if start is None or end is None:
        return None
    start, end = max(start, 0), min(end, duration_s * 1000)
    return (start / 1000, end / 1000) if start < end else None


def _markers(node: Element, duration_s: int) -> tuple[PlexMarker, ...]:
    found = []
    for marker in node.findall("Marker"):
        kind = _MARKER_KINDS.get(marker.get("type", ""))
        span = _span(marker, duration_s)
        if kind is not None and span is not None:
            found.append(PlexMarker(kind, *span, final=marker.get("final") == "1"))
    return tuple(sorted(found, key=lambda m: (m.start_s, m.end_s))[:_MAX_MARKERS])


def _chapters(node: Element, duration_s: int) -> tuple[tuple[PlexChapter, ...], tuple[str, ...]]:
    """The chapters in order, and beside them the image path of each ("" when it has none)."""
    found = []
    for number, chapter in enumerate(node.findall("Chapter"), 1):
        span = _span(chapter, duration_s)
        if span is not None:
            title = " ".join((chapter.get("tag") or "").split())[:_CHAPTER_TITLE_MAX]
            thumb = chapter.get("thumb") or ""
            if not _IMAGE_PATH_RE.fullmatch(thumb):
                thumb = ""
            found.append((span, title or f"Chapter {number}", thumb))
    found.sort(key=lambda c: c[0])
    found = found[:_MAX_CHAPTERS]
    chapters = tuple(PlexChapter(title, *span, has_thumb=bool(t)) for span, title, t in found)
    return chapters, tuple(t for _, _, t in found)


def _episodes(container: Element, nodes: list[Element]) -> list[PlexEpisode]:
    episodes = [_episode(n, container) for n in nodes if n.get("type") == "episode"]
    return sorted(episodes, key=lambda e: e.index)


def _episode(node: Element, container: Element) -> PlexEpisode:
    return PlexEpisode(
        rating_key=node.get("ratingKey", ""),
        index=_int(node.get("index")) or 0,
        title=node.get("title", ""),
        duration_s=_seconds(node.get("duration")),
        thumb=node.get("thumb"),
        season_index=_int(node.get("parentIndex", container.get("parentIndex"))),
        summary=node.get("summary", "").strip(),
        aired=iso_date(node.get("originallyAvailableAt")),
    )


#: How many episodes are asked for at once, and the most of one season.
SEASON_BATCH = 40
SEASON_MOST = 280


class PlexWatch:
    """Read-only Plex reader. Raises PlexNotConfigured when *url* or *token* is empty.

    *http* is injectable for tests; by default a SafeHTTPClient applies the SSRF
    guard (optionally narrowed by *allowed_hosts*), a body cap and a timeout.
    """

    def __init__(
        self,
        url: str | None,
        token: str | None,
        *,
        allowed_hosts: frozenset[str] | None = None,
        http: SafeHTTPClient | None = None,
    ) -> None:
        if not url or not token:
            raise PlexNotConfigured("Plex is not set up")
        self._base = url.rstrip("/")
        self._token = token
        self._http = http or SafeHTTPClient(
            default_timeout=_TIMEOUT,
            default_max_bytes=_XML_MAX_BYTES,
            allowed_hosts=allowed_hosts,
        )
        # The rating key and metadata node ``get_item`` read last.
        self._node_read: tuple[str, Element] | None = None

    def _get(
        self,
        path: str,
        *,
        max_bytes: int = _XML_MAX_BYTES,
        expected_content_type: str | None = None,
    ) -> requests.Response:
        try:
            return self._http.get(
                f"{self._base}{path}",
                headers={"X-Plex-Token": self._token},
                max_bytes=max_bytes,
                retry=False,
                expected_content_type=expected_content_type,
            )
        except SafeHTTPError as exc:
            if exc.status_code == 404:
                raise PlexItemNotFound("Item not found in Plex") from None
            logger.warning(
                "plex_watch.request_failed status=%s reason=%s",
                exc.status_code,
                log_snippet(exc.body_snippet.replace(self._token, "***"), 120),
            )
            if no_answer(exc):
                raise PlexUnreachable("Plex could not be reached") from None
            raise PlexUnavailable("Plex could not be reached") from None
        except requests.RequestException as exc:
            logger.warning("plex_watch.request_failed error=%s", type(exc).__name__)
            if no_answer(exc):
                raise PlexUnreachable("Plex could not be reached") from None
            raise PlexUnavailable("Plex could not be reached") from None

    def _xml(self, path: str) -> Element:
        resp = self._get(path)
        try:
            root: Element = ET.fromstring(resp.content)
            return root
        except (ParseError, ValueError, LookupError):
            raise PlexUnavailable("Plex sent an unreadable response") from None
        finally:
            resp.close()

    def ping(self) -> None:
        """Raise PlexUnavailable unless the server answers its identity request."""
        self._get("/identity", max_bytes=_XML_MAX_BYTES).close()

    def _metadata(self, rating_key: str, query: str = "") -> tuple[Element, Element]:
        """Return (container, item node) for one rating key."""
        container = self._xml(f"/library/metadata/{_check_key(rating_key)}{query}")
        node = next((n for n in container if n.tag in ("Video", "Directory")), None)
        if node is None or node.get("type") not in _ITEM_TYPES:
            raise PlexItemNotFound("Item not found in Plex")
        return container, node

    def item_node(self, rating_key: str) -> Element:
        """The item's metadata node: the one ``get_item`` read last, else read now."""
        if self._node_read is not None and self._node_read[0] == rating_key:
            return self._node_read[1]
        return self._metadata(rating_key)[1]

    def _children(self, rating_key: str) -> tuple[Element, list[Element]]:
        container = self._xml(f"/library/metadata/{_check_key(rating_key)}/children")
        return container, [n for n in container if n.tag in ("Video", "Directory")]

    def get_item(self, rating_key: str, *, marks: bool = False) -> PlexItem:
        """One item; with *marks*, also the intro and credits markers and chapters Plex has for it."""
        query = "?includeMarkers=1&includeChapters=1" if marks else ""
        container, node = self._metadata(rating_key, query)
        if len(node.findall("Media")) > 1:
            checked = f"{query}&checkFiles=1" if query else "?checkFiles=1"
            container, node = self._metadata(rating_key, checked)
        self._node_read = (rating_key, node)
        chapters, chapter_thumbs = (
            _chapters(node, _seconds(node.get("duration"))) if marks else ((), ())
        )
        item_type: ItemType = node.get("type")  # type: ignore[assignment]  # checked in _metadata
        is_episode = item_type == "episode"
        duration_s = _seconds(node.get("duration"))
        return PlexItem(
            type=item_type,
            rating_key=node.get("ratingKey", str(rating_key)),
            title=node.get("title", ""),
            summary=node.get("summary", ""),
            year=_int(node.get("year")),
            duration_s=duration_s,
            library_section_id=node.get("librarySectionID", container.get("librarySectionID", "")),
            thumb=node.get("thumb"),
            index=_int(node.get("index")) if item_type in ("episode", "season") else None,
            parent_index=_int(node.get("parentIndex")) if is_episode else None,
            parent_rating_key=node.get("parentRatingKey") if is_episode else None,
            grandparent_rating_key=node.get("grandparentRatingKey") if is_episode else None,
            grandparent_title=node.get("grandparentTitle") if is_episode else None,
            media=_media(node),
            markers=_markers(node, duration_s) if marks else (),
            chapters=chapters,
            chapter_thumbs=chapter_thumbs,
        )

    def _seasons(self, show_key: str) -> list[PlexSeason]:
        """The show's seasons in order, specials (index 0) excluded."""
        return [s for s in self._with_specials(show_key) if s.index]

    def _with_specials(self, show_key: str) -> list[PlexSeason]:
        _, nodes = self._children(show_key)
        seasons = []
        for n in nodes:
            index = _int(n.get("index"))
            if n.get("type") == "season" and index is not None:
                seasons.append(
                    PlexSeason(
                        rating_key=n.get("ratingKey", ""),
                        index=index,
                        title=n.get("title", ""),
                        summary=n.get("summary", "").strip(),
                        episode_count=_int(n.get("leafCount")),
                    )
                )
        return sorted(seasons, key=lambda s: s.index)

    def get_show(
        self, show_key: str, *, answered: Callable[[], None] | None = None, last: bool = True
    ) -> PlexShow:
        """The show and its seasons. *answered* is called once Plex has given the show itself, to
        begin what may be read beside the rest. Without *last* the last season is not read, which
        ``with_last_season`` does."""
        container, node = self._metadata(show_key)
        if node.get("type") != "show":
            raise PlexItemNotFound("Item not found in Plex")
        if answered is not None:
            answered()
        listed = self._with_specials(show_key)
        seasons = [s for s in listed if s.index]
        genre = node.find("Genre")
        show = PlexShow(
            rating_key=node.get("ratingKey", str(show_key)),
            title=node.get("title", ""),
            summary=node.get("summary", ""),
            year_first=_int(node.get("year")),
            year_last=None,
            genre=genre.get("tag") if genre is not None else None,
            library_section_id=node.get("librarySectionID", container.get("librarySectionID", "")),
            thumb=node.get("thumb"),
            seasons=seasons,
            specials=next((s for s in listed if not s.index), None),
        )
        return self.with_last_season(show) if last else show

    def with_last_season(self, show: PlexShow) -> PlexShow:
        """*show* with its last season's episodes, as ``get_season_episodes``, and the year that
        season last aired."""
        if not show.seasons:
            return show
        container, nodes = self._children(show.seasons[-1].rating_key)
        years = [
            y for n in nodes if (y := _int((n.get("originallyAvailableAt") or "")[:4])) is not None
        ]
        year = max(years, default=None)
        if year is not None and show.year_first is not None:
            year = max(year, show.year_first)
        return replace(show, year_last=year, last_episodes=_episodes(container, nodes))

    def get_season_episodes(self, season_key: str) -> list[PlexEpisode]:
        return _episodes(*self._children(season_key))

    def next_episode(
        self, episode_rating_key: str, current: PlexItem | None = None
    ) -> PlexEpisode | None:
        """The episode after this one, crossing into the next season; None after the last.
        *current*: the episode as already read, so that it is not read again."""
        if current is None or current.rating_key != episode_rating_key:
            current = self.get_item(episode_rating_key)
        if (
            current.type != "episode"
            or not current.parent_rating_key
            or not current.grandparent_rating_key
        ):
            raise PlexItemNotFound("Item not found in Plex")
        if current.parent_index == 0:
            # Specials sit outside the show's regular run, so nothing follows them.
            return None
        for ep in self.get_season_episodes(current.parent_rating_key):
            if ep.index > (current.index or 0):
                return ep
        for season in self._seasons(current.grandparent_rating_key):
            if season.index > (current.parent_index or 0):
                following = self.get_season_episodes(season.rating_key)
                if following:
                    return following[0]
        return None

    def previous_episode(
        self, episode_rating_key: str, current: PlexItem | None = None
    ) -> PlexEpisode | None:
        """The episode before this one, crossing back a season; None before the first.
        *current*: the episode as already read, so that it is not read again."""
        if current is None or current.rating_key != episode_rating_key:
            current = self.get_item(episode_rating_key)
        if (
            current.type != "episode"
            or not current.parent_rating_key
            or not current.grandparent_rating_key
        ):
            raise PlexItemNotFound("Item not found in Plex")
        if current.parent_index == 0:
            # Specials sit outside the show's regular run, so nothing comes before them.
            return None
        for ep in reversed(self.get_season_episodes(current.parent_rating_key)):
            if ep.index < (current.index or 0):
                return ep
        for season in reversed(self._seasons(current.grandparent_rating_key)):
            if season.index < (current.parent_index or 0):
                earlier = self.get_season_episodes(season.rating_key)
                if earlier:
                    return earlier[-1]
        return None

    def episode_parts(self, season_key: str) -> dict[str, str]:
        """The file (part id) in Plex of each episode of the season, by the episode's key."""
        _, nodes = self._children(_check_key(season_key))
        out = {}
        for node in self._saying_which_files_are_there(nodes):
            found = plex_files.there(node)
            part = found[1].find("Part") if found else None
            part_id = part.get("id", "") if part is not None else ""
            if node.get("ratingKey") and _RATING_KEY_RE.fullmatch(part_id):
                out[node.get("ratingKey", "")] = part_id
        return out

    def _saying_which_files_are_there(self, nodes: list[Element]) -> list[Element]:
        """*nodes*, with each of several versions read again so that Plex says which are there."""
        several = [
            key
            for n in nodes
            if len(n.findall("Media")) > 1
            and _RATING_KEY_RE.fullmatch(key := n.get("ratingKey", ""))
        ]
        checked: dict[str, Element] = {}
        for at in range(0, len(several), SEASON_BATCH):
            keys = ",".join(several[at : at + SEASON_BATCH])
            container = self._xml(f"/library/metadata/{keys}?checkFiles=1")
            checked |= {n.get("ratingKey", ""): n for n in container}
        return [checked.get(n.get("ratingKey", ""), n) for n in nodes]

    def season_nodes(self, season_key: str) -> tuple[list[Element], int]:
        """The metadata node of each episode of the season, with its tracks, and how many it has.
        They are read ``SEASON_BATCH`` to a request, and no more than ``SEASON_MOST`` of them."""
        _, listed = self._children(season_key)
        keys = [k for n in listed if _RATING_KEY_RE.fullmatch(k := n.get("ratingKey", ""))]
        nodes: list[Element] = []
        for at in range(0, min(len(keys), SEASON_MOST), SEASON_BATCH):
            batch = keys[at : min(at + SEASON_BATCH, SEASON_MOST)]
            container = self._xml(f"/library/metadata/{','.join(batch)}")
            nodes += [n for n in container if n.get("type") == "episode"]
        return self._saying_which_files_are_there(nodes), len(keys)

    def search_subtitles(self, rating_key: str, language: str) -> list[SubtitleFound]:
        """The subtitles in *language* (ISO 639-1) Plex finds for the item, best first."""
        if not _LANGUAGE_RE.fullmatch(language):
            return []
        container = self._xml(
            f"/library/metadata/{_check_key(rating_key)}/subtitles?language={language}"
        )
        found = [
            SubtitleFound(
                key=key,
                file=(n.get("title") or n.get("displayTitle") or "")[:_SUBTITLE_TEXT_MAX],
                provider=(n.get("providerTitle") or "")[:_SUBTITLE_TEXT_MAX],
                score=_score(n.get("score")),
                hearing_impaired=n.get("hearingImpaired") in ("1", "true"),
                forced=n.get("forced") in ("1", "true"),
            )
            for n in container.iter("Stream")
            if 0 < len(key := n.get("key") or "") <= _SUBTITLE_KEY_MAX
        ]
        found.sort(key=lambda f: -f.score)
        return found[:_SUBTITLES_FOUND_MAX]

    def fetch_image(self, thumb_path: str) -> tuple[bytes, str]:
        """Fetch a Plex-relative image (``/library/...``), or the sized copy a path from
        ``sized_image_path`` names; returns (bytes, content_type).

        A sized copy Plex's transcoder cannot give, an error or an original over the body cap,
        is fetched as the original instead, unless Plex did not answer at all or in time.
        """
        original, sized = _image_paths(thumb_path)
        if sized is not None:
            try:
                return self._image(sized)
            except PlexUnreachable:
                raise
            except PlexError:
                pass
        return self._image(original)

    def _image(self, path: str) -> tuple[bytes, str]:
        resp = self._get(path, max_bytes=_IMAGE_MAX_BYTES)
        try:
            content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            return resp.content, content_type if content_type in _IMAGE_TYPES else "image/jpeg"
        finally:
            resp.close()

    def fetch_preview(self, part_id: str, offset_ms: int) -> bytes:
        """The JPEG preview frame Plex already has for this moment of a file."""
        resp = self._get(
            f"/library/parts/{_check_key(part_id)}/indexes/sd/{int(offset_ms)}",
            max_bytes=_PREVIEW_MAX_BYTES,
            expected_content_type="image/jpeg",
        )
        try:
            if not resp.content.startswith(_JPEG_MAGIC):
                raise PlexUnavailable("Plex sent a preview that is not a JPEG")
            return resp.content
        finally:
            resp.close()
