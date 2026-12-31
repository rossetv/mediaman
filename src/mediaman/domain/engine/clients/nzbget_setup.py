"""Change NZBGet's settings file without losing anything in it: add categories, and switch off
the renaming that loses a season pack's episodes, both in one save and one restart.

NZBGet's ``saveconfig`` rewrites the whole file from the list it is given: an option left out
is gone, news servers and passwords with it. So what goes back is the whole of ``loadconfig``
plus the change. Whenever anything else might change on the way, nothing is written and the owner
is told what to set in NZBGet. A restart breaks off what is running, so it waits until nothing is.

The list holds every password NZBGet has: it is kept in memory only, and no value of a setting
is put in a message or a log line.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Literal, NamedTuple

from mediaman.domain.disks.rules import slug
from mediaman.domain.engine import config_store
from mediaman.domain.engine.importing.cleanup import INCOMING
from mediaman.domain.engine.library import places
from mediaman.domain.engine.library.store import list_root_folders
from mediaman.platform.db import get_db, write_transaction
from mediaman.platform.db.engine_schema import DEFAULT_CATEGORIES
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.storage.disk_reads import DiskReads

from .base import (
    DownloadClientError,
    DownloadLoginError,
    DownloadNoAnswerError,
    DownloadRefusedError,
    same_category,
)
from .nzbget import RENAME_OPTION, NzbgetClient, renames
from .path_mapping import PathMapper

logger = logging.getLogger(__name__)

#: One option of the settings file: its name and value.
Option = tuple[str, str]

_LOCK = threading.Lock()
#: Where a folder really is; a disk that does not say in time holds nobody.
_real: DiskReads[str] = DiskReads(4)
#: The settings before a save, and as sent, while that save may have left the file broken off.
_unsettled: tuple[list[Option], list[Option]] | None = None
#: Kept in ``engine_meta`` as long as ``_unsettled`` is, for a mediaman restarted meanwhile: the
#: time of that save, in seconds since 1970, and nothing of the settings.
_UNSETTLED_KEY = "nzbget_unsettled"
#: How long after that save NZBGet must have started to be known to have started since: it gives
#: its age in whole seconds.
_SINCE_SECONDS = 10
#: How long a restarted NZBGet is given to come back with the change.
_COME_BACK_SECONDS = 30
#: How long a restarted NZBGet is watched for a pause: it replays its scheduled tasks only once it
#: has loaded its queue.
_PAUSE_WATCH_SECONDS = 20
#: The room a disk needs for NZBGet's test of it, which writes as much as it can in a second.
_ROOM_FOR_TEST = 5 * 1024**3
#: How long the file is read again while NZBGet does not answer after a save.
_READ_SECONDS = 5
#: Before this version NZBGet misreads two escaped characters in a row: a value ending in two
#: backslashes loses every option after it, and ``""`` or ``\"`` cuts its own value short.
#: Testing builds of 25.4 itself still have that reader.
_MIN_VERSION = (25, 4)
_PAUSES = ("DownloadPaused", "PostPaused", "ScanPaused")
#: A job in the queue that only waits: a restart finds it again as it was.
_WAITING_JOBS = frozenset({"QUEUED", "PAUSED"})
#: Kept in ``engine_meta`` from before a restart that ends a pause of the downloading until it is
#: paused again: when the pause was to end by itself, in seconds since 1970, or 0, and of which
#: NZBGet.
_PAUSED_KEY = "nzbget_paused_until"
#: Written as a comment ahead of the new lines: NZBGet appends them straight after the file's
#: last line, which may be a comment, or spaces alone, that ends without a line break.
_COMMENT: Option = ("\n# saved by mediaman", "")
#: Saved over a file broken off inside a name. NZBGet keeps a line with no "=" but does not list
#: it, and pauses over it at each start. The first makes an option of it, one that a save without
#: it takes out; the second, once listed, shows that the first was written whole.
_MENDING: list[Option] = [(":", ""), ("mediaman:", "")]
#: What an earlier save can have left as an option: the comment joined to a last line of spaces,
#: which NZBGet does not know and pauses over, and the two above.
_LEFTOVERS = frozenset({"# saved by mediaman", ":", "mediaman:"})
#: What Docker images can have NZBGet start with, whatever its settings file says.
_START_OPTIONS = frozenset({"controlusername", "controlpassword"})
_CATEGORY_LINE = re.compile(r"category(\d+)\.", re.IGNORECASE)
#: What a new name or folder may not hold: control characters, what NZBGet cannot send back,
#: and the ``${`` it expands.
_UNWRITABLE = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\U00010000-\U0010ffff]|\$\{")


class SetupNotDone(Exception):
    """Why NZBGet's settings were not changed, or what is left to do. The message says it in
    plain words; *code* is one of

    nothing written:
    ``nzbget_old``: NZBGet is older than 25.4, or its version cannot be read;
    ``nzbget_login``: this login may not change the settings;
    ``nzbget_busy``: something is downloading, being checked or being unpacked;
    ``nzbget_paused``: the unpacking or the folder scan is paused, and a restart would end that;
    ``nzbget_unloaded``: a user name or password was saved that NZBGet has not loaded;
    ``nzbget_start_options``: NZBGet runs with another login than its file holds, most likely
    given to it as it starts, which no restart ends;
    ``nzbget_refused``: the file cannot be saved back unchanged, or NZBGet did not save it;

    ``nzbget_changed``: someone else saved the settings meanwhile; theirs are left as they are;
    ``nzbget_unsure``: the settings may be damaged and could not be put back;

    the change is saved:
    ``nzbget_restart``: NZBGet was not restarted, being busy, and needs it;
    ``nzbget_not_back``: NZBGet has not come back with it from its restart;
    ``nzbget_left_paused``: it is made, and NZBGet is paused since the restart.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _refused(message: str) -> SetupNotDone:
    return SetupNotDone("nzbget_refused", message)


