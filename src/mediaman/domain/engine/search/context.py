"""What the store knows of a title, read as the ``TitleContext`` its releases are judged in."""

from __future__ import annotations

import posixpath
import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from functools import lru_cache
from typing import cast

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import Kind, TitleKey, UnknownTitle
from mediaman.domain.engine.decide.planner import aired_at, may_air_at
from mediaman.domain.engine.decide.profiles import base_and_merged, file_standing
from mediaman.domain.engine.decide.rank import name_key
from mediaman.domain.engine.decide.types import (
    TRY_AGAIN,
    Candidate,
    Episode,
    GroupRecord,
    KnownName,
    TitleContext,
    Unit,
)
from mediaman.domain.engine.decide.whose import bare_name
from mediaman.domain.engine.library import namesakes
from mediaman.domain.engine.library.dated import airs_daily, asked_days, posted_by_date
from mediaman.domain.engine.library.store import normalise_alias
from mediaman.domain.engine.metadata.refresh import _HOME_DATE_KNOWN, awaits_xem
from mediaman.domain.engine.release.parse_movie import normalise_title
from mediaman.domain.engine.release.parse_tv import normalize_title
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.release.quality import Source
from mediaman.domain.engine.release.series_type import SeriesType
from mediaman.domain.engine.release.upgrade import Standing
from mediaman.shared.time import parse_iso_utc

#: A season pack is taken once every episode in it has aired, or airs within this. Only the
#: pack rule has this allowance: a search asks for and grabs only what ``aired_ids`` gives.
AIRS_SOON = timedelta(days=1)
#: A film with no home date is surely out at home this long after its cinema date.
_HOME_BY = timedelta(days=365)
#: An id a title's folder may be tagged with: "{tvdb-77}", "[tmdbid-77]".
_ID_TAG = re.compile(r"[\[{](?:tvdb|tmdb|imdb)(?:id)?[-=][^\]}]*[\]}]", re.I)

type _Known = Mapping[str, set[KnownName]]


class NoProfile(LookupError):
    """Neither the title nor its library names a quality profile, so nothing can be judged."""


def unit_for(conn: sqlite3.Connection, key: TitleKey, season: int | None = None) -> Unit:
    """The unit of a tracked title, or of one season of it.

    Raises ``UnknownTitle`` when it is not tracked, and ``ValueError`` for a season given for a
    movie or one the show does not have.
    """
    table = "engine_movies" if key.kind == "movie" else "engine_series"
    row = conn.execute(f"SELECT id FROM {table} WHERE tmdb_id = ?", (key.tmdb_id,)).fetchone()
    if row is None:
        raise UnknownTitle(f"{key} is not tracked")
    if season is not None:
        if key.kind == "movie":
            raise ValueError("a movie has no seasons")
        known = conn.execute(
            "SELECT 1 FROM engine_episodes WHERE series_id = ? AND season_number = ? LIMIT 1",
            (row["id"], season),
        ).fetchone()
        if known is None:
            raise ValueError(f"{key} has no season {season}")
    return Unit(key.kind, row["id"], season)


def load_context(
    conn: sqlite3.Connection,
    unit: Unit,
    now: datetime,
    library: _Known | None = None,
    *,
    holds_waiting: bool = True,
) -> TitleContext:
    """The context of *unit*'s title as the store has it at *now*. *library* is what
    ``titles_known_by`` gives for its aliases, where several titles' are read at once. What a
    chosen copy waits for room for is ``active``, as if on its way, unless *holds_waiting* is off:
    a person's own choice may take its place.

    Raises ``UnknownTitle`` when the title is gone, ``NoProfile`` when it has no profile, and
    ``ValueError`` when its profile or overrides cannot be read.
    """
    ctx = (
        _movie(conn, unit, now, library)
        if unit.kind == "movie"
        else _series(conn, unit, now, library)
    )
    if not holds_waiting:
        return ctx
    held = (
        one.slots
        for one in state.waiting_choices(conn, now).values()
        if one.picked and (one.kind, one.title_id) == (unit.kind, unit.title_id)
    )
    return replace(ctx, active=ctx.active.union(*held))


