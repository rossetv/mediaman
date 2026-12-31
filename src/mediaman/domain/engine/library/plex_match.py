"""The engine's files that Plex takes for another title's.

Plex matches a folder to a title by itself, and may take a show for a newer one of its name: the
newer one's page then plays the older one's files. What Plex holds is what the last scan of it
stored, so nothing is asked of Plex here. ``plex_mend`` puts such a match right.
"""

from __future__ import annotations

import json
import posixpath
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Any

from mediaman.domain.engine.decide.whose import dated_name
from mediaman.domain.engine.library import plex_paths
from mediaman.domain.engine.library.namesakes import OWN_SQL

#: What the ``engine_meta`` key of each note of ``plex_mend`` begins with.
NOTE_PREFIX = "plex_match:"


@dataclass(frozen=True)
class Mismatch:
    """Files of one title that one film or season in Plex, of another title, lists as its own."""

    media_id: str
    #: The film or show whose match in Plex is wrong, and its library.
    item: str
    library: str
    kind: str
    title_id: int
    tmdb_id: int
    #: The engine's title, and the one Plex takes it for: name and year.
    ours: str
    theirs: str
    #: The TMDB id of the one Plex takes it for.
    their_id: int | None
    #: Whether mediaman puts it right by itself: never where the title is Plex's own word, as a
    #: person may have changed the match since, nor while a try that failed is waited out.
    is_mended: bool
    #: The files, each with whether the engine fetched it for its title itself.
    files: dict[str, bool]

    @property
    def note(self) -> str:
        return f"{NOTE_PREFIX}{self.kind}:{self.tmdb_id}:{self.item}"


