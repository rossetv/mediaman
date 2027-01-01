"""Setting up a disk: a folder for each library, then Plex and NZBGet told of them.

``begin``, ``share``, ``retry`` and ``library_added`` say what is to be done; ``carry_on`` does it,
one step after another, and each step is stored on the disk's row as it goes. A folder is made only
where mediaman may delete, and nothing that is on a disk already is changed or removed. Once
the disk is in use and Plex has read it, each title with no file elsewhere has the one on it
recorded. Only on a disk that was mediaman's before is a second copy taken up to be settled.
``give_up`` undoes the setting up of a disk that is not in use yet.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import posixpath
import secrets
import shutil
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, NamedTuple

from mediaman.config import load_config
from mediaman.domain.disks.rules import slug
from mediaman.domain.engine import config_store
from mediaman.domain.engine.clients.nzbget_setup import (
    SetupNotDone,
    add_for,
    incoming_dest,
    known_names,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.cleanup import INCOMING
from mediaman.domain.engine.library import places, plex_paths, presence, store
from mediaman.domain.library.metadata.build import build_plex_from_db
from mediaman.platform.db import write_transaction
from mediaman.platform.storage import mounts
from mediaman.platform.storage._delete_roots import DeletionRefused, _validate_delete_roots
from mediaman.platform.storage.path_safety import configured_delete_roots
from mediaman.shared.settings_reader import get_setting
from mediaman.shared.time import now_iso, now_utc

if TYPE_CHECKING:
    from mediaman.domain.engine.adopt_plex import Skipped
    from mediaman.domain.engine.clients.nzbget import NzbgetClient
    from mediaman.domain.library.metadata.plex import PlexClient

logger = logging.getLogger(__name__)

_STEPS = ("folders", "plex", "nzbget")
_FOLDER_NAMES = {"movie": "films", "tv": "tv", "anime": "anime"}
_FIND_PREFIX = "mediaman-find-"
_PLEX_SILENT = "Plex isn’t answering. This goes on once it does."
_NZBGET_BUSY = "NZBGet is downloading. This goes on once it is done."
# The ``engine_meta`` key, with the disk's id, of a disk whose files are to be recorded, as JSON:
# ``after``, when it may next be tried, ``since``, when it was first, ``was_ours``, and
# ``back``, the seasons that came back with it and are to be followed as before.
_TO_RECORD = "disks:record:"
_RECORD_FOR = timedelta(days=7)
# Held while a disk's steps are taken, while it is given up, and while Plex is told of its folders.
# Taken again by the step that tells Plex.
disk_locks: defaultdict[int, threading.RLock] = defaultdict(threading.RLock)
# The disks a person is giving up, for the step under way to stop at.
_given_up: set[int] = set()
_STEP_WAIT_S = 30.0


class Refused(Exception):
    """Why a disk is not taken up. *code* is for the page."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class NoLeave(Refused):
    """mediaman may not delete in each of *folders*, the ones it would make."""

    def __init__(self, folders: list[str], disk: str) -> None:
        super().__init__(
            "no_leave",
            f"mediaman may not delete on {disk}. Add its folders to MEDIAMAN_DELETE_ROOTS where"
            f" mediaman is set up on your server, then restart it: {', '.join(folders)}.",
        )
        self.folders = folders


class Candidate(NamedTuple):
    path: str
    name: str
    free: int
    total: int
    #: ``read_only``, ``one_folder`` or ``accent``; None where it can be picked.
    why_not: str | None
    #: The row of a disk in use that serves only the libraries it had, else None.
    disk_id: int | None = None
    #: The ids of the libraries that disk has folders for.
    libraries: tuple[str, ...] = ()


class _Library(NamedTuple):
    kind: str
    title: str


def _plex(conn: sqlite3.Connection) -> PlexClient | None:
    return build_plex_from_db(conn, load_config().secret_key)


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


# === Which disks can be taken ===


def _on_mount(path: str, offered: Collection[str]) -> list[str]:
    """The *offered* mounted folders that *path* is in, on the same mount, the deepest last."""
    found = []
    for folder in offered:
        with contextlib.suppress(OSError):
            if _under(path, folder) and (path == folder or mounts.same_mount(path, folder)):
                found.append(folder)
    return sorted(found, key=len)


def _same_disk(path: str, other: str) -> bool:
    """Whether the two are one folder, or one of them is in the other on the same mount."""
    return bool(path == other or _on_mount(path, [other]) or _on_mount(other, [path]))


def _mounted_twice(path: str, other: str) -> bool:
    """Whether the two are two mounts of one folder. Not asked of folders that are no mount:
    those told apart inside one mount share its key."""
    table = mounts.MountTable()
    if any(table.point_of(os.path.realpath(p)) != os.path.realpath(p) for p in (path, other)):
        return False
    try:
        return mounts.disk_key(path) == mounts.disk_key(other)
    except OSError:
        return False