def still_wanted(
    conn: sqlite3.Connection, ctx: TitleContext, slots: Iterable[int], now: datetime
) -> bool:
    """Whether what a release judged in *ctx* would be taken for is wanted as it was then: no
    other file has come for any of *slots*, and none is unwanted or stopped since."""
    try:
        # Names only judge releases, and reading every title's is slow under a write lock.
        fresh = load_context(conn, ctx.unit, now, library={})
    except (UnknownTitle, NoProfile):
        return False
    for slot in slots:
        there, judged = fresh.standings.get(slot), ctx.standings.get(slot)
        if there is not None and (judged is None or there.release_name != judged.release_name):
            return False
        if slot not in fresh.wanted or slot in fresh.stopped - ctx.stopped:
            return False
    return True


def aired_ids(conn: sqlite3.Connection, unit: Unit, now: datetime) -> frozenset[int]:
    """The episodes of *unit*'s show that may have aired by *now*; none for a movie."""
    if unit.kind == "movie":
        return frozenset()
    rows = conn.execute(
        "SELECT id, air_date_utc FROM engine_episodes WHERE series_id = ?",
        (unit.title_id,),
    ).fetchall()
    return frozenset(
        r["id"] for r in rows if (at := may_air_at(r["air_date_utc"])) is not None and at <= now
    )


def holds_unaired(unit: Unit, candidate: Candidate, aired: frozenset[int]) -> bool:
    """Whether a TV release that is not a season pack holds an episode not in *aired*."""
    return (
        unit.kind == "tv"
        and not candidate.season_pack
        and not aired.issuperset(candidate.episode_ids)
    )


def _profile_rows(
    conn: sqlite3.Connection, title: sqlite3.Row
) -> tuple[sqlite3.Row | None, sqlite3.Row | None]:
    def profile(profile_id: int | None) -> sqlite3.Row | None:
        if profile_id is None:
            return None
        found: sqlite3.Row | None = conn.execute(
            "SELECT * FROM engine_quality_profiles WHERE id = ?", (profile_id,)
        ).fetchone()
        return found

    library = conn.execute(
        "SELECT profile_id FROM engine_library_settings WHERE plex_library_id = ?",
        (title["plex_library_id"],),
    ).fetchone()
    return profile(library["profile_id"] if library else None), profile(title["profile_id"])


def name_keys(kind: Kind, text: str) -> set[str]:
    """The forms a name is looked up by: the store's, and the one the decision matches by."""
    own = normalise_title(text) if kind == "movie" else normalize_title(text)
    return {k for k in (normalise_alias(text), own) if k}


def titles_known_by(
    conn: sqlite3.Connection, kind: Kind, keys: Collection[str] | None = None
) -> dict[str, set[KnownName]]:
    """The names, by each of *keys* (see ``name_keys``), or by all, of the library's titles of the
    *kind* that are known by it, wanted or not, with or without their year or country."""
    found: dict[str, set[KnownName]] = {}
    if keys is not None and not keys:
        return found
    looked_for = None if keys is None else frozenset(keys)
    table = "engine_movies" if kind == "movie" else "engine_series"
    for title_id, year, name, alias, season in conn.execute(
        f"SELECT id, year, title, NULL, NULL FROM {table}"  # nosec B608
        " UNION ALL SELECT t.id, t.year, a.alias, a.alias, a.season_number"
        f" FROM engine_title_aliases a JOIN {table} t ON t.id = a.title_id WHERE a.kind = ?",
        ("movie" if kind == "movie" else "series",),
    ):
        forms = name_keys(kind, name)
        if (bare := bare_name(name, year)) != name:
            forms |= name_keys(kind, bare)
        forms |= {f"{form}{year}" for form in forms}
        for key in forms if looked_for is None else looked_for & forms:
            found.setdefault(key, set()).add(KnownName(kind, title_id, year, alias, season))
    return found


def _known_elsewhere(
    conn: sqlite3.Connection, unit: Unit
) -> Callable[[Collection[str]], set[KnownName]]:
    """Finds the names other titles of the library have that are one of those asked about. Every
    title is read at the first question."""
    library: dict[str, set[KnownName]] = {}

    def known(names: Collection[str]) -> set[KnownName]:
        if not library:
            library.update(titles_known_by(conn, unit.kind))
        found = (library.get(key, ()) for name in names for key in name_keys(unit.kind, name))
        return {n for them in found for n in them if n.title_id != unit.title_id}

    return known


