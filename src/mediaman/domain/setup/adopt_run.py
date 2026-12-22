"""Bring the movies and shows Plex already holds into the engine's library, on first run.

Three steps, each its own function so a route can call them in turn:

* ``suggest_libraries`` offers, for each Plex library the install scans, the kind of title it
  holds, read from what the library sync stored, and the folder Plex lists for it.
* ``prepare`` turns the person's choices into root folders and library settings, checked as the
  engine's settings page checks them.
* ``run`` adopts the titles, reporting progress, and answers with a short summary.

All of it writes only the engine's library tables. Nothing is sent to a download client, no
media file is moved and nothing is written to Plex, whatever the engine's mode.
"""

from __future__ import annotations

import json
import os
import posixpath
import sqlite3
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from mediaman.domain.engine import config_store
from mediaman.domain.engine.adopt_plex import AdoptSummary, adopt_from_plex
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import store
from mediaman.platform.db import write_transaction
from mediaman.platform.db.engine_schema import DEFAULT_PROFILE_NAMES
from mediaman.shared.settings_reader import get_setting
from mediaman.shared.time import now_iso

if TYPE_CHECKING:
    from mediaman.domain.engine.metadata.tmdb import TmdbMetadataClient
    from mediaman.domain.library.metadata.plex import PlexClient

#: ``progress(phase, done, total)``: the phase is ``"sync"`` or ``"adopt"``.
Progress = Callable[[str, int, int], None]

#: How many skipped or partly adopted titles the summary lists; the ``_total`` figures count them all.
SKIPPED_LISTED = 50

_KINDS = ("movie", "tv", "anime")
_SYNCED_KEY = "setup_synced_plex_libraries"
_LOCATIONS_KEY = "setup_plex_locations"


def _chosen_libraries(conn: sqlite3.Connection) -> list[str]:
    """The Plex libraries the install scans, by id."""
    parsed = get_setting(conn, "plex_libraries", default=[])
    return [str(v) for v in parsed] if isinstance(parsed, list) else []


def _synced(conn: sqlite3.Connection) -> set[str]:
    """The libraries a sync has read already, empty ones too."""
    parsed = get_setting(conn, _SYNCED_KEY, default=[])
    return {str(v) for v in parsed} if isinstance(parsed, list) else set()


def _is_scanned(conn: sqlite3.Connection, library: str, synced: set[str]) -> bool:
    if library in synced:
        return True
    row = conn.execute(
        "SELECT 1 FROM media_items WHERE plex_library_id = ? LIMIT 1", (library,)
    ).fetchone()
    return row is not None


def _remember_synced(conn: sqlite3.Connection, libraries: list[str]) -> None:
    """Note that a sync read these libraries, so one that Plex holds nothing in is not read
    again on every run."""
    both = json.dumps(sorted(_synced(conn) | set(libraries)))
    with write_transaction(conn):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (_SYNCED_KEY, both, now_iso()),
        )


def _locations(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Each library's folders as Plex last listed them, by library id."""
    parsed = get_setting(conn, _LOCATIONS_KEY, default={})
    if not isinstance(parsed, dict):
        return {}
    return {
        str(lib): [str(f) for f in folders if isinstance(f, str)]
        for lib, folders in parsed.items()
        if isinstance(folders, list)
    }


def _remember_locations(conn: sqlite3.Connection, sections: list[Any]) -> None:
    """Keep the folders Plex lists for each chosen library; one Plex no longer lists has none."""
    listed = {str(s["id"]): list(s.get("folders") or []) for s in sections}
    folders = {lib: listed.get(lib, []) for lib in _chosen_libraries(conn)}
    with write_transaction(conn):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (_LOCATIONS_KEY, json.dumps(folders), now_iso()),
        )


def _posix(folders: list[str]) -> list[str]:
    """The folders written as POSIX paths; a Windows one cannot be mapped onto this machine."""
    return [f.rstrip("/") or "/" for f in folders if f.startswith("/")]


