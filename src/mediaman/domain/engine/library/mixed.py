"""A show that holds files of another show of its name: how much of it is whose, season by season,
and where in the other show each of its files belongs.

Nothing is guessed. A file whose names and length do not say whose it is counts as one that cannot
be told, and one whose episode in the other show is not certain stays where it is.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial

from mediaman.domain.engine.decide.reading import Reading, read_series
from mediaman.domain.engine.decide.types import Episode
from mediaman.domain.engine.decide.whose import Place, Says, Show, fits, places_titled, runs_as
from mediaman.domain.engine.library import namesakes, presence, store
from mediaman.domain.engine.library.namesakes import File, Line
from mediaman.domain.engine.release.parse_tv import ParsedSeries, parse_series
from mediaman.platform.storage.mounts import disk_key

OURS, THEIRS, UNTOLD, KEPT, REPLACING = "ours", "theirs", "untold", "kept", "replacing"
#: A question or a replacement about a third show of the name covers it.
ELSEWHERE = "elsewhere"

# Why a file cannot be told, besides the states of namesakes.
#: Both shows' episodes run about as long, and no name says whose it is.
ALIKE = "alike"
NOT_READ = "not_read"
#: It runs as long as neither show's episode.
NEITHER = "neither"

# Why a file that is the other show's stays where it is.
HAS_FILE, NO_EPISODE, TWO_FILES = "has_file", "no_episode", "two_files"
#: Its mark is older than what its names and length say now, so no move takes it.
CLEARED = "cleared"
#: Its names leave open which episode it is, or its length is not that episode's.
UNCLEAR, LENGTH = "unclear", "length"


#: Reads a release's name as a show's, with the episodes of it that it gives.
Reader = Callable[[str], tuple[Reading, list[Place]]]


@dataclass
class Season:
    number: int
    #: The numbers of the episodes in each of OURS to REPLACING.
    episodes: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    #: How many files are in each.
    files: Counter[str] = field(default_factory=Counter)
    #: Why how many files cannot be told.
    why: Counter[str] = field(default_factory=Counter)


@dataclass(frozen=True)
class Plan:
    """Where the files go that are surely the other show's."""

    #: The episodes of the other show each is to be the file of, by the file's id.
    goes: Mapping[int, frozenset[Place]]
    #: Why each of the rest stays.
    stays: Mapping[int, str]


@dataclass(frozen=True)
class Mixed:
    """A question about a show, with what a person needs to answer it."""

    line: Line
    #: None where the files were posted under a name no show is known by.
    other: Show | None
    seasons: tuple[Season, ...]
    plan: Plan | None
    #: How many of the files that are the other show's are taken for it by a sign alone.
    signs: int = 0
    #: The size of the files that would move, and how many of them lie on another disk.
    bytes: int = 0
    copies: int = 0
    #: How large the right copy of each file asked about may be, those that are looked for alone.
    downloads: Mapping[int, int] = field(default_factory=dict)

    @property
    def shown(self) -> str:
        """What stands for the question's files and for where each would go, in the answer of a
        person who was shown them."""
        plan = self.plan
        said = plan and [sorted((i, sorted(at)) for i, at in plan.goes.items()), sorted(plan.stays)]
        return f"{self.line.shown}.{hashlib.sha256(json.dumps(said).encode()).hexdigest()[:16]}"

    def count(self, kind: str) -> int:
        return sum(season.files[kind] for season in self.seasons)


def progress(conn: sqlite3.Connection, series_id: int) -> tuple[int, int]:
    """How many of the lengths that tell whose the show's files are have been read, and of how
    many."""
    files = [f for f in namesakes.files_of(conn, series_id) if not f.said and f.length_tells]
    return sum(f.row["length_seconds"] is not None for f in files), len(files)


def look(conn: sqlite3.Connection, line: Line) -> Mixed:
    """What a person is told with the question *line* of a show."""
    files = namesakes.files_of(conn, line.title_id)
    others = namesakes.namesakes(conn, line.title_id)
    other = next((o for o in others if o.label == line.other), None)
    seasons: dict[int, Season] = {}
    sure = [f for f in files if _is_sure(f, line.other)]
    #: The shows the other questions about this one are about.
    asked = {
        f.row["other_show"] for f in files if f.row["other_show_state"] in namesakes.IN_DOUBT
    } - {line.other}
    rivals = [o for o in others if o.label in asked]
    # Every file is on every card, so that each adds up to the show's files.
    for file in files or _bare(line):
        kind, why = _told_beside(file, other, line.other, rivals)
        for number in sorted({season for season, _ in file.places}):
            season = seasons.setdefault(number, Season(number))
            season.episodes[kind] += [n for s, n in file.places if s == number]
        # A file of two seasons is counted once, in the first.
        first = seasons[min(season for season, _ in file.places)]
        first.files[kind] += 1
        if why is not None:
            first.why[why] += 1
    plan = None
    if other is not None and sure:
        # Only what the mover would take is offered.
        still = [f for f in sure if namesakes.still_anothers(f, line.other)]
        plan = plan_of(conn, still, other)
        refused = plan_of(conn, [f for f in sure if f not in still], other)
        # One that could not go anyway keeps that reason.
        stays = {**plan.stays, **dict.fromkeys(refused.goes, CLEARED), **refused.stays}
        plan = Plan(plan.goes, stays)
        if other.series_id is not None:
            from mediaman.domain.engine.importing import mover  # it imports this module

            in_way = mover.would_refuse(conn, other.series_id, plan.goes)
            goes = {i: at for i, at in plan.goes.items() if i not in in_way}
            plan = Plan(goes, {**plan.stays, **in_way})
    going = [f for f in sure if plan is not None and f.row["id"] in plan.goes]
    wanted = {row["file_id"] for row in line.rows if row["wanted"]}
    return Mixed(
        line=line,
        other=other,
        seasons=tuple(sorted(seasons.values(), key=lambda s: (s.number == 0, s.number))),
        plan=plan,
        signs=sum(f.sign for f in sure),
        bytes=sum(f.row["size_bytes"] for f in going),
        copies=len(going) if other and _apart(conn, line.title_id, other) else 0,
        downloads={f.row["id"]: about(f) for f in files if f.row["id"] in wanted},
    )