def _group_is_of(conn: sqlite3.Connection, series_id: int) -> Callable[[str], str | None]:
    """Tells of which show the downloads by a release group were (``failures.groups_of_others``),
    read at the first question."""
    found: dict[str, str] | None = None

    def group_is_of(group: str) -> str | None:
        nonlocal found
        if found is None:
            found = failures.groups_of_others(conn, series_id)
        return found.get(group.casefold())

    return group_is_of


def _record_of(
    conn: sqlite3.Connection, ctx: TitleContext, series_type: SeriesType, now: datetime
) -> Callable[[str, int | None], GroupRecord | None]:
    """Tells how the downloads of a release group have gone where a slot is, read at the first
    question."""
    found: tuple[dict[tuple[str, int | None], GroupRecord], dict[int, int]] | None = None

    def record_of(group: str, slot: int | None) -> GroupRecord | None:
        nonlocal found
        if found is None:
            found = _group_records(conn, ctx, series_type, now)
        records, seasons = found
        return records.get((group, seasons.get(slot or 0)))

    return record_of


@lru_cache(maxsize=4096)  # a long show's downloads are read at every search
def _group_of(name: str, kind: Kind, series_type: SeriesType) -> str:
    return (parse_release(name, kind, series_type).release_group or "").casefold()


def _group_records(
    conn: sqlite3.Connection, ctx: TitleContext, series_type: SeriesType, now: datetime
) -> tuple[dict[tuple[str, int | None], GroupRecord], dict[int, int]]:
    """``GroupRecord`` by group and season, None for a film's, of every group with a download for
    the title; and the season of each of a show's episodes."""
    unit = ctx.unit
    seasons: dict[int, int] = {}
    asked: dict[int | None, str] = {}
    if unit.kind == "movie":
        row = conn.execute(
            "SELECT reset_at FROM engine_wanted_attempts WHERE kind = 'movie' AND title_id = ?",
            (unit.title_id,),
        ).fetchone()
        asked[None] = (row and row["reset_at"]) or ""
    else:
        asked.update(state.asked_anew(conn, unit.title_id).items())
        seasons = dict(
            conn.execute(
                "SELECT id, season_number FROM engine_episodes WHERE series_id = ?",
                (unit.title_id,),
            ).fetchall()
        )
    rows = conn.execute(
        "SELECT g.id, g.release_title, g.state, g.our_fault, g.last_error, g.state_since,"
        " COALESCE(i.episode_id, i.movie_id) AS slot"
        " FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
        " WHERE g.kind = ? AND g.title_id = ?",
        (unit.kind, unit.title_id),
    )
    failed: dict[tuple[str, int | None], set[int]] = {}
    dead: dict[tuple[str, int | None], dict[int, str]] = {}
    came: dict[tuple[str, int | None], set[int]] = {}
    for row in rows:
        group = _group_of(row["release_title"], unit.kind, series_type)
        if not group:  # releases that name no group have nothing in common
            continue
        season = seasons.get(row["slot"])
        key = group, season
        slots = failed.setdefault(key, set())
        its_fault = (
            row["state"] == "failed"
            and not row["our_fault"]
            and row["last_error"] not in failures.FORGIVEN_ONCE
        )
        if its_fault or name_key(row["release_title"]) in ctx.refused:
            slots.add(row["slot"])
        if row["state_since"] <= asked.get(season, ""):
            continue
        # A failed repair or unpack can also be a whole but broken post, so only this is sure.
        if its_fault and "deleted HEALTH" in (row["last_error"] or "").split("; "):
            dead.setdefault(key, {})[row["id"]] = row["state_since"]
        elif row["state"] in ("completed", "importing", "imported"):
            came.setdefault(key, set()).add(row["id"])
    records = {}
    for key, slots in failed.items():
        died = max(dead.get(key, {}).values(), default=None)
        if died and now - datetime.fromisoformat(died) >= TRY_AGAIN:
            died = None
        records[key] = GroupRecord(
            frozenset(slots), len(dead.get(key, ())), len(came.get(key, ())), died
        )
    return records, seasons


