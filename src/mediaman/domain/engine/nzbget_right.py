"""Keeps the NZBGet in use set as mediaman needs it, by itself: a category for each library, and
its renaming of what it unpacks switched off.

``look`` asks NZBGet what it lacks and has ``nzbget_setup.set_right`` change just that. It is
called when a connection is saved, by a page that shows downloading, and every few minutes; once
NZBGet is found right it is not asked again until its login or a library changes. What has to wait
is taken up by a later look. After a refused save the next is tried only after a pause that doubles
each time, or when an admin has NZBGet checked.

Until it is right nothing is sent to it (``holds``), as what comes could not be filed. What is
known is kept in memory: after a start the first look finds it out anew.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import replace
from typing import Literal, NamedTuple

import requests

from mediaman.domain.engine import config_store, news_server, read_cache
from mediaman.domain.engine.clients import nzbget_setup
from mediaman.domain.engine.clients.base import DownloadClientError
from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig
from mediaman.domain.engine.clients.path_mapping import PathMapper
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
#: How long what was done is told.
_TOLD_S = 600.0
#: The reasons of ``SetupNotDone`` that pass by themselves.
_PASSING = frozenset({"nzbget_busy", "nzbget_paused", "nzbget_restart"})
#: Those found by reading alone, so that looking again costs NZBGet nothing.
_NOT_TRIED = _PASSING | {"nzbget_old", "nzbget_login", "nzbget_unloaded", "nzbget_start_options"}
#: What a missing category waits for that is a problem of its own.
_UNSEEN = "folder_unseen"
#: A library on a disk whose name in NZBGet does not follow from the folders already told.
_UNKNOWN = "folder_unknown"
_SETTING = (
    "mediaman is setting NZBGet up for your libraries, and NZBGet restarts for it. This takes"
    " about a minute."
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
    #: The kinds of library it has no category for; with none, it only renames.
    kinds: tuple[str, ...] = ()
    code: str = ""
    text: str = _SETTING


_lock = threading.Lock()
_thread: threading.Thread | None = None
#: An admin has asked: a refused save is tried again now.
_asked = False
_stand: _Stand | None = None
#: When a refused save may be tried again, and how long the wait before that was.
_wait: tuple[float, float] = (0.0, 0.0)
#: What was last done, and when.
_done: tuple[str, float] = ("", 0.0)


def look(secret_key: str, *, asked: bool = False) -> None:
    """Look at NZBGet, and set right what is not, on a thread of its own: a change takes half a
    minute. While one look goes on another is not begun. *asked*: by an admin just now."""
    global _thread, _asked
    if engine_mode() != "on":
        return  # nothing is downloaded
    with _lock:
        _asked = _asked or asked
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(
                target=_run, args=(secret_key,), name="nzbget-right", daemon=True
            )
            _thread.start()


def holds() -> str | None:
    """Why nothing is to be sent to NZBGet now; None while it is right, or not known. One that
    only will not stop renaming is sent to all the same, and so is one that lacks a category
    only a person can add: the other libraries go on."""
    stand = _stand
    if stand is None or stand.state == "right" or stand.code == _UNKNOWN:
        return None
    if stand.state == "refused" and not stand.kinds:
        return None
    return stand.text


def done() -> str:
    """What was set in NZBGet a moment ago, as a sentence; "" when nothing was."""
    return _done[0] if _done[0] and time.monotonic() - _done[1] < _TOLD_S else ""


def told(problems: Iterable[Problem], mode: str) -> list[Problem]:
    """*problems*, with what NZBGet lacks told as one: that it is being set right, what that
    waits for, or why it cannot be."""
    global _stand
    found = list(problems)
    needs = [p for p in found if p.code in NEEDS]
    if needs and _stand is not None and _stand.state == "right":
        _stand = None  # changed in NZBGet since: the next look sees to it
    stand = _stand
    if mode != "on" or any(p.code == _UNSEEN for p in found):
        return found  # a missing category waits for that one, which only a person can end
    if stand is not None and stand.state == "setting":
        needs += [p for p in found if p.code in _RESTARTING]
    elif not needs:
        return found
    stand = stand or _Stand((), "setting")
    others = [p for p in found if p not in needs]
    kinds = next((p.kinds for p in needs if p.kinds), stand.kinds)
    code, at, about = (
        ("category_missing", "file", "library") if kinds else ("nzbget_renames", "get", "nzbget")
    )
    said = Problem(code, "wait", at, about, stand.text, kinds=kinds, what=stand.code or "setting")
    if stand.state != "refused":
        return [*others, said]
    if holds():
        return [replace(said, level="stop"), *others]
    return [*others, replace(said, level="warn")]


def _run(secret_key: str) -> None:
    global _stand
    try:
        _look(get_db(), secret_key)
    except (DownloadClientError, SSRFRefused, requests.RequestException, ValueError) as exc:
        # Its kind only: what NZBGet replied can hold passwords.
        logger.info("could not look at NZBGet's settings: %s", type(exc).__name__)
    except Exception as exc:
        logger.error("looking at NZBGet's settings failed: %s", type(exc).__name__)
    finally:
        if _stand is not None and _stand.state == "setting":
            _stand = None  # broken off: nothing is being set any more


def _look(conn: sqlite3.Connection, secret_key: str) -> None:
    global _asked, _stand, _wait, _done
    from mediaman.domain.engine import health_check

    asked, _asked = _asked, False

    def find(*, probe: bool) -> health_check.Found:
        return health_check.find(conn, secret_key, [], mode="on", now=now_utc(), probe=probe)

    found = find(probe=False)
    row = found.client
    if row is None or not row["enabled"] or row.get("unreadable"):
        _stand = None
        return
    wanted = {
        library.category: nzbget_setup.incoming_dest(
            library.fact.folder, library.category, found.mappings
        )
        for library in found.libraries
        if library.fact.folder is not None
    }
    login = config_store.changed_at(conn, "client", row["id"], "login_changed")
    key = (row["id"], row["url"], login, *sorted(wanted.items()))
    before = _stand if _stand is not None and _stand.key == key else None
    if before is None:
        _stand = None
    if asked or before is None:
        _wait = (0.0, 0.0)
    client = NzbgetClient(NzbgetConfig(row["url"], row["username"] or "", row["password"] or ""))
    nzbget_setup.pause_again(client)
    if before is not None and before.state == "right" and not asked:
        return

    has = health_check.ask(row)
    if has.answer != "ok":
        return
    there = {category.name for category in has.categories}
    kinds = tuple(x.fact.kind for x in found.libraries if x.category in wanted.keys() - there)
    # Not known after a start: what was held before it is searched for as well.
    held = before is None or holds() is not None

    def stands(state: Literal["setting", "waits", "refused"], code: str, text: str) -> None:
        global _stand
        _stand = _Stand(key, state, kinds, code, text.replace("'", "’"))

    def right() -> None:
        global _stand
        _stand = _Stand(key, "right")
        _send_unsent(conn, held)

    if not kinds and not has.renames:
        right()
        return
    if before is None:
        stands("setting", "", _SETTING)
    # A folder is written only under the name NZBGet has for it: a guess would have NZBGet make it
    # where nobody finds what comes.
    left = None
    if kinds and any(p.code == _UNSEEN for p in find(probe=True).problems):
        left, wanted = (_UNSEEN, "mediaman can’t see NZBGet’s folder."), {}
    for library in found.libraries:
        folder = library.fact.folder or ""
        if library.category in wanted.keys() - there and not nzbget_setup.name_known(
            folder, found.mappings
        ):
            left = (
                _UNKNOWN,
                f"mediaman does not know what NZBGet calls {folder}. In NZBGet under Settings, "
                f"Categories, add {library.category} with that folder.",
            )
            del wanted[library.category]
    if left is not None and not has.renames and wanted.keys() <= there:
        stands("refused", *left)
        return
    if time.monotonic() < _wait[0]:
        return
    try:
        added, renamed = nzbget_setup.set_right(
            client, wanted, lambda: stands("setting", "", _SETTING)
        )
    except nzbget_setup.SetupNotDone as exc:
        if before is None or before.code != exc.code:
            logger.warning("NZBGet is not set right yet: %s", exc.code)
        if exc.code not in _NOT_TRIED:
            pause = min(max(_wait[1] * 2, _AGAIN_S), _LONGEST_S)
            _wait = (time.monotonic() + pause, pause)
        # The change is made: that NZBGet is paused is told as such.
        if exc.code != "nzbget_left_paused":
            stands("waits" if exc.code in _PASSING else "refused", exc.code, str(exc))
            if holds() is None:
                _send_unsent(conn, held)
            return
        added, renamed = [], False
    finally:
        read_cache.forget_all()  # it holds NZBGet's answers alone
    for library in found.libraries:
        ours = nzbget_setup.incoming_dest(library.fact.folder or "", library.category, [])
        theirs = wanted.get(library.category, "")
        if library.category in added and PathMapper(found.mappings).map(theirs) != ours:
            # Written under a name that follows from the others: it need not be asked for.
            config_store.add_path_mapping(conn, row["id"], theirs, ours)
    did = ["Added mediaman’s categories to NZBGet."] if added else []
    did += ["Switched off NZBGet’s renaming of unpacked files."] if renamed else []
    if did:
        _done = (" ".join(did), time.monotonic())
    if left is not None:
        stands("refused", *left)
        if holds() is None:
            _send_unsent(conn, held)
    else:
        right()


def _send_unsent(conn: sqlite3.Connection, held: bool) -> None:
    """Search again for what was found and could not be sent while NZBGet was held back."""
    if held:
        for unit, reason in news_server.unsent(conn):
            enqueue(conn, unit, reason, now_iso())