def _library_folders(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT path FROM engine_root_folders").fetchall()
    typed = (path for paths in places.folders(conn).values() for path in paths)
    return {os.path.normpath(path) for path in (*(r["path"] for r in rows), *typed)}


def _enabled_client(conn: sqlite3.Connection) -> int | None:
    row = conn.execute(
        "SELECT id FROM engine_download_clients WHERE enabled ORDER BY id LIMIT 1"
    ).fetchone()
    return None if row is None else int(row["id"])


def _nzbget_folders(conn: sqlite3.Connection, client: NzbgetClient | None) -> list[str]:
    """NZBGet's own folders, as mediaman sees them; none where it cannot say."""
    client_id = _enabled_client(conn)
    if client is None or client_id is None:
        return []
    try:
        config = {o["Name"]: o["Value"] for o in client.call("config")}  # type: ignore[attr-defined]  # rationale: the reply is a list of options
        mapper = PathMapper(known_names(conn, client_id).pairs)
        main = config.get("MainDir", "")
        return [
            os.path.normpath(mapper.map(value.replace("${MainDir}", main)))
            for name in ("MainDir", "DestDir", "InterDir")
            if (value := config.get(name, "").strip())
        ]
    except Exception:  # rationale: it only narrows a list, and NZBGet may be silent or odd
        logger.warning("disks.nzbget_folders_unread", exc_info=True)
        return []


def _why_not(conn: sqlite3.Connection, path: str, libraries: set[str]) -> str | None:
    try:
        read_only = not os.access(path, os.W_OK | os.X_OK) or bool(
            os.statvfs(path).f_flag & os.ST_RDONLY
        )
    except OSError:
        read_only = True
    if read_only:
        return "read_only"
    if path in libraries:
        return "one_folder"
    client_id = _enabled_client(conn)
    if client_id is not None:
        folder = posixpath.join(path, "films")
        theirs = incoming_dest(folder, "x", known_names(conn, client_id).pairs) or folder
        if not theirs.isascii():
            return "accent"
    return None


def _candidate(
    conn: sqlite3.Connection,
    path: str,
    name: str,
    why_not: str | None,
    disk_id: int | None = None,
    libraries: tuple[str, ...] = (),
) -> Candidate | None:
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return None
    return Candidate(path, name, usage.free, usage.total, why_not, disk_id, libraries)


def _serves(conn: sqlite3.Connection, disk: places.Disk) -> tuple[str, ...]:
    own = {
        row["root_folder_id"]: row["plex_library_id"]
        for row in config_store.list_library_settings(conn)
    }
    found = {root.library or own.get(root.id) for root in disk.roots}
    return tuple(sorted(str(library) for library in found if library))


def _known_libraries(conn: sqlite3.Connection) -> set[str]:
    """The ids of the libraries ticked and those set up."""
    ticked = get_setting(conn, "plex_libraries", default=[])
    known = {str(t) for t in ticked} if isinstance(ticked, list) else set()
    return known | {s["plex_library_id"] for s in config_store.list_library_settings(conn)}


def can_serve_more(conn: sqlite3.Connection, disk: places.Disk) -> bool:
    """Whether using *disk*, one in use, for everything changes a thing: there is another disk
    to share with, or a library that has no folder on it."""
    others = [d for d in places.disks(conn, "adding", "in_use", "emptying") if d.id != disk.id]
    return bool(others) or not _known_libraries(conn) <= set(_serves(conn, disk))


def _stands_at(disk: places.Disk, path: str) -> bool:
    """Whether *disk* is the one at *path*, or has a library folder just below it."""
    return disk.path == path or any(posixpath.dirname(root.path) == path for root in disk.roots)


def _is_another(conn: sqlite3.Connection, disk: places.Disk) -> bool:
    """Whether what is mounted where *disk* was is surely not that disk: none of its library
    folders is there with the marker mediaman left in it."""
    from mediaman.domain.disks import absence

    if absence._there(conn, disk, set(presence.away(conn))) is not False:
        return False
    for root in disk.roots:
        if presence._looks.read(root.path, presence._look) is None:
            return False
        try:
            mark = presence._read_mark(root.path)
        except OSError:  # the disk itself, failing
            return False
        if mark is not None and mark in ("", presence.mark_of(conn, root.path)):
            return False
    return True


def _replaced(conn: sqlite3.Connection, path: str) -> list[places.Disk]:
    """The disks that count as gone and have another in their place at *path*."""
    return [
        disk
        for disk in places.disks(conn, "gone")
        if _stands_at(disk, path) and _is_another(conn, disk)
    ]


def candidates(conn: sqlite3.Connection, client: NzbgetClient | None = None) -> list[Candidate]:
    """The disks mediaman sees and does not use for every library, without the only one in use
    where that holds them all. One in the place of a disk that counts as gone is offered as any
    other. *client*, where NZBGet is set up, tells which folders are its
    own."""
    offered = mounts.candidates()
    data = os.path.normpath(os.environ.get("MEDIAMAN_DATA_DIR") or "/data")
    skipped = [data, *_nzbget_folders(conn, client)]
    libraries = _library_folders(conn)
    rows = places.disks(conn, "adding", "in_use", "emptying", "empty", "gone")
    used = [row.path for row in rows]
    names = {row.name.casefold() for row in rows}

    found: list[Candidate] = []
    # Disks that serve only their own libraries come first, at their widest folder.
    for disk in rows:
        if disk.shared or disk.state != "in_use" or disk.id in unended(conn):
            continue
        if not can_serve_more(conn, disk):
            continue
        wider = _on_mount(disk.path, offered)
        above = [f for f in wider if f != disk.path]
        path = above[-1] if above else disk.path
        why = _why_not(conn, path, libraries)
        if why is None and offered and not wider:
            why = "one_folder"
        entry = _candidate(conn, path, disk.name, why, disk.id, _serves(conn, disk))
        if entry is not None:
            found.append(entry)

    shared = [entry.path for entry in found]
    new: list[str] = []
    for path in offered:
        if any(_under(path, folder) for folder in skipped):
            continue
        replaced = _replaced(conn, path)
        kept = [row for row in rows if row not in replaced]
        # The empty mount point of a disk that is out.
        if any(_stands_at(row, path) and not os.path.isdir(row.path) for row in kept):
            continue
        taken = [*(row.path for row in kept), *shared]
        if any(_same_disk(path, other) for other in taken):
            continue
        if any(_mounted_twice(path, other) for other in (*taken, *new)):
            continue
        base = name = places.short_name(path, [*used, *offered])
        number = 1
        others = names - {row.name.casefold() for row in replaced}
        while name.casefold() in others:
            number += 1
            name = f"{base} {number}"
        entry = _candidate(conn, path, name, _why_not(conn, path, libraries))
        if entry is not None:
            found.append(entry)
            new.append(path)
            names.add(name.casefold())
    return found


# === The libraries and their folders ===


def _libraries(conn: sqlite3.Connection, plex: PlexClient | None) -> dict[str, _Library] | None:
    """Each library there is, by id: those ticked and those set up. None where Plex has to say
    what one is and does not answer."""
    settings = {s["plex_library_id"]: s for s in config_store.list_library_settings(conn)}
    wanted = _known_libraries(conn)
    listed: dict[str, Any] | None = None
    if plex is not None:
        try:
            listed = {lib["id"]: lib for lib in plex.get_libraries()}
        except Exception:  # rationale: plexapi raises many kinds, and each means "not now"
            logger.warning("disks.plex_libraries_unread", exc_info=True)
    found = {}
    for library in sorted(wanted, key=lambda i: (len(i), i)):
        seen = None if listed is None else listed.get(library)
        if listed is not None and seen is None:
            continue
        title = seen["title"] if seen else ""
        if library in settings:
            kind = settings[library]["kind"]
        elif seen is None:
            return None
        else:
            kind = {"movie": "movie", "show": "tv"}.get(seen["type"], "")
            if kind == "tv" and "anime" in title.casefold():
                kind = "anime"
            if not kind:
                continue
        found[library] = _Library(kind, title)
    return found


def _missing(
    conn: sqlite3.Connection, path: str, disk_id: int | None, libraries: Mapping[str, _Library]
) -> dict[str, str] | None:
    """The folder to make, by library id, for each that has none on the disk. None where a second
    library of one kind has no name to be told by."""
    own = {
        s["plex_library_id"]: s["root_folder_id"] for s in config_store.list_library_settings(conn)
    }
    roots = conn.execute("SELECT * FROM engine_root_folders").fetchall()
    here = [r for r in roots if r["disk_id"] == disk_id and disk_id is not None]
    taken = {os.path.normpath(r["path"]): r["plex_library_id"] for r in here}
    made: dict[str, str] = {}
    kinds: set[str] = set()
    for library, found in libraries.items():
        first = found.kind not in kinds
        kinds.add(found.kind)
        if any(r["plex_library_id"] == library or r["id"] == own.get(library) for r in here):
            continue
        folder = posixpath.join(path, _FOLDER_NAMES[found.kind])
        if not first or folder in taken:
            if not found.title:
                return None
            folder = posixpath.join(path, slug(found.title, ()))
            number = 1
            while folder in made.values() or taken.get(folder) not in (None, library):
                number += 1
                folder = posixpath.join(path, f"{slug(found.title, ())}-{number}")
        made[library] = folder
    return made


def _without_leave(folders: Collection[str]) -> list[str]:
    """Those of *folders* that are in no folder mediaman may delete from."""
    try:
        roots = [str(r) for r in _validate_delete_roots(configured_delete_roots())]
    except DeletionRefused:
        roots = []
    return [f for f in folders if not any(_under(os.path.realpath(f), r) for r in roots)]


def _check_leave(
    conn: sqlite3.Connection, path: str, disk_id: int | None, name: str, plex: PlexClient | None
) -> None:
    libraries = _libraries(conn, plex)
    if libraries is None:
        raise Refused("plex_silent", "Plex isn’t answering. Try again once it does.")
    folders = _missing(conn, path, disk_id, libraries)
    if folders is None:
        raise Refused("plex_silent", "Plex isn’t answering. Try again once it does.")
    if _without_leave(list(folders.values())):
        raise NoLeave(list(folders.values()), name)


# === The row ===


def _setup(conn: sqlite3.Connection, disk_id: int) -> dict[str, dict[str, Any]]:
    row = conn.execute("SELECT setup FROM engine_disks WHERE id = ?", (disk_id,)).fetchone()
    return json.loads(row["setup"] or "{}") if row else {}


def _pending(conn: sqlite3.Connection) -> set[int]:
    """The disks with a step that is not done."""
    rows = conn.execute("SELECT id, setup FROM engine_disks WHERE setup IS NOT NULL")
    return {
        row["id"]
        for row in rows.fetchall()
        if any(s["state"] != "done" for s in json.loads(row["setup"]).values())
    }


def unended(conn: sqlite3.Connection) -> set[int]:
    """The disks whose setup has not ended: a step is not done, or the disk is not yet in use for
    everything, as while its speed is measured."""
    begun = {r["id"] for r in conn.execute("SELECT id FROM engine_disks WHERE setup IS NOT NULL")}
    return _pending(conn) | {
        disk.id
        for disk in places.disks(conn, "adding", "in_use")
        if disk.state == "adding" or (disk.id in begun and not disk.shared)
    }


def _fresh() -> dict[str, dict[str, Any]]:
    setup: dict[str, dict[str, Any]] = {
        step: {"state": "todo", "code": None, "said": None, "since": None} for step in _STEPS
    }
    # By root folder's id, whether Plex listed it before mediaman told Plex of it.
    setup["plex"]["listed"] = {}
    return setup


def _write_setup(conn: sqlite3.Connection, disk_id: int, setup: Mapping[str, Any]) -> None:
    conn.execute("UPDATE engine_disks SET setup = ? WHERE id = ?", (json.dumps(setup), disk_id))


def _start_again(conn: sqlite3.Connection, disk_id: int) -> None:
    """Have every step taken anew. Folders still waiting for an earlier round's go on waiting, and
    what was found of them stays known."""
    old = _setup(conn, disk_id)
    setup = _fresh()
    if disk_id in unended(conn):
        setup["folders"]["roots"] = old["folders"].get("roots", [])
        found = (("folders", "was_ours"), ("folders", "ours"), ("plex", "listed"))
        for step, key in found:
            setup[step].pop(key, None)
            if key in old[step]:
                setup[step][key] = old[step][key]
    _write_setup(conn, disk_id, setup)


def taken_back(conn: sqlite3.Connection, disk_id: int) -> None:
    """A disk is in use again. Where it serves every library, or was to, and one that was ticked
    meanwhile has no folder on it, have its steps taken anew. Joins the caller's transaction."""
    disk = places.disk(conn, disk_id)
    assert disk is not None
    if not (disk.shared or _setup(conn, disk_id)):
        return
    if not _known_libraries(conn) <= set(_serves(conn, disk)):
        _start_again(conn, disk_id)


def _set(
    conn: sqlite3.Connection,
    disk_id: int,
    step: str,
    state: str,
    code: str | None = None,
    said: str | None = None,
    now: datetime | None = None,
) -> None:
    with write_transaction(conn):
        setup = _setup(conn, disk_id)
        if step not in setup:
            return
        # Kept while it waits: downloads are held back for so long and no longer.
        since = setup[step]["since"] if state == "doing" else None
        since = since or (now.isoformat() if now else now_iso())
        setup[step] |= {"state": state, "code": code, "said": said, "since": since}
        _write_setup(conn, disk_id, setup)


# === What a person asks for ===


def begin(conn: sqlite3.Connection, path: str, name: str) -> int:
    """Take up the disk at *path*, one ``candidates`` offers; its id. One that counts as gone and
    was there before it is taken off the list. Raises Refused."""
    from mediaman.domain.disks import absence

    path = os.path.normpath(path)
    found = next((c for c in candidates(conn) if c.path == path and c.disk_id is None), None)
    if found is None:
        raise Refused("not_listed", "mediaman doesn’t see that disk.")
    if found.why_not:
        raise Refused(found.why_not, "This disk can’t be used.")
    name = name.strip()
    if not 0 < len(name) <= 64 or not name.isprintable():
        raise Refused("bad_name", "Give the disk a name.")
    replaced = _replaced(conn, path)
    own = {disk.id for disk in replaced}
    rows = conn.execute("SELECT id, name FROM engine_disks").fetchall()
    if name.casefold() in {row["name"].casefold() for row in rows if row["id"] not in own}:
        raise Refused("name_taken", "Another disk has that name.")
    plex = _plex(conn)
    _check_leave(conn, path, None, name, plex)
    for old in replaced:
        if plex is None:
            raise Refused("plex_silent", "Plex isn’t answering. Try again once it does.")
        try:
            absence._check_plex_forgot(conn, plex, old)
        except absence.Refused as exc:
            said = f"{old.name}, which was there before, is still on the list. {exc}"
            raise Refused("old_disk", said) from exc
    with write_transaction(conn):
        for old in replaced:
            absence._forget_disk(conn, old)
        if conn.execute("SELECT 1 FROM engine_disks WHERE path = ?", (path,)).fetchone():
            raise Refused("not_listed", "That disk is being added already.")
        made = conn.execute(
            "INSERT INTO engine_disks (name, path, state, setup, added_at)"
            " VALUES (?, ?, 'adding', ?, ?)",
            (name, path, json.dumps(_fresh()), now_iso()),
        )
    assert made.lastrowid is not None
    return made.lastrowid


def share(conn: sqlite3.Connection, disk_id: int) -> None:
    """Have the disk in use that serves only its own libraries serve every one. Raises Refused."""
    found = next((c for c in candidates(conn) if c.disk_id == disk_id), None)
    if found is None:
        raise Refused("not_listed", "That disk can’t be taken up now.")
    if found.why_not:
        raise Refused(found.why_not, "This disk can’t be used.")
    _check_leave(conn, found.path, disk_id, found.name, _plex(conn))
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_disks SET path = ? WHERE id = ? AND NOT EXISTS"
            " (SELECT 1 FROM engine_disks WHERE path = ?)",
            (found.path, disk_id, found.path),
        )
        _write_setup(conn, disk_id, _fresh())


