"""The real mediaman, for a test to drive over HTTP beside a real NZBGet.

Run as ``python -m tests.nzbget.app <TMDB stand-in's address>`` with mediaman's own environment
variables. Only TMDB is answered by a stand-in, and no other name is looked up, so nothing leaves
this machine. What mediaman does every few minutes it does every few seconds, so that a test need
not wait, and a fetch that goes on without end shows.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import stat
import sys
import time
from datetime import timedelta
from urllib.parse import urlsplit

TMDB = "api.themoviedb.org"


def _stay_here(stand_in: str) -> None:
    look_up = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else str(host)
        if name == TMDB:
            name = "93.184.215.14"  # never connected to: the stand-in answers
        elif not name.startswith("127.") and name != "localhost":
            raise socket.gaierror(f"{name} is not looked up in a test")
        return look_up(name, port, *args, **kwargs)

    # Before mediaman is imported: it keeps the resolver it finds.
    socket.getaddrinfo = getaddrinfo
    from mediaman.platform.http.client import _core

    dispatch = _core._dispatch

    def answered_here(caller, method, url, **kwargs):
        parts = urlsplit(url)
        if parts.hostname == TMDB:
            url = f"{stand_in}{parts.path}"
        return dispatch(caller, method, url, **kwargs)

    _core._dispatch = answered_here


def _hurry() -> None:
    from mediaman.domain.engine.decide import planner
    from mediaman.domain.engine.importing import watcher, watching
    from mediaman.domain.engine.live import runtime
    from mediaman.domain.engine.search import rss
    from mediaman.domain.library.scanner import scheduler
    from mediaman.domain.media_actions import swap

    runtime.SEARCH_EVERY_S = 2.0
    runtime.QUEUE_EVERY_S = 5.0
    watcher.IDLE_SECONDS = watcher.HISTORY_SECONDS = 5.0
    watcher.SENDING_GRACE = watcher.VANISHED_SECONDS = 10.0
    watcher.PATIENCE_SECONDS = 20.0
    watcher.WATCHED_SECONDS = watcher.REPAIR_SECONDS = 2.0
    watching.COMING_BACK = timedelta(0)
    rss.clamp_interval = lambda _minutes: 5 / 60
    planner.CUTOFF_PER_HOUR = 1000
    # Plex is read again at once, not a minute after an import.
    scheduler._SYNC_AHEAD_EVERY = timedelta(seconds=4)
    swap._DOWNLOAD_EVERY_S = swap._PLEX_EVERY_S = 2.0
    runtime.show_what_was_asked_for = lambda *_: scheduler.bring_library_sync_forward()
    if os.environ.get("MEDIAMAN_TEST_QUICK_DISKS"):
        _look_after_disks_often()


def _look_after_disks_often() -> None:
    """Not for every test: it measures each disk, writing to it, once there are two or more."""
    from mediaman.domain.library.scanner import scheduler

    add = scheduler._add_disks_job

    def often(jobs, disks_fn) -> None:
        add(jobs, disks_fn)
        jobs.reschedule_job("disks", trigger="interval", seconds=2)

    scheduler._add_disks_job = often


def _die_before_clearing(others: list[int]) -> None:
    """End as killed just before a finished job's history entry is deleted in NZBGet; *others*
    are the jobs of the tests before, whose entries may still be there to delete."""

    def heard(event: str, args: tuple) -> None:
        if event != "http.client.send" or not isinstance(args[1], bytes):
            return
        if b"HistoryFinalDelete" not in args[1]:
            return
        # The command, an offset, a text and the jobs' numbers.
        asked = json.loads(args[1][args[1].index(b"{") :])
        if not set(asked["params"][3]) <= set(others):
            os.kill(os.getpid(), signal.SIGKILL)

    sys.addaudithook(heard)


def _slow_copy() -> None:
    """Take a second over each large read, as a copy between slow disks does."""
    read = os.read

    def slowly(fd: int, size: int) -> bytes:
        if size >= 1 << 20:
            time.sleep(1)
        return read(fd, size)

    os.read = slowly


def _stall_after_rename() -> None:
    """Hang as a folder of a library is synced, which a file that has just taken its name in it
    waits for: the file is in place, and nothing is written of it yet."""
    fsync = os.fsync
    libraries = tuple(f"{root}/" for root in os.environ["MEDIAMAN_DELETE_ROOTS"].split(":"))

    def stall(fd: int) -> None:
        folder = stat.S_ISDIR(os.fstat(fd).st_mode)
        if folder and os.readlink(f"/proc/self/fd/{fd}").startswith(libraries):
            time.sleep(600)
        fsync(fd)

    os.fsync = stall


def _die_at_delete(name: str, *, after: bool) -> None:
    """End as killed just before, or just after, the file called *name* is deleted."""
    unlink = os.unlink

    def die(path: str, *, dir_fd: int | None = None) -> None:
        if os.path.basename(os.fsdecode(path)) != name:
            unlink(path, dir_fd=dir_fd)
            return
        if after:
            unlink(path, dir_fd=dir_fd)
        os.kill(os.getpid(), signal.SIGKILL)

    os.unlink = die


def main() -> None:
    _stay_here(sys.argv[1])
    _hurry()
    match sys.argv[2:]:
        case ["die-before-clearing", *others]:
            _die_before_clearing([int(job) for job in others])
        case ["slow-copy"]:
            _slow_copy()
        case ["stall-after-rename"]:
            _stall_after_rename()
        case ["die-before-delete", name]:
            _die_at_delete(name, after=False)
        case ["die-after-delete", name]:
            _die_at_delete(name, after=True)
        case []:
            pass
        case how:
            raise SystemExit(f"no such way to run: {how}")
    from mediaman.main import cli_main

    del sys.argv[1:]
    cli_main()


if __name__ == "__main__":
    main()
