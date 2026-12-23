"""The titles of one name: which they are, and the files of one show that lie under another.

Two shows are namesakes when a name of one, its title or an alias, is one of the other's once folded,
a year or a country in brackets aside, and so are two films of about the same year. Those in the library are found among its titles; those outside it are learned from the
metadata source with a title's refresh, and kept with what tells their episodes apart. Both are
kept in ``engine_meta``, one row for a series, so a search reads one row and no title is compared
with every other. A film's namesakes in the library are looked for among the films of its years as it
is asked for.

``look_over`` finds the files that are another show's (``decide.whose``), or may be, however they
came in. ``replace_wrong`` has those replaced that surely are, a few at a time: only then does one
count as no file, for the right copy to replace it. The rest are left as they are. A name proves nothing by itself, since
a disc may carry any year. A length alone proves nothing either where the show itself runs so, for
the guide may be wrong about it.

A show that has one file of another's may have many: the rest of its lengths are read at once.
"""

from __future__ import annotations

import json
import logging
import os
import posixpath
import re
import sqlite3
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from mediaman.domain.engine.decide.reading import read_series
from mediaman.domain.engine.decide.types import Episode, Unit
from mediaman.domain.engine.decide.whose import (
    Place,
    Says,
    Show,
    Told,
    Whose,
    as_posted,
    fits,
    forms_of,
    going_by,
    places_in,
    places_titled,
    runs_as,
    together,
    twice,
    whose_name,
)
from mediaman.domain.engine.importing.sample import NotAVideo, RuntimeReader, read_runtime
from mediaman.domain.engine.library import presence, store
from mediaman.domain.engine.metadata.schedule import ENDED
from mediaman.domain.engine.release.parse_tv import ParsedSeries, parse_series
from mediaman.domain.engine.state import (
    own_transaction,
    wrong_copies,
)
from mediaman.shared.time import now_iso

logger = logging.getLogger(__name__)

_KEY = "namesakes:"
_FILM_KEY = "film_namesakes:"
#: In engine_meta, the last file whose length a look read: the next goes on after it, so that files
#: that cannot be read never keep the others waiting.
_READ_UP_TO = "namesakes_read_up_to"
#: Set while the files are to be judged again soon, without waiting for the hourly look.
_DUE = "namesakes_due"
#: Of what is kept of a series: all its lengths were read since a file of it seemed another show's.
_READ_THROUGH = "read_through"
#: The most files whose length one look reads; the rest wait for the next, but for those of a show
#: that has a file of another's.
READS_PER_LOOK = 20
#: How many files are looked at to see how long the show itself runs, and how far two lengths may
#: be apart.
_BESIDE, _ALIKE = 12, 0.15
#: How many titles of another show the files of a season carry before those count among its files,
#: and how many files of a release group, before it is known by them.
_TITLES_ENOUGH = 5
#: How a file is named when it is filed ("Show - S01E02 - Title"): the title is of the episode it was
#: filed as, whatever it is.
_FILED = re.compile(r" - (?:S\d+E\d+[-E\d]*|\d{4}-\d{2}-\d{2}) - ", re.I)
#: How long a disk rests after so many files of such a show.
_REST_S = 15

# What is known of a file that is, or may be, another show's (other_show_state).
#: Its length shows it, and the other show has its own.
HAS_OWN = "replace"
#: Its length shows it, and it is the only copy of it the other show has in the library.
LACKS = "lacks"
#: It seems another show's, by its name or length, and that show is not in the library.
OUTSIDE = "outside"
#: Its name says another show, its length this one.
LENGTH = "length"
#: Its name says this show, its length another.
RUNS = "runs"
#: Its name says another show, and its length says nothing.
UNSURE = "unsure"
#: Its names have signs of this show and of another.
TORN = "torn"
#: Nothing tells whose it is, among files of its season that are mostly the other show's.
BESIDE = "beside"
#: No state but why a file has none (other_show_why): it was moved from the show it is noted with, so
#: that one is out of the question.
MOVED = "moved"
#: It runs as long as two episodes of this show, and as one of the other.
DOUBLE = "double"
#: No other show's: its release is tagged in languages nobody asked for (``library.dubbed``).
DUBBED = "dubbed"
#: It was fetched for want of a file, and nothing showed whose it is; the only one a film's file
#: can be.
TAKEN = "taken"
#: It is being replaced, and a person wants it kept.
ASKED, KEPT = "asked", "kept"
#: The same of one that was taken.
AGAIN = "again"
#: The files that count as none, so that the right ones are looked for.
NOT_THERE = (ASKED, AGAIN)
NOT_THERE_SQL = "SELECT id FROM engine_episode_files WHERE other_show_state IN ('asked', 'again')"
FILMS_NOT_THERE_SQL = "SELECT id FROM engine_movie_files WHERE other_show_state = 'again'"
#: Those with something against them, each a question of its own.
AGAINST = (HAS_OWN, LACKS, OUTSIDE, LENGTH, RUNS, UNSURE, TORN, BESIDE)
#: Those that are surely another show's.
SURE = (HAS_OWN, LACKS, OUTSIDE)
#: The most episodes of a show whose files are replaced at once, so that a wrong guess shows on few.
AT_ONCE = 5
#: How many wrong copies are fetched for an episode that has a file before it is left with that.
TRIES = 3
#: How long a file nobody offers the right copy for is left before it is looked for again.
REST = timedelta(days=7)
#: The most searches of a season in a day for a file whose turn has come: later ones wait.
SEARCHES_A_DAY = 3
#: The key in engine_meta of the episodes of a show whose files were, or are, replaced as wrong.
_REPLACED = "replaced_files:"
#: The key of whose turn it is among them: ``turns``.
_TURNS = "replacing:"
#: Of a file f: it is the show's own as far as anyone knows, whatever its language.
OWN_SQL = f"(f.other_show_state IS NULL OR f.other_show_state = '{DUBBED}' OR f.other_show_why = '{DUBBED}')"
# --- Which shows are namesakes --------------------------------------------


def _kept(conn: sqlite3.Connection, title_id: int, key: str = _KEY) -> dict[str, Any]:
    row = conn.execute(
        "SELECT value FROM engine_meta WHERE key = ?", (f"{key}{title_id}",)
    ).fetchone()
    return json.loads(row[0]) if row else {}


def _keep(conn: sqlite3.Connection, title_id: int, kept: dict[str, Any], key: str = _KEY) -> None:
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (f"{key}{title_id}", json.dumps(kept, ensure_ascii=False)),
    )