def _library_kind(conn: sqlite3.Connection, library: str) -> str | None:
    """Whether a scanned library holds movies or TV; None while nothing of it is scanned."""
    row = conn.execute(
        "SELECT media_type FROM media_items WHERE plex_library_id = ? LIMIT 1", (library,)
    ).fetchone()
    if row is None:
        return None
    return "movie" if row[0] == "movie" else "tv"


def suggest_libraries(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """What to offer for each scanned Plex library: its kind and the folder it lives in.

    Each entry is ``{"plex_library", "kind", "folder", "folder_present"}``. The folder is the
    library's first folder as Plex lists it (empty when Plex lists none mediaman could map), and
    ``folder_present`` says whether mediaman sees it at that path. A library the sync has not
    read yet is left out: see ``ensure_scanned``.
    """
    locations = _locations(conn)
    suggestions = []
    for library in _chosen_libraries(conn):
        kind = _library_kind(conn, library)
        if kind is None:
            continue
        folder = next(iter(_posix(locations.get(library, []))), "")
        suggestions.append(
            {
                "plex_library": library,
                "kind": kind,
                "folder": folder,
                "folder_present": bool(folder) and os.path.isdir(folder),
            }
        )
    return suggestions


def _check_choice(choice: dict[str, Any], seen: set[str]) -> tuple[str, str, str]:
    if not isinstance(choice, dict):
        raise ValueError("Each choice needs a Plex library.")
    library = str(choice.get("plex_library") or "")
    kind = choice.get("kind")
    folder = choice.get("folder")
    if not library or len(library) > 64:
        raise ValueError("Each choice needs a Plex library.")
    if library in seen:
        raise ValueError("A Plex library can be chosen only once.")
    if kind not in _KINDS:
        raise ValueError("Choose whether the library holds movies, TV or anime.")
    if not isinstance(folder, str) or not folder.startswith("/"):
        raise ValueError("Give the full folder, starting with /.")
    if not os.path.isdir(folder):
        raise ValueError(f"The folder {folder} does not exist where mediaman runs.")
    seen.add(library)
    return library, kind, folder


def _root_for(conn: sqlite3.Connection, kind: str, folder: str, now: str) -> int:
    """The id of the root folder at *folder*, made if need be; it must suit the library's kind."""
    suits = {"movie"} if kind == "movie" else {"tv", "anime"}
    clean = "/" + "/".join(p for p in folder.split("/") if p not in ("", "."))
    for root in store.list_root_folders(conn):
        if root["path"].rstrip("/") == clean.rstrip("/"):
            if root["kind"] not in suits:
                raise ValueError(f"The folder {folder} is already set up for another kind.")
            return int(root["id"])
    return store.add_root_folder(conn, kind, folder, now)


def _default_profile(conn: sqlite3.Connection, kind: str) -> int | None:
    """The profile a newly set up library of *kind* is given; None where the owner has removed
    or renamed it."""
    profiles = "movie" if kind == "movie" else "tv"
    return next(
        (
            p["id"]
            for p in config_store.list_profiles(conn)
            if p["kind"] == profiles and p["name"] == DEFAULT_PROFILE_NAMES[profiles]
        ),
        None,
    )


def prepare(conn: sqlite3.Connection, choices: Iterable[dict[str, Any]]) -> None:
    """Create the root folders and library settings the *choices* name, or change nothing.

    A choice is ``{"plex_library", "kind", "folder"}`` with kind ``movie``, ``tv`` or ``anime``;
    the folder must exist where mediaman runs. A library that has settings keeps its profile and
    monitoring, a missing profile too; only its kind and folder change. A new library is given the
    default profile of its kind, as is one whose profile does not suit its new kind. Raises
    ValueError, in plain words, for a choice the engine's settings would refuse.
    """
    seen: set[str] = set()
    checked = [_check_choice(c, seen) for c in choices]
    if not checked:
        raise ValueError("Choose at least one library.")
    now = now_iso()
    with write_transaction(conn):
        for library, kind, folder in checked:
            root_id = _root_for(conn, kind, folder, now)
            current = config_store.get_library_settings(conn, library) or {}
            before = current.get("kind")
            # TV and anime libraries both use TV profiles, so a switch between them keeps it.
            same_profiles = (before == "movie") == (kind == "movie")
            profile_id = current.get("profile_id")
            if not before or (profile_id and not same_profiles):
                profile_id = _default_profile(conn, kind)
            config_store.set_library_settings(
                conn,
                library,
                kind=kind,
                root_folder_id=root_id,
                profile_id=profile_id,
                series_type_default=(
                    current["series_type_default"]
                    if before == kind
                    else "anime"
                    if kind == "anime"
                    else "standard"
                ),
                monitor_new=current.get("monitor_new", "all"),
            )


def needs_scan(conn: sqlite3.Connection) -> bool:
    """Whether Plex must be read first: a chosen library has not been synced yet, or its folders
    are not known. Reads, writes nothing."""
    synced = _synced(conn)
    known = _locations(conn)
    return any(
        lib not in known or not _is_scanned(conn, lib, synced) for lib in _chosen_libraries(conn)
    )


def ensure_scanned(
    conn: sqlite3.Connection, plex: PlexClient, progress: Progress | None = None
) -> None:
    """Read each chosen library's folders from Plex, and run a library sync when one has
    nothing scanned, so its kind is known.

    Raises what Plex raises when it cannot be read.
    """
    chosen = _chosen_libraries(conn)
    if not needs_scan(conn):
        return
    if progress:
        progress("sync", 0, 1)
    sections = plex.get_libraries()
    _remember_locations(conn, sections)
    if needs_scan(conn):
        _sync(conn, plex, chosen, sections)
    if progress:
        progress("sync", 1, 1)


def _sync(
    conn: sqlite3.Connection, plex: PlexClient, chosen: list[str], sections: list[Any]
) -> None:
    # Imported here: the scanner is heavy and only a first run with nothing scanned needs it.
    from mediaman.domain.eviction.run import PASS_LOCK
    from mediaman.domain.library.scanner.engine import ScanEngine

    with PASS_LOCK:
        if needs_scan(conn):  # not, when a run that held the lock first has done the sync
            ScanEngine(
                conn=conn,
                plex_client=plex,
                library_ids=chosen,
                library_types={s["id"]: s["type"] for s in sections},
                library_titles={s["id"]: s["title"] for s in sections},
                library_uuids={s["id"]: s["uuid"] for s in sections if "uuid" in s},
                secret_key="",  # a sync reads nothing sealed; only a full scan's follow-ups do
            ).sync_library()
            _remember_synced(conn, chosen)


class _ReportingPlex:
    """The Plex client, reporting each library as the adoption begins to list it.

    The report is made when the adoption looks up the listing, before it calls it: whatever
    *progress* raises, such as a request to stop, then ends the adoption instead of being taken
    for a library Plex could not list. It keeps nothing of what it lists, so only the library
    being adopted is ever in memory.
    """

    _LISTINGS = ("get_movie_items", "get_show_seasons")

    def __init__(self, plex: PlexClient, total: int, skipped: int, progress: Progress) -> None:
        self._plex = plex
        self._total = total
        self._progress = progress
        self.listed = skipped  # a library with no root folder is passed over, so counts as done

    def __getattr__(self, name: str) -> Any:
        if name in self._LISTINGS:
            self._progress("adopt", self.listed, self._total)
            self.listed += 1
        return getattr(self._plex, name)


def _plex_folder(folders: list[str], root: str) -> str | None:
    """Which of a library's folders, as Plex lists them, is the chosen *root*; None when none
    can be told. One folder is the root; of several, the one at the root's own path, else the
    one alone in sharing its last name."""
    if len(folders) == 1:
        return folders[0]
    if root in folders:
        return root
    named = [f for f in folders if posixpath.basename(f) == posixpath.basename(root)]
    return named[0] if len(named) == 1 else None


def _path_mapper(conn: sqlite3.Connection, locations: dict[str, list[str]]) -> PathMapper:
    """Plex's folder of each library onto the root folder chosen for it, where the two differ.

    The folders are the ones Plex lists for the library, never guessed from where its titles
    sit: a library whose titles all share a subfolder would otherwise map that subfolder onto
    the root. A Windows folder is not mapped, so its files are skipped with the reason.
    """
    pairs = []
    for lib in config_store.list_library_settings(conn):
        root = conn.execute(
            "SELECT path FROM engine_root_folders WHERE id = ?", (lib["root_folder_id"],)
        ).fetchone()
        if root is None:
            continue
        mine = root["path"].rstrip("/") or "/"
        plex_side = _plex_folder(_posix(locations.get(lib["plex_library_id"], [])), mine)
        if plex_side is not None and plex_side != mine:
            pairs.append((plex_side, mine))
    return PathMapper(pairs)


def _count_wanted(conn: sqlite3.Connection) -> int:
    """Monitored movies and episodes with no file, which a running engine would search for."""
    (movies,) = conn.execute(
        "SELECT COUNT(*) FROM engine_movies WHERE monitored = 1 AND evicted_at IS NULL"
        " AND file_id IS NULL"
    ).fetchone()
    (episodes,) = conn.execute(
        "SELECT COUNT(*) FROM engine_episodes e"
        " JOIN engine_series s ON s.id = e.series_id"
        " JOIN engine_seasons n ON n.series_id = e.series_id AND n.season_number = e.season_number"
        " WHERE s.monitored = 1 AND n.monitored = 1 AND n.evicted_at IS NULL"
        " AND e.monitored = 1 AND e.numbering_review = 0 AND e.file_id IS NULL"
        " AND e.air_date_utc <= ?",
        (now_iso(),),
    ).fetchone()
    return int(movies + episodes)


def _summary(conn: sqlite3.Connection, adopted: AdoptSummary) -> dict[str, Any]:
    return {
        "series": sum(1 for a in adopted.adopted if a.kind == "series"),
        "movies": sum(1 for a in adopted.adopted if a.kind == "movie"),
        "wanted": _count_wanted(conn),
        "skipped": [
            {"title": s.title, "reason": s.reason} for s in adopted.skipped[:SKIPPED_LISTED]
        ],
        "skipped_total": len(adopted.skipped),
        # Adopted, but without some of their files: not among those that cannot come across.
        "partial": [
            {"title": s.title, "reason": s.reason} for s in adopted.partial[:SKIPPED_LISTED]
        ],
        "partial_total": len(adopted.partial),
    }


def run(
    conn: sqlite3.Connection,
    plex: PlexClient,
    tmdb: TmdbMetadataClient | None,
    progress: Progress,
) -> dict[str, Any]:
    """Adopt every prepared library's titles and summarise what happened.

    Libraries are read one at a time, each reported through *progress* as ``("adopt", done,
    total)`` in libraries. A show Plex has no TMDB match for, any show without a TMDB client,
    and a title whose file is not on disk where its Plex folder maps to, is skipped with its
    reason. It is safe to run again: what is tracked is left alone.
    """
    # Plex's folders are read afresh: they decide which file on disk each title points at.
    _remember_locations(conn, plex.get_libraries())
    ensure_scanned(conn, plex, progress)
    libraries = config_store.list_library_settings(conn)
    total = len(libraries)
    rootless = sum(1 for lib in libraries if lib["root_folder_id"] is None)
    reporting = _ReportingPlex(plex, total, rootless, progress)
    adopted = adopt_from_plex(
        conn,
        reporting,  # type: ignore[arg-type]  # stands in for the client; it forwards what is used
        tmdb,
        now=now_iso(),
        from_plex=_path_mapper(conn, _locations(conn)),
    )
    progress("adopt", total, total)
    return _summary(conn, adopted)
