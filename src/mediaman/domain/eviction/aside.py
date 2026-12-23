"""What people's deletes put aside, and what removes it behind them.

A slow disk takes seconds to give back a large file. So a delete only moves the title's files into
the hidden folder ``ASIDE`` of their library's folder, which is all there is to know of them:
whatever lies there is to be removed. ``free`` looks in that folder of every library, as mediaman
starts, at each library sync and after each delete, and one thread for each folder removes files
until none is left; those of one disk take turns. Until its file is gone the evictor counts its
bytes as on their way (``waiting``), and from then on by the note of its removal.

A file that cannot be removed is said in the log, left for the next look, and not counted: its
space may never come.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Hashable

from mediaman.domain.eviction import removing
from mediaman.domain.eviction.removed import note_removal
from mediaman.domain.library.scanner.repository.settings import read_delete_allowed_roots_setting
from mediaman.platform.db import close_db, get_db
from mediaman.platform.storage import remove_set_aside, set_aside
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.platform.storage.mounts import disk_key
from mediaman.shared.settings_reader import get_setting

logger = logging.getLogger(__name__)

_reads: DiskReads[dict[str, int] | None] = DiskReads(8, keeps=False)

_lock = threading.Lock()
# The folders a thread is at, and those of them that were put more in since it last looked.
_running: set[str] = set()
_again: set[str] = set()
_turns: defaultdict[Hashable, threading.Lock] = defaultdict(threading.Lock)
# The files that could not be removed when last tried, and the folders that could not be read.
_stuck: set[str] = set()
# What is being removed now, with its bytes: a disk may take the name out long before the room is back.
_going: dict[str, int] = {}
_unread: set[str] = set()


def folders(conn: sqlite3.Connection) -> set[str]:
    """Every folder files may have been put aside in: each library's, ticked or not, and those
    mediaman may delete from."""
    thresholds = get_setting(conn, "disk_thresholds", default={})
    paths = [
        cfg.get("path") if isinstance(cfg, dict) else None
        for cfg in (thresholds.values() if isinstance(thresholds, dict) else ())
    ]
    paths += read_delete_allowed_roots_setting(conn, quiet=True)
    return {os.path.normpath(p.strip()) for p in paths if isinstance(p, str) and p.strip()}


def _look(folder: str) -> dict[str, int] | None:
    """``set_aside``; none for a folder mediaman may not read, as what is in it cannot be removed
    either, and None where its disk fails to say, as it may do for a moment. Each is said in the
    log once."""
    try:
        found = set_aside(folder)
    except OSError as exc:
        with _lock:
            told = folder in _unread
            _unread.add(folder)
        if not told:
            logger.warning("media.delete_aside_unread folder=%s — %s", folder, exc)
        return {} if isinstance(exc, PermissionError) else None
    with _lock:
        _unread.discard(folder)
    return found


def waiting(folder: str) -> dict[str, int] | None:
    """The files put aside in *folder* that are still to go, with the bytes each frees; None when
    the disk does not say, or not in time."""
    found = _reads.read(folder, _look)
    if found is None:
        return None
    with _lock:
        going = {p: s for p, s in _going.items() if os.path.dirname(os.path.dirname(p)) == folder}
    return {path: size for path, size in found.items() if path not in _stuck} | going


def free(conn: sqlite3.Connection) -> None:
    """Have whatever lies aside removed, on threads of their own; never raises."""
    # rationale: the titles are deleted already, and the next library sync looks again.
    try:
        for folder in folders(conn):
            with _lock:
                if folder in _running:
                    _again.add(folder)
                    continue
                _running.add(folder)
            try:
                threading.Thread(
                    target=_empty, args=(folder,), name="delete-aside", daemon=True
                ).start()
            except RuntimeError:
                with _lock:
                    _running.discard(folder)
                raise
    except Exception:
        logger.warning("media.delete_aside_failed", exc_info=True)


def _empty(folder: str) -> None:
    while True:
        # rationale: nobody is there to hear it, and the next library sync looks again.
        try:
            if _look(folder):
                with _turns[disk_key(folder)]:
                    _remove_all(folder)
        except Exception as exc:
            logger.warning("media.delete_aside_failed folder=%s — %s", folder, exc)
        finally:
            close_db()
        with _lock:
            if folder not in _again:
                _running.discard(folder)
                return
            _again.discard(folder)


def _remove_all(folder: str) -> None:
    """Remove what lies aside in *folder*, and what comes meanwhile, each file tried once."""
    failed: set[str] = set()
    with removing.entered([folder]) as got_on:
        while files := {p: size for p, size in (_look(folder) or {}).items() if p not in failed}:
            path, size = next(iter(files.items()))
            got_on(size)
            # Counted by its name here until it is gone, and by this note from then on.
            note_removal(get_db(), path, size)
            began = time.monotonic()
            with _lock:
                _going[path] = size
            try:
                remove_set_aside(path)
            except OSError as exc:
                failed.add(path)
                if path not in _stuck:
                    logger.warning("media.delete_aside_stays path=%s — %s", path, exc)
                _stuck.add(path)
                continue
            finally:
                with _lock:
                    del _going[path]
            _stuck.discard(path)
            if time.monotonic() - began >= removing.ANSWERS_WITHIN:
                # Gone only now, and its space may still be late.
                note_removal(get_db(), path, size)