def _login() -> SetupNotDone:
    return SetupNotDone(
        "nzbget_login",
        "This NZBGet login may not change NZBGet's settings. Give mediaman the main one: "
        "ControlUsername and ControlPassword, in NZBGet under Settings, Security.",
    )


def _changed(message: str) -> SetupNotDone:
    return SetupNotDone("nzbget_changed", message)


class Names(NamedTuple):
    """How NZBGet names our folders."""

    #: (NZBGet's, mediaman's) path prefixes.
    pairs: list[tuple[str, str]]
    #: False when a disk did not answer: a name that follows may be missing.
    whole: bool = True


def known_names(conn: sqlite3.Connection, client_id: int) -> Names:
    """What a person told, the newest word on a folder of ours first, and what follows from it for
    a library in the very folder a told one is in. Worked out at each read, so that a name corrected
    or taken back leaves nothing behind."""
    # Of two words on one path of NZBGet's the first told counts.
    each: dict[str, str] = {}
    for m in config_store.list_path_mappings(conn, client_id):
        each.setdefault(m["remote_prefix"].rstrip("/"), m["local_prefix"].rstrip("/"))
    told: list[tuple[str, str]] = []
    # Another name of a folder: what NZBGet has there is still found by it.
    older: list[tuple[str, str]] = []
    libraries: list[tuple[str, str]] = []
    for theirs, ours in reversed(each.items()):
        if any(ours == o for _, o in told):
            older.append((theirs, ours))
            continue
        told.append((theirs, ours))
        # Told of the incoming folder in a library, it is as good as told of the library.
        library, incoming, rest = ours.partition(f"/{INCOMING}")
        if theirs.endswith(incoming + rest):
            libraries.append((library, theirs.removesuffix(incoming + rest)))
    if not told:
        return Names([])
    roots = [root["path"].rstrip("/") for root in list_root_folders(conn)]
    folders = [folder for folder in roots if not _covered(folder, told)]
    # Without the links in them, which could lead to another disk.
    real = (
        _real.read_all([*folders, *(library for library, _ in libraries)], os.path.realpath)
        if folders
        else {}
    )
    mapper = PathMapper(told)
    follows = []
    for folder in folders:
        at = real[folder]
        for library, named in libraries:
            above, _, called = named.rpartition("/")
            beside = real[library]
            if at is None or beside is None or not above or called != os.path.basename(library):
                continue
            mine = f"{above}/{os.path.basename(at)}"
            # Not where NZBGet's folder of that name is told to be another one.
            if os.path.dirname(at) == os.path.dirname(beside) and mapper.map(mine) == mine:
                follows.append((mine, folder))
                break
    return Names(told + follows + older, None not in real.values())


def _covered(path: str, names: Iterable[tuple[str, str]]) -> bool:
    return any(f"{path}/".startswith(f"{ours}/") for _, ours in names)


def incoming_dest(folder: str, category: str, names: Sequence[tuple[str, str]]) -> str | None:
    """The folder for *category* inside the library *folder*, as NZBGet names it by *names*
    (the pairs of ``known_names``). With none, NZBGet is taken to name every folder as mediaman does; with
    some it is known not to, and a folder they say nothing of gives None."""
    local = f"{folder.rstrip('/')}/{INCOMING}/{category}"
    if names and not _covered(local, names):
        return None
    return PathMapper((ours, theirs) for theirs, ours in names).map(local)