def notes(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """What ``plex_mend`` keeps of each film or show of Plex, by ``Mismatch.note``."""
    return {
        row[0]: json.loads(row[1])
        for row in conn.execute(
            "SELECT key, value FROM engine_meta WHERE substr(key, 1, ?) = ?",
            (len(NOTE_PREFIX), NOTE_PREFIX),
        )
    }


def plays_another_title(conn: sqlite3.Connection, media_id: str, path: str) -> bool:
    """Whether the file at *path*, which Plex plays for the film or season *media_id*, was fetched
    for another title. A file the engine only read in proves nothing: its title was Plex's word."""
    row = conn.execute(
        "SELECT CAST(plex_library_id AS TEXT) FROM media_items WHERE id = ?", (media_id,)
    ).fetchone()
    mapper = plex_paths.path_mapper(conn, row[0] if row else None)
    path = plex_paths.as_mediaman_sees(mapper, path)
    return any(m.files.get(path) for m in mismatches(conn) if m.media_id == media_id)


def told(found: Mismatch) -> str:
    """What an admin is told of *found*: there is nothing for them to do."""
    said = "Plex has this under another title."
    return f"{said} mediaman is putting it right." if found.is_mended else said


def mismatches(conn: sqlite3.Connection) -> Iterator[Mismatch]:
    mapped, to_plex = plex_paths.stored_mapper(conn), plex_paths.ToPlex(lambda: conn)
    for kind in ("tv", "movie"):
        for title in _not_in_plex(conn, kind):
            files = files_of(conn, kind, "t.id = ?", title["id"])
            if not files:
                continue
            # As it stands in the JSON of tracked_files, whose letters may be escaped: where
            # mediaman has it, or as Plex names it where no scan has mapped it yet.
            folders = [
                json.dumps(f"{name}/")[1:-1]
                for folder in _folders_of(conn, kind, title)
                for name in (folder, to_plex.map(folder))
            ]
            held = " OR ".join("instr(tracked_files, ?) > 0" for _ in folders)
            for item in conn.execute(  # nosec B608
                "SELECT id, COALESCE(show_rating_key, id) AS item,"
                " COALESCE(show_title, title) AS title, year, tmdb_id, tvdb_id,"
                " tracked_files, CAST(plex_library_id AS TEXT) AS library FROM media_items WHERE unlisted = 0"
                f" AND (media_type = 'movie') = ? AND ({held})",
                (kind == "movie", *folders),
            ).fetchall():
                if not _contradicts(kind, title, item):
                    continue
                listed = {
                    posixpath.normpath(mapped(item["library"], f["path"]))
                    for f in json.loads(item["tracked_files"])
                } & files.keys()
                if listed:
                    listed -= files_of(conn, kind, "t.tmdb_id = ?", item["tmdb_id"]).keys()
                if listed:
                    proven = files_of(conn, kind, "t.id = ?", title["id"], proven=True)
                    found = Mismatch(
                        media_id=item["id"],
                        item=item["item"],
                        library=item["library"],
                        kind=kind,
                        title_id=title["id"],
                        tmdb_id=title["tmdb_id"],
                        ours=dated_name(title["title"], title["year"]),
                        theirs=dated_name(item["title"], item["year"]),
                        their_id=item["tmdb_id"],
                        is_mended=all(proven[path] for path in listed),
                        files={path: files[path] for path in listed},
                    )
                    waits = conn.execute(
                        "SELECT 1 FROM engine_meta WHERE key = ?"
                        " AND json_extract(value, '$.state') IN ('waits', 'left')",
                        (found.note,),
                    ).fetchone()
                    yield replace(found, is_mended=False) if waits else found


def _folders_of(conn: sqlite3.Connection, kind: str, title: sqlite3.Row) -> list[str]:
    """The title's own folder, and every other one that has a file of it, on other disks."""
    others = conn.execute(
        "SELECT DISTINCT rtrim(root, '/') || '/' || folder FROM engine_file_places"
        " WHERE kind = ? AND title_id = ?",
        ("movie" if kind == "movie" else "episode", title["id"]),
    )
    return list(dict.fromkeys([title["folder"], *(row[0] for row in others if row[0])]))


def _contradicts(kind: str, title: sqlite3.Row, item: sqlite3.Row) -> bool:
    """Whether every id both sides know differs: one that agrees is the same title, whose other
    id a source has changed."""
    columns = ("tmdb_id",) if kind == "movie" else ("tmdb_id", "tvdb_id")
    known = [(title[c], item[c]) for c in columns if title[c] and item[c]]
    return bool(known) and all(ours != theirs for ours, theirs in known)


def _not_in_plex(conn: sqlite3.Connection, kind: str) -> list[sqlite3.Row]:
    """The titles with a folder that Plex lists nothing under the ids of: few, so that the paths
    of the whole library are never gone through."""
    listed = (
        "SELECT {0} FROM media_items WHERE {0} IS NOT NULL AND unlisted = 0"
        f" AND (media_type = 'movie') = {int(kind == 'movie')}"
    )
    table, tvdb = ("engine_movies", "NULL") if kind == "movie" else ("engine_series", "t.tvdb_id")
    return conn.execute(
        f"SELECT t.id, t.title, t.year, t.tmdb_id, {tvdb} AS tvdb_id,"
        f" rtrim(r.path, '/') || '/' || t.path AS folder FROM {table} t"
        " JOIN engine_root_folders r ON r.id = t.root_folder_id WHERE t.path IS NOT NULL"
        f" AND t.tmdb_id NOT IN ({listed.format('tmdb_id')})"
        f" AND ({tvdb} IS NULL OR {tvdb} NOT IN ({listed.format('tvdb_id')}))"
        " ORDER BY t.title, t.id"
    ).fetchall()


def files_of(
    conn: sqlite3.Connection, kind: str, where: str, value: int | None, *, proven: bool = False
) -> dict[str, bool]:
    """The path of each file of the titles *where* finds, with whether the engine fetched it; or,
    with *proven*, whether anything but Plex's word says that it is the title's: that it was
    fetched, or came over from an earlier app. One the engine itself holds to be another show's
    is left out."""
    title, file, link, came_as = (
        ("engine_movies", "engine_movie_files", "movie_id", "moviefile")
        if kind == "movie"
        else ("engine_series", "engine_episode_files", "series_id", "episodefile")
    )
    says = "f.imported_from_grab_id IS NOT NULL"
    if proven:
        says += (
            f" OR EXISTS (SELECT 1 FROM arr_id_map m WHERE m.arr_kind = '{came_as}'"
            " AND m.engine_id = f.id)"
        )
    return {
        posixpath.join(row["root"], row["folder"], row["relative_path"]): bool(row["says"])
        for row in conn.execute(
            "SELECT p.root, p.folder, f.relative_path,"
            f" {says} AS says FROM {file} f"
            f" JOIN {title} t ON t.id = f.{link}"
            " JOIN engine_file_places p ON p.kind = ? AND p.file_id = f.id"
            f" WHERE p.folder IS NOT NULL AND {OWN_SQL} AND {where}",
            ("movie" if kind == "movie" else "episode", value),
        )
    }
