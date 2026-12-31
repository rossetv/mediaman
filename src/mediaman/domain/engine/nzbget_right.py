"""Keeps the NZBGet in use set as mediaman needs it, by itself: a category for each library, and
its renaming of what it unpacks switched off.

``look`` reads what NZBGet lacks and has ``nzbget_setup.set_right`` change just that. It is called
when a connection is saved, by a page that shows downloading, and every few minutes; once NZBGet
is found right it is not asked again until its login, a library or a folder's name changes. After
a refused save the next is tried only after a pause that doubles each time, or when an admin has
NZBGet checked; what NZBGet lacks is read at each look all the same.

Nothing is sent to it while it is being changed, nor to one that has none of the categories
needed, as what comes could not be filed (``holds``). Each look works that out from what it reads.
"""

from __future__ import annotations

import logging
import math
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import replace
from typing import Literal, NamedTuple

import requests

from mediaman.domain.engine import config_store, news_server, read_cache
from mediaman.domain.engine.clients import nzbget_setup
from mediaman.domain.engine.clients.base import DownloadClientError, same_category
from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig
from mediaman.domain.engine.decide.search_state import enqueue
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.engine.problems import Problem
from mediaman.platform.db import get_db
from mediaman.platform.http import SSRFRefused
from mediaman.shared.time import now_iso, now_utc

logger = logging.getLogger(__name__)

#: How long after a refused save the next is tried, doubled each time up to the longest.
_AGAIN_S = 30.0
_LONGEST_S = 86400.0
#: The same for asking again about a folder NZBGet could not use, which writes nothing.
_LONGEST_ASK_S = 3600.0
#: How long what was done is told.
_TOLD_S = 600.0
#: The reasons of ``SetupNotDone`` that pass by themselves.
_PASSING = frozenset({"nzbget_busy", "nzbget_paused", "nzbget_restart"})
#: Those found by reading alone, so that looking again costs NZBGet nothing.
_NOT_TRIED = _PASSING | {"nzbget_old", "nzbget_login", "nzbget_unloaded", "nzbget_start_options"}
#: What a missing category waits for that is a problem of its own.
_UNSEEN = "folder_unseen"
#: NZBGet does not have a library's folder under the name it was to be given.
_BLIND = "nzbget_blind"
#: A library on a disk whose name in NZBGet does not follow from the folders already told.
_UNKNOWN = "folder_unknown"
_SETTING = (
    "mediaman is setting NZBGet up for your libraries, and NZBGet restarts for it. This takes"
    " about a minute."
)
_IN_VAIN = (
    "NZBGet was restarted with what mediaman set, and runs without it. Something it is started"
    " with, such as an option in its Docker settings, says otherwise."
)
#: The codes of what this sets right, or why it cannot.
NEEDS = ("category_missing", "nzbget_renames")
#: What a restarting NZBGet looks like.
_RESTARTING = ("nzbget_down", "nzbget_never")


class _Stand(NamedTuple):
    """How NZBGet stood at the last look."""

    #: The login, and the categories and folders wanted, that this is about.
    key: tuple[object, ...]
    state: Literal["setting", "waits", "refused", "right"]
    holds: bool
    #: The kinds of library it has no category, or a wrong folder, for; with none, it only renames.
    kinds: tuple[str, ...] = ()
    code: str = ""
    text: str = _SETTING
    #: The library folder a person is asked NZBGet's name for.
    path: str | None = None


_lock = threading.Lock()
_thread: threading.Thread | None = None
_running = False
#: An admin has asked: a refused save is tried again now.
_asked = False
#: What NZBGet was found right in has been changed there since.
_stale = False
_stand: _Stand | None = None
#: What the last look was about (``_Stand.key``): what follows is of it.
_key: tuple[object, ...] = ()
#: When a refused save may be tried again, and how long the wait before that was.
_wait: tuple[float, float] = (0.0, 0.0)
#: What NZBGet lacked when it was last restarted for it, and how often that has not helped.
_vain: tuple[object, int] = (None, 0)
#: What NZBGet said of each folder it was to be given, until when that counts, and the pause.
_seen: dict[str, tuple[str, float, float]] = {}
#: What was last done, and when.
_done: tuple[str, float] = ("", 0.0)