def make_incoming(conn: sqlite3.Connection, path: str) -> tuple[bool | None, bool]:
    """Make the folder *path* where only mediaman's own part of it is missing, as NZBGet's category
    folder is before the first download. Whether it is there or may be made, None when its disk does
    not answer; and whether it is there now, which mediaman may not have the right to see to."""
    from mediaman.domain.engine import quality_files
    from mediaman.domain.engine.library import presence

    here = quality_files.is_folder(conn, path)
    if here is not False:
        return here, bool(here)
    typed = Path(path)
    above = next((p for p in typed.parents if quality_files.is_folder(conn, str(p))), None)
    parts = typed.parts
    if not above or ".." in parts or INCOMING not in parts[: len(above.parts) + 1]:
        return False, False
    media = Path(*parts[: parts.index(INCOMING)])
    missing = [p for p in (typed, *typed.parents) if p.is_relative_to(above)][-2::-1]
    # A file or a dangling link in the way is not a folder to be made, nothing is made
    # through a link out of the media folder, nor on what a disk that is away left.
    try:
        if (
            os.path.lexists(missing[0])
            or not Path(os.path.realpath(above)).is_relative_to(os.path.realpath(media))
            or presence.is_away(conn, str(media), presence.look(str(media)))
        ):
            return False, False
    except OSError:
        return False, False
    try:
        for folder in missing:
            try:
                folder.mkdir()
            except FileExistsError:
                continue  # made by another meanwhile, and as that one wants it
            parent = folder.parent.stat()
            try:
                os.chown(folder, -1, parent.st_gid)
            except OSError:
                # NZBGet, of the other group, could not write there: it may make its own.
                folder.rmdir()
                return True, False
            # After the group: a change of group drops the setgid bit. NZBGet often runs as
            # another user, and mediaman keeps its own access.
            with contextlib.suppress(OSError):
                folder.chmod(stat.S_IMODE(parent.st_mode) | stat.S_IRWXU)
    except OSError:
        return True, False
    return True, True


def sees(client: NzbgetClient, folder: str) -> Literal["yes", "no", "shut", "unknown"]:
    """Whether NZBGet has *folder*, by its own name, and may write there: its disk test opens a
    file in it. It writes for a second, the least it takes, and takes the file away again, so it
    is asked only while nothing is under way, else SetupNotDone is raised."""
    _check_idle(client)
    try:
        client.call("testdiskspeed", body=_body("testdiskspeed", [folder, 0, 1, 1]))
    except DownloadClientError as exc:
        if "No such file or directory" in str(exc):
            return "no"
        shut = ("Permission denied", "Read-only file system")
        return "shut" if any(why in str(exc) for why in shut) else "unknown"
    return "yes"


def ask_folder(
    conn: sqlite3.Connection, client: NzbgetClient, folder: str, category: str, named: str
) -> str:
    """What NZBGet says (``sees``) of the folder of *category* in the library *folder*, which it
    calls *named*; "" when the disk does not answer. "unknown" where it is not asked: mediaman
    has to make the folder first, and the disk needs room for the test."""
    here = incoming_dest(folder, category, []) or ""
    there, made = make_incoming(conn, here)
    if there is None:
        return ""
    room = made and shutil.disk_usage(here).free > _ROOM_FOR_TEST
    return sees(client, named) if room else "unknown"


def disk_categories(conn: sqlite3.Connection) -> list[places.Root]:
    """The root folders with a category of their own that NZBGet is set up for: of a disk whose
    NZBGet step waits, those it had before."""
    found = []
    for disk in places.disks(conn):
        row = conn.execute("SELECT setup FROM engine_disks WHERE id = ?", (disk.id,)).fetchone()
        setup = json.loads(row["setup"] or "{}")
        done = (setup.get("nzbget") or {}).get("state", "done") == "done"
        new = () if done else (setup.get("folders") or {}).get("roots", ())
        # A disk still being added had none before.
        if done or disk.state != "adding":
            found += [root for root in disk.roots if root.category and root.id not in new]
    return found


def add_for(
    conn: sqlite3.Connection, client: NzbgetClient, roots: Sequence[places.Root]
) -> Literal["done", "busy"]:
    """Give NZBGet a category for each of *roots*, the folders of one disk, in one save and one
    restart. A folder gets a category of its own, which is noted with it; one that the client's
    category for its kind already leads to keeps that. No category that is there is changed.

    "busy" is to be tried again later. Raises SetupNotDone for what a person has to see to.
    """
    row = conn.execute(
        "SELECT * FROM engine_download_clients WHERE enabled ORDER BY id LIMIT 1"
    ).fetchone()
    names = known_names(conn, row["id"])
    if not names.whole:
        return "busy"  # a disk does not answer, and nothing is written on a guess
    try:
        there = [_load(client), _options(client, "config")]
        wanted = _disk_wanted(conn, row, roots, there, names.pairs)
        for name, (root, named) in wanted.items():
            if all(_number(_categories(options)[0], name) for options in there):
                continue
            answer = ask_folder(conn, client, root.path, name, named)
            if not answer:
                return "busy"
            if answer == "no":
                raise _cannot_find()
            if answer == "shut":
                raise SetupNotDone(
                    "nzbget_shut", f"NZBGet may not write in {named}. Give it the right to."
                )
        set_right(
            client,
            {name: named for name, (_, named) in wanted.items()},
            whose=f"{row['id']} {row['url']}",
        )
    except SetupNotDone as exc:
        if exc.code in ("nzbget_busy", "nzbget_paused", "nzbget_restart"):
            return "busy"
        if exc.code != "nzbget_left_paused":  # the change is made, and health tells of the pause
            raise
    except DownloadClientError as exc:
        if isinstance(exc, DownloadLoginError):
            raise _login() from None
        raise _refused(
            "mediaman could not read NZBGet's settings, so nothing was changed."
        ) from None
    return "done"


