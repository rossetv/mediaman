"""The libraries setup connects, and bringing what Plex holds into the engine's library.

Each step is its own function so a route can call them in turn:

* ``library_choices`` offers each film and show library Plex lists, with its kind and folder.
* ``save_libraries`` keeps the person's choice: which are on, and each one's folder and kind.
  ``prepare`` does the folder and kind alone, checked as the engine's settings page checks them.
* ``suggest_libraries`` offers, for each Plex library the install scans, the kind of title it
  holds, read from what the library sync stored, and the folder Plex lists for it.
* ``run`` adopts the titles, reporting progress, and answers with a short summary.

All of it writes only settings and the engine's library tables. Nothing is sent to a download
client, no media file is moved and nothing is written to Plex, whatever the engine's mode.
"""

from __future__ import annotations

import contextlib
import json
import logging
import posixpath
import sqlite3
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from mediaman.domain.engine import config_store, quality_files
from mediaman.domain.engine.adopt_plex import ALREADY, AdoptSummary, Skipped, adopt_from_plex
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import on_disk, store
from mediaman.domain.setup.progress import PENDING, SOURCE_KEY
from mediaman.platform.db import write_transaction
from mediaman.platform.db.engine_schema import DEFAULT_PROFILE_NAMES
from mediaman.shared.audit import security_event_or_raise
from mediaman.shared.settings_reader import get_setting, get_string_setting
from mediaman.shared.time import now_iso

if TYPE_CHECKING:
    from mediaman.domain.engine.metadata.tmdb import TmdbMetadataClient
    from mediaman.domain.library.metadata._plex_types import PlexLibrarySection
    from mediaman.domain.library.metadata.plex import PlexClient

#: ``progress(phase, done, total)``: the phase is ``"sync"`` or ``"adopt"``.
Progress = Callable[[str, int, int], None]

#: How many skipped or partly adopted titles the summary lists; the ``_total`` figures count them all.
SKIPPED_LISTED = 50

_KINDS = ("movie", "tv", "anime")
#: The kinds of Plex library mediaman files titles into, and the kind of each unless said.
_KIND_OF_PLEX_TYPE = {"movie": "movie", "show": "tv"}
#: What a library first set up here follows by itself: new episodes of shows and no films, so
#: that reading it in fetches nothing it already holds and nothing old.
_FOLLOWED = {"movie": "none", "tv": "future", "anime": "future"}
_SYNCED_KEY = "setup_synced_plex_libraries"
_LOCATIONS_KEY = "setup_plex_locations"
#: The libraries the last reading into the engine held.
_READ_KEY = "setup_read_libraries"
#: The machine identifier of the Plex server whose library ids are kept.
_SERVER_KEY = "setup_plex_server"

logger = logging.getLogger(__name__)


def chosen_libraries(conn: sqlite3.Connection) -> list[str]:
    """The Plex libraries the install scans, by id."""
    parsed = get_setting(conn, "plex_libraries", default=[])
    return [str(v) for v in parsed] if isinstance(parsed, list) else []


def _synced(conn: sqlite3.Connection) -> set[str] | None:
    """The libraries a sync has read already, empty ones too; None where none was noted."""
    parsed = get_setting(conn, _SYNCED_KEY, default=None)
    return {str(v) for v in parsed} if isinstance(parsed, list) else None


def _is_scanned(conn: sqlite3.Connection, library: str, synced: set[str] | None) -> bool:
    # Titles stored before syncs were noted tell as much. Once they are noted, the note alone
    # does: stored titles can be another server's, under the same library id.
    if synced is not None:
        return library in synced
    row = conn.execute(
        "SELECT 1 FROM media_items WHERE plex_library_id = ? LIMIT 1", (library,)
    ).fetchone()
    return row is not None


def _store(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Save one unsealed setting; joins the caller's transaction."""
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
        " updated_at = excluded.updated_at",
        (key, value, now_iso()),
    )


def _remember_synced(conn: sqlite3.Connection, libraries: list[str]) -> None:
    """Note that a sync read these libraries, so one that Plex holds nothing in is not read
    again on every run."""
    both = json.dumps(sorted((_synced(conn) or set()) | set(libraries)))
    with write_transaction(conn):
        _store(conn, _SYNCED_KEY, both)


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
    folders = {lib: listed.get(lib, []) for lib in chosen_libraries(conn)}
    with write_transaction(conn):
        _store(conn, _LOCATIONS_KEY, json.dumps(folders))


def server_of(plex: object) -> str:
    """The machine identifier of the server *plex* is connected to; empty where it says none."""
    found = getattr(getattr(plex, "server", None), "machineIdentifier", None)
    return found if isinstance(found, str) else ""