def _aliases(conn: sqlite3.Connection, kind: str, title_id: int) -> tuple[str, ...]:
    return tuple(
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT alias FROM engine_title_aliases WHERE kind = ? AND title_id = ?",
            (kind, title_id),
        )
    )


def show_of(
    series: sqlite3.Row, episodes: Iterable[sqlite3.Row], names: tuple[str, ...] = ()
) -> Show:
    """A series of the library with its *episodes*, known by *names* too, as ``whose`` compares
    shows."""
    told: dict[Place, Told] = {}
    for e in episodes:
        place = (e["season_number"], e["episode_number"])
        # A number the source dropped and gave again: the episode it lists now wins.
        if place not in told or e["gone_from_source_at"] is None:
            day = e["aired_on"]
            aired = day or e["air_date_utc"]
            told[place] = Told(e["title"], aired, e["runtime_minutes"], sure=day is not None)
    return Show(
        title=series["title"],
        year=series["year"],
        minutes=series["runtime_minutes"],
        episodes=told,
        tmdb_id=series["tmdb_id"],
        tvdb_id=series["tvdb_id"],
        imdb_id=series["imdb_id"],
        series_id=series["id"],
        names=names,
        ended=(series["status"] or "").lower() in ENDED,
    )


def numbers_of(episodes: Iterable[sqlite3.Row]) -> tuple[Episode, ...]:
    """The numbers of *episodes*, as ``read_series`` reads a name by them."""
    return tuple(
        Episode(
            id=e["id"],
            season=e["season_number"],
            number=e["episode_number"],
            absolute=e["absolute_number"],
            scene_season=e["scene_season"],
            scene_number=e["scene_episode"],
            scene_absolute=e["scene_absolute"],
        )
        for e in episodes
    )


def film_of(movie: sqlite3.Row, names: tuple[str, ...]) -> Show:
    """A film of the library, known by *names* too, as ``whose`` compares films."""
    return Show(
        title=movie["title"],
        year=movie["year"],
        minutes=movie["runtime_minutes"],
        tmdb_id=movie["tmdb_id"],
        imdb_id=movie["imdb_id"],
        names=names,
        film=True,
    )


def films(conn: sqlite3.Connection, movie_id: int) -> tuple[Show, ...]:
    """The film, then the others known by one of its names, those in the library first, whose year
    is near enough for a release to be of either; empty for no such film."""
    movie = store.get_movie(conn, movie_id)
    if movie is None:
        return ()
    ours = film_of(movie, _aliases(conn, "movie", movie_id))
    here = [
        film_of(row, _aliases(conn, "movie", row["id"]))
        for row in conn.execute(
            "SELECT * FROM engine_movies WHERE id != :id"
            " AND (:year IS NULL OR year IS NULL OR year BETWEEN :year - 2 AND :year + 2)"
            " ORDER BY id",
            {"id": movie_id, "year": movie["year"]},
        ).fetchall()
    ]
    names = (ours.title, *ours.names)
    held = {film.tmdb_id for film in here}
    others = (
        _told(o, movie["original_language"])
        for o in _kept(conn, movie_id, _FILM_KEY).get("others", ())
    )
    return (
        ours,
        *(film for film in here if film.goes_by(names)),
        *(film for film in others if film.tmdb_id not in held and film.goes_by(names)),
    )


def load_show(conn: sqlite3.Connection, series_id: int) -> Show | None:
    series = store.get_series(conn, series_id)
    if series is None:
        return None
    return show_of(
        series, store.list_episodes(conn, series_id), _aliases(conn, "series", series_id)
    )


def namesakes(conn: sqlite3.Connection, series_id: int) -> tuple[Show, ...]:
    """The other shows of the series' name, those in the library first."""
    kept = _kept(conn, series_id)
    here = [show for i in kept.get("library", ()) if (show := load_show(conn, i)) is not None]
    series = store.get_series(conn, series_id)
    language = series["original_language"] if series else None
    told = {s.tmdb_id: s for s in (_told(o, language) for o in kept.get("others", ()))}
    # One just added has no episodes read yet: what the source told of it stands for it till then.
    here = [show if show.episodes else told.get(show.tmdb_id, show) for show in here]
    held = {show.tmdb_id for show in here}
    return (*here, *(s for s in told.values() if s.tmdb_id not in held))


def _told(other: dict[str, Any], language: str | None) -> Show:
    """A namesake as it was kept, its names written out as posts of *language* write them, which
    is the language of the title it shares them with."""
    episodes = {(s, n): Told(title, aired, m) for s, n, title, aired, m in other["episodes"]}
    names = other.get("names", ())
    written = (as_posted(n, language) for n in (other["title"], *names))
    return Show(
        title=other["title"],
        year=other["year"],
        minutes=other["minutes"],
        episodes=episodes,
        tmdb_id=other["tmdb_id"],
        tvdb_id=other["tvdb_id"],
        imdb_id=other["imdb_id"],
        # One kept before its other names and films were has neither.
        names=tuple(dict.fromkeys((*names, *(w for w in written if w != other["title"])))),
        film=other.get("film", False),
        ended=bool(other.get("ended")),
    )


def learned(
    conn: sqlite3.Connection, title_id: int, *, film: bool = False
) -> tuple[str | None, dict[int, Any]]:
    """When the source was last asked for the namesakes of the series, or the *film*, and those it
    gave that the library lacked, as they are kept, by TMDB id."""
    kept = _kept(conn, title_id, _FILM_KEY if film else _KEY)
    return kept.get("asked"), {other["tmdb_id"]: other for other in kept.get("others", ())}


def as_kept(show: Show, *, ended: bool) -> dict[str, Any]:
    """*show*, which the library lacks, as ``learn`` keeps it."""
    return {
        "tmdb_id": show.tmdb_id,
        "tvdb_id": show.tvdb_id,
        "imdb_id": show.imdb_id,
        "title": show.title,
        "year": show.year,
        "minutes": show.minutes,
        "names": list(show.names),
        "film": show.film,
        "ended": ended,
        "episodes": [[*place, t.title, t.aired, t.minutes] for place, t in show.episodes.items()],
    }