def _cannot_find() -> SetupNotDone:
    return SetupNotDone(
        "nzbget_cannot_find",
        "Say what NZBGet calls it on NZBGet’s page, under Folders with two names, then try again.",
    )


def _disk_wanted(
    conn: sqlite3.Connection,
    client: sqlite3.Row,
    roots: Sequence[places.Root],
    there: list[list[Option]],
    pairs: Sequence[tuple[str, str]],
) -> dict[str, tuple[places.Root, str]]:
    """The category each of *roots* is to have, with its folder as NZBGet names it: the one noted
    with the root, else one made from the kind's and the disk's name, numbered where taken."""
    folders: dict[str, set[str]] = {}
    for options in there:
        values = {name.lower(): value for name, value in options}
        for name, number in _categories(options)[0]:
            said = values.get(f"category{number}.destdir", "")
            said = said.replace("${MainDir}", values.get("maindir", "")).rstrip("/\\")
            folders.setdefault(name.casefold(), set()).add(said)
    others = {
        r["category"].casefold()
        for r in list_root_folders(conn)
        if r["category"] and r["id"] not in {root.id for root in roots}
    }
    wanted: dict[str, tuple[places.Root, str]] = {}
    for root in roots:
        kinds = client[f"category_{root.kind}"] or DEFAULT_CATEGORIES[root.kind]
        dest = incoming_dest(root.path, kinds, pairs)
        if dest is None:
            raise _cannot_find()
        if not root.category and folders.get(kinds.casefold()) == {dest.rstrip("/\\")}:
            continue
        disk = places.disk(conn, root.disk_id) if root.disk_id else None
        base = f"{kinds}-{slug(disk.name if disk else '', ())}"
        name, number = str(root.category or base), 1
        while True:
            dest = incoming_dest(root.path, name, pairs) or ""
            key = name.casefold()
            taken = key in others or key in (n.casefold() for n in wanted)
            if not taken and folders.get(key, set()) <= {dest.rstrip("/\\")}:
                break
            number += 1
            name = f"{base}-{number}"
        if name != root.category:
            with write_transaction(conn):
                conn.execute(
                    "UPDATE engine_root_folders SET category = ? WHERE id = ?", (name, root.id)
                )
        wanted[name] = root, dest
    return wanted


class Needs(NamedTuple):
    """What NZBGet's settings lack of what mediaman needs."""

    #: The categories it does not have, and those whose folder, one of ours, is not the one wanted.
    missing: tuple[str, ...] = ()
    moved: tuple[str, ...] = ()
    #: It renames what it unpacks.
    renaming: bool = False


def _needs(
    options: list[Option],
    wanted: Mapping[str, str | None],
    move: bool,
    *,
    by_itself: bool = False,
) -> Needs:
    """What *options* lack. With *move*, a category that has an incoming folder of mediaman's,
    which nobody else would name so, is to have the one *wanted*. *by_itself*: NZBGet renames where
    its settings do not say."""
    there = _categories(options)[0]
    values = {name.lower(): value for name, value in options}
    moved = []
    for name, folder in wanted.items():
        if move and folder is not None and (n := _number(there, name)):
            now = values.get(f"category{n}.destdir", "")
            now = now.replace("${MainDir}", values.get("maindir", "")).rstrip("/\\")
            if f"/{INCOMING}/" in now.replace("\\", "/") and now != folder.rstrip("/\\"):
                moved.append(name)
    said = values.get(RENAME_OPTION.lower())
    return Needs(
        tuple(name for name in wanted if not _number(there, name)),
        tuple(moved),
        by_itself if said is None else renames({RENAME_OPTION: said}),
    )


def _both(
    file: list[Option], running: list[Option], wanted: Mapping[str, str | None], move: bool
) -> tuple[Needs, Needs]:
    """What the file lacks, and what the settings NZBGet runs with do."""
    runs = _needs(running, wanted, move)
    return _needs(file, wanted, move, by_itself=runs.renaming), runs


def joined(one: Needs, other: Needs) -> Needs:
    return Needs(
        tuple(dict.fromkeys(one.missing + other.missing)),
        tuple(dict.fromkeys(one.moved + other.moved)),
        one.renaming or other.renaming,
    )