def _is_plex_path(path: str) -> bool:
    absolute = path.startswith(("/", "\\\\")) or path[1:3] in (":\\", ":/")
    parts = path.replace("\\", "/").split("/")
    return absolute and len(path) <= 1000 and path.isprintable() and ".." not in parts


def retry(conn: sqlite3.Connection, disk_id: int, plex_path: str | None = None) -> None:
    """Go on from the step that failed. *plex_path* is where a person says Plex sees the disk."""
    disk = places.disk(conn, disk_id)
    setup = _setup(conn, disk_id)
    if disk is None or disk.id not in _pending(conn):
        raise Refused("not_listed", "There is nothing to try again for that disk.")
    plex_path = (plex_path or "").strip() or None
    if plex_path is not None and not _is_plex_path(plex_path):
        raise Refused("bad_path", "Give the whole path, as Plex has it.")
    _check_leave(conn, disk.path, disk_id, disk.name, _plex(conn))
    for step in setup.values():
        if step["state"] != "done":
            step.update(state="todo", code=None, said=None, since=None)
    with write_transaction(conn):
        _write_setup(conn, disk_id, setup)
        if plex_path:
            conn.execute("UPDATE engine_disks SET plex_path = ? WHERE id = ?", (plex_path, disk_id))


def library_added(conn: sqlite3.Connection, library_id: str) -> None:
    """A library was ticked: one whose only folder is missing takes the one Plex has it in now.
    Else each disk that serves every library makes it a folder; where there is no such disk, it
    takes the folder Plex has it in.

    What goes wrong with a folder stands as a failed step on its disk.
    """
    # Imported where used: it takes parts of this module.
    from mediaman.domain.disks import moved

    library_id = str(library_id)
    plex = _plex(conn)
    if moved.follow_plex(conn, library_id, plex):
        return
    pending, waiting = _pending(conn), unended(conn)
    shared = [
        disk for disk in places.disks(conn, "adding", "in_use") if disk.shared or disk.id in waiting
    ]
    if not shared:
        _take_plex_folder(conn, library_id, plex)
        return
    libraries = _libraries(conn, plex)
    for disk in shared:
        # A disk that has a folder for it already is left as it is.
        if libraries is not None and disk.id not in pending:
            missing = _missing(conn, disk.path, disk.id, libraries)
            if missing is not None and library_id not in missing:
                continue
        with write_transaction(conn):
            _start_again(conn, disk.id)
        if libraries is None:
            _set(conn, disk.id, "folders", "failed", "plex_silent", _PLEX_SILENT)
        else:
            _make_folders(conn, disk.id, libraries)