def learn(
    conn: sqlite3.Connection, series_id: int, others: Sequence[dict[str, Any]], now: str
) -> None:
    """Keep what the source gave of the series' namesakes outside the library, and find those in
    it, which a title just added may be the first of."""
    kept = _kept(conn, series_id)
    _keep(conn, series_id, {**kept, "asked": now, "others": list(others)})
    if kept.get("others", []) != list(others):
        judge_soon(conn)
    link(conn)


def learn_films(
    conn: sqlite3.Connection, movie_id: int, others: Sequence[dict[str, Any]], now: str
) -> None:
    """Keep what the source gave of the film's namesakes."""
    _keep(conn, movie_id, {"asked": now, "others": list(others)}, _FILM_KEY)


def films_asked(conn: sqlite3.Connection) -> set[int]:
    """The films whose namesakes the source was asked for."""
    keys = conn.execute(
        "SELECT key FROM engine_meta WHERE key >= ? AND key < ?", (_FILM_KEY, _FILM_KEY[:-1] + ";")
    )
    return {int(key.removeprefix(_FILM_KEY)) for (key,) in keys}


def link(conn: sqlite3.Connection) -> list[int]:
    """Note which shows of the library share a name; returns every series with a namesake, in the
    library or outside it. Writes only what changed."""
    named: dict[str, set[int]] = defaultdict(set)
    known: dict[int, set[str]] = defaultdict(set)
    for series_id, year, name in conn.execute(
        "SELECT id, year, title FROM engine_series UNION"
        " SELECT s.id, s.year, a.alias FROM engine_title_aliases a"
        " JOIN engine_series s ON s.id = a.title_id WHERE a.kind = 'series'"
    ):
        for folded in forms_of(name, year):
            named[folded].add(series_id)
            known[series_id].add(folded)
    kept = {
        int(key.removeprefix(_KEY)): json.loads(value)
        for key, value in conn.execute(
            "SELECT key, value FROM engine_meta WHERE key >= ? AND key < ?",
            (_KEY, _KEY[:-1] + ";"),
        )
    }
    found = []
    for series_id in sorted(known):
        was = kept.get(series_id, {})
        library = sorted(set().union(*(named[n] for n in known[series_id])) - {series_id})
        if was.get("library", []) != library:
            _keep(conn, series_id, {**was, "library": library})
            judge_soon(conn)
        if library or was.get("others"):
            found.append(series_id)
    return found


def judge_soon(conn: sqlite3.Connection, series_id: int | None = None) -> None:
    """Have the files judged again soon, as something that judges them has changed; with
    *series_id*, only where that show shares its name with another."""
    if series_id is not None:
        kept = _kept(conn, series_id)
        if not (kept.get("library") or kept.get("others")):
            return
    conn.execute("INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, '1')", (_DUE,))


def take_due(conn: sqlite3.Connection) -> bool:
    """Whether the files are to be judged again, which the caller then does."""
    with own_transaction(conn):
        return conn.execute("DELETE FROM engine_meta WHERE key = ?", (_DUE,)).rowcount > 0


# --- Files of another show ------------------------------------------------


@dataclass(frozen=True)
class File:
    """A file of a show with namesakes."""

    row: sqlite3.Row
    path: Path
    ours: Show
    places: frozenset[Place]
    #: What its release and its own name say, in the order they are gone by.
    names: tuple[ParsedSeries, ...]
    #: The show a name says it is of; None where none says any.
    named: Show | None
    #: The shows it may be of where no name says so.
    among: tuple[Show, ...]
    #: Whether its release name proves it this show's, or the title it was filed with speaks for that.
    proved: bool
    #: Whether a name has the title of that very episode of this show, or of the one *named*, alone:
    #: whose it is is sure, however long it runs.
    titled: bool = False
    #: The one of *among* whose episode a name has the title of, though this show gives it another.
    leans: Show | None = None
    #: That title is a sign alone, as a guide it speaks against has none there.
    sign: bool = False
    #: That title is one many shows use: it counts beside others alone.
    common: bool = False
    #: The one *named* is so only by the start of a title: how long it runs goes first.
    loose: bool = False
    #: Its names say as much against the one *named* as for it. With *titled* no length settles it.
    torn: bool = False

    @property
    def said(self) -> bool:
        """Whether a person has said whose it is, or chose its release."""
        return self.row["picked"] or self.row["other_show_state"] in (ASKED, AGAIN, KEPT)

    @property
    def kept(self) -> bool:
        """Whether a person has said that it is this show's."""
        row = self.row
        if row["other_show_state"] is None:
            return row["other_show_why"] in (BESIDE, MOVED)
        return bool(row["other_show_state"] == KEPT)

    def is_settled(self, label: str | None) -> bool:
        """Whether a person's answer took the show of that *label* out of the question."""
        row = self.row
        if row["other_show_state"] is not None or row["other_show_why"] != MOVED:
            return False
        return label is None or label == row["other_show"]

    @property
    def length_tells(self) -> bool:
        """Whether how long it runs may show it to be another's, or must clear it of that."""
        if self.titled:
            return False  # nor does one settle what its names contradict
        return self.named is not None or any(_differ(self, other) for other in self.among)

    def theirs(self, other: Show) -> Collection[Place]:
        """Where *other* has what the names give."""
        return places_in(other, self.names, self.places)


def _rest(should_stop: Callable[[], bool]) -> None:
    for _ in range(_REST_S):
        if should_stop():
            return
        time.sleep(1)


def look_over(
    conn: sqlite3.Connection,
    *,
    read: RuntimeReader = read_runtime,
    should_stop: Callable[[], bool] = lambda: False,
) -> int:
    """Look at the files of every show with a namesake and note those that are another show's, or
    may be; returns how many are new. How long one runs is read once and kept, at most
    ``READS_PER_LOOK`` files a look; one that cannot be read, or whose disk is away, waits for a
    later look. All the lengths of a show that has a file of another's are read once that is seen.
    Where no show has a namesake no file is looked at."""
    with own_transaction(conn):
        shows = link(conn)
    files: list[File] = []
    away = {title_id for kind, title_id in presence.titles_away(conn) if kind == "tv"}
    for series_id in shows:
        if should_stop():
            return 0
        if series_id not in away:
            files += _files_in_question(conn, series_id)
    lengths = _read_a_few(conn, files, read, should_stop)
    new = _judge_all(conn, files, lengths, away, read, should_stop)
    del files
    for series_id in _suspects(conn) & set(shows) - away:
        new += _read_through(conn, series_id, away, read, should_stop)
        new += _judge_beside(conn, series_id)
    return new