def _source(file: sqlite3.Row) -> tuple[str, int]:
    return file["release_title"] or "", file["size_bytes"]


def _base(
    conn: sqlite3.Connection, unit: Unit, title: sqlite3.Row, library: _Known | None
) -> TitleContext:
    """What a movie and a show share: names, ids and profiles, with nothing wanted yet."""
    profiles = base_and_merged(*_profile_rows(conn, title), title["profile_overrides"])
    if profiles is None:
        raise NoProfile(f"{title['title']} has no quality rules")
    alias_kind = "movie" if unit.kind == "movie" else "series"
    aliases = conn.execute(
        "SELECT alias, source FROM engine_title_aliases WHERE kind = ? AND title_id = ?"
        " AND season_number IS NULL ORDER BY id",
        (alias_kind, unit.title_id),
    ).fetchall()
    known = tuple(dict.fromkeys(a["alias"] for a in aliases))
    keys = {a: name_keys(unit.kind, a) for a in known}
    if library is None:
        library = titles_known_by(conn, unit.kind, set().union(*keys.values()))
    others = {
        a: frozenset(n for k in ks for n in library.get(k, ()) if n.title_id != unit.title_id)
        for a, ks in keys.items()
    }
    shared = {a: names for a, names in others.items() if names}
    # Releases go by the scene's own names, the one the title had when its folder was made, and its
    # original one.
    folder = normalise_alias(_ID_TAG.sub("", posixpath.basename(title["path"] or "")))

    def place(row: sqlite3.Row) -> int:
        name = normalise_alias(row["alias"])
        if row["source"] == "xem":
            return 0
        if row["source"] == "country":
            return 3  # only to know a post by: never asked for
        if folder in (name, f"{name}{title['year']}"):
            return 1
        return 2 if row["source"] == "original" else 3

    likely = sorted((a for a in aliases if a["alias"] not in shared and place(a) < 3), key=place)
    return TitleContext(
        unit=unit,
        names=(title["title"],),
        profile=profiles[0],
        merged=profiles[1],
        aliases=known,
        known_as=tuple(dict.fromkeys(a["alias"] for a in likely)),
        shared=shared,
        year=title["year"],
        tmdb_id=title["tmdb_id"],
        imdb_id=title["imdb_id"],
        original_language=title["original_language"],
        runtime_minutes=title["runtime_minutes"],
        refused=state.refused(conn, unit.kind, unit.title_id),
        chosen=frozenset(
            post
            for one in state.chosen_releases(conn, unit.kind, unit.title_id)
            for post in one["copies"]
        ),
        known_elsewhere=_known_elsewhere(conn, unit),
    )


def _chosen_grabs(conn: sqlite3.Connection, unit: Unit) -> dict[int, datetime]:
    """When each grab of the title that a person chose was made, by its id."""
    rows = conn.execute(
        "SELECT id, created_at FROM engine_grabs WHERE kind = ? AND title_id = ? AND picked = 1",
        (unit.kind, unit.title_id),
    )
    return {r["id"]: at for r in rows if (at := parse_iso_utc(r["created_at"])) is not None}


def _standing(file: sqlite3.Row, base: TitleContext, *, titled: bool = False) -> Standing:
    mark = file["other_show_state"]
    standing = file_standing(file, base.merged, base.original_language, titled=titled)
    name = file["release_title"]
    # Stored as a TV recording for want of a source: else a like copy would replace it as better.
    if base.series_type == "anime" and name and standing.quality.source is Source.TV:
        read = parse_release(name, "tv", "anime").quality
        if read.source is Source.WEBDL and read.resolution == standing.quality.resolution:
            standing = replace(standing, quality=read)
    return replace(
        standing,
        unknown_gives_way=file["imported_from_grab_id"] is not None,
        left_alone=mark == namesakes.KEPT,
        length=file["length_seconds"] if base.unit.kind == "tv" else None,
    )


def _title(conn: sqlite3.Connection, table: str, unit: Unit) -> sqlite3.Row:
    row: sqlite3.Row | None = conn.execute(
        f"SELECT * FROM {table} WHERE id = ?", (unit.title_id,)
    ).fetchone()
    if row is None:
        raise UnknownTitle(f"no {unit.kind} {unit.title_id}")
    return row