def _take_plex_folder(conn: sqlite3.Connection, library_id: str, plex: PlexClient | None) -> None:
    # Imported where used: it takes parts of this module.
    from mediaman.domain.disks import moved

    settings = config_store.get_library_settings(conn, library_id)
    if settings is not None and settings["root_folder_id"] is not None:
        return
    libraries = _libraries(conn, plex)
    found = (libraries or {}).get(library_id)
    if found is None:
        logger.warning("disks.library_unknown library=%r", library_id)
        return
    listed = plex_paths.locations(conn)
    plex_type = "movie" if found.kind == "movie" else "show"
    asked = (library_id, plex_type, found.title, listed.get(library_id, []))
    folder = moved.offered(conn, [asked], listed)[library_id][1]
    if folder is None:
        logger.warning("disks.library_has_no_folder library=%r", library_id)
        return
    _save_library(conn, library_id, found, folder)
    moved.forget_typed(conn, library_id, found.kind, listed)


def _save_library(
    conn: sqlite3.Connection, library_id: str, library: _Library, folder: str
) -> None:
    """Give the library *folder*, with the rules a save in Settings would give it."""
    from mediaman.domain.engine import quality_files

    entry = {"plex_library_id": library_id, "kind": library.kind, "new_folder": folder}
    names = {library_id: library.title} if library.title else {}
    added = quality_files.save(conn, [], [entry], names=names, now=now_iso())
    _mark(conn, added)


# === Giving up ===


def _set_state(conn: sqlite3.Connection, disk_id: int, state: str) -> None:
    with write_transaction(conn):
        conn.execute("UPDATE engine_disks SET state = ? WHERE id = ?", (state, disk_id))


def _were_ours(conn: sqlite3.Connection, disk: places.Disk) -> set[int]:
    """The root folders of the disk that were mediaman's before it was added, by id."""
    folders = _setup(conn, disk.id)["folders"]
    every = [root.id for root in disk.roots] if folders.get("was_ours") else []
    return set(folders.get("ours", every))


def _stay_in_plex(conn: sqlite3.Connection, disk: places.Disk) -> list[int]:
    """The root folders, by id, that Plex keeps when the disk is given up: those mediaman did not
    add to it. Where that was not noted, those that may hold something."""

    def may_hold(folder: str) -> bool:
        try:
            seen = presence.look(folder)
        except PermissionError:
            return True
        return seen.holds or seen.missing

    listed = _setup(conn, disk.id)["plex"].get("listed")
    if listed is None:
        return [root.id for root in disk.roots if may_hold(root.path)]
    return [root.id for root in disk.roots if listed.get(str(root.id), True)]


def _clear(disk: places.Disk, ours: Collection[int]) -> None:
    """Take what mediaman made off a disk that is given up; a folder holding anything else
    stays, and so does all of it where the disk cannot be reached or written. Of the root folders
    *ours*, mediaman's before, only what looked for them goes."""
    if not _is_mounted(disk.path):
        return
    for root in disk.roots:
        incoming = os.path.join(root.path, INCOMING)
        if root.id not in ours and not _without_leave([incoming]):
            shutil.rmtree(incoming, ignore_errors=True)
        with contextlib.suppress(OSError):
            for name in os.listdir(root.path):
                if name.startswith(_FIND_PREFIX):
                    os.rmdir(os.path.join(root.path, name))
        if root.id in ours:
            continue
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(root.path, presence.MARKER))
        with contextlib.suppress(OSError):
            os.rmdir(root.path)