def _is_foreign(file: File) -> bool:
    """Whether it is surely another show's."""
    if file.sign or file.kept:
        return False
    if file.row["other_show_state"] in SURE:
        return True
    return file.titled and file.named is not None and not file.torn


def _titles_carried(files: Iterable[File]) -> set[str]:
    """The titles of another show's episodes that the names of *files* are a sign of."""
    return {
        (file.named.episodes[place].title or "").casefold()
        for file in files
        if file.sign and not (file.common or file.torn or file.kept) and file.named is not None
        for place in file.theirs(file.named)
        if place in file.named.episodes
    }


def _has_support(files: Iterable[File], season: int) -> bool:
    """Whether so many files of the season carry titles of another show that how long one runs, by
    guides that are rough about it, speaks against none of them."""
    there = (f for f in files if any(s == season for s, _ in f.places))
    return len(_titles_carried(there)) >= _TITLES_ENOUGH


def _mostly_foreign(files: Iterable[File], season: int) -> bool:
    """Whether most of the *files* of the season are another show's, surely or, where their names
    carry enough of its titles, by that sign."""
    there = [f for f in files if any(s == season for s, _ in f.places)]
    signs = [f for f in there if f.sign and not (f.common or f.kept) and f.named is not None]
    foreign = sum(map(_is_foreign, there))
    if len(_titles_carried(signs)) >= _TITLES_ENOUGH:
        foreign += len(signs)
    return foreign * 2 > len(there)


def _group(file: File) -> str:
    return (file.row["release_group"] or "").casefold()


def _groups(files: Iterable[File]) -> tuple[dict[str, str], set[str]]:
    """The release groups whose files here are another show's as far as their titles tell, enough of
    them and none of this show's, with that show; and those known from this show's alone."""
    foreign: dict[str, Counter[str]] = defaultdict(Counter)
    ours = set()
    for file in files:
        if not (group := _group(file)):
            continue
        if file.kept or file.proved:
            ours.add(group)
        elif (
            file.named is not None and (file.titled or file.sign) and not (file.common or file.torn)
        ):
            foreign[group][file.named.label] += 1
    most = {group: labels.most_common(1)[0] for group, labels in foreign.items()}
    theirs = {g: label for g, (label, n) in most.items() if n >= _TITLES_ENOUGH and g not in ours}
    return theirs, ours - foreign.keys()


def _judge_beside(conn: sqlite3.Connection, series_id: int) -> int:
    """Mark the files nothing tells the show of in a season whose files are mostly another's, and take
    that off one that is told since. It stays when the others have gone: it is no more this show's
    for that. Returns how many are new."""
    files, new = files_of(conn, series_id), 0
    others = {o.label: o for o in namesakes(conn, series_id)}
    foreign: dict[int, Counter[str]] = defaultdict(Counter)
    for file in files:
        if file.row["other_show"] and file.row["other_show_state"] in SURE:
            foreign[min(file.places)[0]][file.row["other_show"]] += 1
    whose = {
        season: labels.most_common(1)[0][0]
        for season, labels in foreign.items()
        if _mostly_foreign(files, season)
    }
    by_group, own_groups = _groups(files)
    supported = {s for s in {min(f.places)[0] for f in files} if _has_support(files, s)}
    for file in files:
        state, season = file.row["other_show_state"], min(file.places)[0]
        if file.said or state not in (None, BESIDE):
            continue
        if state is None and file.kept:
            continue
        group = _group(file)
        label = file.row["other_show"] if state else by_group.get(group) or whose.get(season)
        if label is None or (state is None and group in own_groups):
            continue
        other, length = others.get(label), file.row["length_seconds"]
        ours = other is None or file.proved
        if other is not None and not ours:
            # What it has no episode for cannot be its.
            ours = not any(place in other.episodes for place in file.places)
            if (
                not ours
                and not state
                and file.length_tells
                and season not in supported
                and group not in by_group
            ):
                if length is None:
                    continue
                there = file.theirs(other)
                ours = runs_as(length, file.ours, file.places, other, there) is Says.OURS
        if ours and state:
            _note(conn, file.row, None, None)
        elif not ours and not state:
            _note(conn, file.row, label, BESIDE)
            new += 1
    return new


def _suspects(conn: sqlite3.Connection) -> set[int]:
    """The shows that have a file of another's, or seem to."""
    marks = ", ".join("?" for _ in AGAINST)
    found = conn.execute(
        "SELECT DISTINCT f.series_id FROM engine_episode_files f JOIN engine_episodes e"
        f" ON e.file_id = f.id WHERE f.other_show_state IN ({marks})",
        AGAINST,
    )
    return {series_id for (series_id,) in found}


def _read_through(
    conn: sqlite3.Connection,
    series_id: int,
    away: Collection[int],
    read: RuntimeReader,
    should_stop: Callable[[], bool],
) -> int:
    """Read every length of the show not read yet, a few at a time, and judge its files, once; one
    that cannot be read is not waited for. Returns how many are new."""
    if _kept(conn, series_id).get(_READ_THROUGH):
        return 0
    files = _files_in_question(conn, series_id)
    unread = [f for f in files if f.row["length_seconds"] is None and f.path.is_file()]
    lengths: dict[int, float] = {}
    for start in range(0, len(unread), READS_PER_LOOK):
        if start:
            _rest(should_stop)
        lengths |= _read_lengths(conn, unread[start : start + READS_PER_LOOK], read, should_stop)
        if should_stop():
            return 0
    new = _judge_all(conn, files, lengths, away, read, should_stop)
    if not should_stop():
        with own_transaction(conn):
            _keep(conn, series_id, {**_kept(conn, series_id), _READ_THROUGH: True})
    return new