def release_years(stored: str | None) -> frozenset[int]:
    """The years a film's row keeps of its release dates."""
    return frozenset(int(year) for year in (stored or "").split(",") if year)


def _movie(
    conn: sqlite3.Connection, unit: Unit, now: datetime, library: _Known | None
) -> TitleContext:
    movie = _title(conn, "engine_movies", unit)
    base = _base(conn, unit, movie, library)
    slot = movie["id"]
    evicted = movie["evicted_at"] is not None
    standings: dict[int, Standing] = {}
    stopped: set[int] = set()
    mistaken: frozenset[int] = frozenset()
    sources: dict[int, tuple[str, int]] = {}
    chosen_at: dict[int, datetime] = {}
    if movie["file_id"] is not None:
        file = conn.execute(
            "SELECT * FROM engine_movie_files WHERE id = ?", (movie["file_id"],)
        ).fetchone()
        if file is not None:
            sources[slot] = _source(file)
        if file is not None and file["other_show_state"] in namesakes.NOT_THERE:
            mistaken = frozenset({slot})
        elif file is not None:
            standings[slot] = _standing(file, base)
            if file["upgrades_stopped"]:
                stopped.add(slot)
            if at := _chosen_grabs(conn, unit).get(file["imported_from_grab_id"]):
                chosen_at[slot] = at
    active = conn.execute(
        "SELECT 1 FROM engine_grab_items WHERE active = 1 AND movie_id = ? LIMIT 1", (slot,)
    ).fetchone()
    film, *others = namesakes.films(conn, slot)
    years = {movie["year"], *(o.year for o in others)}
    dated_home = conn.execute(
        "SELECT 1 FROM engine_meta WHERE key = ?", (f"{_HOME_DATE_KNOWN}{slot}",)
    ).fetchone()
    released = parse_iso_utc(movie["release_date"])
    return replace(
        base,
        home_at=released if dated_home else None,
        out_at=released if dated_home or not released else released + _HOME_BY,
        record_of=_record_of(conn, base, base.series_type, now),
        read_at=now,
        show=film,
        namesakes=tuple(others),
        # A release a year off can be another film of the name that the library does not
        # hold: no file is worth replacing on that.
        release_years=release_years(movie["release_years"])
        if movie["file_id"] is None
        else frozenset(),
        # The film's own is among them where another of its year is known.
        namesake_years=None if None in years else frozenset(o.year for o in others if o.year),
        wanted=frozenset({slot}) if movie["monitored"] and not evicted else frozenset(),
        evicted=frozenset({slot}) if evicted else frozenset(),
        standings=standings,
        mistaken=mistaken,
        sources=sources,
        active=frozenset({slot}) if active else frozenset(),
        stopped=frozenset(stopped),
        chosen_at=chosen_at,
    )