def look(secret_key: str, *, asked: bool = False) -> None:
    """Look at NZBGet, and set right what is not, on a thread of its own: a change takes half a
    minute. While one look goes on another is not begun: one that is *asked* for, by an admin just
    now, follows on it."""
    global _thread, _asked, _running
    if engine_mode() != "on":
        return  # nothing is downloaded
    with _lock:
        _asked = _asked or asked
        if not _running:
            _thread = threading.Thread(
                target=_run, args=(secret_key,), name="nzbget-right", daemon=True
            )
            _thread.start()
            _running = True


def holds() -> str | None:
    """Why nothing is to be sent to NZBGet now; None while it may be, or nothing is known."""
    stand = _stand
    return stand.text if stand is not None and stand.holds else None


def setting() -> bool:
    """Whether NZBGet is being set right now: it restarts for it, and does not answer meanwhile."""
    stand = _stand
    return stand is not None and stand.state == "setting"


def done() -> str:
    """What was set in NZBGet a moment ago, as a sentence; "" when nothing was."""
    return _done[0] if _done[0] and time.monotonic() - _done[1] < _TOLD_S else ""


def told(problems: Iterable[Problem], mode: str, *, read: bool = True) -> list[Problem]:
    """*problems*, with what NZBGet lacks told as one: that it is being set right, what that
    waits for, or why it cannot be. Without *read* they are of what NZBGet said some time ago."""
    global _stale
    found = list(problems)
    needs = [p for p in found if p.code in NEEDS]
    stand = _stand
    if needs and stand is not None and stand.state == "right":
        if not read:
            return [p for p in found if p not in needs]
        # Changed in NZBGet since: the next look reads it anew.
        _stale, stand = True, None
    if mode != "on" or any(p.code == _UNSEEN for p in found):
        return found  # a missing category waits for that one, which only a person can end
    if stand is not None and stand.state == "setting":
        needs += [p for p in found if p.code in _RESTARTING]
    elif not needs and not (stand is not None and stand.state == "refused" and stand.kinds):
        return found
    stand = stand or _Stand((), "setting", True)
    others = [p for p in found if p not in needs]
    kinds = next((p.kinds for p in needs if p.kinds), stand.kinds)
    code, at, about = (
        ("category_missing", "file", "library") if kinds else ("nzbget_renames", "get", "nzbget")
    )
    # One that waits while downloads go on is a note beside them, and has nothing to be named by.
    what = (stand.code or "setting") if stand.holds or stand.state == "refused" else None
    said = Problem(code, "wait", at, about, stand.text, kinds=kinds, what=what, path=stand.path)
    if stand.state != "refused":
        return [*others, said]
    if stand.holds:
        return [replace(said, level="stop"), *others]
    return [*others, replace(said, level="warn")]


def _run(secret_key: str) -> None:
    global _running
    while True:
        _look_through(secret_key)
        with _lock:
            if not _asked:
                _running = False
                return


def _look_through(secret_key: str) -> None:
    global _asked, _stand
    with _lock:
        asked, _asked = _asked, False
    try:
        if _look(get_db(), secret_key, asked):
            _look(get_db(), secret_key, False)  # changed: what it lacks now is read anew
    except (DownloadClientError, SSRFRefused, requests.RequestException, ValueError) as exc:
        # Its kind only: what NZBGet replied can hold passwords.
        logger.info("could not look at NZBGet's settings: %s", type(exc).__name__)
    except Exception as exc:
        logger.error("looking at NZBGet's settings failed: %s", type(exc).__name__)
    finally:
        if _stand is not None and _stand.state == "setting":
            _stand = None  # broken off: nothing is being set any more