def _judge_all(
    conn: sqlite3.Connection,
    files: Iterable[File],
    lengths: Mapping[int, float],
    away: Collection[int],
    read: RuntimeReader,
    should_stop: Callable[[], bool],
) -> int:
    new = 0
    #: Of the show last asked for, every file: its files are judged one after another.
    whole: tuple[int, list[File]] = (0, [])
    for file in files:
        if should_stop():
            break
        was = file.row["other_show_state"]
        length = file.row["length_seconds"] or lengths.get(file.row["id"])
        rivals = (*file.among, *([file.named] if file.named else []))
        if any(other.series_id in away for other in rivals):
            continue
        if length is None and not file.titled:
            continue
        other, now = _judge(conn, file, length or 0)
        series_id = file.row["series_id"]
        if whole[0] != series_id and (file.sign or file.named is None) and other is not None:
            whole = series_id, files_of(conn, series_id)
        if file.sign and other is not None and now in (LENGTH, UNSURE):
            # Once it was the other's by its season it stays so, as the rest are moved away.
            if was in SURE and other.label == file.row["other_show"]:
                continue
            if _has_support(whole[1], min(file.places)[0]):
                now = _what_of(conn, file, other)
        if other is not None and length and file.named is None and file.leans is None:
            show = (f for f in whole[1] if f.row["id"] != file.row["id"])
            if runs_so_itself(
                conn, show, file.places, other, length, read=read, should_stop=should_stop
            ):
                other = now = None
            if should_stop():
                break  # perhaps before all was read that speaks
        label = None if other is None else other.label
        if file.is_settled(label):
            continue
        if was in (TAKEN, BESIDE, DUBBED) and now not in AGAINST:
            continue  # as little tells of it as when it came, or what is beside it is judged after
        changed = (now, label) != (was, file.row["other_show"])
        if changed and _note(conn, file.row, label, now) and was in (None, DUBBED):
            new += 1
            logger.info("%s may be of %s: %s", file.row["release_title"], label, now)
    return new


def runs_so_itself(
    conn: sqlite3.Connection,
    show: Iterable[File],
    places: Collection[Place],
    other: Show,
    length: float,
    *,
    read: RuntimeReader,
    should_stop: Callable[[], bool] = lambda: False,
) -> bool:
    """Whether a file at *places* that runs *length*, which alone speaks for *other*, runs as the
    show itself does, though its guide says otherwise: most of the files of its season nearest to
    it that are surely the show's run so, and two at least. *show* is its other files."""
    show, [(season, number), *_] = list(show), sorted(places)
    foreign = _mostly_foreign(show, season)
    beside = []
    for file in show:
        # One that a person has replaced as it is wrong tells nothing.
        if file.row["other_show_state"] in NOT_THERE:
            continue
        if file.named is None and len(file.places) == 1:
            [(its, at)] = file.places
            if its == season:
                beside.append((abs(at - number), file))
    near = [file for _, file in sorted(beside, key=lambda one: one[0])[:_BESIDE]]
    unread = [f for f in near if f.row["length_seconds"] is None and f.path.is_file()]
    found = _read_lengths(conn, unread, read, should_stop)
    runs = [(f, f.row["length_seconds"] or found.get(f.row["id"])) for f in near]
    # Its name says so, the guide is right about it, or the other show has no such episode and will
    # have none; one with a title of the other's says nothing, whatever its number, and nor does
    # one among files that are mostly not the show's.
    sure = [
        seconds
        for f, seconds in runs
        if seconds
        and (
            f.titled
            or (
                not foreign
                and not f.sign
                and f.row["other_show_state"] != BESIDE
                and (fits(seconds, f.ours, f.places) or other.never_has(f.places))
                and not any(places_titled(name, other, loose=True) for name in f.names)
            )
        )
    ]
    so = sum(abs(seconds - length) <= _ALIKE * length for seconds in sure)
    return so > 1 and so * 2 > len(sure)


def _files_in_question(conn: sqlite3.Connection, series_id: int) -> list[File]:
    """The show's files a length could show to be another's, or must clear of it, but for those a
    person has settled. One no length would tell anything of has its mark taken off."""
    found = []
    for file in files_of(conn, series_id):
        row = file.row
        if file.said:
            chosen = row["picked"] and row["other_show_state"] in SURE
            if chosen and not still_anothers(file, row["other_show"]):
                _note(conn, row, None, None)
            continue
        if (
            file.proved
            and file.named is None
            and row["other_show_state"] == TAKEN
            and row["other_show"] is not None
        ):
            # Its episode's title was not known when it came in.
            _note(conn, row, None, None)
            # It is judged on as what it is now, so that the judgement can be written.
            file = next(iter(files_of(conn, series_id, only=row["id"])), file)
            row = file.row
        if file.length_tells or (file.titled and file.named is not None):
            found.append(file)
        elif row["other_show_state"] not in (None, TAKEN, BESIDE, DUBBED):
            _note(conn, row, None, None)
    return found


def _of_name(
    name: str, parsed: ParsedSeries, ours: Show, places: Collection[Place], others: Sequence[Show]
) -> Whose:
    """What *name* says of whose the file is. One it was given when it was filed has the title and
    the year of what it was filed as, whatever it is."""
    if not _FILED.search(name):
        return whose_name(parsed, ours, places, others)
    said = whose_name(
        replace(parsed, year=None) if parsed.year == ours.year else parsed, ours, places, others
    )
    return replace(said, titled=False) if said.says is Says.OURS else said


def files_of(conn: sqlite3.Connection, series_id: int, *, only: int | None = None) -> list[File]:
    """The show's files, or the one of the id *only*, each with what its names say; none for a show
    without a namesake."""
    series, ours = store.get_series(conn, series_id), load_show(conn, series_id)
    others = namesakes(conn, series_id)
    folder = store.get_title_path(conn, "series", series_id)
    if series is None or ours is None or folder is None or not others:
        return []
    read = _reader(conn, series)
    held: dict[int, tuple[sqlite3.Row, set[Place]]] = {}
    for row in conn.execute(
        "SELECT f.*, e.season_number, e.episode_number, COALESCE(g.picked, 0) AS picked"
        " FROM engine_episodes e JOIN engine_episode_files f ON f.id = e.file_id"
        " LEFT JOIN engine_grabs g ON g.id = f.imported_from_grab_id WHERE e.series_id = ?"
        " AND f.id = COALESCE(?, f.id)",
        (series_id, only),
    ):
        held.setdefault(row["id"], (row, set()))[1].add(
            (row["season_number"], row["episode_number"])
        )
    found = []
    for row, at in held.values():
        places = frozenset(at)
        release, own = _said_by(row, read)
        # A file nobody knows the release of is named by this show's title when it is filed.
        by = ours.title if release is None or release.unparsed else release.title
        among = tuple(
            o
            for o in (going_by((by,), ours, others) if release is not None else ())
            if o.may_have(o.night(release.air_date) if release and release.air_date else places)
        )
        said = Whose(Says.NOTHING)
        known = release is not None and not release.unparsed
        if release is not None and known:
            said = _of_name(row["release_title"], release, ours, places, others)
        if own is not None and not own.unparsed:
            name = posixpath.basename(row["relative_path"])
            by_own = _of_name(name, own, ours, places, others)
            # That it is this show's may be no more than how it was filed.
            if by_own.says is not Says.OURS or by_own.titled or not known:
                said = together(said, by_own)
        named = said.torn or (said.other if said.says is Says.OTHER else None)
        proved = said.says is Says.OURS
        leans = said.other if named is None else None
        path = Path(folder, row["relative_path"])
        names = tuple(name for name in (release, own) if name is not None)
        torn = said.torn is not None
        found.append(
            File(
                row,
                path,
                ours,
                places,
                names,
                named,
                among,
                proved,
                said.titled,
                leans,
                said.sign,
                said.common,
                said.loose,
                torn,
            )
        )
    return found


