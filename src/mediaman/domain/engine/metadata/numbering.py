"""What a refresh writes for a series: its episodes, their scene and absolute numbers, disputes.

A series' numbering_source says whose numbers it keeps:

- ``tmdb``: TMDB's own order. ``tmdb_group:<id>``: the TMDB episode group an admin
  picked, passed in as the TMDB client reads it; each of its groups is a season, in
  the group's order, and a group of specials only is season 0. Both are cross-checked
  against TVmaze, regular seasons only (season 0 is not comparable).
- ``frozen``: the numbering copied at migration. No source renumbers a stored episode;
  a source episode is tied to a stored one by tvdb episode id, else tmdb episode id,
  else title and an air date within a day, when that fits one stored episode and no
  other source episode. One that matches none is added only when it plainly follows
  the stored episodes (see _follows); any other is handed back, never added. A regular
  one is added flagged unless TVmaze has an episode at its number that aired within a
  day of it, and each refresh that consults TVmaze checks it so again, at its stored
  number. An episode kept from migration has no verdict to check: its number is the
  migrated one, trusted over every source.

Two sources dispute an episode when one has nothing at its number, when their air
dates are more than a day apart, or when its title is one the other source gives a
different episode (two episodes swapped on one day). An item's ``disputed`` is True
for a disputed episode, False for one TVmaze agrees with, and None when TVmaze was not
consulted or does not list the series; ``dispute`` then says why, with what each
source has. refresh_episodes flags a disputed episode for review, and the wanted list
skips a flagged episode, so nothing is grabbed for it until a person accepts its
numbering or a later refresh finds the sources agree. A refresh that could not cross-check
leaves every flag as it is.

XEM entries are numbered as TVDB numbers them (season_number, episode_number,
absolute_number) with the scene numbers in the scene fields. TVDB and TMDB numbers are
taken to be the same only where TVmaze, which follows TVDB, agrees with TMDB.

TMDB gives an episode a calendar date only. Where TVmaze agrees with TMDB on an episode
(and is not in dispute), its air time in UTC stands in for TMDB's bare date, and its
runtime for an episode TMDB gives none.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from mediaman.domain.engine.library.store import NOT_PLACED, normalise_alias
from mediaman.domain.engine.metadata.anime_lists import AnimeEntry
from mediaman.domain.engine.metadata.nights import nights_aired
from mediaman.domain.engine.metadata.tmdb import EpisodeGroup
from mediaman.domain.engine.metadata.types import Dispute, EpisodeInfo, SeasonInfo, SeriesInfo

_GROUP_SOURCE = re.compile(r"tmdb_group:[A-Za-z0-9]+")
# TMDB keeps the original network's local date, TVmaze a UTC time: a day apart is one airing.
_AIR_DATE_SLACK_DAYS = 1
# A season numbered this or later is a year.
_FIRST_YEAR = 1900
# How many of the nights stored last show how a source numbers a show stored by the year.
_LATEST = 10
# A title that says nothing about which episode it is, compared after normalise_alias.
_PLACEHOLDER_TITLE = re.compile(r"(episode|ep|chapter)?\d*|tba|tbd|untitled")

Place = tuple[int, int]


@dataclass(frozen=True, slots=True)
class RefreshPlan:
    """episodes is what refresh_episodes takes. unmatched holds the source episodes left
    out: a frozen series' ones that could be neither tied to a stored episode nor added,
    the regular episodes an admin-picked group does not place, and the specials it leaves
    out at a number it gives another special. The group's left-out episodes are also in
    episodes, marked ``unplaced``, so the store never deletes their rows. runtime_minutes
    is the series' typical episode length: TMDB's, else the middle one of the episodes'.
    new_unplaced holds a frozen series' unmatched regular episodes that aired no earlier than
    its newest stored one, for a person to see. untied is what refresh_episodes takes as such;
    None where the source's answer may not be whole."""

    episodes: tuple[dict[str, Any], ...]
    disputes: tuple[Dispute, ...]
    unmatched: tuple[EpisodeInfo, ...] = ()
    runtime_minutes: int | None = None
    new_unplaced: tuple[EpisodeInfo, ...] = ()
    untied: tuple[dict[str, Any], ...] | None = None


def check_numbering_source(value: str) -> str:
    if value in ("tmdb", "frozen") or _GROUP_SOURCE.fullmatch(value):
        return value
    raise ValueError(f"unknown numbering source: {value!r}")


