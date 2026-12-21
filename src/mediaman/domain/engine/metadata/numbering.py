"""What a refresh writes for a series: its episodes, their scene and absolute numbers, disputes.

A series' numbering_source says whose numbers it keeps:

- ``tmdb``: TMDB's own order. ``tmdb_group:<id>``: the TMDB episode group an admin
  picked; the caller passes that group's order as the TMDB series. Both are
  cross-checked against TVmaze, regular seasons only (season 0 is not comparable).
- ``frozen``: the numbering copied at migration. No source renumbers a stored episode;
  a source episode is tied to a stored one by tvdb episode id, else by air date and
  title, and one that matches none is handed back, never added.

A disputed episode's item carries ``disputed: True``. refresh_episodes flags it for
review, and the wanted list skips a flagged episode, so nothing is grabbed for it until
a person accepts its numbering or a later refresh finds the sources agree.

XEM entries are numbered as TVDB numbers them (season_number, episode_number,
absolute_number) with the scene numbers in the scene fields. TVDB and TMDB numbers are
taken to be the same only where TVmaze, which follows TVDB, agrees with TMDB.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from mediaman.domain.engine.library.store import normalise_alias
from mediaman.domain.engine.metadata.types import Dispute, EpisodeInfo, SeriesInfo

_GROUP_SOURCE = re.compile(r"tmdb_group:[A-Za-z0-9]+")
# TMDB keeps the original network's local date, TVmaze a UTC time: a day apart is one airing.
_AIR_DATE_SLACK_DAYS = 1

Place = tuple[int, int]


@dataclass(frozen=True, slots=True)
class RefreshPlan:
    """episodes is what refresh_episodes takes; unmatched holds a frozen series' source
    episodes that no stored episode could be tied to."""

    episodes: tuple[dict[str, Any], ...]
    disputes: tuple[Dispute, ...]
    unmatched: tuple[EpisodeInfo, ...] = ()


def check_numbering_source(value: str) -> str:
    if value in ("tmdb", "frozen") or _GROUP_SOURCE.fullmatch(value):
        return value
    raise ValueError(f"unknown numbering source: {value!r}")


def plan_refresh(
    tmdb: SeriesInfo,
    numbering_source: str,
    *,
    series_type: str = "standard",
    tvmaze: SeriesInfo | None = None,
    xem: Sequence[EpisodeInfo] = (),
    absolute_group: SeriesInfo | None = None,
    stored: Iterable[sqlite3.Row | Mapping[str, Any]] = (),
) -> RefreshPlan:
    """Number *tmdb*'s episodes as *numbering_source* says.

    absolute_group is TMDB's absolute episode group, if the series has one; stored is
    the series' current episode rows, used only for a frozen series. Absolute numbers
    are given to anime only, from the most trusted source that has one: XEM, then
    TMDB's absolute group, then a running count when TVmaze agrees with the whole
    season structure. An episode with neither a tmdb nor a tvdb id cannot be matched
    on a later refresh and is left out.
    """
    check_numbering_source(numbering_source)
    if numbering_source == "frozen":
        return _plan_frozen(tmdb, stored)
    episodes = _episodes(tmdb)
    disputes = cross_check(episodes, tvmaze) if tvmaze is not None else []
    disputed = {(d.season_number, d.episode_number) for d in disputes}

    def trusted(place: Place) -> bool:
        return tvmaze is not None and place not in disputed

    scene = {_place(x): x for x in xem if x.season_number > 0}
    absolute: dict[Place, int] = {}
    if series_type == "anime":
        absolute = _absolute_numbers(
            episodes, scene, absolute_group, trusted, running=tvmaze is not None and not disputes
        )
    items = []
    for ep in episodes:
        if ep.tmdb_episode_id is None and ep.tvdb_episode_id is None:
            continue
        place = _place(ep)
        item: dict[str, Any] = {
            "season_number": ep.season_number,
            "episode_number": ep.episode_number,
            "tmdb_episode_id": ep.tmdb_episode_id,
            "tvdb_episode_id": ep.tvdb_episode_id,
            "title": ep.title,
            "air_date_utc": ep.air_date_utc,
            "absolute_number": absolute.get(place),
            "disputed": place in disputed,
        }
        mapped = scene.get(place)
        if mapped is not None and trusted(place):
            item |= {
                "scene_season": mapped.scene_season,
                "scene_episode": mapped.scene_episode,
                "scene_absolute": mapped.scene_absolute,
            }
        items.append(item)
    return RefreshPlan(episodes=tuple(items), disputes=tuple(disputes))


def cross_check(episodes: Sequence[EpisodeInfo], tvmaze: SeriesInfo) -> list[Dispute]:
    """Where TVmaze numbers a regular season differently from *episodes* (TMDB's).

    An episode is disputed when the other source has nothing at its number, or both
    give an air date and the dates are more than a day apart.
    """
    ours = {_place(e): e for e in episodes if e.season_number > 0}
    theirs = {_place(e): e for e in _episodes(tvmaze) if e.season_number > 0}
    disputes = []
    for place, ep in sorted(ours.items()):
        other = theirs.get(place)
        if other is None:
            disputes.append(
                Dispute(*place, reason="TVmaze has no episode at this number", tmdb=_describe(ep))
            )
        elif _days_apart(ep.air_date_utc, other.air_date_utc) > _AIR_DATE_SLACK_DAYS:
            disputes.append(
                Dispute(
                    *place,
                    reason="the sources give different air dates",
                    tmdb=_describe(ep),
                    tvmaze=_describe(other),
                )
            )
    for place in sorted(theirs.keys() - ours.keys()):
        disputes.append(
            Dispute(
                *place, reason="TMDB has no episode at this number", tvmaze=_describe(theirs[place])
            )
        )
    return disputes


def _absolute_numbers(
    episodes: Sequence[EpisodeInfo],
    scene: Mapping[Place, EpisodeInfo],
    absolute_group: SeriesInfo | None,
    trusted: Callable[[Place], bool],
    *,
    running: bool,
) -> dict[Place, int]:
    regular = [e for e in episodes if e.season_number > 0]
    specials = {e.tmdb_episode_id for e in episodes if e.season_number == 0}
    in_group: dict[int, int] = {}
    if absolute_group is not None:
        position = 0
        for entry in _episodes(absolute_group, keep_order=True):
            if entry.tmdb_episode_id is None or entry.tmdb_episode_id in specials:
                continue
            position += 1
            in_group[entry.tmdb_episode_id] = position
    count = _running_count(regular) if running else {}
    numbers: dict[Place, int] = {}
    for ep in regular:
        place = _place(ep)
        mapped = scene.get(place)
        candidates = (
            mapped.absolute_number if mapped is not None and trusted(place) else None,
            in_group.get(ep.tmdb_episode_id) if ep.tmdb_episode_id is not None else None,
            ep.absolute_number,
            count.get(place),
        )
        found = next((n for n in candidates if n is not None), None)
        if found is not None:
            numbers[place] = found
    return numbers


def _running_count(regular: Sequence[EpisodeInfo]) -> dict[Place, int]:
    """Episodes counted across the regular seasons, or nothing if a season has a gap."""
    seasons: dict[int, list[int]] = {}
    for ep in regular:
        seasons.setdefault(ep.season_number, []).append(ep.episode_number)
    if any(sorted(n) != list(range(1, len(n) + 1)) for n in seasons.values()):
        return {}
    ordered = sorted(_place(e) for e in regular)
    return {place: n for n, place in enumerate(ordered, start=1)}


def _plan_frozen(
    tmdb: SeriesInfo, stored: Iterable[sqlite3.Row | Mapping[str, Any]]
) -> RefreshPlan:
    rows = list(stored)
    by_tvdb: dict[int, list[Any]] = {}
    by_key: dict[tuple[str, str], list[Any]] = {}
    for row in rows:
        if row["tvdb_episode_id"] is not None:
            by_tvdb.setdefault(row["tvdb_episode_id"], []).append(row)
        key = _key(row["title"], row["air_date_utc"])
        if key is not None:
            by_key.setdefault(key, []).append(row)
    used: set[int] = set()
    items: list[dict[str, Any]] = []
    episodes = _episodes(tmdb)
    left: list[EpisodeInfo] = []
    for ep in episodes:
        found = by_tvdb.get(ep.tvdb_episode_id, []) if ep.tvdb_episode_id is not None else []
        if not found:
            left.append(ep)
        elif not all(r["id"] in used for r in found):
            # Another part of an episode the stored numbering keeps as one adds nothing.
            items += _frozen_items(ep, [r for r in found if r["id"] not in used], used)
    unmatched: list[EpisodeInfo] = []
    for ep in left:
        key = _key(ep.title, ep.air_date_utc)
        candidates = [r for r in by_key.get(key, []) if r["id"] not in used] if key else []
        if len(candidates) == 1:
            items += _frozen_items(ep, candidates, used)
        else:
            unmatched.append(ep)
    return RefreshPlan(episodes=tuple(items), disputes=(), unmatched=tuple(unmatched))


def _frozen_items(ep: EpisodeInfo, rows: Sequence[Any], used: set[int]) -> list[dict[str, Any]]:
    """Items that keep each stored row's own number and ids, so the store pairs them."""
    items = []
    for row in rows:
        used.add(row["id"])
        item: dict[str, Any] = {
            "season_number": row["season_number"],
            "episode_number": row["episode_number"],
            "tmdb_episode_id": row["tmdb_episode_id"],
            "tvdb_episode_id": row["tvdb_episode_id"],
        }
        if item["tmdb_episode_id"] is None and item["tvdb_episode_id"] is None:
            continue
        # A source episode the stored numbering splits in two gives neither part its title.
        if len(rows) == 1:
            item |= {"title": ep.title, "air_date_utc": ep.air_date_utc}
        items.append(item)
    return items


def _episodes(series: SeriesInfo, *, keep_order: bool = False) -> list[EpisodeInfo]:
    seasons = sorted(series.seasons, key=lambda s: s.season_number)
    episodes = [e for s in seasons for e in s.episodes]
    return episodes if keep_order else sorted(episodes, key=_place)


def _place(ep: EpisodeInfo) -> Place:
    return ep.season_number, ep.episode_number


def _key(title: str | None, air_date: str | None) -> tuple[str, str] | None:
    name = normalise_alias(title or "")
    day = (air_date or "")[:10]
    return (name, day) if name and day else None


def _days_apart(a: str | None, b: str | None) -> int:
    """Days between two ISO dates; 0 when either is missing or unreadable."""
    try:
        first, second = date.fromisoformat((a or "")[:10]), date.fromisoformat((b or "")[:10])
    except ValueError:
        return 0
    return abs((first - second).days)


def _describe(ep: EpisodeInfo) -> str:
    number = f"S{ep.season_number:02d}E{ep.episode_number:02d}"
    return " ".join(p for p in (number, ep.air_date_utc and ep.air_date_utc[:10], ep.title) if p)