def lacking(
    client: NzbgetClient, wanted: Mapping[str, str | None], move: bool
) -> tuple[Needs, Needs]:
    """What NZBGet's settings file lacks, and what NZBGet does as it runs. *wanted* gives each
    category's folder as NZBGet names it, None where that is not known; for *move* see
    ``_needs``."""
    return _both(_load(client), _options(client, "config"), wanted, move)


def set_right(
    client: NzbgetClient,
    wanted: Mapping[str, str],
    begin: Callable[[], object] = lambda: None,
    *,
    move: bool = False,
    whose: str = "",
) -> Needs:
    """Give NZBGet each category of *wanted* (name to output folder as NZBGet names it), for
    *move* see ``_needs``, and have it leave the names of what it unpacks alone
    (``RENAME_OPTION``). Then restart NZBGet and wait until it runs so. *begin* is called once it
    is known that something is to change and can be. *whose* names this NZBGet among others
    (``pause_again``).

    Returns what it lacked. Writes and restarts nothing when that is nothing. Raises SetupNotDone,
    whose code tells whether anything was written.
    """
    if not all(writable(name, folder) for name, folder in wanted.items()):
        raise _refused(
            "mediaman cannot write that category name or folder into NZBGet's settings. Do it by "
            "hand."
        )
    with _LOCK:
        try:
            check_version(client)
            _check_idle(client)
            _settle(client)
            read = _load(client)
            before = [option for option in read if option[0].strip() not in _LEFTOVERS]
            running = _options(client, "config")
            file, runs = _both(before, running, wanted, move)
            lacked = joined(runs, file)
            if not any(lacked):
                return lacked
            if any(value == "***" for _, value in read):
                raise _login()
            options = _fixed(before, wanted, file)
            if options != read:
                _check_goes_back_unchanged(client, before, running)
            begin()
            if options != read:
                _write(client, read, before, options)
        except DownloadClientError as exc:
            if isinstance(exc, DownloadLoginError):
                raise _login() from None
            raise _refused(
                "mediaman could not read NZBGet's settings, so nothing was changed."
            ) from None
        _restart(client, lambda options: not any(_needs(options, wanted, move)), whose)
    logger.info(
        "NZBGet got %d categories and %d folders, renaming switched off: %s",
        len(lacked.missing),
        len(lacked.moved),
        lacked.renaming,
    )
    return lacked


def _fixed(options: list[Option], wanted: Mapping[str, str], needs: Needs) -> list[Option]:
    there = _categories(options)[0]
    new = {f"category{_number(there, n)}.destdir": wanted[n] for n in needs.moved}
    if needs.renaming:
        new[RENAME_OPTION.lower()] = "no"
    fixed = [(name, new.pop(name.lower(), value)) for name, value in options]
    if needs.renaming and RENAME_OPTION.lower() in new:
        fixed.append((RENAME_OPTION, "no"))
    return fixed + _new_lines(options, {name: wanted[name] for name in needs.missing})


def writable(name: str, folder: str) -> bool:
    """Whether NZBGet's settings file can hold the category and its folder."""
    for text in (name, folder):
        # NZBGet trims the end of a line as it reads it back.
        if not text or text != text.strip() or _UNWRITABLE.search(text):
            return False
    # The name is a folder's too, inside the library's hidden incoming folder.
    return not name.startswith(".") and "/" not in name and "\\" not in name


def check_version(client: NzbgetClient) -> None:
    """Raise SetupNotDone for an NZBGet whose settings saving could lose."""
    version = re.match(r"(\d+)\.(\d+)(.*)", client.version())
    number = (int(version[1]), int(version[2])) if version else (0, 0)
    if number < _MIN_VERSION or (version and number == _MIN_VERSION and version[3]):
        raise SetupNotDone(
            "nzbget_old",
            "NZBGet older than 25.4 can lose settings when another program saves them. Update "
            "NZBGet, or do it by hand.",
        )


def _check_idle(client: NzbgetClient) -> dict[str, object]:
    """NZBGet's status, with nothing under way that a restart would break off. A pause of the
    downloading is no hindrance (``pause_again``)."""
    status = client.status()
    if status.get("PostPaused") or status.get("ScanPaused"):
        raise SetupNotDone(
            "nzbget_paused",
            "NZBGet's unpacking or folder scan is paused. mediaman goes on by itself once you "
            "resume it in NZBGet.",
        )
    jobs = client.call_list("listgroups")
    under_way = status.get("PostJobCount") or status.get("ServerStandBy") is False
    if under_way or any(job.get("Status") not in _WAITING_JOBS for job in jobs):
        raise SetupNotDone(
            "nzbget_busy", "mediaman does this by itself once NZBGet's current downloads are done."
        )
    return status