def give_up(conn: sqlite3.Connection, plex: PlexClient, disk_id: int) -> None:
    """Forget a disk that is still being added: the folders mediaman added leave Plex, its rows go,
    and what mediaman made on it is removed. Raises Refused, or ``absence.Refused`` where taking a disk
    off the list would."""
    from mediaman.domain.disks import absence, plex_folders

    _given_up.add(disk_id)
    try:
        if not disk_locks[disk_id].acquire(timeout=_STEP_WAIT_S):
            raise Refused("busy", "mediaman is in the middle of a step. Try again in a minute.")
        try:
            disk = places.disk(conn, disk_id)
            if disk is None or disk.state != "adding":
                raise Refused("not_listed", "Only a disk that is being added can be given up.")
            ours, setup = _were_ours(conn, disk), _setup(conn, disk_id)
            given_up = setup | {"plex": setup["plex"] | {"stays": _stay_in_plex(conn, disk)}}
            # Plex is left without the folders of an empty disk, which can then be taken off.
            with write_transaction(conn):
                _write_setup(conn, disk_id, given_up)
                _set_state(conn, disk_id, "empty")
            try:
                plex_folders.settle(conn, plex)
                absence.take_off(conn, plex, disk_id)
            except Exception:
                with write_transaction(conn):
                    _write_setup(conn, disk_id, setup)
                    _set_state(conn, disk_id, "adding")
                raise
            if not setup["folders"].get("was_ours"):
                presence.forget(conn, [root.path for root in disk.roots])
            _clear(disk, ours)
        finally:
            disk_locks[disk_id].release()
    finally:
        _given_up.discard(disk_id)


# === The steps ===


def _mark(conn: sqlite3.Connection, folders: Collection[str]) -> None:
    from mediaman.domain.engine.importing.run import mark_root

    presence.choose(conn, mark_root, folders)
    presence.note_seen(conn, mark_root)


def _is_mounted(path: str) -> bool:
    """Whether the disk at *path* is there, so that nothing is made where only its mount point
    was left."""
    if not os.path.isdir(path):
        return False
    if mounts.MountTable().point_of(os.path.realpath(path)) is None:
        return True
    return bool(_on_mount(path, mounts.candidates()))


def _make_folders(
    conn: sqlite3.Connection, disk_id: int, libraries: Mapping[str, _Library]
) -> None:
    disk = places.disk(conn, disk_id)
    assert disk is not None
    folders = _missing(conn, disk.path, disk_id, libraries)
    if folders is None:
        _set(conn, disk_id, "folders", "doing", "plex_silent", _PLEX_SILENT)
        return
    if _without_leave(list(folders.values())):
        said = str(NoLeave(list(folders.values()), disk.name))
        _set(conn, disk_id, "folders", "failed", "no_leave", said)
        return
    if not _is_mounted(disk.path):
        said = "mediaman can’t find the disk. Plug it in, then try again."
        _set(conn, disk_id, "folders", "failed", "folder_failed", said)
        return
    try:
        for library_id, folder in folders.items():
            _make_folder(conn, disk_id, library_id, libraries[library_id], folder)
    except (OSError, ValueError) as exc:
        logger.warning("disks.folder_not_made disk=%s", disk_id, exc_info=True)
        said = f"mediaman couldn’t make a folder: {getattr(exc, 'strerror', None) or exc}."
        _set(conn, disk_id, "folders", "failed", "folder_failed", said)
        return
    _claim_roots(conn, disk_id)
    _set(conn, disk_id, "folders", "done")


def _make_folder(
    conn: sqlite3.Connection, disk_id: int, library_id: str, library: _Library, folder: str
) -> None:
    # Read before mediaman leaves its marker here now.
    mark = presence.look(folder).mark
    with contextlib.suppress(FileExistsError):
        os.mkdir(folder)
    if not os.path.isdir(folder):
        raise ValueError(f"{folder} is not a folder")
    row = conn.execute("SELECT id FROM engine_root_folders WHERE path = ?", (folder,)).fetchone()
    with write_transaction(conn):
        root_id = row["id"] if row else store.add_root_folder(conn, library.kind, folder, now_iso())
        conn.execute(
            "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = ? WHERE id = ?",
            (disk_id, library_id, root_id),
        )
        # Named so that places holds this folder back, and no other, until every step is done.
        setup = _setup(conn, disk_id)
        setup["folders"].setdefault("roots", []).append(root_id)
        ours = setup["folders"].setdefault("ours", [])
        if mark:
            ours.append(root_id)
        # Only on such a disk is a second copy of a title one to delete.
        if mark and presence.is_known(conn, mark):
            setup["folders"]["was_ours"] = True
        _write_setup(conn, disk_id, setup)
    settings = config_store.get_library_settings(conn, library_id)
    if settings is None or settings["root_folder_id"] is None:
        _save_library(conn, library_id, library, folder)
    _mark(conn, [folder])


def _claim_roots(conn: sqlite3.Connection, disk_id: int) -> None:
    """A folder the disk had already stays its library's, and is noted so."""
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_root_folders SET plex_library_id = (SELECT MIN(l.plex_library_id)"
            " FROM engine_library_settings l WHERE l.root_folder_id = engine_root_folders.id)"
            " WHERE disk_id = ? AND plex_library_id IS NULL",
            (disk_id,),
        )


def _join(base: str, rest: str) -> str:
    """*rest*, a path with ``/``, below *base*, a folder as Plex names it."""
    if not rest:
        return base
    windows = "\\" in base or base[1:2] == ":"
    separator = "\\" if windows else "/"
    return base.rstrip("/\\") + separator + rest.strip("/").replace("/", separator)


def _plex_names(conn: sqlite3.Connection, disk: places.Disk, typed: str | None) -> list[str]:
    """What Plex may call the disk: what was typed, mediaman's own path, and what the names of
    other folders make of it."""
    pairs = [
        (row["path"], row["plex_path"])
        for row in conn.execute(
            "SELECT path, plex_path FROM engine_root_folders WHERE plex_path IS NOT NULL"
        )
    ]
    pairs += [
        (mine, theirs)
        for found in plex_paths.in_force(conn).values()
        for theirs, mine in found.rules
    ]
    names = [*([typed] if typed else []), disk.path]
    # Every level of each pair is tried: a wrong name cannot show the folder just made.
    for mine, theirs in pairs:
        ours = mine.strip("/").split("/")
        other = theirs.replace("\\", "/").rstrip("/").split("/")
        for cut in range(len(ours) + 1):
            above = "/" + "/".join(ours[: len(ours) - cut])
            base = "/".join(other[: max(len(other) - cut, 0)])
            if base and _under(disk.path, above):
                if "\\" in theirs:
                    base = base.replace("/", "\\")
                names.append(_join(base, disk.path[len(above) :].strip("/")))
    return list(dict.fromkeys(names))


class _DiskFailed(Exception):
    """The disk failed under the folder Plex is asked for."""


@contextlib.contextmanager
def _on_the_disk() -> Iterator[None]:
    """Tell the disk's errors from Plex's, among which every ``OSError`` counts."""
    try:
        yield
    except OSError as exc:
        raise _DiskFailed from exc