def plan_refresh(
    tmdb: SeriesInfo,
    numbering_source: str,
    *,
    series_type: str = "standard",
    group: EpisodeGroup | None = None,
    tvmaze: Sequence[SeasonInfo] | None = None,
    xem: Sequence[EpisodeInfo] = (),
    absolute_group: EpisodeGroup | None = None,
    stored: Iterable[sqlite3.Row | Mapping[str, Any]] = (),
    tvdb_ids: Mapping[Place, int | None] | None = None,
    anime_entries: Sequence[AnimeEntry] = (),
    downloading: Collection[int] = (),
) -> RefreshPlan:
    """Number *tmdb*'s episodes as *numbering_source* says.

    TMDB's series answer leaves every episode's TVDB id unfetched; tvdb_ids holds the
    ones the caller fetched (TmdbClient.tvdb_episode_ids), keyed by TMDB's season and
    episode number, None where TMDB has none. A frozen series needs them for each
    episode whose tmdb id no stored row holds yet: one not fetched is tied to a stored
    episode by title and air date only, and is never added as a new episode.
    downloading holds the ids of the stored episodes a download is under way for, whose
    numbers stay.

    group is the episode group a ``tmdb_group:<id>`` source names, and is needed then;
    tvmaze is TVmaze's seasons. absolute_group is TMDB's absolute episode group, if the
    series has one; stored is the series' current episode rows, used only for a frozen
    series. anime_entries are the anime list's entries for the series (an anime's only).
    Absolute numbers are given to anime only, all from one source, the most
    trusted that has any: XEM, then TMDB's absolute group, then the anime list (see
    _listed_absolute), then a running count when TVmaze agrees with the whole season
    structure. A number the result gives two
    episodes is given to neither, and both are disputed. An episode with neither a tmdb
    nor a tvdb id cannot be matched on a later refresh and is left out.
    """
    check_numbering_source(numbering_source)
    fetched = tvdb_ids or {}
    unfetched = {
        _place(e)
        for e in _episodes(tmdb.seasons)
        if e.tvdb_episode_id is None and _place(e) not in fetched
    }
    tmdb = replace(
        tmdb,
        seasons=tuple(
            replace(
                s,
                episodes=tuple(
                    replace(e, tvdb_episode_id=fetched.get(_place(e), e.tvdb_episode_id))
                    for e in s.episodes
                ),
            )
            for s in tmdb.seasons
        ),
    )
    # A TVmaze with no regular episode has nothing to compare: the series is not listed.
    listing = tvmaze if tvmaze is not None and _episodes(tvmaze, regular=True) else None
    if tvmaze is not None:
        tmdb = _with_nights(tmdb, tvmaze)
    scene = {_place(x): x for x in xem if x.season_number > 0}
    anime = series_type == "anime"
    if numbering_source == "frozen":
        return _plan_frozen(
            tmdb,
            stored,
            listing,
            scene if anime else None,
            absolute_group if anime else None,
            unfetched,
            nights=tvmaze is not None,
            downloading=downloading,
        )
    episodes = _episodes(tmdb.seasons)
    unplaced: list[EpisodeInfo] = []
    if numbering_source != "tmdb":
        if group is None or numbering_source != f"tmdb_group:{group.id}":
            raise ValueError(f"{numbering_source} needs that episode group's order")
        episodes, unplaced = _in_group_order(episodes, group)
    alike = listing is not None and not _one_goes_by_year(_seasons_of(episodes), listing)
    disputes = cross_check(episodes, listing) if listing is not None and alike else []
    disputed = {(d.season_number, d.episode_number): d for d in reversed(disputes)}

    def trusted(place: Place) -> bool:
        return alike and place not in disputed

    absolute: dict[Place, int] = {}
    if anime:
        absolute = _absolute_numbers(
            episodes,
            scene,
            absolute_group,
            trusted,
            _listed_absolute(episodes, anime_entries, disputed),
            running=alike and not disputes,
        )
        given = Counter(absolute.values())
        for ep in episodes:
            place = _place(ep)
            if place in absolute and given[absolute[place]] > 1:
                clash = Dispute(
                    *place,
                    reason=f"absolute number {absolute.pop(place)} would be given to two episodes",
                    tmdb=_describe(ep),
                )
                disputes.append(clash)
                disputed.setdefault(place, clash)
    items = []
    theirs = _Theirs(listing, by_number=alike) if listing is not None else None
    for ep in episodes:
        if ep.tmdb_episode_id is None and ep.tvdb_episode_id is None:
            continue
        place = _place(ep)
        dispute = disputed.get(place)
        if theirs is not None and place not in disputed:
            ep = _with_tvmaze(ep, theirs.get(ep, place))
        item: dict[str, Any] = {
            "season_number": ep.season_number,
            "episode_number": ep.episode_number,
            "tmdb_episode_id": ep.tmdb_episode_id,
            "tvdb_episode_id": ep.tvdb_episode_id,
            "title": ep.title,
            "air_date_utc": ep.air_date_utc,
            "runtime_minutes": ep.runtime_minutes,
            "absolute_number": absolute.get(place),
            "disputed": True if dispute else (False if listing is not None else None),
        }
        if tvmaze is not None:
            item["aired_on"] = ep.aired_on
        if dispute is not None:
            item["dispute"] = _dispute_text(dispute)
        mapped = scene.get(place)
        if mapped is not None and trusted(place):
            item |= {
                "scene_season": mapped.scene_season,
                "scene_episode": mapped.scene_episode,
                "scene_absolute": mapped.scene_absolute,
            }
        items.append(item)
    for ep in unplaced:
        if ep.tmdb_episode_id is not None or ep.tvdb_episode_id is not None:
            items.append({**_ids_and_number(ep), "unplaced": True})
    disputes.sort(key=lambda d: (d.season_number, d.episode_number or 0))
    return RefreshPlan(
        episodes=tuple(items),
        disputes=tuple(disputes),
        unmatched=tuple(unplaced),
        runtime_minutes=_series_runtime(tmdb, items),
        untied=tuple(map(_untied, unplaced)) if tmdb.whole else None,
    )