def _options(client: NzbgetClient, method: str) -> list[Option]:
    # With an object hook the reply is decoded strictly: a byte NZBGet passes on raw fails
    # rather than being guessed at.
    options = []
    for item in client.call_list(method, object_hook=dict):
        name, value = item.get("Name"), item.get("Value")
        if not isinstance(name, str) or not isinstance(value, str):
            raise DownloadClientError(f"NZBGet reply for '{method}' is not a list of options")
        options.append((name, value))
    if not options:
        raise DownloadClientError(f"NZBGet reply for '{method}' holds no option")
    return options


def _load(client: NzbgetClient) -> list[Option]:
    """The settings file as it is, ``${MainDir}`` and the like unexpanded."""
    return _options(client, "loadconfig")


def _check_goes_back_unchanged(
    client: NzbgetClient, options: list[Option], running: list[Option]
) -> None:
    """Refuse whatever saving the list back would alter."""
    # NZBGet matches names without their case, writes the first value to every line of that
    # name and appends the option once more.
    names = [name.lower() for name, _ in options]
    if len(set(names)) != len(names):
        raise _refused(
            "NZBGet's settings file has a setting written twice. Remove one of the two, or do "
            "it by hand."
        )
    if _holds_non_ascii(client):
        raise _refused(
            "NZBGet's settings hold accented or special characters, such as é, which saving "
            "could change. Do it by hand."
        )
    # loadconfig trims the end of each value; the running settings still have it.
    if any(value != value.rstrip() for _, value in running):
        raise _refused(
            "A setting in NZBGet ends with a space, which saving would drop. Remove the space, "
            "or do it by hand."
        )
    loaded = {name.lower(): value for name, value in running}
    unlike = {
        name.lower()
        for name, value in options
        if ("password" in name.lower() or "username" in name.lower())
        and loaded.get(name.lower()) != value
    }
    if unlike - _START_OPTIONS:
        raise SetupNotDone(
            "nzbget_unloaded",
            "NZBGet has saved settings it has not loaded yet. Restart NZBGet, and mediaman "
            "goes on by itself.",
        )
    if unlike:
        raise SetupNotDone(
            "nzbget_start_options",
            "NZBGet runs with another login than its settings file holds, as it does when Docker "
            "gives it one. In NZBGet under Settings, Security, set ControlUsername and "
            "ControlPassword to the login it runs with.",
        )


def _holds_non_ascii(client: NzbgetClient) -> bool:
    """Whether the settings file holds anything but plain ASCII, which alone is sure to go
    back as it is: NZBGet lists the one byte of a Latin-1 "é" and the two of a UTF-8 one alike.
    It reads a byte that is not ASCII together with those after it, so the
    text may decode to anything, ASCII too; in the reply as it is sent, though, each is a
    ``\\u`` escape or a byte of its own. Bytes it drops at the very end of a value cannot be
    seen."""
    reply = client.reply("loadconfig")
    if b'"Name"' not in reply:
        raise DownloadClientError("NZBGet reply for 'loadconfig' holds no option")
    return not reply.isascii() or b"u" in re.findall(rb"\\(.)", reply)


def _number(there: list[tuple[str, int]], name: str) -> int | None:
    """The number of the category *name*, which counts from 1."""
    return next((n for theirs, n in there if same_category(theirs, name)), None)


def _categories(options: list[Option]) -> tuple[list[tuple[str, int]], int]:
    """The categories NZBGet reads from *options*, each with its name and number; and the first
    number with no line, where it stops reading."""
    values = {name.lower(): value for name, value in options}
    used = {int(m[1]) for name, _ in options if (m := _CATEGORY_LINE.match(name))}
    found: list[tuple[str, int]] = []
    n = 1
    while n in used:
        if name := values.get(f"category{n}.name"):
            found.append((name, n))
        n += 1
    return found, n


def _new_lines(options: list[Option], wanted: Mapping[str, str]) -> list[Option]:
    """The lines that add *wanted*, which the file lacks."""
    used = {int(m[1]) for name, _ in options if (m := _CATEGORY_LINE.match(name))}
    _, gap = _categories(options)
    unread = any(m > gap for m in used)

    lines: list[Option] = []
    n = gap
    for name, folder in wanted.items():
        while n in used:
            n += 1
        used.add(n)
        lines += [(f"Category{n}.Name", name), (f"Category{n}.DestDir", folder)]
    # Filling the gap would have NZBGet read the categories after it, which it does not now.
    if lines and unread:
        raise _refused(
            f"NZBGet has no category number {gap} but has later ones, which it does not read. "
            "Number them without a gap in NZBGet, or do it by hand."
        )
    return lines


def _body(method: str, params: list[object]) -> bytes:
    """A call as UTF-8: NZBGet keeps one byte of a "\\u00e9"."""
    return json.dumps({"method": method, "params": params}, ensure_ascii=False).encode()