def _find(conn: sqlite3.Connection, plex: PlexClient, disk: places.Disk) -> bool:
    """Ask Plex's folder browser for a folder made on the disk, and note where it sees each of
    the disk's folders. False where it sees it nowhere."""
    row = conn.execute("SELECT plex_path FROM engine_disks WHERE id = ?", (disk.id,)).fetchone()
    # Another library's folder may be missing.
    home = next((r.path for r in disk.roots if os.path.isdir(r.path)), disk.roots[0].path)
    probe = os.path.join(home, _FIND_PREFIX + secrets.token_hex(6))
    with _on_the_disk():
        for left in os.listdir(home):
            if left.startswith(_FIND_PREFIX):
                with contextlib.suppress(OSError):
                    os.rmdir(os.path.join(home, left))
        os.mkdir(probe)
    try:
        rest = probe[len(disk.path) :]
        seen = next(
            (
                name
                for name in _plex_names(conn, disk, row["plex_path"])
                if plex.finds_folder(_join(name, rest.strip("/")))
            ),
            None,
        )
    finally:
        with _on_the_disk():
            os.rmdir(probe)
    if seen is None:
        return False
    with write_transaction(conn):
        conn.executemany(
            "UPDATE engine_root_folders SET plex_path = ? WHERE id = ?",
            [
                (_join(seen, root.path[len(disk.path) :].strip("/")), root.id)
                for root in disk.roots
                if root.plex_path is None
            ],
        )
    return True


def _note_listed(
    conn: sqlite3.Connection, disk: places.Disk, before: Mapping[str, list[str]]
) -> None:
    """Note which of the disk's folders Plex listed *before* it was told of them, by library."""
    from mediaman.domain.disks import plex_folders

    with write_transaction(conn):
        setup = _setup(conn, disk.id)
        listed = setup["plex"].get("listed")
        if listed is None:
            return
        for root in disk.roots:
            if root.library is not None and str(root.id) not in listed:
                listed[str(root.id)] = plex_folders.lists(conn, root, before[root.library])
        _write_setup(conn, disk.id, setup)


def _plex_step(conn: sqlite3.Connection, disk_id: int, plex: PlexClient | None) -> None:
    disk = places.disk(conn, disk_id)
    assert disk is not None
    if not disk.roots:
        _set(conn, disk_id, "plex", "done")
        return
    if plex is None:
        _set(conn, disk_id, "plex", "doing", "plex_silent", _PLEX_SILENT)
        return
    # Imported where used: the engine's Plex code is not loaded with this module.
    from mediaman.domain.disks import plex_folders
    from mediaman.domain.engine.importing.plex_scan import PLEX_ERRORS

    if not _is_mounted(disk.path):
        said = "mediaman can’t find the disk. Plug it in, then try again."
        _set(conn, disk_id, "plex", "failed", "folder_failed", said)
        return
    try:
        # Read before a folder has its name in Plex: from then on it may be added at any time.
        before = {root.library: plex.folders(root.library) for root in disk.roots if root.library}
        if any(root.plex_path is None for root in disk.roots):
            if not _find(conn, plex, disk):
                row = conn.execute("SELECT plex_path FROM engine_disks WHERE id = ?", (disk_id,))
                tried = row.fetchone()["plex_path"] or disk.path
                said = f"Plex has no folder {tried}. It may know the disk by another path."
                _set(conn, disk_id, "plex", "failed", "plex_cannot_find", said)
                return
            disk = places.disk(conn, disk_id)
            assert disk is not None
        _note_listed(conn, disk, before)
        plex_folders.settle(conn, plex)
        # The folders made now: another library's may be missing, and is not waited for.
        made = _setup(conn, disk_id)["folders"].get("roots", [])
        wanted = [
            (root.library, root.plex_path)
            for root in disk.roots
            if root.id in made and root.library is not None and root.plex_path is not None
        ]
        for library, path in wanted:
            listed = {folder.rstrip("/\\") for folder in plex.folders(library)}
            if path.rstrip("/\\") not in listed:
                said = "Plex hasn’t taken the folder yet. mediaman tries again."
                _set(conn, disk_id, "plex", "doing", "plex_waiting", said)
                return
        for library, path in wanted:
            plex.scan(library, path)
    except _DiskFailed:
        logger.warning("disks.probe_folder_failed disk=%s", disk_id, exc_info=True)
        said = "mediaman couldn’t use the disk. Check it, then try again."
        _set(conn, disk_id, "plex", "failed", "folder_failed", said)
        return
    except PLEX_ERRORS:
        logger.warning("disks.plex_step_waits disk=%s", disk_id, exc_info=True)
        _set(conn, disk_id, "plex", "doing", "plex_silent", _PLEX_SILENT)
        return
    _set(conn, disk_id, "plex", "done")


def _nzbget_step(
    conn: sqlite3.Connection, disk_id: int, nzbget: NzbgetClient | None, now: datetime
) -> None:
    if _enabled_client(conn) is None:
        _set(conn, disk_id, "nzbget", "done")
        return
    disk = places.disk(conn, disk_id)
    assert disk is not None
    try:
        answer = "busy" if nzbget is None else add_for(conn, nzbget, disk.roots)
    except SetupNotDone as exc:
        # NZBGet loads what it has saved as it restarts, and a person ends a pause: asked again.
        state = "doing" if exc.code in ("nzbget_unloaded", "nzbget_paused") else "failed"
        _set(conn, disk_id, "nzbget", state, exc.code, str(exc), now)
        return
    if answer == "busy":
        _set(conn, disk_id, "nzbget", "doing", "nzbget_busy", _NZBGET_BUSY, now)
    else:
        _set(conn, disk_id, "nzbget", "done")


def _finish(
    conn: sqlite3.Connection, disk_id: int, stop: Callable[[], bool], now: datetime
) -> None:
    disk = places.disk(conn, disk_id)
    assert disk is not None
    if disk.speed is None:
        try:
            from mediaman.domain.disks import measuring

            measuring.run(conn, disk, stop=stop)
        except Exception:  # rationale: a disk with no figure counts as the slowest
            logger.warning("disks.not_measured disk=%s", disk_id, exc_info=True)
    if disk_id in _given_up:
        return
    was_ours = _setup(conn, disk_id)["folders"].get("was_ours", False)
    with write_transaction(conn):
        # One stopped or counted as gone meanwhile stays so, and is finished once used again.
        finished = conn.execute(
            "UPDATE engine_disks SET state = 'in_use', shared = 1"
            " WHERE id = ? AND state IN ('adding', 'in_use')",
            (disk_id,),
        )
        if not finished.rowcount:
            return
        conn.execute(
            "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)",
            (
                f"{_TO_RECORD}{disk_id}",
                json.dumps({"after": now.isoformat(), "was_ours": was_ours}),
            ),
        )


def _carry(
    conn: sqlite3.Connection,
    disk_id: int,
    plex: PlexClient | None,
    nzbget: NzbgetClient | None,
    stop: Callable[[], bool],
    now: datetime,
) -> None:
    for step in _STEPS:
        if disk_id in _given_up:
            return
        state = _setup(conn, disk_id)[step]["state"]
        if state == "failed":
            return
        if state != "done":
            if step == "folders":
                libraries = _libraries(conn, plex)
                if libraries is None:
                    _set(conn, disk_id, step, "doing", "plex_silent", _PLEX_SILENT)
                else:
                    _make_folders(conn, disk_id, libraries)
            elif step == "plex":
                _plex_step(conn, disk_id, plex)
            else:
                _nzbget_step(conn, disk_id, nzbget, now)
            if _setup(conn, disk_id)[step]["state"] != "done":
                return
    disk = places.disk(conn, disk_id)
    if disk is not None and (disk.state == "adding" or not disk.shared):
        _finish(conn, disk_id, lambda: stop() or disk_id in _given_up, now)