def knows_server(conn: sqlite3.Connection) -> bool:
    return bool(get_string_setting(conn, _SERVER_KEY))


def is_other_server(conn: sqlite3.Connection, server_id: str) -> bool:
    """Whether what is kept by library id is of another server than *server_id*."""
    before = get_string_setting(conn, _SERVER_KEY)
    return bool(before and server_id and before != server_id)


def note_server(conn: sqlite3.Connection, server_id: str, *, actor: str, ip: str) -> bool:
    """Remember which Plex server is connected; whether it replaced another.

    A library's id means nothing on another server, so all that was kept by one goes: the
    ticks, kinds, folders and cleanup limits, and what was read. A reading of the old server
    is owed for the new one. Titles and files stay.
    """
    if not server_id or get_string_setting(conn, _SERVER_KEY) == server_id:
        return False
    with write_transaction(conn):
        other = is_other_server(conn, server_id)
        if other:
            _take_folders_away(conn, set())
            conn.execute("DELETE FROM engine_library_settings")
            conn.execute(
                "DELETE FROM settings WHERE key IN ('plex_libraries', 'disk_thresholds', ?, ?)",
                (_LOCATIONS_KEY, _READ_KEY),
            )
            _store(conn, _SYNCED_KEY, "[]")
            if get_string_setting(conn, SOURCE_KEY) == "plex":
                _store(conn, SOURCE_KEY, PENDING)
            security_event_or_raise(
                conn,
                event="settings.write",
                actor=actor,
                ip=ip,
                detail={
                    "keys": ["plex_libraries", "disk_thresholds"],
                    "via": "another_plex_server",
                },
            )
        _store(conn, _SERVER_KEY, server_id)
    if other:
        logger.warning("setup.plex_server_changed: its libraries are to be chosen again")
    return other


def unread_libraries(conn: sqlite3.Connection) -> set[str]:
    """The ticked libraries with a folder that the last reading did not hold; none where
    nothing has been read."""
    read = get_setting(conn, _READ_KEY, default=None)
    if not isinstance(read, list):
        return set()
    foldered = {
        lib["plex_library_id"]
        for lib in config_store.list_library_settings(conn)
        if lib["root_folder_id"] is not None
    }
    return (foldered & set(chosen_libraries(conn))) - {str(v) for v in read}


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
    here = on_disk.folders(f for folders in locations.values() for f in _posix(folders))
    suggestions = []
    for library in chosen_libraries(conn):
        kind = _library_kind(conn, library)
        if kind is None:
            continue
        folder = next(iter(_posix(locations.get(library, []))), "")
        suggestions.append(
            {
                "plex_library": library,
                "kind": kind,
                "folder": folder,
                "folder_present": folder in here,
            }
        )
    return suggestions


class Refused(ValueError):
    """A choice of libraries nothing is stored of: *code* says why, *library* at which one."""

    def __init__(self, code: str, message: str, library: str | None = None) -> None:
        super().__init__(message)
        self.code, self.library = code, library


def _folders_here(conn: sqlite3.Connection, paths: Iterable[str]) -> dict[str, bool | None]:
    """Whether each of *paths* is a folder here; None for one whose disk does not answer. All
    are looked at together, so that hung disks hold the caller no longer than one of them would.
    """
    facts = quality_files._look(conn, paths)
    return {path: None if found is None else found["exists"] for path, found in facts.items()}


def _clean_folder(folder: str) -> str:
    return "/" + "/".join(p for p in folder.split("/") if p not in ("", "."))


def _storable(folder: object) -> bool:
    """Whether the engine could store *folder* as a root folder."""
    return (
        isinstance(folder, str)
        and folder.startswith("/")
        and ".." not in folder.split("/")
        and "\\" not in folder
        and folder.isprintable()
    )


def _check_choice(
    choice: dict[str, Any], seen: set[str], here: dict[str, bool | None]
) -> tuple[str, str, str]:
    if not isinstance(choice, dict):
        raise Refused("bad_choice", "Each choice needs a Plex library.")
    library = str(choice.get("plex_library") or "")
    kind = choice.get("kind")
    folder = choice.get("folder")
    if not library or len(library) > 64:
        raise Refused("bad_choice", "Each choice needs a Plex library.")
    if library in seen:
        raise Refused("bad_choice", "A Plex library can be chosen only once.", library)
    if kind not in _KINDS:
        raise Refused(
            "bad_choice", "Choose whether the library holds movies, TV or anime.", library
        )
    if not isinstance(folder, str) or not folder.startswith("/"):
        raise Refused("no_folder", "Give the full folder, starting with /.", library)
    # A name the engine never stores as a folder is refused as one that is not there.
    if folder in here and here[folder] is None:
        raise Refused("disk_silent", quality_files.SILENT_DISK, library)
    if not here.get(folder):
        raise Refused(
            "not_a_folder", f"The folder {folder} does not exist where mediaman runs.", library
        )
    seen.add(library)
    return library, kind, folder