def _save(client: NzbgetClient, options: list[Option]) -> None:
    """Raises DownloadClientError unless NZBGet says it wrote the file."""
    entries = [{"Name": name, "Value": value} for name, value in options]
    # It reads the two fields of an entry by position: Name, then Value.
    if client.call("saveconfig", body=_body("saveconfig", [entries])) is not True:
        raise DownloadRefusedError("NZBGet did not run saveconfig")


def _write_note(key: str, note: str) -> None:
    with write_transaction(conn := get_db()):
        conn.execute("INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)", (key, note))


def _note_unsettled(before: list[Option], sent: list[Option]) -> None:
    global _unsettled
    try:
        _write_note(_UNSETTLED_KEY, str(int(time.time())))
    except sqlite3.Error:
        logger.exception("could not note that NZBGet's settings are being saved")
        raise _refused(
            "mediaman could not write to its own database, so nothing was changed. Check that "
            "its disk is not full."
        ) from None
    _unsettled = before, sent


def _note_settled() -> None:
    global _unsettled
    _unsettled = None
    # A note left behind only holds up the next change until NZBGet has been restarted.
    try:
        with write_transaction(conn := get_db()):
            conn.execute("DELETE FROM engine_meta WHERE key = ?", (_UNSETTLED_KEY,))
    except sqlite3.Error:
        logger.exception("could not note that NZBGet's settings are saved")


def _check_not_forgotten(client: NzbgetClient) -> None:
    """Leave alone what a save of an earlier run of mediaman may have left broken off: nothing
    is known of it now. Once NZBGet has started since, it runs with whatever is there."""
    noted = (
        get_db()
        .execute("SELECT value FROM engine_meta WHERE key = ?", (_UNSETTLED_KEY,))
        .fetchone()
    )
    if noted is None:
        return
    # A clock that was ahead when the note was made would keep every later start before it.
    since = min(int(noted[0]), int(time.time()))
    if since < int(noted[0]):
        # The change is refused either way, and the next one tries to write it again.
        with contextlib.suppress(sqlite3.Error):
            _write_note(_UNSETTLED_KEY, str(since))
    age = client.status().get("UpTimeSec")
    if not isinstance(age, int) or time.time() - age < since + _SINCE_SECONDS:
        raise SetupNotDone(
            "nzbget_unsure",
            "mediaman was restarted before it could tell whether NZBGet had saved its settings "
            "whole. Open NZBGet's Settings and look them over, the news servers first. Once they "
            "are right, restart NZBGet. If NZBGet then pauses, its Messages name "
            "the line to take out of its settings file.",
        )
    _note_settled()


def _settle(client: NzbgetClient) -> None:
    """Put back what an earlier save may have left broken off, before anything is made of it."""
    if _unsettled is None:
        _check_not_forgotten(client)
        return
    before, sent = _unsettled
    found = _read_back(client)
    if not found:
        raise _unsure()
    # Equal to *before* it may still end in a piece of a name, which is not listed.
    if found != sent and (_shortened(found, before) or _shortened(found, sent)):
        _note_unsettled(before, sent)
        _put_back(client, before)
    _note_settled()


def _write(
    client: NzbgetClient, read: list[Option], before: list[Option], sent: list[Option]
) -> None:
    """Save *sent* over the file that holds *read*, and read it back; put *before* back if the
    save left the file broken off."""
    # A save from NZBGet's own page, or a download, may have arrived since the file was read.
    _check_idle(client)
    if _load(client) != read:
        raise _changed(
            "NZBGet's settings were saved by someone else just now, so nothing was changed. "
            "mediaman tries again by itself."
        )
    failure: DownloadClientError | None = None
    _note_unsettled(before, sent)
    try:
        _save(client, [_COMMENT, *sent])
    except DownloadClientError as exc:
        failure = exc
    after = _read_back(client)
    if after is None:
        raise _unsure()
    if after == sent:  # written, whether or not the answer arrived
        _note_settled()
        return
    if after == read and failure and not isinstance(failure, DownloadNoAnswerError):
        _note_settled()
        if isinstance(failure, DownloadLoginError):
            raise _login()
        raise _refused(
            "NZBGet did not save the change, so nothing was changed. Give NZBGet the right to "
            "write its settings file, nzbget.conf."
        )
    if after and after != read and not _shortened(after, sent):
        _note_settled()
        raise _changed(
            "NZBGet's settings are not as mediaman saved them, perhaps because someone else "
            "changed them, so they were left as they are. Check them in NZBGet."
        )
    # NZBGet is not restarted: it goes on with the settings it has in memory.
    _put_back(client, before)
    _note_settled()
    raise _refused(
        "NZBGet did not save the settings as they were sent, so they were put back as they "
        "were. Check that its disk is not full."
    )


def _put_back(client: NzbgetClient, options: list[Option]) -> None:
    """Save *options* over a file that was broken off, leaving nothing of the break."""
    with contextlib.suppress(DownloadClientError):
        _save(client, [*_MENDING, *options])
    if _MENDING[-1] in (_read_back(client) or []):
        with contextlib.suppress(DownloadClientError):
            _save(client, options)
        if _read_back(client) == options:
            return
    raise _unsure()