def _differ(file: File, other: Show) -> bool:
    """Whether the other show's episode runs so differently that a length would tell."""
    there = file.theirs(other)
    theirs = (other.runs(there) or 0) * 60.0
    return runs_as(theirs, file.ours, file.places, other, there, named=True) is Says.OTHER or twice(
        theirs, file.ours, file.places
    )


def _read_a_few(
    conn: sqlite3.Connection,
    files: Iterable[File],
    read: RuntimeReader,
    should_stop: Callable[[], bool],
) -> dict[int, float]:
    """How long a few of the files run that no look has read yet."""
    unread = sorted(
        (f for f in files if f.row["length_seconds"] is None and f.path.is_file()),
        key=lambda f: f.row["id"],
    )
    if not unread:
        return {}
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_READ_UP_TO,)).fetchone()
    last = int(row[0]) if row else 0
    few = sorted(unread, key=lambda f: f.row["id"] <= last)[:READS_PER_LOOK]
    found = _read_lengths(conn, few, read, should_stop)
    if not should_stop():
        with own_transaction(conn):
            conn.execute(
                "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
                " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (_READ_UP_TO, str(few[-1].row["id"])),
            )
    return found


def _read_lengths(
    conn: sqlite3.Connection,
    files: Iterable[File],
    read: RuntimeReader,
    should_stop: Callable[[], bool],
) -> dict[int, float]:
    """How long the *files* run, kept for good."""
    found: dict[int, float] = {}
    stamps: dict[int, str | None] = {}
    for file in files:
        if should_stop():
            break
        file_id = file.row["id"]
        stamp = stamp_of(file.path)
        try:
            length = read(file.path)
        except NotAVideo:
            length = None
        if length:
            found[file_id], stamps[file_id] = length, stamp
    if not found:
        return found
    with own_transaction(conn):
        conn.executemany(
            "UPDATE engine_episode_files SET length_seconds = ?, length_stamp = ? WHERE id = ?",
            [(length, stamps[file_id], file_id) for file_id, length in found.items()],
        )
    return found


def stamp_of(path: str | Path) -> str | None:
    """What tells the file at *path* from another put in its place; None where none can be seen."""
    try:
        found = os.stat(path)
    except OSError:
        return None
    return f"{found.st_size}:{found.st_mtime_ns}"


def is_as_known(row: sqlite3.Row, path: str | Path) -> bool:
    """Whether the file at *path* is the one that the length, or at least the size, on record in
    *row* is of."""
    now = stamp_of(path)
    known = row["length_stamp"] if "length_stamp" in row.keys() else None  # noqa: SIM118
    if now is None or known:
        return now is not None and now == known
    return bool(row["size_bytes"] == int(now.split(":")[0]))


def _is_whole(row: sqlite3.Row, path: str) -> bool:
    """Whether the file at *path* is as it is on record in *row*; of one whose size is not known,
    whether there is anything in it."""
    if row["size_bytes"] or row["length_stamp"]:
        return is_as_known(row, path)
    try:
        return os.stat(path).st_size > 0
    except OSError:
        return False


def still_anothers(file: File, label: str | None) -> bool:
    """Whether the names and length of a file marked as surely the show of *label*'s still say so,
    by the guides as they are now."""
    other, how = _weigh(file, file.row["length_seconds"] or 0)
    # What its season told beside its title was so when it was marked.
    still = how in SURE or (file.sign and how in (LENGTH, UNSURE))
    return bool(still) and other is not None and other.label == label


def _judge(conn: sqlite3.Connection, file: File, length: float) -> tuple[Show | None, str | None]:
    """The other show a file of that *length* is of, or may be, and what is done about it."""
    other, how = _weigh(file, length)
    return (
        (other, how) if other is None or how not in SURE else (other, _what_of(conn, file, other))
    )


def _what_of(conn: sqlite3.Connection, file: File, other: Show) -> str:
    """The one of ``SURE`` that a file which is the *other* show's is."""
    if other.series_id is None:
        return OUTSIDE
    own = _has_that_itself(conn, other, file.names, file.places, file.path)
    return HAS_OWN if own else LACKS


def _weigh(file: File, length: float) -> tuple[Show | None, str | None]:
    """The same as ``_judge`` by its names and *length* alone, which no disk is read for: ``LACKS``
    stands for any file that is surely the other show's."""

    def by_length(other: Show, *, named: bool) -> Says:
        return runs_as(length, file.ours, file.places, other, file.theirs(other), named=named)

    if file.named is not None:
        if file.titled:
            return file.named, TORN if file.torn else LACKS
        says = by_length(file.named, named=True)
        if file.torn:
            return (None, None) if says is Says.OURS else (file.named, TORN)
        if (file.loose or file.common) and says is Says.OURS:
            return None, None
        if says is Says.OTHER or (file.sign and not file.common and says is Says.NOTHING):
            return file.named, LACKS
        return file.named, LENGTH if says is Says.OURS else UNSURE
    # Only the show whose title it has, where it has one: no third one for its length alone.
    among = file.among if file.leans is None else (file.leans,)
    for other in among:
        if by_length(other, named=False) is Says.OTHER:
            return other, RUNS if file.proved else LACKS
    if file.leans is not None and not fits(length, file.ours, file.places):
        return file.leans, UNSURE
    if not file.proved and twice(length, file.ours, file.places):
        for other in among:
            if fits(length, other, file.theirs(other)):
                return other, DOUBLE
    return None, None


