"""The downloads held for one show that are another show's of its name in the library, and whether
that show has their episodes already: then a person clears them together, and where it lacks one
that is offered to it.

What is said of them for a page is by the store alone. ``still_has`` reads the disks, for the press.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass
from functools import reduce
from pathlib import Path

from mediaman.domain.engine.decide.whose import Place, Says, Show, Whose, together, whose_name
from mediaman.domain.engine.library import mixed, namesakes, store
from mediaman.domain.engine.release.parse_tv import ParsedSeries
from mediaman.domain.engine.state import NAMES


@dataclass(frozen=True)
class Other:
    """The show a held download is of."""

    show: Show
    #: Its episodes that the download holds, all of them.
    places: frozenset[Place]
    #: It has a file of each, by the store, that nobody is asked about.
    has: bool
    #: It has none of any, wants them all, and nothing brings one.
    lacks: bool


type _Of = tuple[Show, frozenset[Place]]

#: By show, for as long as it and those of its name are the same: what the names of each download
#: held for it gave, by id with what they were read from. A page asks every few seconds, and there
#: may be a hundred.
_known: dict[int, tuple[Hashable, dict[int, tuple[Hashable, _Of | None]]]] = {}


def of_others(
    conn: sqlite3.Connection, grabs: Iterable[sqlite3.Row], *, all_held: bool = False
) -> dict[int, Other]:
    """By id, those of the held *grabs* whose file names a show of the library that is not the one
    it was fetched for, where it is certain which of its episodes they are and nothing speaks
    against it. The rest a person judges one by one. *all_held* says there are no others held, so
    what is known of any more is let go."""
    held: dict[int, list[sqlite3.Row]] = {}
    for grab in grabs:
        if grab["kind"] == "tv" and grab["in_doubt"] and NAMES in (grab["last_error"] or ""):
            held.setdefault(grab["title_id"], []).append(grab)
    for gone in set(_known) - held.keys() if all_held else ():
        _known.pop(gone, None)
    found: dict[int, Other] = {}
    for series_id, rows in held.items():
        read = _read(conn, series_id, rows, all_held=all_held)
        for show in {show.series_id: show for show, _ in read.values()}.values():
            there, free = _files_of(conn, show)
            for grab_id, (of, places) in read.items():
                if of.series_id == show.series_id:
                    found[grab_id] = Other(show, places, places <= there, places <= free)
    return found


def still_has(conn: sqlite3.Connection, other: Other, file: str) -> bool:
    """Whether the show's own files of all that the download holds, whose video is *file*, are on
    its disk now."""
    return other.has and namesakes.has_its_own(conn, other.show, other.places, file)


def _read(
    conn: sqlite3.Connection, series_id: int, rows: Sequence[sqlite3.Row], *, all_held: bool
) -> dict[int, _Of]:
    ours = namesakes.load_show(conn, series_id)
    others = namesakes.namesakes(conn, series_id)
    if ours is None or not any(o.series_id for o in others):
        return {}
    shows = tuple((s.label, s.names, frozenset(s.episodes.items())) for s in (ours, *others))
    before = _known.get(series_id)
    known = before[1] if before is not None and before[0] == shows else {}
    said = {r["id"]: (r["release_title"], r["last_error"], r["kept_file"]) for r in rows}
    new = [r for r in rows if r["id"] not in known or known[r["id"]][0] != said[r["id"]]]
    read = _read_anew(conn, series_id, new, ours, others) if new else {}
    now = {i: known[i] for i in said if i in known} | {
        r["id"]: (said[r["id"]], read.get(r["id"])) for r in new
    }
    _known[series_id] = shows, now if all_held else {**known, **now}
    return {i: found for i, (_, found) in now.items() if found is not None}


def _read_anew(
    conn: sqlite3.Connection,
    series_id: int,
    rows: Sequence[sqlite3.Row],
    ours: Show,
    others: tuple[Show, ...],
) -> dict[int, _Of]:
    series = store.get_series(conn, series_id)
    if series is None:
        return {}
    by_ours = namesakes._reader(conn, series)
    by_theirs = {o.label: mixed._reader(conn, o) for o in others if o.series_id}
    found = {}
    for row in rows:
        # As the import found it, which knows how long the file runs: "but it runs as this does"
        # speaks against the name.
        other = next(
            (
                o
                for o in others
                if o.series_id and f"{NAMES}{o.label}, and " in (row["last_error"] or "")
            ),
            None,
        )
        if other is None:
            continue
        file = json.loads(row["kept_file"] or "{}").get("file") or ""
        names = tuple(
            name
            for name in namesakes._said_by(
                {"release_title": row["release_title"], "relative_path": file},  # type: ignore[arg-type]
                by_ours,
            )
            if name is not None and not name.unparsed
        )
        at = frozenset(
            (season, number)
            for season, number in conn.execute(
                "SELECT e.season_number, e.episode_number FROM engine_grab_items i"
                " JOIN engine_episodes e ON e.id = i.episode_id WHERE i.grab_id = ?",
                (row["id"],),
            )
        )
        each = [whose_name(name, ours, at, others) for name in names]
        said = reduce(together, each) if each else Whose(Says.NOTHING)
        if said.torn or said.says is not Says.OTHER or said.other is None:
            continue
        if said.other.label != other.label:
            continue
        places = _places(row, file, ours, other, names, at, said, by_theirs[other.label])
        if places and places <= other.episodes.keys():
            found[row["id"]] = other, places
    return found


def _places(
    row: sqlite3.Row,
    file: str,
    ours: Show,
    other: Show,
    names: tuple[ParsedSeries, ...],
    at: frozenset[Place],
    said: Whose,
    read: mixed.Reader,
) -> frozenset[Place]:
    """The episodes of *other* that the download holds; none where that is not certain."""
    if any(name.is_full_season or name.is_multi_season for name in names):
        # It may hold any episode of them, whatever this show has.
        seasons = {season for name in names for season in name.seasons}
        return frozenset(place for place in other.episodes if place[0] in seasons)
    if not any(name.episodes or name.absolute_episodes or name.air_date for name in names):
        return frozenset()
    video = namesakes.File(
        row={"release_title": row["release_title"], "length_seconds": None},  # type: ignore[arg-type]
        path=Path(file),
        ours=ours,
        places=at,
        names=names,
        named=other,
        among=(),
        proved=False,
        titled=said.titled,
        sign=said.sign,
        common=said.common,
        loose=said.loose,
    )
    found = mixed._place_in(video, other, read, by_length=False)
    return frozenset() if isinstance(found, str) else found


def _files_of(conn: sqlite3.Connection, show: Show) -> tuple[set[Place], set[Place]]:
    """Where the *show* has a file that nobody is asked about, and where it wants one that nothing
    brings."""
    there, free = set(), set()
    for row in conn.execute(
        "SELECT e.season_number, e.episode_number, e.file_id,"
        " COALESCE(f.other_show_state, 'kept') = 'kept' AS own,"
        " s.monitored AND n.monitored AND n.evicted_at IS NULL AND e.monitored"
        "  AND NOT e.numbering_review AND e.gone_from_source_at IS NULL"
        "  AND NOT EXISTS (SELECT 1 FROM engine_grab_items i WHERE i.episode_id = e.id"
        "   AND i.active = 1) AS wanted"
        " FROM engine_episodes e JOIN engine_series s ON s.id = e.series_id"
        " JOIN engine_seasons n ON n.series_id = e.series_id AND n.season_number = e.season_number"
        " LEFT JOIN engine_episode_files f ON f.id = e.file_id WHERE e.series_id = ?",
        (show.series_id,),
    ):
        place = (row["season_number"], row["episode_number"])
        if row["file_id"] is not None and row["own"]:
            there.add(place)
        elif row["file_id"] is None and row["wanted"]:
            free.add(place)
    return there, free


def episodes_at(conn: sqlite3.Connection, other: Other) -> list[int]:
    """The ids of the episodes a download is of."""
    return [
        row["id"]
        for row in store.list_episodes(conn, other.show.series_id or 0)
        if (row["season_number"], row["episode_number"]) in other.places
        and row["gone_from_source_at"] is None
    ]
