"""Which TMDB titles are already in the library.

A title matches on its TMDB id: the one Plex gave the library item, or for a show the one
its TVDB id maps to (through the download engine, or through TMDB itself). Failing that, a
library item with no TMDB id of its own matches on its title and year together, the year read
from a "(2005)" in the title or in the folder Plex holds it in; without one, an exact title
counts only when the engine reports the title downloaded and the years, where both are known,
are at most one apart, so a remake that shares a title is left out of the library rather than
hidden.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from mediaman.shared.title_states import ACTION_IN_LIBRARY, ACTION_PARTIAL

from ._view import DownloadView

_NOT_WORD = re.compile(r"[\W_]+")
_YEAR = re.compile(r"\((\d{4})\)")
_TRAILING_YEAR = re.compile(r"\s*\((\d{4})\)\s*$")


def normalise_title(title: str) -> str:
    return _NOT_WORD.sub(" ", title.casefold()).strip()


def _year_in(text: str | None) -> int | None:
    found = _YEAR.search(text or "")
    return int(found.group(1)) if found else None


def folder_year(file_path: str | None) -> int | None:
    """The year in a movie's file or its folder, or in the folder of a season's show."""
    return _year_in("/".join((file_path or "").replace("\\", "/").split("/")[-2:]))


def library_ids(conn: sqlite3.Connection) -> dict[str, tuple[int | None, int | None]]:
    """(TMDB id, year) of every library title by ref ("movie-<key>", "show-<key>"), either
    None when unknown. A show's TMDB id is the one any of its seasons carries; its year
    is read from the show's folder, the parent of a season's."""
    found: dict[str, tuple[int | None, int | None]] = {}
    for row in conn.execute(
        "SELECT id, tmdb_id, file_path FROM media_items WHERE media_type = 'movie'"
    ):
        found[f"movie-{row['id']}"] = (row["tmdb_id"], folder_year(row["file_path"]))
    for row in conn.execute(
        "SELECT show_rating_key, MAX(tmdb_id) AS tmdb_id, MIN(file_path) AS file_path"
        " FROM media_items WHERE show_rating_key IS NOT NULL GROUP BY show_rating_key"
    ):
        found[f"show-{row['show_rating_key']}"] = (row["tmdb_id"], folder_year(row["file_path"]))
    return found


class SeenTitles:
    """The titles a row already shows. Two are the same title on one media type and TMDB
    id; when either lacks the id, on one title, the years at most one apart where both
    are known."""

    def __init__(self) -> None:
        self._ids: set[tuple[str, int]] = set()
        self._named: dict[tuple[str, str], list[tuple[bool, int | None]]] = {}

    def add(self, kind: str, tmdb_id: int | None, title: str, year: int | None) -> bool:
        """Take in a title of *kind* "movie" or "tv"; False when the row shows it already."""
        if tmdb_id and (kind, tmdb_id) in self._ids:
            return False
        name = normalise_title(title)
        named = self._named.setdefault((kind, name), [])
        if name and any(
            not (tmdb_id and has_id) and (not year or not other or abs(year - other) <= 1)
            for has_id, other in named
        ):
            return False
        if tmdb_id:
            self._ids.add((kind, tmdb_id))
        named.append((bool(tmdb_id), year))
        return True


@dataclass(frozen=True, slots=True)
class LibraryIndex:
    """Library refs ("movie-<key>", "show-<key>") by TMDB id, TVDB id, title and year."""

    movies_by_tmdb: dict[int, str] = field(default_factory=dict)
    shows_by_tmdb: dict[int, str] = field(default_factory=dict)
    shows_by_tvdb: dict[int, str] = field(default_factory=dict)
    movies_by_title: dict[str, str] = field(default_factory=dict)
    shows_by_title: dict[str, str] = field(default_factory=dict)
    movies_by_title_year: dict[tuple[str, int], str] = field(default_factory=dict)
    shows_by_title_year: dict[tuple[str, int], str] = field(default_factory=dict)
    year_of: dict[str, int] = field(default_factory=dict)
    tmdb_of: dict[str, int] = field(default_factory=dict)

    @classmethod
    def build(
        cls,
        movies: Iterable[tuple[str, str, int | None]],
        shows: Iterable[tuple[str, str, int | None]],
        *,
        ids: Mapping[str, tuple[int | None, int | None]] | None = None,
        tmdb_for_tvdb: Mapping[int, int] | None = None,
    ) -> LibraryIndex:
        """From (key, title, TMDB id) per movie and (key, title, TVDB id) per show, with
        the (TMDB id, year) by ref of ``library_ids`` and the TMDB ids known for TVDB ids."""
        ids = ids or {}
        tmdb_for_tvdb = tmdb_for_tvdb or {}
        index = cls()
        for key, title, tmdb_id in movies:
            ref = f"movie-{key}"
            own_tmdb, year = ids.get(ref, (None, None))
            index._add(ref, title, tmdb_id or own_tmdb, year, index.movies_by_tmdb, True)
        for key, title, tvdb_id in shows:
            ref = f"show-{key}"
            own_tmdb, year = ids.get(ref, (None, None))
            if tvdb_id:
                index.shows_by_tvdb.setdefault(tvdb_id, ref)
            tmdb_id = own_tmdb or (tmdb_for_tvdb.get(tvdb_id) if tvdb_id else None)
            index._add(ref, title, tmdb_id, year, index.shows_by_tmdb, False)
        return index

    def _add(
        self,
        ref: str,
        title: str,
        tmdb_id: int | None,
        year: int | None,
        by_tmdb: dict[int, str],
        movie: bool,
    ) -> None:
        trailing = _TRAILING_YEAR.search(title)
        if trailing:
            title, year = title[: trailing.start()], int(trailing.group(1))
        name = normalise_title(title)
        if tmdb_id:
            by_tmdb.setdefault(tmdb_id, ref)
            self.tmdb_of.setdefault(ref, tmdb_id)
        self._add_name(self.movies_by_title if movie else self.shows_by_title, name, ref)
        if year:
            self.year_of[ref] = year
            by_title_year = self.movies_by_title_year if movie else self.shows_by_title_year
            self._add_name(by_title_year, (name, year), ref)

    def _add_name[K](self, by_name: dict[K, str], name: K, ref: str) -> None:
        # Only an item with no TMDB id can be found by name, so it goes before a namesake.
        held = by_name.setdefault(name, ref)
        if held in self.tmdb_of and ref not in self.tmdb_of:
            by_name[name] = ref

    def library_ref(
        self,
        kind: str,
        tmdb_id: int,
        title: str,
        view: DownloadView,
        *,
        year: int | None = None,
        tvdb_id: int | None = None,
    ) -> str | None:
        """The library ref of a TMDB title ("movie" or "tv"), or None when it is not held.
        *year* is TMDB's year of the title and *tvdb_id* the TVDB id TMDB gives a show."""
        name = normalise_title(title)

        def same_title(ref: str) -> bool:
            # A title the library knows under another TMDB id is another title.
            return self.tmdb_of.get(ref, tmdb_id) == tmdb_id

        if kind == "movie":
            found = self.movies_by_tmdb.get(tmdb_id)
            by_title, by_title_year = self.movies_by_title, self.movies_by_title_year
        else:
            found = self.shows_by_tmdb.get(tmdb_id)
            by_title, by_title_year = self.shows_by_title, self.shows_by_title_year
            for tvdb in (view.tvdb_id(tmdb_id), tvdb_id):
                if found is None and tvdb:
                    found = self.shows_by_tvdb.get(tvdb)
        if found is None and year:
            found = by_title_year.get((name, year))
            if found is not None and not same_title(found):
                found = None
        if found is not None:
            return found
        if view.state(kind, tmdb_id)[0] in (ACTION_IN_LIBRARY, ACTION_PARTIAL):
            candidate = by_title.get(name)
            if candidate and not same_title(candidate):
                return None
            held_year = self.year_of.get(candidate) if candidate else None
            # A remake shares the title of an older library title, so known years apart are
            # two titles; one apart is one title, dated by two of its releases.
            if year and held_year and abs(year - held_year) > 1:
                return None
            return candidate
        return None
