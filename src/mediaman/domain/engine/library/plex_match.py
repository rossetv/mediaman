"""The engine's files that Plex takes for another title's.

Plex matches a folder to a title by itself, and may take a show for a newer one of its name: the
newer one's page then plays the older one's files. What Plex holds is what the last scan of it
stored, so nothing is asked of Plex here, and a match put right is seen at the next scan.
"""

from __future__ import annotations

import json
import posixpath
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass

from mediaman.domain.engine.library import plex_paths


@dataclass(frozen=True)
class Mismatch:
    """Files of one title that one film or season in Plex, of another title, lists as its own."""

    media_id: str
    kind: str
    title_id: int
    tmdb_id: int
    #: The engine's title, and the one Plex takes it for: name and year.
    ours: str
    theirs: str
    #: The files, each with whether the engine fetched it for its title itself.
    files: dict[str, bool]


def problems(conn: sqlite3.Connection) -> list[str]:
    """What a person has to put right in Plex, in a line for each title."""
    found = {(m.kind, m.title_id): m for m in mismatches(conn)}
    return [told(m) for m in found.values()]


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
    """What an admin is told of *found*, and does about it in Plex."""
    theirs = "another title of that name" if found.theirs == found.ours else found.theirs
    return (
        f"Plex takes files of {found.ours} for {theirs}, so they are on the wrong page. In Plex,"
        f" open the title that has them, choose Fix Match and pick {found.ours}. If it has files"
        " of its own as well, choose Split Apart first. This goes once mediaman has read Plex"
        " again."
    )


def _named(title: str, year: int | None) -> str:
    return f"{title} ({year})" if year and not title.endswith(f"({year})") else title


def mismatches(conn: sqlite3.Connection) -> Iterator[Mismatch]:
    mapped, to_plex = plex_paths.stored_mapper(conn), plex_paths.ToPlex(lambda: conn)
    for kind in ("tv", "movie"):
        for title in _not_in_plex(conn, kind):
            files = _files(conn, kind, "t.id = ?", title["id"])
            if not files:
                continue
            # As it stands in the JSON of tracked_files, whose letters may be escaped: where
            # mediaman has it, or as Plex names it where no scan has mapped it yet.
            folders = [
                json.dumps(f"{folder}/")[1:-1]
                for folder in (title["folder"], to_plex.map(title["folder"]))
            ]
            for item in conn.execute(
                "SELECT id, COALESCE(show_title, title) AS title, year, tmdb_id, tvdb_id,"
                " tracked_files, CAST(plex_library_id AS TEXT) AS library FROM media_items WHERE unlisted = 0"
                " AND (media_type = 'movie') = ?"
                " AND (instr(tracked_files, ?) > 0 OR instr(tracked_files, ?) > 0)",
                (kind == "movie", *folders),
            ).fetchall():
                if not _contradicts(kind, title, item):
                    continue
                listed = {
                    posixpath.normpath(mapped(item["library"], f["path"]))
                    for f in json.loads(item["tracked_files"])
                } & files.keys()
                if listed:
                    listed -= _files(conn, kind, "t.tmdb_id = ?", item["tmdb_id"]).keys()
                if listed:
                    yield Mismatch(
                        media_id=item["id"],
                        kind=kind,
                        title_id=title["id"],
                        tmdb_id=title["tmdb_id"],
                        ours=_named(title["title"], title["year"]),
                        theirs=_named(item["title"], item["year"]),
                        files={path: files[path] for path in listed},
                    )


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


def _files(conn: sqlite3.Connection, kind: str, where: str, value: int | None) -> dict[str, bool]:
    """The path of each file of the titles *where* finds, with whether the engine fetched it. One
    the engine itself holds to be another show's is left out."""
    title, file, link = (
        ("engine_movies", "engine_movie_files", "movie_id")
        if kind == "movie"
        else ("engine_series", "engine_episode_files", "series_id")
    )
    return {
        posixpath.join(row["root"], row["folder"], row["relative_path"]): bool(row["fetched"])
        for row in conn.execute(
            "SELECT r.path AS root, t.path AS folder, f.relative_path,"
            f" f.imported_from_grab_id IS NOT NULL AS fetched FROM {file} f"
            f" JOIN {title} t ON t.id = f.{link}"
            " JOIN engine_root_folders r ON r.id = t.root_folder_id"
            f" WHERE t.path IS NOT NULL AND f.other_show_state IS NULL AND {where}",
            (value,),
        )
    }