# === What is on the disk already ===


class _OnDisk:
    """Plex, listing only the films and shows that have a file on one disk."""

    def __init__(self, plex: PlexClient, mapper: PathMapper, disk: places.Disk) -> None:
        self._plex, self.mapper = plex, mapper
        self._folders = [root.path for root in disk.roots]

    def here(self, path: str) -> str:
        """*path*, as Plex names it, as mediaman does where it is on the disk; else empty."""
        mine = plex_paths.as_mediaman_sees(self.mapper, path)
        return mine if any(_under(mine, folder) for folder in self._folders) else ""

    def get_movie_items(self, library: str) -> list[Any]:
        return [
            item
            for item in self._plex.get_movie_items(library)
            if any(self.here(f["path"]) for f in item["tracked_files"])
        ]

    def get_show_seasons(self, library: str, *, specials: bool = False) -> list[Any]:
        seasons = self._plex.get_show_seasons(library, specials=specials)
        shows = {
            season["show_rating_key"]
            for season in seasons
            if any(self.here(f["path"]) for f in season["tracked_files"])
        }
        return [season for season in seasons if season["show_rating_key"] in shows]


def _record_found(conn: sqlite3.Connection, plex: PlexClient, now: datetime) -> None:
    """Record the files of each disk that was set up, once Plex has read its folders. What cannot
    be read yet is tried again for a week, each wait as long as all the time gone by so far."""
    rows = conn.execute(
        "SELECT key, value FROM engine_meta WHERE key LIKE ?", (f"{_TO_RECORD}%",)
    ).fetchall()
    for row in rows:
        disk, note = places.disk(conn, int(row["key"].removeprefix(_TO_RECORD))), None
        if disk is not None and disk.state == "in_use":
            note = json.loads(row["value"])
            # Not in the minute it was done: Plex may not have begun its scan yet.
            if note["after"] >= now.isoformat():
                continue
            try:
                if any(plex.scanning(root.library) for root in disk.roots if root.library):
                    continue
                owed = _record(conn, plex, disk, note, now)
            except Exception:  # rationale: plexapi raises many kinds; the next minute tries again
                logger.warning("disks.files_not_recorded disk=%s", disk.id, exc_info=True)
            else:
                since = datetime.fromisoformat(note.get("since") or now.isoformat())
                if owed and now - since < _RECORD_FOR:
                    after = min(now + (now - since), since + _RECORD_FOR)
                    note |= {"after": after.isoformat(), "since": since.isoformat()}
                else:
                    for left in owed:
                        _say_left_out(disk, left.title, left.reason)
                    note = None
        with write_transaction(conn):
            if note is None:
                conn.execute("DELETE FROM engine_meta WHERE key = ?", (row["key"],))
            else:
                conn.execute(
                    "UPDATE engine_meta SET value = ? WHERE key = ?", (json.dumps(note), row["key"])
                )


def _record(
    conn: sqlite3.Connection,
    plex: PlexClient,
    disk: places.Disk,
    note: dict[str, Any],
    now: datetime,
) -> list[Skipped]:
    """Have each title with no file take the one on *disk*; return those that could not be read
    and may be at another time. Where the disk ``was_ours`` by its *note*, the second copy of a title
    is recorded beside its file for ``parted.settle_copies``. The seasons that came back and the
    titles told of as left out are added to the note. All else is left as it is."""
    # Imported where used: the engine's reading of Plex is not loaded with this module.
    from mediaman.domain.engine.adopt_plex import ALREADY, adopt_from_plex
    from mediaman.domain.engine.migrate.service import tmdb_client

    mapper = plex_paths.path_mapper(conn)
    found = _OnDisk(plex, mapper, disk)
    libraries = {root.library for root in disk.roots if root.library}
    kinds = {s["plex_library_id"]: s["kind"] for s in config_store.list_library_settings(conn)}
    movies, seasons = [], []
    for library in libraries & set(kinds):
        if kinds[library] == "movie":
            movies += found.get_movie_items(library)
        else:
            seasons += found.get_show_seasons(library, specials=True)
    back = note.setdefault("back", [])
    back += _no_longer_evicted(conn, found, movies, seasons)
    adopted = adopt_from_plex(
        conn,
        found,  # type: ignore[arg-type]  # it has the two listings that are read
        tmdb_client(conn, load_config().secret_key),
        now=now_iso(),
        from_plex=mapper,
        whole=False,
        record_only=True,
    )
    _follow_whole(conn, back, now)
    told = note.setdefault("told", [])
    for left in adopted.skipped:
        said = [left.title, left.reason]
        if not left.library and left.reason != ALREADY and said not in told:
            _say_left_out(disk, *said)
            told.append(said)
    if note["was_ours"]:
        _record_copies(conn, found, disk, movies, seasons)
    return adopted.owed


def _say_left_out(disk: places.Disk, title: str, reason: str) -> None:
    logger.warning("disks.title_left_out disk=%s title=%r reason=%s", disk.id, title, reason)


def _title_id(conn: sqlite3.Connection, kind: str, item: Mapping[str, Any]) -> int | None:
    """The film or show on record that Plex's *item*, a film or a season, is of."""
    from mediaman.domain.engine import adopt_plex

    names = [item["show_title"]] if kind == "episode" else []
    row = adopt_plex.tracked(conn, kind, item["tmdb_id"], item.get("tvdb_id"), names)
    return None if row is None else int(row["id"])


