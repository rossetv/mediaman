"""The releases the download engine finds that are taken as another copy of a title: those with
an audio language asked for, and those to take in place of a Dolby Vision file that cannot play
or be converted."""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import cache

from mediaman.domain.engine.api import Release
from mediaman.domain.tv.cast.tracks import LANGUAGES

COPIES_MAX = 12

_DOLBY_VISION_RE = re.compile(r"\b(?:DV|DoVi|Dolby[ ._-]?Vision)\b", re.IGNORECASE)


def audio_languages(release: Release) -> tuple[str, ...]:
    """The audio languages the release names, as mediaman's codes; without the engine's
    "unknown" and "multi", which name none."""
    return tuple(code for code in release.languages if code in LANGUAGES)


def engine_copies_with(releases: Iterable[Release], language: str) -> list[Release]:
    """The releases that name *language* among their audio and that the engine takes in place
    of the file there, in the engine's own order, best first; after them those it takes once there
    is room, and those only a person's pick takes."""
    found = [
        r
        for r in releases
        if language in audio_languages(r)
        and r.takeable(replace_existing=True, waits=True, picked=True)
    ]
    return _fitting_first(found)[:COPIES_MAX]


def _fitting_first(releases: Iterable[Release]) -> list[Release]:
    return sorted(releases, key=lambda r: not r.takeable(replace_existing=True))


@cache
def _heights() -> dict[str, int]:
    from mediaman.domain.engine.release import quality

    return {q.name: q.resolution for q in vars(quality).values() if isinstance(q, quality.Quality)}


def engine_in_place_of(
    releases: Iterable[Release], height: int | None, *, refuse_dolby_vision: bool
) -> list[Release]:
    """The releases to try in place of a file *height* lines high that cannot play, best
    first: those at that height in the engine's own order, then those at 1080p, and after them in
    the same way those there is no room for yet. One that has or
    names Dolby Vision is passed over where *refuse_dolby_vision*."""
    wanted = [None] if height is None else list(dict.fromkeys([height, 1080]))
    found: dict[int | None, list[Release]] = {h: [] for h in wanted}
    for release in releases:
        at = None if height is None else _heights().get(release.quality)
        if at not in found or not release.takeable(replace_existing=True, waits=True):
            continue
        if refuse_dolby_vision and (
            release.dolby_vision or _DOLBY_VISION_RE.search(f"{release.name} {release.quality}")
        ):
            continue
        found[at].append(release)
    return _fitting_first(r for h in wanted for r in found[h])