def _checked(
    conn: sqlite3.Connection, choices: Iterable[dict[str, Any]]
) -> list[tuple[str, str, str]]:
    given = list(choices)
    folders = [c.get("folder") for c in given if isinstance(c, dict)]
    here = _folders_here(conn, [f for f in folders if isinstance(f, str) and _storable(f)])
    seen: set[str] = set()
    checked = [_check_choice(c, seen, here) for c in given]
    if not checked:
        raise Refused("none", "Choose at least one library.")
    return checked


def _root_for(conn: sqlite3.Connection, library: str, kind: str, folder: str, now: str) -> int:
    """The id of the root folder at *folder*, made if need be; it must suit the library's kind."""
    suits = {"movie"} if kind == "movie" else {"tv", "anime"}
    clean = _clean_folder(folder)
    for root in store.list_root_folders(conn):
        if root["path"].rstrip("/") == clean.rstrip("/"):
            if root["kind"] not in suits:
                raise Refused(
                    "other_kind",
                    f"The folder {folder} is already set up for another kind.",
                    library,
                )
            return int(root["id"])
    try:
        return store.add_root_folder(conn, kind, folder, now)
    except ValueError as exc:  # the path is checked already: it overlaps another root folder
        raise Refused("overlap", str(exc), library) from None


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
    default profile of its kind, as is one whose profile does not suit its new kind, and follows
    only the new episodes of shows. Raises
    Refused, a ValueError in plain words, for a choice the engine's settings would refuse.
    """
    checked = _checked(conn, choices)
    with write_transaction(conn):
        _set_up(conn, checked)


def _set_up(conn: sqlite3.Connection, checked: list[tuple[str, str, str]]) -> None:
    """Write each library's folder and settings; inside the caller's transaction."""
    now = now_iso()
    for library, kind, folder in checked:
        root_id = _root_for(conn, library, kind, folder, now)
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
            monitor_new=current.get("monitor_new", _FOLLOWED[kind]),
        )


def _take_folders_away(conn: sqlite3.Connection, keep: set[str]) -> None:
    """Take every library's folder from it, and forget each of those folders that no title is in
    and that is not one of *keep*: left behind, a folder typed wrong would refuse the right one
    as overlapping it. Inside the caller's transaction.
    """
    held = set()
    for lib in config_store.list_library_settings(conn):
        if lib["root_folder_id"] is None:
            continue
        held.add(lib["root_folder_id"])
        config_store.set_library_settings(
            conn,
            lib["plex_library_id"],
            kind=lib["kind"],
            profile_id=lib["profile_id"],
            root_folder_id=None,
            series_type_default=lib["series_type_default"],
            monitor_new=lib["monitor_new"],
        )
    for root in store.list_root_folders(conn):
        if root["id"] in held and root["path"] not in keep:
            with contextlib.suppress(store.RootFolderInUse):
                store.remove_root_folder(conn, root["id"])


def save_libraries(
    conn: sqlite3.Connection, choices: Iterable[dict[str, Any]], *, actor: str, ip: str
) -> None:
    """Keep the person's libraries, or change nothing: the *choices*, as ``prepare`` takes them,
    are the ones that are on, and are ticked to be scanned. Every other library is left with no
    folder, so nothing new goes there; its titles stay.
    """
    checked = _checked(conn, choices)  # the disks are looked at before the write lock is taken
    ticked = [library for library, _, _ in checked]
    with write_transaction(conn):
        _take_folders_away(conn, {_clean_folder(folder) for _, _, folder in checked})
        _set_up(conn, checked)
        _store(conn, "plex_libraries", json.dumps(ticked))
        security_event_or_raise(
            conn,
            event="settings.write",
            actor=actor,
            ip=ip,
            detail={"keys": ["plex_libraries"], "via": "setup", "libraries": ticked},
        )


def library_choices(
    conn: sqlite3.Connection, sections: Iterable[PlexLibrarySection]
) -> list[dict[str, Any]]:
    """Each film and show library of *sections*, as Plex lists them: what is saved of it, else
    the kind and folder that can be told from Plex and the disks, else Plex's own folder.

    ``seen`` says mediaman sees ``folder``; ``on`` that the library is ticked, all of them while
    none is; ``takes`` that new titles of its kind go into it.
    """
    ticked = set(chosen_libraries(conn))
    saved = {s["plex_library_id"]: s for s in config_store.list_library_settings(conn)}
    roots = {r["id"]: r["path"] for r in store.list_root_folders(conn)}
    offered = [s for s in sections if s["type"] in _KIND_OF_PLEX_TYPE]
    guesses = quality_files.guesses(
        conn,
        [(str(s["id"]), s["type"], s["title"], s.get("folders") or []) for s in offered],
    )
    choices: list[dict[str, Any]] = []
    for section in offered:
        library = str(section["id"])
        mine = saved.get(library, {})
        listed = section.get("folders") or []
        posix = _posix(listed)
        kind, found = guesses[library]
        folder = roots.get(mine.get("root_folder_id")) or found or next(iter(posix), "")
        choices.append(
            {
                "id": library,
                "name": section["title"],
                "kind": mine.get("kind") or kind,
                "count": section.get("count"),
                "folder": folder,
                "plex_folder": (folder and _plex_folder(posix, folder)) or next(iter(listed), ""),
                "on": not ticked or library in ticked,
            }
        )
    here = _folders_here(conn, [c["folder"] for c in choices if c["folder"]])
    # A request goes into the first library of its kind with a folder, in the order of the ids.
    filed = {lib: s["kind"] for lib, s in saved.items() if s["root_folder_id"] is not None}
    for choice in choices:
        if choice["on"]:
            filed.setdefault(choice["id"], choice["kind"])
    first: dict[str, str] = {}
    for library in sorted(filed):
        first.setdefault(filed[library], library)
    for choice in choices:
        choice["seen"] = bool(here.get(choice["folder"]))
        choice["takes"] = first.get(choice["kind"]) == choice["id"]
    return choices


def needs_scan(conn: sqlite3.Connection) -> bool:
    """Whether Plex must be read first: a chosen library has not been synced yet, or its folders
    are not known. Reads, writes nothing."""
    synced = _synced(conn)
    known = _locations(conn)
    return any(
        lib not in known or not _is_scanned(conn, lib, synced) for lib in chosen_libraries(conn)
    )


def ensure_scanned(
    conn: sqlite3.Connection, plex: PlexClient, progress: Progress | None = None
) -> None:
    """Read each chosen library's folders from Plex, and run a library sync when one has
    nothing scanned, so its kind is known.

    Raises what Plex raises when it cannot be read.
    """
    chosen = chosen_libraries(conn)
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
        " AND e.monitored = 1 AND e.file_id IS NULL AND e.air_date_utc <= ?",
        (now_iso(),),
    ).fetchone()
    return int(movies + episodes)


def _listed_part(titles: list[Skipped]) -> list[dict[str, str]]:
    return [{"title": t.title, "reason": t.reason} for t in titles[:SKIPPED_LISTED]]


def _summary(conn: sqlite3.Connection, adopted: AdoptSummary) -> dict[str, Any]:
    # A title tracked already is in the library, not one that could not be brought in.
    skipped = [s for s in adopted.skipped if s.reason != ALREADY]
    return {
        "series": sum(1 for a in adopted.adopted if a.kind == "series"),
        "movies": sum(1 for a in adopted.adopted if a.kind == "movie"),
        "wanted": _count_wanted(conn),
        "skipped": _listed_part(skipped),
        "skipped_total": len(skipped),
        # Adopted, but without some of their files: not among those that cannot come across.
        "partial": _listed_part(adopted.partial),
        "partial_total": len(adopted.partial),
        # Not read this time, titles and whole libraries: another reading may bring them in.
        "owed": _listed_part(adopted.owed),
        "owed_total": len(adopted.owed),
        "specials": adopted.specials,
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
    reason. What another reading may still bring in is ``owed``. It is safe to run again: what is
    tracked is left alone.
    """
    # Plex's folders are read afresh: they decide which file on disk each title points at.
    sections = plex.get_libraries()
    _remember_locations(conn, sections)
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
        names={str(section["id"]): section["title"] for section in sections},
    )
    # Not where another server was connected meanwhile: these ids are the old one's.
    if not is_other_server(conn, server_of(plex)):
        read = [lib["plex_library_id"] for lib in libraries if lib["root_folder_id"] is not None]
        with write_transaction(conn):
            _store(conn, _READ_KEY, json.dumps(read))
    progress("adopt", total, total)
    return _summary(conn, adopted)