def _no_longer_evicted(
    conn: sqlite3.Connection, found: _OnDisk, movies: list[Any], seasons: list[Any]
) -> list[tuple[int, int]]:
    """A film or season that left the library and has a file here, which is not another title's,
    has not left it after all. Returns the seasons, as (series id, number): nothing of those is
    wanted yet."""
    from mediaman.domain.engine import adopt_plex
    from mediaman.domain.engine.library import parted

    back = []
    for kind, item in [*(("movie", m) for m in movies), *(("episode", s) for s in seasons)]:
        title_id = _title_id(conn, kind, item)
        if kind == "movie":
            row = conn.execute(
                "SELECT id AS title, NULL AS season, evicted_at FROM engine_movies"
                " WHERE id = ? AND file_id IS NULL AND evicted_at IS NOT NULL",
                (title_id,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT series_id AS title, season_number AS season, evicted_at"
                " FROM engine_seasons WHERE series_id = ? AND season_number = ?"
                " AND evicted_at IS NOT NULL",
                (title_id, item["season_number"]),
            ).fetchone()
        if row is None:
            continue
        whole = {
            path
            for f in item["tracked_files"]
            if _is_whole(path := found.here(f["path"]), f["size"])
        }
        if whole - adopt_plex.of_another(conn, kind, whole, title_id):
            with write_transaction(conn):
                parted._unmark(conn, kind, row, row["evicted_at"])
            if kind == "episode":
                back.append((row["title"], row["season"]))
    return back


def _follow_whole(conn: sqlite3.Connection, seasons: list[Sequence[int]], now: datetime) -> None:
    """Follow each of *seasons* that has a file for all that has aired as it was before, but not
    one that was asked for or evicted since it came back."""
    from mediaman.domain.engine.library import parted

    for series_id, number in seasons:
        whole = conn.execute(
            "SELECT 1 FROM engine_seasons WHERE series_id = ?1 AND season_number = ?2"
            " AND evicted_at IS NULL AND NOT monitored"
            " AND NOT EXISTS (SELECT 1 FROM engine_episodes WHERE series_id = ?1"
            " AND season_number = ?2 AND file_id IS NULL"
            " AND (air_date_utc IS NULL OR air_date_utc <= ?3))",
            (series_id, number, now.isoformat()),
        ).fetchone()
        if whole is not None:
            parted.season_as_it_left(conn, series_id, number)


def _is_whole(path: str, size: int) -> bool:
    try:
        return bool(path) and os.stat(path).st_size == size
    except OSError:
        return False


def _record_copies(
    conn: sqlite3.Connection,
    found: _OnDisk,
    disk: places.Disk,
    movies: list[Any],
    seasons: list[Any],
) -> None:
    """Record the file here of each film or episode whose file on record is on another disk,
    where Plex lists both for it and this one is all of the only version here."""
    from mediaman.domain.engine import adopt_plex

    # Every version of a title together, though Plex may list them as several items.
    listed: dict[tuple[Any, ...], list[Any]] = {}
    for item in movies:
        listed.setdefault(("movie", _title_id(conn, "movie", item)), []).extend(item["versions"])
    for season in seasons:
        series_id = _title_id(conn, "episode", season)
        for episode in season["episodes"]:
            key = ("episode", series_id, season["season_number"], episode["number"])
            listed.setdefault(key, []).extend(episode["versions"])

    copies: dict[str, list[sqlite3.Row]] = {}
    sizes: dict[str, int] = {}
    # A file of several episodes is a copy only where it is one of each.
    not_copies: set[str] = set()
    for (kind, *title), versions in listed.items():
        paths = {
            adopt_plex.composed(plex_paths.as_mediaman_sees(found.mapper, f["path"]))
            for version in versions
            for f in version
        }
        here = {tuple(found.here(f["path"]) for f in version) for version in versions}
        here = {version for version in here if any(version)}
        sizes |= {found.here(f["path"]): f["size"] for v in versions for f in v}
        slot = conn.execute(_WITH_FILE[kind], title).fetchone()
        alone = len(here) == 1 and all(len(version) == 1 for version in here)
        if (
            alone
            and slot is not None
            and adopt_plex.composed(slot["path"]) in paths
            and not found.here(slot["path"])
        ):
            for (path,) in here:
                copies.setdefault(path, []).append(slot)
        else:
            not_copies.update(path for version in here for path in version)

    known = {r["path"] for r in conn.execute("SELECT path FROM engine_file_places")}
    known = {adopt_plex.composed(path) for path in known | adopt_plex._moving(conn)}
    for path in copies.keys() - not_copies:
        if adopt_plex.composed(path) in known:
            continue
        slots = copies[path]
        # Listed under two titles, there is no telling whose copy it is.
        if len({slot["title"] for slot in slots}) > 1:
            continue
        root = next(root for root in disk.roots if _under(path, root.path))
        parts = posixpath.relpath(path, root.path).split("/")
        folder = adopt_plex.folder_of(parts, slots[0]["folder"].split("/"))
        if folder is not None and _is_whole(path, sizes[path]):
            kind = "movie" if root.kind == "movie" else "episode"
            fields = adopt_plex._file_fields(path, sizes[path], root.kind)
            held = [(slot["id"], slot["file_id"]) for slot in slots]
            if (spelt := "/".join(folder)) != slots[0]["folder"]:
                fields["folder"] = spelt
            _keep_copy(conn, kind, held, (root, "/".join(parts[len(folder) :])), fields)


# The film or episode with its file on record, by its title's id.
_WITH_FILE = {
    "movie": "SELECT t.id, t.id AS title, t.file_id, t.path AS folder, p.path"
    " FROM engine_movies t"
    " JOIN engine_file_places p ON p.kind = 'movie' AND p.file_id = t.file_id"
    " WHERE t.id = ?",
    "episode": "SELECT e.id, e.series_id AS title, e.file_id, s.path AS folder, p.path"
    " FROM engine_episodes e"
    " JOIN engine_series s ON s.id = e.series_id"
    " JOIN engine_file_places p ON p.kind = 'episode' AND p.file_id = e.file_id"
    " WHERE s.id = ? AND e.season_number = ? AND e.episode_number = ?",
}


def _keep_copy(
    conn: sqlite3.Connection,
    kind: str,
    slots: list[tuple[int, int]],
    where: tuple[places.Root, str],
    fields: Mapping[str, Any],
) -> None:
    """Record a second file of the films or episodes *slots*, each with the file it has and
    keeps, as one they are parted from."""
    from mediaman.domain.engine.library import parted

    root, relative = where
    ids = [slot for slot, _ in slots]
    table = "engine_movies" if kind == "movie" else "engine_episodes"
    with write_transaction(conn):
        if kind == "movie":
            store.add_movie_file(
                conn, ids[0], relative, now_iso(), root_folder_id=root.id, **fields
            )
        else:
            store.add_episode_file(conn, ids, relative, now_iso(), root_folder_id=root.id, **fields)
        parted.part(conn, kind, ids)
        conn.executemany(
            f"UPDATE {table} SET file_id = ? WHERE id = ?",  # nosec B608
            [(file_id, slot) for slot, file_id in slots],
        )


def carry_on(
    conn: sqlite3.Connection,
    plex: PlexClient | None,
    nzbget: NzbgetClient | None,
    *,
    stop: Callable[[], bool] = lambda: False,
    now: datetime | None = None,
) -> None:
    """Take each disk that is being set up as far as it goes now, and record what one that is
    set up already has on it. To be called outside a write transaction."""
    now = now or now_utc()
    waiting = unended(conn)
    # One whose steps are all done but which was not finished is finished here.
    for disk in places.disks(conn, "adding", "in_use"):
        if disk.id not in waiting:
            continue
        with disk_locks[disk.id]:
            # Given up since it was listed.
            if places.disk(conn, disk.id) is None:
                continue
            try:
                _carry(conn, disk.id, plex, nzbget, stop, now)
            except Exception:  # rationale: told on the row, and one disk holds up none
                logger.exception("disks.setup_failed disk=%s", disk.id)
                for step, found in _setup(conn, disk.id).items():
                    if found["state"] != "done":
                        said = "Something went wrong. Try again."
                        _set(conn, disk.id, step, "failed", "failed", said)
                        break
    if plex is not None:
        _record_found(conn, plex, now)