def has_its_own(
    conn: sqlite3.Connection, other: Show, places: Collection[Place], path: str | Path
) -> bool:
    """Whether the other show is in the library and misses nothing if the file at *path* goes: it
    has on its disk, for each episode, a file that is not that very one."""
    if not places or other.series_id is None:
        return False
    if presence.library_away(conn, "tv", other.series_id) is not None:
        return False  # nothing tells what is there, and a disk that hangs would hold this up
    folder = store.get_title_path(conn, "series", other.series_id)
    if folder is None:
        return False
    gone = os.path.realpath(path)
    held = set()
    for row in conn.execute(
        "SELECT e.season_number, e.episode_number, f.* FROM engine_episodes e"
        " JOIN engine_episode_files f ON f.id = e.file_id"
        " WHERE e.series_id = ? AND COALESCE(f.other_show_state, 'kept') = 'kept'",
        (other.series_id,),
    ).fetchall():
        place = (row["season_number"], row["episode_number"])
        if place in places:
            own = os.path.join(folder, row["relative_path"])
            if os.path.isfile(own) and os.path.realpath(own) != gone and _is_whole(row, own):
                held.add(place)
    return held.issuperset(places)


def _has_that_itself(
    conn: sqlite3.Connection,
    other: Show,
    names: Sequence[ParsedSeries],
    places: Collection[Place],
    path: str | Path,
) -> bool:
    """``has_its_own`` of what the *names* of a file, this show's at *places*, give. By a day that
    is not surely the one it aired, nobody can tell which episode the other show is to have."""
    there = places_in(other, names, places)
    by_day = next((n.air_date for n in names if n.air_date or n.episodes), None)
    aired = [other.episodes.get(p, Told()) for p in there]
    if by_day and not all(t.sure and (t.aired or "")[:10] == str(by_day) for t in aired):
        return False
    return has_its_own(conn, other, there, path)


def _reader(conn: sqlite3.Connection, series: sqlite3.Row) -> Callable[[str], ParsedSeries | None]:
    """Reads the name of a release or a file of the show as the search and the import do; None for
    one that says a later season and leaves open which episodes it numbers."""
    episodes = numbers_of(store.list_episodes(conn, series["id"]))
    aliases, anime = _aliases(conn, "series", series["id"]), series["series_type"] == "anime"

    def read(name: str) -> ParsedSeries | None:
        parsed = parse_series(name, series["series_type"])
        found = read_series(
            parsed, names=(series["title"],), aliases=aliases, episodes=episodes, anime=anime
        )
        return None if found.unsure else found.series

    return read


def _said_by(
    row: sqlite3.Row, read: Callable[[str], ParsedSeries | None]
) -> tuple[ParsedSeries | None, ParsedSeries | None]:
    """What the release of the file of *row* and its own name say."""
    return read(row["release_title"] or ""), read(posixpath.basename(row["relative_path"]))


def replace_wrong(conn: sqlite3.Connection, now: str | None = None) -> int:
    """Have a few files of each show replaced that are surely another show's, or in a language nobody
    asked for: each stays until the right one is in. A place among the few goes to the next once
    that is, or once nobody offers it (``_is_over``): that file is left for ``REST``, but for what is
    posted since. Not one a person keeps or picked, nor of what is not wanted. Returns how many are
    new."""
    # Imported here: it leads back to this module.
    from mediaman.domain.engine.library.wanted import LOOKED_FOR

    now = now or now_iso()
    by_show: dict[int, dict[int, list[sqlite3.Row]]] = defaultdict(lambda: defaultdict(list))
    for row in conn.execute(
        "SELECT e.series_id, e.id AS episode, e.season_number AS season, f.id AS file,"
        " f.other_show_state AS state"
        " FROM engine_episodes e JOIN engine_episode_files f ON f.id = e.file_id"
        " JOIN engine_series s ON s.id = e.series_id"
        " JOIN engine_seasons n ON n.series_id = s.id AND n.season_number = e.season_number"
        " LEFT JOIN engine_grabs g ON g.id = f.imported_from_grab_id"
        " WHERE f.other_show_state IS NOT NULL AND f.other_show_state != ?"
        " AND s.monitored AND n.monitored AND n.evicted_at IS NULL AND e.monitored"
        " AND NOT e.numbering_review AND NOT f.upgrades_stopped AND COALESCE(g.picked, 0) = 0"
        f" AND {LOOKED_FOR}"
        " ORDER BY e.season_number, e.episode_number",
        (KEPT,),
    ).fetchall():
        by_show[row["series_id"]][row["file"]].append(row)
    return sum(_give_turns(conn, series_id, files, now) for series_id, files in by_show.items())


@dataclass
class Turn:
    """Whether the right copy of a file that is wrong is looked for now."""

    #: When it was first seen to be replaced.
    seen: str
    #: Since when it has one of the ``AT_ONCE`` places; None while it waits for one.
    since: str | None = None
    #: When it last gave its place up.
    ended: str | None = None


def _may_go(turn: Turn, rested: str) -> bool:
    return turn.since is None and (turn.ended is None or turn.ended <= rested)


def turns(conn: sqlite3.Connection, series_id: int) -> dict[int, Turn]:
    """The turn of each file of the show that is being replaced, by its id."""
    row = conn.execute(
        "SELECT value FROM engine_meta WHERE key = ?", (f"{_TURNS}{series_id}",)
    ).fetchone()
    return {int(file): Turn(*kept) for file, kept in json.loads(row[0]).items()} if row else {}