def _unsure() -> SetupNotDone:
    logger.error("NZBGet's settings may be damaged after saving them")
    return SetupNotDone(
        "nzbget_unsure",
        "NZBGet may not have saved its settings properly, perhaps for want of disk space. "
        "mediaman puts them back by itself once it can. Or open its Settings and look them over, the "
        "news servers first. Do not restart NZBGet until they are right.",
    )


def _read_back(client: NzbgetClient) -> list[Option] | None:
    """The file after a save: empty when NZBGet answers with no list of settings, None when it
    does not answer."""
    deadline = time.monotonic() + _READ_SECONDS
    while True:
        try:
            return _load(client)
        except DownloadClientError as exc:
            if not isinstance(exc.__cause__, SafeHTTPError):
                return []
        if time.monotonic() >= deadline:
            return None
        time.sleep(1)


def _shortened(found: list[Option], whole: list[Option]) -> bool:
    """Whether *found* is what NZBGet lists of a file of *whole* broken off somewhere."""
    if not 0 < len(found) <= len(whole):
        return False
    last = len(found) - 1
    name, value = found[last]
    # The first byte alone of an accented letter is listed as another letter.
    if value and not value[-1].isascii():
        value = value[:-1]
    return (
        found[:last] == whole[:last] and name == whole[last][0] and whole[last][1].startswith(value)
    )


def _restart(client: NzbgetClient, loaded: Callable[[list[Option]], bool], whose: str) -> None:
    """NZBGet reads its settings only when it starts; ``reload`` starts it over."""
    try:
        status = _check_idle(client)
        until = _paused_until(status)
        if until is not None:
            _write_note(_PAUSED_KEY, f"{until} {whose}")
    except (SetupNotDone, DownloadClientError, sqlite3.Error):
        raise SetupNotDone(
            "nzbget_restart",
            "The change is saved. mediaman restarts NZBGet for it once nothing is downloading.",
        ) from None
    # A lost answer may be NZBGet already going down: only its settings afterwards tell.
    with contextlib.suppress(DownloadClientError):
        client.call("reload")
    deadline = time.monotonic() + _COME_BACK_SECONDS
    while True:
        with contextlib.suppress(DownloadClientError):
            if until is not None:
                _pause(client, until)
            if loaded(_options(client, "config")):
                break
        if time.monotonic() >= deadline:
            raise SetupNotDone(
                "nzbget_not_back",
                "The change is saved, but NZBGet has not come back with it. Restart NZBGet.",
            )
        # Paused again before it has fetched much.
        time.sleep(1 if until is None else 0.2)
    pause_again(client, whose)
    _check_not_left_paused(client, _PAUSES if until is None else _PAUSES[1:])


def _paused_until(status: dict[str, object]) -> int | None:
    """When the pause of the downloading is to end by itself, 0 for never; None without one."""
    if not status.get("DownloadPaused"):
        return None
    ends, now = status.get("ResumeTime"), status.get("ServerTime")
    if not isinstance(ends, int) or not isinstance(now, int) or not ends:
        return 0
    return int(time.time()) + ends - now


def _pause(client: NzbgetClient, until: int) -> None:
    left = until - int(time.time())
    if until and left <= 0:
        return  # it is over
    client.call("pausedownload")
    if until:
        client.call("scheduleresume", [left])


def pause_again(client: NzbgetClient, whose: str) -> None:
    """Pause the downloading that a restart of ours has let go on, for as long as it was to be;
    never that of another NZBGet than *whose*."""
    row = get_db().execute("SELECT value FROM engine_meta WHERE key = ?", (_PAUSED_KEY,)).fetchone()
    if row is None:
        return
    until, _, of = row[0].partition(" ")
    if of == whose:
        try:
            _pause(client, int(until))
        except DownloadClientError:
            return  # the note stays, for the next look
    with write_transaction(conn := get_db()):
        conn.execute("DELETE FROM engine_meta WHERE key = ?", (_PAUSED_KEY,))


def _check_not_left_paused(client: NzbgetClient, pauses: tuple[str, ...]) -> None:
    """None of *pauses* was on before the restart. None is ended from here: a person may have
    set it since, and errors in NZBGet's settings pause it too."""
    deadline = time.monotonic() + _PAUSE_WATCH_SECONDS
    while True:
        with contextlib.suppress(DownloadClientError):
            status = client.status()
            if any(status.get(flag) for flag in pauses):
                raise SetupNotDone(
                    "nzbget_left_paused",
                    "The change is made, but NZBGet is paused since its restart. Look in "
                    "NZBGet, and resume it there.",
                )
        if time.monotonic() >= deadline:
            return
        time.sleep(1)