def _tell(conn: sqlite3.Connection, stand: _Stand) -> None:
    """Keep how NZBGet stands. What was found and could not be sent while it was held back, by an
    earlier run of mediaman too, is searched for again once it is not."""
    global _stand
    held = _stand is None or _stand.holds
    _stand = stand
    if held and not stand.holds:
        for unit, reason in news_server.unsent(conn):
            enqueue(conn, unit, reason, now_iso())


def _asks(
    conn: sqlite3.Connection, client: NzbgetClient, folder: str, category: str, named: str
) -> str:
    """``nzbget_setup.ask_folder``, kept: what NZBGet cannot use it is asked again ever more
    seldom."""
    now = time.monotonic()
    said, until, pause = _seen.get(named, ("", 0.0, 0.0))
    if said and now < until:
        return said
    said = nzbget_setup.ask_folder(conn, client, folder, category, named)
    if not said:
        return ""
    pause = min(max(pause * 2, _AGAIN_S), _LONGEST_ASK_S)
    _seen[named] = (said, now + pause if said in ("no", "shut") else math.inf, pause)
    return said


def _look(conn: sqlite3.Connection, secret_key: str, asked: bool) -> bool:
    """Whether NZBGet was changed."""
    global _stale, _stand, _key, _wait, _vain, _done
    from mediaman.domain.engine import health_check
    from mediaman.domain.engine.library import presence

    stale, _stale = _stale, False

    def find(*, probe: bool) -> health_check.Found:
        return health_check.find(conn, secret_key, [], mode="on", now=now_utc(), probe=probe)

    found = find(probe=False)
    row = found.client
    if row is None or not row["enabled"] or row.get("unreadable"):
        _stand = None
        return False
    names = nzbget_setup.known_names(conn, row["id"])
    if not names.whole:
        return False  # a disk does not answer, and nothing is written on a guess
    # Each category with its kind and folder: the libraries', and those of the folders on disks.
    every: list[tuple[str, str, str]] = [
        (x.category, x.fact.kind, x.fact.folder) for x in found.libraries if x.fact.folder
    ]
    own = nzbget_setup.disk_categories(conn)
    if own:
        # Nothing is said here of a disk that is away, where a library is on others too.
        away = set(presence.disconnected(conn))
        spread = away & health_check.told_elsewhere(conn)
        every = [x for x in every if x[2] not in spread]
        every += [(r.category or "", r.kind, r.path) for r in own if r.path not in away]
    # Two libraries may share a category: the first counts.
    folders: dict[str, str] = {}
    for category, _, path in every:
        if not any(same_category(category, name) for name in folders):
            folders[category] = path
    wanted = {
        category: nzbget_setup.incoming_dest(folder, category, names.pairs)
        for category, folder in folders.items()
    }
    login = config_store.changed_at(conn, "client", row["id"], "login_changed")
    key = (row["id"], row["url"], login, *wanted.items())
    client = NzbgetClient(NzbgetConfig(row["url"], row["username"] or "", row["password"] or ""))
    whose = f"{row['id']} {row['url']}"
    nzbget_setup.pause_again(client, whose)
    before = _stand if _stand is not None and _stand.key == key else None
    if before is not None and before.state == "right" and not (asked or stale):
        return False
    if key != _key or asked:
        _key, _wait, _vain = key, (0.0, 0.0), (None, 0)
        _seen.clear()

    # With no name told NZBGet may have any for a folder that is there: it is left as it is.
    move = bool(names.pairs)
    file, runs = nzbget_setup.lacking(client, wanted, move)
    lacks = nzbget_setup.joined(runs, file)
    # One that has none of them has filed nothing yet. Any other goes on as it did.
    new = bool(wanted) and len(runs.missing) == len(wanted)
    change = (*lacks.missing, *lacks.moved)
    kinds = tuple(
        dict.fromkeys(
            kind
            for category, kind, _ in every
            if any(same_category(category, name) for name in change)
        )
    )

    def tell(
        state: Literal["setting", "waits", "refused"],
        code: str = "",
        text: str = _SETTING,
        holds: bool = new,
        path: str | None = None,
    ) -> None:
        _tell(conn, _Stand(key, state, holds, kinds, code, text.replace("'", "’"), path))

    # A folder is written only under the name NZBGet has for it: a guess would have NZBGet make it
    # where nobody finds what comes.
    todo = {name: folder for name in change if (folder := wanted[name]) is not None}
    left = None
    if lacks.missing and not move and any(p.code == _UNSEEN for p in find(probe=True).problems):
        todo, left = {}, (_UNSEEN, "mediaman can’t see NZBGet’s folder.")
    elif unknown := [name for name in lacks.missing if name not in todo]:
        left = (
            _UNKNOWN,
            f"mediaman does not know what NZBGet calls {folders[unknown[0]]}. In NZBGet under "
            f"Settings, Categories, add {unknown[0]} with that folder.",
        )
    for name in [n for n in todo if not nzbget_setup.writable(n, todo[n])]:
        left = (
            "nzbget_refused",
            f"mediaman cannot write {todo.pop(name)} into NZBGet's settings. Add {name} by hand.",
        )
    if before is None and new:
        tell("setting")  # nothing is sent there during the disk tests, which take a second each
    blind = None
    try:
        for name in [n for n in todo if n in (*file.missing, *file.moved)]:
            folder = folders[name]
            answer = _asks(conn, client, folder, name, todo[name])
            if not answer:
                return False
            if answer == "no":
                blind = blind or folder
                left = (_BLIND, f"NZBGet does not see {blind} under that name.")
            elif answer == "shut":
                left = (
                    "nzbget_shut",
                    f"NZBGet may not write in {todo[name]}. Give it the right to.",
                )
            if answer in ("no", "shut"):
                del todo[name]
    except nzbget_setup.SetupNotDone as exc:
        tell("waits", exc.code, str(exc))
        return False
    if not todo and not lacks.renaming:
        if left is None:
            read_cache.forget_all()  # what it said before it was put right by hand
            _tell(conn, _Stand(key, "right", False))
        else:
            tell("refused", *left, path=blind)
        return False
    if before is not None and time.monotonic() < _wait[0]:
        _tell(conn, before._replace(holds=new, kinds=kinds))
        return False
    # A restart alone that has not helped will not help now, and no save is made a third time.
    if _vain[0] != lacks:
        _vain = (lacks, 0)
    elif _vain[1] >= (2 if any(file) else 1):
        tell("refused", "nzbget_in_vain", _IN_VAIN)
        return False
    try:
        did = nzbget_setup.set_right(
            client, todo, lambda: tell("setting", holds=True), move=move, whose=whose
        )
    except nzbget_setup.SetupNotDone as exc:
        if exc.code in ("nzbget_not_back", "nzbget_left_paused"):
            _vain = (lacks, _vain[1] + 1)
        # The change is made: that NZBGet is paused is told as such.
        if exc.code == "nzbget_left_paused":
            return True
        if before is None or before.code != exc.code:
            logger.warning("NZBGet is not set right yet: %s", exc.code)
        if exc.code not in _NOT_TRIED:
            pause = min(max(_wait[1] * 2, _AGAIN_S), _LONGEST_S)
            _wait = (time.monotonic() + pause, pause)
        tell("waits" if exc.code in _PASSING else "refused", exc.code, str(exc))
        return False
    finally:
        read_cache.forget_all()  # it holds NZBGet's answers alone
    _vain = (lacks, _vain[1] + 1)
    said = ["Added mediaman’s categories to NZBGet."] if did.missing else []
    said += ["Told NZBGet its own names for your folders."] if did.moved else []
    said += ["Switched off NZBGet’s renaming of unpacked files."] if did.renaming else []
    _done = (" ".join(said), time.monotonic())
    return any(did)