def _bare(line: Line) -> Iterable[File]:
    """The files asked about of a show that nobody knows a namesake of any more, by their marks."""
    places: dict[int, set[Place]] = defaultdict(set)
    rows = {row["file_id"]: row for row in line.rows}
    for row in line.rows:
        places[row["file_id"]].add((row["season_number"], row["episode_number"]))
    return [
        File(
            {**dict(rows[i]), "id": i, "picked": 0},  # type: ignore[arg-type]
            path=None,  # type: ignore[arg-type]
            ours=Show(line.title), places=frozenset(at), names=(), named=None, among=(),
            proved=False,
        )
        for i, at in places.items()
    ]  # fmt: skip


def about(file: File) -> int:
    """About how many bytes the right copy of the *file*'s episodes would be: as good as this one,
    and as long as they run."""
    size, length, minutes = file.row["size_bytes"], file.row["length_seconds"], None
    if length:
        minutes = file.ours.runs(file.places)
    return int(size * minutes * 60 / length) if minutes else int(size)


def _is_sure(file: File, label: str | None) -> bool:
    row = file.row
    return row["other_show_state"] in namesakes.SURE and row["other_show"] == label


def _state(file: File) -> str | None:
    """What is known of whose the file is: that its language is in question says nothing of that."""
    state: str | None = file.row["other_show_state"]
    return None if state == namesakes.DUBBED else state


def _told(file: File, other: Show | None) -> tuple[str, str | None]:
    """Whose the file is as far as anyone can tell, and for one that cannot be told why."""
    state = _state(file)
    if state == namesakes.KEPT or (
        state is None and file.row["other_show_why"] == namesakes.BESIDE
    ):
        return KEPT, None
    if state in namesakes.NOT_THERE:
        return REPLACING, None
    if file.is_settled(None if other is None else other.label):
        return OURS, None
    if state is not None:
        return (THEIRS, None) if state in namesakes.SURE else (UNTOLD, state)
    may_be = {o.label for o in (*file.among, file.named) if o is not None}
    if file.said or file.proved or other is None or other.label not in may_be:
        return OURS, None
    length, there = file.row["length_seconds"], file.theirs(other)
    if runs_as(length, file.ours, file.places, other, there) is Says.OURS:
        return OURS, None
    if not file.length_tells:
        return UNTOLD, ALIKE
    return UNTOLD, NEITHER if length else NOT_READ


def _told_beside(
    file: File, other: Show | None, label: str | None, rivals: Iterable[Show]
) -> tuple[str, str | None]:
    """``_told`` for the card about *other*, known as *label*, of a show which has questions about
    *rivals* too. A file of this show on one card is that on all of them."""
    state = _state(file)
    if state == namesakes.ASKED and file.row["other_show_why"] == namesakes.DUBBED:
        return REPLACING, None
    if state in (*namesakes.IN_DOUBT, *namesakes.NOT_THERE) and file.row["other_show"] != label:
        return ELSEWHERE, None
    kind, why = _told(file, other)
    if state is None and kind == UNTOLD and any(_told(file, r)[0] == OURS for r in rivals):
        return OURS, None
    return kind, why


def _apart(conn: sqlite3.Connection, series_id: int, other: Show) -> bool:
    """Whether the two shows' files lie on two disks, as far as that can be told now."""
    if other.series_id is None:
        return False  # it is added beside this one
    roots = [
        row["path"]
        for i in (series_id, other.series_id)
        for row in conn.execute(
            "SELECT r.path FROM engine_series s JOIN engine_root_folders r"
            " ON r.id = s.root_folder_id WHERE s.id = ?",
            (i,),
        )
    ]
    if len(set(roots)) < 2 or any(
        presence.library_away(conn, "tv", i) is not None for i in (series_id, other.series_id)
    ):
        return False
    try:
        return disk_key(roots[0]) != disk_key(roots[1])
    except OSError:
        return False