def _untied(ep: EpisodeInfo, *, unread: bool = False) -> dict[str, Any]:
    return {
        **_ids_and_number(ep), "title": ep.title, "air_date_utc": ep.air_date_utc, "unread": unread,
    }  # fmt: skip


def _ids_and_number(ep: EpisodeInfo) -> dict[str, Any]:
    return {
        "season_number": ep.season_number,
        "episode_number": ep.episode_number,
        "tmdb_episode_id": ep.tmdb_episode_id,
        "tvdb_episode_id": ep.tvdb_episode_id,
    }


def _dispute_text(dispute: Dispute) -> str:
    seen = (("TMDB", dispute.tmdb), ("TVmaze", dispute.tvmaze))
    sides = [f"{name}: {what}" for name, what in seen if what]
    return f"{dispute.reason} ({'; '.join(sides)})" if sides else dispute.reason


def cross_check(episodes: Sequence[EpisodeInfo], tvmaze: Sequence[SeasonInfo]) -> list[Dispute]:
    """Where TVmaze numbers a regular season differently from *episodes* (TMDB's).

    An episode is disputed when the other source has nothing at its number, both give
    an air date and the dates are more than a day apart, or the two titles differ and
    one of them is the other source's title for a different episode. Titles that only
    differ (a translation, a reworded name) dispute nothing.
    """
    ours = {_place(e): e for e in episodes if e.season_number > 0}
    theirs = {_place(e): e for e in _episodes(tvmaze) if e.season_number > 0}
    our_titles = _places_by_title(ours)
    their_titles = _places_by_title(theirs)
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
        elif _titles_clash(place, _title(ep), _title(other), our_titles, their_titles):
            disputes.append(
                Dispute(
                    *place,
                    reason="the sources give this number another episode's title",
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


def _title(ep: EpisodeInfo) -> str | None:
    name = normalise_alias(ep.title or "")
    return None if _PLACEHOLDER_TITLE.fullmatch(name) else name


def _places_by_title(episodes: Mapping[Place, EpisodeInfo]) -> dict[str, set[Place]]:
    found: dict[str, set[Place]] = {}
    for place, ep in episodes.items():
        title = _title(ep)
        if title is not None:
            found.setdefault(title, set()).add(place)
    return found


def _titles_clash(
    place: Place,
    ours: str | None,
    theirs: str | None,
    our_titles: Mapping[str, set[Place]],
    their_titles: Mapping[str, set[Place]],
) -> bool:
    if ours is None or theirs is None or ours == theirs:
        return False
    return bool(their_titles.get(ours, set()) - {place} or our_titles.get(theirs, set()) - {place})


def _in_group_order(
    episodes: Sequence[EpisodeInfo], group: EpisodeGroup
) -> tuple[list[EpisodeInfo], list[EpisodeInfo]]:
    """*episodes* renumbered as *group* orders them, and the regular ones it leaves out.

    Each of the group's groups is a season, numbered from 1 in the group's order, and
    one that holds only specials is season 0. A special the group leaves out keeps its
    own number, unless the group gives that number to another special: then it is left
    out too.
    """
    by_id = {e.tmdb_episode_id: e for e in episodes if e.tmdb_episode_id is not None}
    specials = {e.tmdb_episode_id for e in episodes if e.season_number == 0}
    parts: dict[int, list[int]] = {}
    for entry in sorted(group.episodes, key=lambda e: (e.group_order, e.episode_order)):
        ids = parts.setdefault(entry.group_order, [])
        if entry.tmdb_episode_id not in ids:
            ids.append(entry.tmdb_episode_id)
    placed: set[int] = set()
    numbered: list[EpisodeInfo] = []
    season = 0
    special = 0
    for ids in parts.values():
        ids = [i for i in ids if i not in placed]
        if not ids:
            continue
        placed.update(ids)
        only_specials = all(i in specials for i in ids)
        if not only_specials:
            season += 1
        for n, tmdb_id in enumerate(ids, start=1):
            if only_specials:
                special += 1
            known = by_id.get(tmdb_id)
            numbered.append(
                EpisodeInfo(
                    season_number=0 if only_specials else season,
                    episode_number=special if only_specials else n,
                    title=known.title if known else None,
                    air_date_utc=known.air_date_utc if known else None,
                    aired_on=known.aired_on if known else None,
                    tmdb_episode_id=tmdb_id,
                    tvdb_episode_id=known.tvdb_episode_id if known else None,
                )
            )
    left = [e for e in episodes if e.tmdb_episode_id not in placed]
    taken = {_place(e) for e in numbered}
    numbered += [e for e in left if e.season_number == 0 and _place(e) not in taken]
    unplaced = [e for e in left if e.season_number > 0 or _place(e) in taken]
    return sorted(numbered, key=_place), unplaced


def _absolute_numbers(
    episodes: Sequence[EpisodeInfo],
    scene: Mapping[Place, EpisodeInfo],
    absolute_group: EpisodeGroup | None,
    trusted: Callable[[Place], bool],
    listed: Mapping[Place, int],
    *,
    running: bool,
) -> dict[Place, int]:
    """The regular episodes' absolute numbers, all from the first source that has any.

    Two sources count differently where one skips a recap or a split episode, so an
    episode the chosen source lacks gets no number rather than one from another source.
    """
    regular = [e for e in episodes if e.season_number > 0]
    from_xem = {
        place: m.absolute_number
        for place, m in scene.items()
        if m.absolute_number is not None and trusted(place)
    }
    if from_xem:
        return {_place(e): from_xem[_place(e)] for e in regular if _place(e) in from_xem}
    in_group = _group_positions(absolute_group, episodes)
    if in_group:
        return {
            _place(e): in_group[e.tmdb_episode_id] for e in regular if e.tmdb_episode_id in in_group
        }
    if listed:
        return dict(listed)
    return _running_count(regular) if running else {}


def _listed_absolute(
    episodes: Sequence[EpisodeInfo], entries: Sequence[AnimeEntry], disputed: Mapping[Any, Any]
) -> dict[Place, int]:
    """Absolute numbers from the anime list, for the one case it settles.

    When every entry the list holds for the series, keyed by its TMDB id, is marked
    absolute-numbered and TMDB keeps all the regular episodes in one season, that season's
    numbers are the absolute ones. An entry's offset turns AniDB's own numbers into these, so
    it is not needed here. Any entry that names a season or none, or a season split, says
    nothing about absolute numbers, and a disputed episode gets none. Entries keyed by a TVDB
    id are never passed: a TVDB series can be shared by a sequel TMDB lists on its own, whose
    numbers the entry's offset would shift.
    """
    regular = [e for e in episodes if e.season_number > 0]
    if not entries or not all(e.absolute for e in entries):
        return {}
    if len({e.season_number for e in regular}) != 1:
        return {}
    return {_place(e): e.episode_number for e in regular if _place(e) not in disputed}


def _group_positions(
    absolute_group: EpisodeGroup | None, episodes: Iterable[EpisodeInfo]
) -> dict[int, int]:
    """Each tmdb episode id's absolute number in TMDB's absolute group, specials skipped."""
    if absolute_group is None:
        return {}
    specials = {e.tmdb_episode_id for e in episodes if e.season_number == 0}
    positions: dict[int, int] = {}
    for entry in sorted(absolute_group.episodes, key=lambda e: (e.group_order, e.episode_order)):
        if entry.tmdb_episode_id not in specials and entry.tmdb_episode_id not in positions:
            positions[entry.tmdb_episode_id] = len(positions) + 1
    return positions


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
    tmdb: SeriesInfo,
    stored: Iterable[sqlite3.Row | Mapping[str, Any]],
    tvmaze: Sequence[SeasonInfo] | None,
    scene: Mapping[Place, EpisodeInfo] | None,
    absolute_group: EpisodeGroup | None,
    unfetched: set[Place],
    *,
    nights: bool,
    downloading: Collection[int],
) -> RefreshPlan:
    """scene is given for anime only; unfetched holds the places of the episodes whose
    TVDB id was not fetched; nights says TVmaze was asked for the nights they aired. A new
    regular episode is disputed when TVmaze does not confirm its number or, for anime, when
    it can get no absolute number of its own. The new nights of a show stored by the year, which
    TMDB numbers by the season, are numbered by _nights_by_year."""
    rows = list(stored)
    # One shown only because it could not be placed says nothing of how its season is numbered.
    shown = {r["id"] for r in rows if _is_shown(r)}
    proven = [r for r in rows if r["id"] not in shown]
    by_year = scene is None and _is_stored_by_year(proven, tmdb)
    # Those nothing relies on yet are numbered anew, as TVmaze may since have put one right.
    loose = {
        r["id"]
        for r in rows
        if by_year and tvmaze is not None and r["id"] not in downloading and _is_loose(r)
    }
    nightly: list[tuple[EpisodeInfo, Any]] = []
    since = max(
        (
            (r["aired_on"] or r["air_date_utc"] or "")[:10]
            for r in _stored_before(proven)
            if by_year
        ),
        default="",
    )
    by_id: dict[tuple[str, int | None], list[Any]] = {}
    by_title: dict[str, list[Any]] = {}
    for row in rows:
        for column in ("tvdb_episode_id", "tmdb_episode_id"):
            if row[column] is not None:
                by_id.setdefault((column, row[column]), []).append(row)
        name = normalise_alias(row["title"] or "")
        if name:
            by_title.setdefault(name, []).append(row)
    seasons = _seasons_of(_episodes(tmdb.seasons)) | {r["season_number"] for r in rows}
    alike = tvmaze is not None and not _one_goes_by_year(seasons, tvmaze)
    theirs = None if tvmaze is None else _Theirs(tvmaze, by_number=alike)
    anime = scene is not None
    used: set[int] = set()
    items: list[dict[str, Any]] = []
    matched: list[tuple[Place, list[Any]]] = []
    left: list[EpisodeInfo] = []
    #: The night each stored episode aired, of a show stored by the year.
    aired: dict[Place, str] = {}
    for ep in _episodes(tmdb.seasons):
        found = by_id.get(("tvdb_episode_id", ep.tvdb_episode_id), []) or by_id.get(
            ("tmdb_episode_id", ep.tmdb_episode_id), []
        )
        if not found:
            left.append(ep)
            continue
        if len(found) == 1 and found[0]["id"] in loose and _night(ep) >= since:
            used.add(found[0]["id"])
            nightly.append((ep, found[0]))
            continue
        matched.append((_place(ep), found))
        if by_year and ep.aired_on:
            aired |= dict.fromkeys((_place_of(r) for r in found), ep.aired_on)
        if not all(r["id"] in used for r in found):
            # Another part of an episode the stored numbering keeps as one adds nothing.
            fresh = [r for r in found if r["id"] not in used]
            items += _frozen_items(ep, fresh, used, theirs, anime, nights=nights)
    # Sonarr keeps a UTC date and TMDB the network's local one, so an evening airing in
    # the Americas is a day apart; within a day, the title must fit one episode each way.
    near = [
        [
            r
            for r in by_title.get(normalise_alias(ep.title or ""), [])
            if r["id"] not in used and _within_a_day(ep.air_date_utc, r["air_date_utc"])
        ]
        for ep in left
    ]
    claims = Counter(r["id"] for found in near for r in found)
    unmatched: list[EpisodeInfo] = []
    in_group = _group_positions(absolute_group, _episodes(tmdb.seasons))
    absolutes = _Absolutes(rows, in_group) if anime else None
    # One whose id a stored episode still has, though it is tied to another, is not sure of either.
    untied = [
        _untied(ep)
        for ep in _episodes(tmdb.seasons)
        if any(
            r["id"] not in used
            for c in ("tvdb_episode_id", "tmdb_episode_id")
            for r in by_id.get((c, getattr(ep, c)), ())
        )
    ]
    for ep, candidates in zip(left, near, strict=True):
        if not (len(candidates) == 1 and claims[candidates[0]["id"]] == 1):
            untied.append(_untied(ep, unread=_place(ep) in unfetched))
        if len(candidates) == 1 and claims[candidates[0]["id"]] == 1:
            matched.append((_place(ep), candidates))
            items += _frozen_items(ep, candidates, used, theirs, anime, nights=nights)
        elif candidates:
            unmatched.append(ep)
        elif _place(ep) in unfetched:
            # It may be a stored episode under another title: only its TVDB id would say.
            unmatched.append(ep)
        elif (
            not (by_year and ep.season_number > 0)
            and _follows(
                ep, proven, [m for m in matched if not any(r["id"] in shown for r in m[1])]
            )
            and (ep.tmdb_episode_id or ep.tvdb_episode_id)
        ):
            item: dict[str, Any] = {
                **_ids_and_number(ep),
                "title": ep.title,
                "air_date_utc": ep.air_date_utc,
                "frozen_new": True,
            }
            doubt = _unconfirmed(ep, theirs)
            if nights:
                item["aired_on"] = ep.aired_on
            if doubt is None and theirs is not None and ep.season_number > 0:
                confirmed = _with_tvmaze(ep, theirs.get(ep, _place(ep)))
                item |= {
                    "air_date_utc": confirmed.air_date_utc,
                    "runtime_minutes": confirmed.runtime_minutes,
                }
            if scene is not None and absolutes is not None and ep.season_number > 0:
                mapped = scene.get(_place(ep))
                number, problem = absolutes.give(ep, mapped, guess=doubt is None)
                item["absolute_number"] = number
                doubt = doubt or problem
            item["disputed"] = doubt is not None
            if doubt is not None:
                item["dispute"] = doubt
            items.append(item)
        elif (
            by_year
            and ep.season_number > 0
            and (ep.tmdb_episode_id or ep.tvdb_episode_id)
            and _night(ep) >= (since or "0")
        ):
            nightly.append((ep, None))
        else:
            unmatched.append(ep)
    if nightly:
        moving = {row["id"] for _, row in nightly if row is not None}
        kept = [r for r in rows if r["id"] not in moving]
        items += _nights_by_year(nightly, kept, aired, tvmaze)
    newest = max(
        (r["air_date_utc"][:10] for r in proven if r["season_number"] > 0 and r["air_date_utc"]),
        default=None,
    )
    return RefreshPlan(
        episodes=tuple(items),
        disputes=(),
        unmatched=tuple(unmatched),
        runtime_minutes=_series_runtime(tmdb, items),
        new_unplaced=tuple(
            ep
            for ep in unmatched
            if newest
            and ep.season_number > 0
            and (ep.air_date_utc or "")[:10] >= newest
            and (ep.tmdb_episode_id or ep.tvdb_episode_id)
            and _place(ep) not in unfetched
            # One at a stored episode's number that aired with it is that episode, under other
            # ids or another title.
            and not any(
                _place_of(r) == _place(ep) and _within_a_day(ep.air_date_utc, r["air_date_utc"])
                for r in rows
            )
        ),
        untied=tuple(untied) if tmdb.whole else None,
    )


def _is_shown(row: Any) -> bool:
    """Whether a stored episode was added only to be shown, under a number it cannot keep."""
    return bool(dict(row).get("review_reason") == NOT_PLACED)


def _is_stored_by_year(rows: Sequence[Any], tmdb: SeriesInfo) -> bool:
    """Whether every regular season stored is a year and TMDB's are not. An episode a person keeps
    under TMDB's number does not count."""
    others = [r for r in rows if 0 < r["season_number"] < _FIRST_YEAR]
    if not any(r["season_number"] >= _FIRST_YEAR for r in rows):
        return False
    listed = _seasons_of(_episodes(tmdb.seasons, regular=True))
    return all(r["numbering_settled"] for r in others) and any(n < _FIRST_YEAR for n in listed)


def _is_loose(row: Any) -> bool:
    """Whether a stored episode's number is one a refresh gave it, which no file has and no person
    has settled or flagged."""
    if not row["season_number"] or row["file_id"] is not None or row["numbering_settled"]:
        return False
    given = row["source_disputed"] is not None and (
        row["review_set_by_refresh"] or not row["numbering_review"]
    )
    return bool(given) or _is_shown(row)


def _stored_before(rows: Sequence[Any]) -> list[Any]:
    """The regular episodes stored before the engine had the show: a refresh gives a verdict on
    each it adds, and those have none."""
    rows = [r for r in rows if r["season_number"] >= _FIRST_YEAR and not _is_shown(r)]
    return [r for r in rows if r["source_disputed"] is None] or rows


def _night(ep: EpisodeInfo) -> str:
    return (ep.aired_on or ep.air_date_utc or "")[:10]


def _nights_by_year(
    nightly: Sequence[tuple[EpisodeInfo, Any]],
    rows: Sequence[Any],
    aired: Mapping[Place, str],
    tvmaze: Sequence[SeasonInfo] | None,
) -> list[dict[str, Any]]:
    """Items for the new nights of a show stored by the year.

    *nightly* holds each with its stored row, where one is stored that is numbered anew. A night
    gets the number TVmaze gives the episode of that night, provided it comes after the last one
    stored before the engine had the show, and TVmaze numbers the latest of those as they are
    stored. Any other is disputed, under the next number of its year that is no other night's.
    """
    first = _stored_before(rows)
    last = max(_place_of(r) for r in first)
    listed = _episodes(tvmaze or (), regular=True)
    numbered = {_place(e): e for e in listed}
    by_night: dict[str | None, list[EpisodeInfo]] = {}
    for e in listed:
        by_night.setdefault(e.aired_on, []).append(e)
    of_ours = Counter([*aired.values(), *(ep.aired_on for ep, _ in nightly)])

    titles = {_place_of(r): normalise_alias(r["title"] or "") for r in first}

    def same_as_stored(place: Place) -> bool:
        theirs = numbered.get(place)
        return theirs is not None and (
            theirs.aired_on == aired[place]
            or (bool(t := _title(theirs)) and t == titles.get(place))
        )

    def agrees(season: int) -> bool:
        """Whether TVmaze numbers as the latest stored nights of the season are. One it lacks, or
        has on another day, does not decide, unless its count may have slipped since."""
        season = season if any(r["season_number"] == season for r in first) else last[0]
        latest = sorted(p for p in aired if p[0] == season and p <= last)[-_LATEST:]
        if not latest:
            return False
        others = [p for p in latest if not same_as_stored(p)]
        if len(others) > (1 if len(latest) >= _LATEST / 2 else 0):
            return False
        end = latest[-1]
        slipped = aired[end] in by_night or (
            end in numbered and (numbered[end].aired_on or "") > aired[end]
        )
        return end not in others or not slipped

    taken = {_place_of(r) for r in rows}
    seasons = {season for season, _ in taken}
    items: list[dict[str, Any]] = []
    for ep, row in sorted(nightly, key=lambda n: (_night(n[0]), _place(n[0]))):
        night = _night(ep)
        same = by_night.get(ep.aired_on, []) if ep.aired_on else []
        if len(same) > 1 or of_ours[ep.aired_on] > 1:
            same = [e for e in same if _title(e) and _title(e) == _title(ep)]
        other = same[0] if len(same) == 1 else None
        year = int(night[:4])
        doubt = None
        if other is None:
            doubt = (
                "has no one episode of that night" if tvmaze is not None else "was not consulted"
            )
        elif not agrees(other.season_number):
            doubt = "numbers what is stored of that season otherwise"
        elif (
            _place(other) <= last
            or _place(other) in taken
            or not {other.season_number, other.season_number - 1} & seasons
        ):
            doubt = f"gives it {_describe(other)}, which does not follow what is stored"
        if other is not None and doubt is None:
            place = _place(other)
        else:
            others = numbered if agrees(year) else {}
            number = max((n for season, n in taken if season == year), default=0) + 1
            while (year, number) in others:
                number += 1
            place = year, number
        taken.add(place)
        seasons.add(place[0])
        known = _with_tvmaze(ep, other)
        item: dict[str, Any] = {
            **_ids_and_number(ep),
            "season_number": place[0],
            "episode_number": place[1],
            "title": ep.title,
            "air_date_utc": known.air_date_utc,
            "runtime_minutes": known.runtime_minutes,
            "disputed": doubt is not None,
        }
        if tvmaze is not None:
            item["aired_on"] = ep.aired_on
        if doubt is not None:
            item["dispute"] = f"TVmaze {doubt}, so its number is a guess (TMDB: {_describe(ep)})"
        if row is None:
            item["frozen_new"] = True
        else:
            item |= {"tmdb_episode_id": row["tmdb_episode_id"] or ep.tmdb_episode_id,
                     "tvdb_episode_id": row["tvdb_episode_id"] or ep.tvdb_episode_id,
                     "renumbers": True}  # fmt: skip
        items.append(item)
    return items


def _unconfirmed(ep: EpisodeInfo, theirs: _Theirs | None, place: Place | None = None) -> str | None:
    """Why TVmaze does not confirm a frozen episode's number, or None if it does.

    TVmaze numbers as TVDB does, and so as the stored numbering: it must have an episode
    at the same number (*place*, the stored one, else the episode's) that aired within a
    day of *ep*. Where it numbers by the year instead, it must have one of the same night.
    Specials are not compared.
    """
    if place is None:
        place = _place(ep)
    if place[0] == 0:
        return None
    if theirs is None:
        return (
            "TVmaze was not consulted, so nothing confirms this new episode's number"
            f" (TMDB: {_describe(ep)})"
        )
    other = theirs.get(ep, place)
    if (
        other is not None
        and other.air_date_utc
        and _days_apart(ep.air_date_utc, other.air_date_utc) <= _AIR_DATE_SLACK_DAYS
    ):
        return None
    seen = _describe(other) if other is not None else "nothing at this number"
    number = f"S{place[0]:02d}E{place[1]:02d}"
    return f"TVmaze does not confirm {number} (TMDB: {_describe(ep)}; TVmaze: {seen})"


class _Absolutes:
    """The absolute numbers a frozen anime series holds, and those given to its new episodes."""

    def __init__(self, rows: Sequence[Any], in_group: Mapping[int, int]) -> None:
        self._in_group = in_group
        self._places = {_place_of(r) for r in rows}
        self._numbers = {
            _place_of(r): r["absolute_number"] for r in rows if r["absolute_number"] is not None
        }

    def give(
        self, ep: EpisodeInfo, mapped: EpisodeInfo | None, *, guess: bool
    ) -> tuple[int | None, str | None]:
        """A new episode's number, from XEM or the absolute group, else the episode before
        it plus one when *guess* allows (its own number is confirmed); or None and why
        there is none."""
        place = _place(ep)
        number = mapped.absolute_number if mapped is not None else None
        if number is None and ep.tmdb_episode_id is not None:
            number = self._in_group.get(ep.tmdb_episode_id)
        if number is None and guess:
            before = self._numbers.get(self._before(place))
            number = before + 1 if before is not None else None
        self._places.add(place)
        if number is None:
            return None, "no source gives this new episode an absolute number"
        if number in self._numbers.values():
            return None, f"absolute number {number} is already another episode's"
        self._numbers[place] = number
        return number, None

    def _before(self, place: Place) -> Place:
        season, number = place
        if number > 1:
            return season, number - 1
        earlier = [p for p in self._places if season > 1 and p[0] == season - 1]
        return max(earlier) if earlier else (season - 1, 0)


def _follows(
    ep: EpisodeInfo, rows: Sequence[Any], matched: Sequence[tuple[Place, Sequence[Any]]]
) -> bool:
    """Whether a frozen series can take *ep*, which matches no stored episode, at its number.

    It must come after every stored episode of its season, both in number and in air
    date (the same day counts: a double bill), or open the season after the last stored
    regular one and air no earlier than that season's last episode. The season it
    follows must hold at least one episode the source numbers as stored, and none it
    numbers differently, or the source's numbers cannot be trusted there.
    """
    season = ep.season_number
    seasons = {r["season_number"] for r in rows}
    regular = [s for s in seasons if s > 0]
    if season in seasons:
        after = season
    elif season > 0 and regular and season == max(regular) + 1:
        after = max(regular)
    else:
        return False
    before = [r for r in rows if r["season_number"] == after]
    days = [d for r in before if (d := (r["air_date_utc"] or "")[:10])]
    day = (ep.air_date_utc or "")[:10]
    if not day or not days or day < max(days):
        return False
    if season == after and ep.episode_number <= max(r["episode_number"] for r in before):
        return False
    involved = [
        (place, found)
        for place, found in matched
        if place[0] == after or any(r["season_number"] == after for r in found)
    ]
    return bool(involved) and all(
        len(found) == 1 and _place_of(found[0]) == place for place, found in involved
    )


def _frozen_items(
    ep: EpisodeInfo,
    rows: Sequence[Any],
    used: set[int],
    theirs: _Theirs | None,
    anime: bool,
    *,
    nights: bool,
) -> list[dict[str, Any]]:
    """Items that keep each stored row's own number and ids, so the store pairs them.

    A row tied to the episode alone also gets the episode's id it lacks, so a later
    refresh ties them by that id too. A row a refresh gave a verdict (an episode added
    after migration) gets a fresh one when TVmaze was consulted, except a regular anime
    one still without an absolute number, whose flag stays for that.
    """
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
        unnumbered = anime and row["season_number"] > 0 and row["absolute_number"] is None
        if theirs is not None and row["source_disputed"] is not None and not unnumbered:
            doubt = _unconfirmed(ep, theirs, _place_of(row))
            item["disputed"] = doubt is not None
            if doubt is not None:
                item["dispute"] = doubt
        # A source episode the stored numbering splits in two gives neither part its title.
        if len(rows) == 1:
            place = _place_of(row)
            known = ep
            if theirs is not None and _unconfirmed(ep, theirs, place) is None:
                known = _with_tvmaze(ep, theirs.get(ep, place))
            item |= {
                "title": ep.title,
                "air_date_utc": known.air_date_utc,
                "runtime_minutes": known.runtime_minutes,
            }
            if nights:
                item["aired_on"] = ep.aired_on
            if item["tmdb_episode_id"] is None:
                item["tmdb_episode_id"] = ep.tmdb_episode_id
            elif item["tvdb_episode_id"] is None:
                item["tvdb_episode_id"] = ep.tvdb_episode_id
        items.append(item)
    return items


def _episodes(seasons: Sequence[SeasonInfo], *, regular: bool = False) -> list[EpisodeInfo]:
    found = (e for s in seasons for e in s.episodes if not regular or e.season_number > 0)
    return sorted(found, key=_place)


def _place(ep: EpisodeInfo) -> Place:
    return ep.season_number, ep.episode_number


def _place_of(row: Any) -> Place:
    return row["season_number"], row["episode_number"]


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat((value or "")[:10])
    except ValueError:
        return None


def _with_tvmaze(ep: EpisodeInfo, other: EpisodeInfo | None) -> EpisodeInfo:
    """*ep* with the air time and runtime of TVmaze's *other* for the same episode, where TMDB's
    lacks them. A bare TMDB date takes TVmaze's time only within a day of it: TMDB keeps the
    network's local date, TVmaze a UTC time."""
    if other is None or ep.season_number == 0:
        return ep
    changes: dict[str, Any] = {}
    if ep.runtime_minutes is None and other.runtime_minutes is not None:
        changes["runtime_minutes"] = other.runtime_minutes
    given, theirs = ep.air_date_utc, other.air_date_utc
    if (
        theirs
        and len(theirs) > len("YYYY-MM-DD")
        and (given is None or (len(given) == len("YYYY-MM-DD") and _within_a_day(given, theirs)))
    ):
        changes["air_date_utc"] = theirs
    return replace(ep, **changes) if changes else ep


class _Theirs:
    """TVmaze's episodes, found by the number of one of TMDB's or, where the two number their
    seasons otherwise, by the night it aired."""

    def __init__(self, tvmaze: Sequence[SeasonInfo], *, by_number: bool) -> None:
        self._by_number = {_place(e): e for e in _episodes(tvmaze)} if by_number else None
        nights = Counter(e.aired_on for e in _episodes(tvmaze, regular=True))
        self._by_night = {
            e.aired_on: e for e in _episodes(tvmaze, regular=True) if nights[e.aired_on] == 1
        }

    def get(self, ep: EpisodeInfo, place: Place) -> EpisodeInfo | None:
        if self._by_number is not None:
            return self._by_number.get(place)
        return self._by_night.get(ep.aired_on) if ep.aired_on else None


def _seasons_of(episodes: Iterable[EpisodeInfo]) -> set[int]:
    return {e.season_number for e in episodes}


def _one_goes_by_year(ours: set[int], theirs: Sequence[SeasonInfo]) -> bool:
    """Whether one of the two numbers all its regular seasons by the year and the other does not,
    where no number can agree or differ. Any other seasons that never meet are a dispute: a
    revival may be the first season of one and the fifth of the other."""
    listed = _seasons_of(_episodes(theirs, regular=True))
    by_year = [all(n >= _FIRST_YEAR for n in seasons) for seasons in (ours - {0}, listed)]
    return ours.isdisjoint(listed) and by_year[0] != by_year[1]


def _with_nights(tmdb: SeriesInfo, tvmaze: Sequence[SeasonInfo]) -> SeriesInfo:
    """*tmdb* with the night each episode aired, None where that is unsure."""
    listed = [e for s in tmdb.seasons for e in s.episodes]
    nights = iter(nights_aired(listed, _episodes(tvmaze), _title))
    return replace(
        tmdb,
        seasons=tuple(
            replace(s, episodes=tuple(replace(e, aired_on=next(nights)) for e in s.episodes))
            for s in tmdb.seasons
        ),
    )


def _series_runtime(tmdb: SeriesInfo, items: Sequence[Mapping[str, Any]]) -> int | None:
    """TMDB's runtime for the series, else the middle (lower of two) of its regular episodes'."""
    if tmdb.runtime_minutes is not None:
        return tmdb.runtime_minutes
    lengths = sorted(
        i["runtime_minutes"] for i in items
        if i["season_number"] > 0 and i.get("runtime_minutes") is not None
    )  # fmt: skip
    return lengths[(len(lengths) - 1) // 2] if lengths else None


def _days_apart(a: str | None, b: str | None) -> int:
    """Days between two ISO dates; 0 when either is missing or unreadable."""
    first, second = _day(a), _day(b)
    return abs((first - second).days) if first and second else 0


def _within_a_day(a: str | None, b: str | None) -> bool:
    """Whether two ISO dates, both given and readable, are at most a day apart."""
    first, second = _day(a), _day(b)
    return bool(first and second) and _days_apart(a, b) <= _AIR_DATE_SLACK_DAYS


def _describe(ep: EpisodeInfo) -> str:
    number = f"S{ep.season_number:02d}E{ep.episode_number:02d}"
    return " ".join(p for p in (number, ep.air_date_utc and ep.air_date_utc[:10], ep.title) if p)