def _series(
    conn: sqlite3.Connection, unit: Unit, now: datetime, library: _Known | None
) -> TitleContext:
    series = _title(conn, "engine_series", unit)
    base = replace(
        _base(conn, unit, series, library),
        series_type=cast(SeriesType, series["series_type"]),
    )
    seasons = {
        r["season_number"]: r
        for r in conn.execute(
            "SELECT * FROM engine_seasons WHERE series_id = ?", (unit.title_id,)
        ).fetchall()
    }
    files = {
        r["id"]: r
        for r in conn.execute(
            "SELECT * FROM engine_episode_files WHERE series_id = ?", (unit.title_id,)
        ).fetchall()
    }
    active = {
        r[0]
        for r in conn.execute(
            "SELECT i.episode_id FROM engine_grab_items i JOIN engine_episodes e"
            " ON e.id = i.episode_id WHERE i.active = 1 AND e.series_id = ?",
            (unit.title_id,),
        ).fetchall()
    }
    rows = conn.execute(
        "SELECT * FROM engine_episodes WHERE series_id = ?"
        " ORDER BY season_number, episode_number, id",
        (unit.title_id,),
    ).fetchall()
    daily = airs_daily(conn, series, rows)
    by_date = posted_by_date(conn, series, daily=daily)
    show = namesakes.show_of(series, rows, base.aliases)
    places: defaultdict[int, list[tuple[int, int]]] = defaultdict(list)
    for r in rows:
        places[r["file_id"]].append((r["season_number"], r["episode_number"]))
    episodes: list[Episode] = []
    wanted: set[int] = set()
    evicted: set[int] = set()
    dropped: set[int] = set()
    standings: dict[int, Standing] = {}
    stopped: set[int] = set()
    mistaken: set[int] = set()
    dubbed: set[int] = set()
    sources: dict[int, tuple[str, int]] = {}
    chosen_grabs = _chosen_grabs(conn, unit)
    chosen_at: dict[int, datetime] = {}
    listed = {
        (r["season_number"], r["episode_number"]) for r in rows if r["gone_from_source_at"] is None
    }
    for row in rows:
        season = seasons.get(row["season_number"])
        evicted_season = season is not None and season["evicted_at"] is not None
        looked_for = (
            row["gone_from_source_at"] is None
            or row["numbering_settled"]
            or series["numbering_source"] == "frozen"
            or all(number != row["season_number"] for number, _ in listed)
        )
        asked = bool(
            series["monitored"]
            and season is not None
            and season["monitored"]
            and row["monitored"]
            and not row["numbering_review"]
            and looked_for
        )
        if row["gone_from_source_at"] is not None and (
            # A listed episode has the number, so releases under it are that one's.
            (row["season_number"], row["episode_number"]) in listed
            # Nothing lists it, nobody has or wants it: a season pack need not hold it.
            or (row["file_id"] is None and not asked and not evicted_season)
        ):
            continue
        aired = aired_at(row["air_date_utc"])
        episodes.append(
            Episode(
                id=row["id"],
                season=row["season_number"],
                number=row["episode_number"],
                absolute=row["absolute_number"],
                scene_season=row["scene_season"],
                scene_number=row["scene_episode"],
                scene_absolute=row["scene_absolute"],
                # One the source lacks and never dated holds no pack back: it may never
                # be dated.
                aired=row["gone_from_source_at"] is not None
                if aired is None
                else aired <= now + AIRS_SOON,
                asked_days=asked_days(row) if by_date else (),
                aired_at=may_air_at(row["air_date_utc"]),
                title=row["title"],
                year=int(day[:4])
                if (day := row["aired_on"] or row["air_date_utc"] or "")[:4].isdigit()
                else None,
            )
        )
        if not looked_for:
            dropped.add(row["id"])
        if evicted_season:
            evicted.add(row["id"])
        elif asked:
            wanted.add(row["id"])
        file = files.get(row["file_id"])
        if file is not None:
            sources[row["id"]] = _source(file)
        if file is not None and file["other_show_state"] in namesakes.NOT_THERE:
            mistaken.add(row["id"])
            if file["other_show_why"] == namesakes.DUBBED:
                dubbed.add(row["id"])
        elif file is not None:
            titled = show.names_a_language(places[row["file_id"]])
            standings[row["id"]] = _standing(file, base, titled=titled)
            if file["upgrades_stopped"]:
                stopped.add(row["id"])
            if at := chosen_grabs.get(file["imported_from_grab_id"]):
                chosen_at[row["id"]] = at
    return replace(
        base,
        tvdb_id=series["tvdb_id"],
        show=show,
        daily=daily,
        namesakes=namesakes.namesakes(conn, unit.title_id),
        record_of=_record_of(conn, base, series["series_type"], now),
        read_at=now,
        # The first season is numbered alike by the sources and by releases. A frozen series
        # takes no new episode while XEM is silent, and its stored numbers need no XEM.
        awaiting_xem=frozenset(e.id for e in episodes if e.scene_season is None and e.season != 1)
        if series["numbering_source"] != "frozen" and awaits_xem(conn, unit.title_id)
        else frozenset(),
        episodes=tuple(episodes),
        wanted=frozenset(wanted),
        evicted=frozenset(evicted),
        dropped=frozenset(dropped),
        standings=standings,
        mistaken=frozenset(mistaken),
        dubbed=frozenset(dubbed),
        sources=sources,
        group_is_of=_group_is_of(conn, unit.title_id),
        active=frozenset(active),
        stopped=frozenset(stopped),
        chosen_at=chosen_at,
    )
