"""Say in the log what the app was doing when its event loop stood still.

While the loop is held nothing is answered, and by the time anyone looks the cause is gone.
"""

from __future__ import annotations

import asyncio
import logging
import resource
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import FrameType

logger = logging.getLogger(__name__)

_LOOK_EVERY = 2.0
_LATE_AFTER = 2.0
_SAY_EVERY = 60.0
_FRAMES = 8
_CGROUP = Path("/sys/fs/cgroup")


def start(loop: asyncio.AbstractEventLoop) -> Callable[[], None]:
    """Watch *loop*, the running one, on a thread of its own; the answer stops that."""
    stop = threading.Event()
    args = (loop, threading.get_ident(), stop)
    threading.Thread(target=_watch, args=args, name="stall-watch", daemon=True).start()
    return stop.set


def _watch(
    loop: asyncio.AbstractEventLoop,
    loop_thread: int,
    stop: threading.Event,
    look_every: float = _LOOK_EVERY,
    late_after: float = _LATE_AFTER,
) -> None:
    said_at = -_SAY_EVERY
    while True:
        before, began = _load(), time.monotonic()
        if stop.wait(look_every):
            return
        beat = threading.Event()
        asked = time.monotonic()
        try:
            loop.call_soon_threadsafe(beat.set)
        except RuntimeError:  # the loop is closed
            return
        # A look that comes late itself means that no thread could run, not only the loop's.
        own_delay = asked - began - look_every
        if own_delay <= late_after and beat.wait(late_after):
            continue
        say = time.monotonic() - said_at >= _SAY_EVERY
        if say:
            said_at = time.monotonic()
            logger.warning(
                "stall: the event loop is over %.0f s late, this watch %.1f s; since the last look %s; %s",
                late_after,
                own_delay,
                _spent(before, _load()),
                _stacks(loop_thread),
            )
        while not beat.wait(1.0):
            if stop.is_set():
                return
        if say:
            logger.warning("stall: over, %.1f s after it was seen", time.monotonic() - asked)


def _load() -> dict[str, float]:
    """What the process used so far, and how often its container's limits held it back."""
    used = resource.getrusage(resource.RUSAGE_SELF)
    load = {"cpu_s": used.ru_utime + used.ru_stime, "disk_faults": float(used.ru_majflt)}
    for name, key, shown in (
        ("cpu.stat", "nr_throttled", "cpu_limit_hits"),
        ("memory.events", "max", "memory_limit_hits"),
    ):
        try:
            lines = (_CGROUP / name).read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            if line.startswith(f"{key} "):
                load[shown] = float(line.split()[1])
    return load


def _spent(before: dict[str, float], now: dict[str, float]) -> str:
    return " ".join(f"{name}={now[name] - before.get(name, 0.0):.1f}" for name in now)


def _stacks(loop_thread: int) -> str:
    """Where each thread is, innermost call first, by file, line and function: never a value.

    Threads that only wait for work are left out, save the loop's.
    """
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    shown: list[str] = []
    for ident, frame in sys._current_frames().items():
        if ident == threading.get_ident():
            continue
        calls: list[str] = []
        ours = False
        at: FrameType | None = frame
        while at is not None:
            file = at.f_code.co_filename
            ours = ours or "/mediaman/" in file
            if len(calls) < _FRAMES:
                calls.append(f"{file.rsplit('/', 1)[-1]}:{at.f_lineno} {at.f_code.co_name}")
            at = at.f_back
        if ours or ident == loop_thread:
            shown.append(f"[{names.get(ident, ident)}] " + " < ".join(calls))
    return " ".join(shown)