# --- Where a file belongs in the other show ---------------------------------


def plan_of(conn: sqlite3.Connection, files: Iterable[File], other: Show) -> Plan:
    """Where in *other* each of *files*, which are surely its, belongs."""
    read = _reader(conn, other)
    goes: dict[int, frozenset[Place]] = {}
    stays: dict[int, str] = {}
    for file in files:
        at = _place_in(file, other, read)
        if isinstance(at, str):
            stays[file.row["id"]] = at
        else:
            goes[file.row["id"]] = at
    taken = Counter(place for at in goes.values() for place in at)
    held = set() if other.series_id is None else _held(conn, other.series_id)
    for file_id, at in list(goes.items()):
        if held & at:
            stays[file_id] = HAS_FILE
        elif any(taken[place] > 1 for place in at):
            stays[file_id] = TWO_FILES
        else:
            continue
        del goes[file_id]
    return Plan(goes, stays)


def _held(conn: sqlite3.Connection, series_id: int) -> set[Place]:
    return {
        (row["season_number"], row["episode_number"])
        for row in store.list_episodes(conn, series_id)
        if row["file_id"] is not None
    }


def _reader(conn: sqlite3.Connection, other: Show) -> Reader:
    """Reads a release's name as the *other* show's, with the episodes of it that it gives."""
    series = None if other.series_id is None else store.get_series(conn, other.series_id)
    if series is not None:
        episodes = namesakes.numbers_of(store.list_episodes(conn, series["id"]))
    else:
        episodes = tuple(Episode(i, *place) for i, place in enumerate(other.episodes))
    at = {e.id: (e.season, e.number) for e in episodes}
    kind = "standard" if series is None else series["series_type"]
    reading = partial(
        read_series,
        names=(other.title,), aliases=other.names, episodes=episodes, anime=kind == "anime",
    )  # fmt: skip

    def read(name: str) -> tuple[Reading, list[Place]]:
        found = reading(parse_series(name, kind))
        return found, [at[i] for i in found.episode_ids]

    return read


def _place_in(
    file: File, other: Show, read: Reader, *, by_length: bool = True
) -> frozenset[Place] | str:
    """The episodes of *other* the *file* is, or why that cannot be said: by the title its name
    carries, else by the numbers or the day in it. Unless *by_length* is off, it has to run as long
    as they do."""
    if file.common:
        return frozenset(file.theirs(other))  # it is a sign at that very number alone
    found = by_title(file, other)
    if (file.titled or file.sign) and (sure := found & frozenset(file.theirs(other))):
        return sure  # whatever its length: the title of that very number is proof
    if not found:
        numbered = _numbered(file, other, read)
        if isinstance(numbered, str):
            return numbered
        found = numbered
        loose = by_title(file, other, loose=True)
        if loose and not found <= loose:
            return UNCLEAR
    elif len(found) > 1:
        return UNCLEAR  # two of its episodes are called that
    if not found <= other.episodes.keys():
        return NO_EPISODE
    if by_length and other.runs(found) and not fits(file.row["length_seconds"], other, found):
        return LENGTH
    return found


def by_title(file: File, other: Show, *, loose: bool = False) -> frozenset[Place]:
    """The episodes of *other* whose title a name of the *file* carries, or *loose* a long one with
    other words after it. A file that is filed is
    named by this show's episode, so a title that is that one's says nothing."""
    for name in file.names:
        if len(name.episodes) > 1:
            continue
        found = places_titled(name, other, loose=loose)
        if found and not places_titled(name, file.ours) & file.places:
            return found
    return frozenset()


def _numbered(file: File, other: Show, read: Reader) -> frozenset[Place] | str:
    release = file.row["release_title"]
    reading, there = read(release) if release else (None, [])
    parsed = None if reading is None else reading.series
    if reading is not None and reading.unsure:
        return UNCLEAR
    if parsed is not None and not (parsed.is_full_season or parsed.is_multi_season):
        if there:
            whole = len(there) >= max(len(parsed.episodes), len(parsed.absolute_episodes), 1)
            return frozenset(there) if whole else NO_EPISODE
        if parsed.air_date:
            return _night(parsed, other)
        if parsed.episodes or parsed.absolute_episodes:
            return NO_EPISODE
    # Its release names no episode: its own name does, or how it is filed.
    own = file.names[-1] if file.names else None
    if own is not None and own.air_date and not own.episodes:
        return _night(own, other)
    numbers = {(s, n) for s in own.seasons for n in own.episodes} if own is not None else set()
    return frozenset(numbers or file.places)


def _night(parsed: ParsedSeries, other: Show) -> frozenset[Place] | str:
    """The one episode *other* aired on the very day the name gives."""
    found = other.on_day(parsed.air_date) if parsed.air_date else set()
    exact = {
        p
        for p in found
        if other.episodes[p].sure and (other.episodes[p].aired or "")[:10] == str(parsed.air_date)
    }
    if not found:
        return NO_EPISODE
    return frozenset(exact) if len(exact) == 1 else UNCLEAR