def _give_turns(
    conn: sqlite3.Connection, series_id: int, files: dict[int, list[sqlite3.Row]], now: str
) -> int:
    # Imported here: it leads back to this module.
    from mediaman.domain.engine.decide.search_state import enqueue

    going: list[int] = []
    with own_transaction(conn):
        key = f"{_REPLACED}{series_id}"
        kept = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (key,)).fetchone()
        replaced: list[int] = json.loads(kept[0]) if kept else []
        held = {file: turn for file, turn in turns(conn, series_id).items() if file in files}
        for file, rows in files.items():
            if file in held:
                continue
            if rows[0]["state"] in NOT_THERE:
                held[file] = Turn(now)
            elif any(row["episode"] in replaced for row in rows):
                held[file] = Turn(now, ended=now)  # what came for it was wrong again
        rested = (datetime.fromisoformat(now) - REST).isoformat()
        wrong = wrong_copies(conn, series_id)
        for file, its in held.items():
            if its.since and (
                its.since <= rested or _is_over(conn, series_id, files[file], its.since, wrong)
            ):
                its.since, its.ended = None, now
        waiting = [
            (turn.ended if turn else None, rows[0]["state"] not in NOT_THERE, file)
            for file, rows in files.items()
            if rows[0]["state"] in (*NOT_THERE, *SURE, DUBBED)
            and ((turn := held.get(file)) is None or _may_go(turn, rested))
        ]
        taken = sum(len(files[file]) for file, its in held.items() if its.since)
        for ended, new, file in sorted(waiting, key=lambda w: (w[0] or "", w[1])):
            if taken and taken + len(files[file]) > AT_ONCE:
                continue
            taken += len(files[file])
            held[file] = Turn(held[file].seen if file in held else now, now, ended)
            if new:
                going.append(file)
                replaced += [row["episode"] for row in files[file]]
        conn.executemany(
            "UPDATE engine_episode_files SET other_show_why = other_show_state,"
            " other_show_state = ? WHERE id = ? AND other_show_state IS NOT NULL"
            " AND other_show_state != ?",
            [(ASKED, file, KEPT) for file in going],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)",
            [
                (key, json.dumps(replaced)),
                (
                    f"{_TURNS}{series_id}",
                    json.dumps({f: [t.seen, t.since, t.ended] for f, t in held.items()}),
                ),
            ],
        )
        idle = {
            row["season"]
            for file, its in held.items()
            if its.since
            for row in files[file]
            if not _last_try(conn, files[file], its.since)[0]
            and not _was_searched(conn, series_id, row["season"], files[file], its.since)
        }
    day = (datetime.fromisoformat(now) - timedelta(days=1)).isoformat()
    for season in sorted(idle):
        [(lately,)] = conn.execute(
            "SELECT COUNT(*) FROM engine_search_jobs WHERE kind = 'tv' AND title_id = ?"
            " AND season_number = ? AND started_at > ?",
            (series_id, season, day),
        ).fetchall()
        if lately >= SEARCHES_A_DAY:
            continue
        enqueue(conn, Unit("tv", series_id, season), "backlog", now)
    if going:
        logger.info("files of show %s are replaced as they are wrong: %d", series_id, len(going))
    return len(going)


def _is_over(
    conn: sqlite3.Connection,
    series_id: int,
    rows: list[sqlite3.Row],
    since: str,
    wrong: Mapping[int, Sequence[str]],
) -> bool:
    """Whether nobody offers the right copy of the file of *rows*, looked for *since* then: enough
    that came were wrong, or a search brought nothing for it. While another search waits or runs
    nothing says so yet: what was found for it may wait for a place among the show's downloads."""
    if _last_try(conn, rows, since)[0]:
        return False
    if any(sum(at >= since for at in wrong.get(row["episode"], ())) >= TRIES for row in rows):
        return True
    seasons = {row["season"] for row in rows}
    searching = {
        season
        for (season,) in conn.execute(
            "SELECT season_number FROM engine_search_jobs WHERE kind = 'tv' AND title_id = ?"
            " AND finished_at IS NULL",
            (series_id,),
        )
    }
    return searching.isdisjoint({None, *seasons}) and all(
        _was_searched(conn, series_id, season, rows, since, answered=True) for season in seasons
    )


def _last_try(conn: sqlite3.Connection, rows: list[sqlite3.Row], since: str) -> tuple[bool, str]:
    """Whether a download for any episode of *rows* is under way, and when anything last became of
    one, or *since* where that is later."""
    marks = ", ".join("?" for _ in rows)
    active, last = conn.execute(
        "SELECT COALESCE(MAX(i.active), 0), COALESCE(MAX(g.state_since), '')"
        " FROM engine_grab_items i JOIN engine_grabs g ON g.id = i.grab_id"
        f" WHERE i.episode_id IN ({marks})",
        [row["episode"] for row in rows],
    ).fetchone()
    return bool(active), max(last, since)


def _was_searched(
    conn: sqlite3.Connection,
    series_id: int,
    season: int,
    rows: list[sqlite3.Row],
    since: str,
    *,
    answered: bool = False,
) -> bool:
    """Whether a search for the season waits or began after the last try for the file of *rows*, or
    with *answered* ended so that it says what is offered."""
    # Imported here: it leads back to this module.
    from mediaman.domain.engine.decide.search_state import ALL_LEFT_OUT

    # One closed before it began says nothing.
    how = (
        f"started_at >= ? AND outcome IN ('grabbed', 'none_found', 'none_taken', '{ALL_LEFT_OUT}')"
        if answered
        else "(started_at >= ? OR (started_at IS NULL AND finished_at IS NULL))"
    )
    return (
        conn.execute(
            "SELECT 1 FROM engine_search_jobs WHERE kind = 'tv' AND title_id = ?"
            f" AND season_number = ? AND {how} LIMIT 1",
            (series_id, season, _last_try(conn, rows, since)[1]),
        ).fetchone()
        is not None
    )


def spared(row: sqlite3.Row, *, asked: bool) -> str | None:
    """Why the file of *row* is not to go for another copy, as a person keeps it; None when it may, as
    when they *asked* for that copy."""
    return "a person keeps it" if row["other_show_state"] == KEPT and not asked else None


def _note(conn: sqlite3.Connection, file: sqlite3.Row, show: str | None, how: str | None) -> bool:
    """Write what a look found of the *file* as it read it; nothing is written, and False returned,
    where the file has been moved or a person has answered since."""
    with own_transaction(conn):
        written = conn.execute(
            "UPDATE engine_episode_files SET other_show = ?, other_show_state = ?,"
            " other_show_why = NULL"
            " WHERE id = ? AND series_id = ? AND other_show_state IS ? AND other_show_why IS ?",
            (
                show,
                how,
                file["id"],
                file["series_id"],
                file["other_show_state"],
                file["other_show_why"],
            ),
        )
        return written.rowcount > 0


def given_up(conn: sqlite3.Connection, *, films: bool) -> set[int]:
    """The files of episodes, or of films, that a person has had replaced: they go for any right
    copy."""
    return {f for f, how in marked(conn, films=films).items() if how in (ASKED, AGAIN)}


def marked(conn: sqlite3.Connection, *, films: bool = False) -> dict[int, str]:
    """What is known of each file of an episode, or of a film, that is another title's, or may be,
    by its id."""
    table = "engine_movie_files" if films else "engine_episode_files"
    query = f"SELECT id, other_show_state FROM {table} WHERE other_show_state IS NOT NULL"
    return {row[0]: row[1] for row in conn.execute(query)}
