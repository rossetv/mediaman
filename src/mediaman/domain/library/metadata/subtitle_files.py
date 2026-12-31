"""Text subtitles read from the media files themselves, for the player to draw.

A subtitle stored inside a video file is taken out by ffmpeg from the file as mediaman sees it,
at the path Plex reports, a window of ``WINDOW_S`` at a time: a whole file is many gigabytes to
read. ffmpeg seeks into the file, reads on to the window's end, and keeps the cues' own times. Each
window is kept in the disk cache, and the one after it is made ready in the background.

A file mediaman cannot see, or one ffmpeg fails on, is unreadable: its subtitles are burned in
as before, and one ffmpeg failed on is not tried again for a while. A read that only runs out of
time counts so the second time in a row.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from typing import NoReturn
from xml.etree.ElementTree import Element

from mediaman.domain.library.metadata.webvtt import to_webvtt
from mediaman.domain.tv.cast.tracks import Track, is_text, part_of
from mediaman.platform.storage import disk_cache

logger = logging.getLogger(__name__)

#: Seconds of the title each window of an inside subtitle holds.
WINDOW_S = 300
#: How long a file ffmpeg failed on is taken as unreadable.
UNREADABLE_S = 3600.0
_TIMEOUT_S = 60.0
_MAX_BYTES = 4 * 1024 * 1024
# Each run reads the file from disk and can keep a core busy; more at once would slow the streams
# being played.
_SLOTS = threading.BoundedSemaphore(2)
# How long a window someone waits for waits for a slot.
_WAIT_S = 20.0
_KEEP_S = 30 * 86400.0
# The image installs its own ffmpeg in /usr/local/bin.
_ENV = {"PATH": "/usr/local/bin:/usr/bin:/bin"}
# How long after a window's end the read goes on, for a cue stored a little late in the file.
_LATE_S = 5
# Later than any title lasts.
_NEVER_S = 10_000_000
# The device every write to fails, which ends a read at the window's end.
_FULL = "/dev/full"
# What ffmpeg ends with once it has written to it.
_READ_ENOUGH = 256 - errno.ENOSPC
# What reading text subtitles out of Matroska and MP4 needs of an ffmpeg.
_NEEDS = {"-demuxers": ("matroska", "mov"), "-encoders": ("subrip",), "-muxers": ("srt", "mpegts")}

#: (file, stream index) -> until when ffmpeg is not run on it again.
_unreadable: dict[tuple[str, int], float] = {}
#: (file, stream index) -> until when another slow read of it is the second in a row.
_slow: dict[tuple[str, int], float] = {}
_lock = threading.Lock()


class Unreadable(Exception):
    """The subtitle could not be read from its file."""


class Busy(Exception):
    """As many subtitles as may be are being read already; asking again soon may do."""


@functools.cache
def find_ffmpeg() -> str | None:
    """This machine's ffmpeg where it can read text subtitles out of a video file, else None."""
    path = shutil.which("ffmpeg", path=_ENV["PATH"])
    if path is None:
        return None
    if not os.path.exists(_FULL):
        logger.warning("there is no %s to end a subtitle's read; they are burned in", _FULL)
        return None
    for flag, names in _NEEDS.items():
        try:
            done = subprocess.run(
                [path, "-hide_banner", flag],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                env=_ENV,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        # A format with other names is listed as one word: "matroska,webm".
        listed = set(re.split(r"[\s,]+", done.stdout.decode(errors="replace")))
        if done.returncode != 0 or not all(n in listed for n in names):
            logger.warning("ffmpeg cannot read text subtitles out of files; they are burned in")
            return None
    return path


def sources(node: Element, subtitles: list[Track]) -> dict[str, dict[str, object]]:
    """Where each text subtitle of the item's metadata *node* is read from, by track id: kept
    with its stream, on the server only.

    One beside the video (``{"external": ext}``) is Plex's to give; one inside it
    (``{"file": path, "index": n}``) is read here, where the file can be seen.
    """
    part = part_of(node)
    file = part.get("file", "") if part is not None else ""
    streams = {s.get("id"): s for s in ([] if part is None else part.findall("Stream"))}
    found: dict[str, dict[str, object]] = {}
    for track in subtitles:
        stream = streams.get(track["id"])
        if stream is None or not is_text(track):
            continue
        if track["external"]:
            ext = {"subrip": "srt", "webvtt": "vtt"}.get(track["codec"] or "", track["codec"] or "")
            if ext in ("srt", "ass", "ssa", "vtt"):
                found[track["id"]] = {"external": ext}
            continue
        index = stream.get("index", "")
        if index.isdigit() and len(index) <= 3 and readable(file, int(index)):
            found[track["id"]] = {"file": file, "index": int(index)}
    return found


def readable(file: str, index: int) -> bool:
    """Whether stream *index* of *file* can be read here, as far as is known before trying."""
    if not os.path.isabs(file) or not os.path.isfile(file) or find_ffmpeg() is None:
        return False
    with _lock:
        return _unreadable.get((file, index), 0.0) <= time.monotonic()


def window(file: str, index: int, start_s: int) -> str:
    """The cues of stream *index* of *file* that start in the window from *start_s*, as
    WebVTT; the next window is made ready meanwhile. Raises ``Unreadable``, or ``Busy``."""
    start_s -= start_s % WINDOW_S
    try:
        stat = os.stat(file)
    except OSError:
        raise Unreadable("the file is not there") from None

    def key(at: int) -> str:
        return f"subtitle:{file}:{stat.st_size}:{stat.st_mtime_ns}:{index}:{at}"

    def fetch(at: int, wait_s: float | None) -> disk_cache.Image:
        return _extract(file, index, at, wait_s).encode(), {"mime": "text/vtt"}

    try:
        body, _ = disk_cache.img().get_or_fetch(
            key(start_s), _KEEP_S, _KEEP_S, lambda: fetch(start_s, _WAIT_S), hold_s=2.0
        )
    except disk_cache.Refused:
        raise Busy("another read of it takes long") from None
    after = start_s + WINDOW_S
    if readable(file, index):
        # Brief: one that could not start is not held against whoever asks for that window.
        disk_cache.img().peek(key(after), _KEEP_S, _KEEP_S, lambda: fetch(after, None), brief=True)
    return body.decode()


def _extract(file: str, index: int, start_s: int, wait_s: float | None) -> str:
    """The window's cues, read once there is a slot: *wait_s* is how long somebody waits for
    one, or None for a window made ready ahead, which starts now or not at all."""
    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        raise Unreadable("no ffmpeg that reads subtitles")
    if not (_only_run() if wait_s is None else _SLOTS.acquire(timeout=wait_s)):
        raise Busy("every slot is taken")
    # The seek comes before the input, so only the window is read; -copyts keeps the cues'
    # times as they are in the title. The first window is not sought: a seek to 0 in a
    # Matroska file without a seek index skips the cues at its start. The time sought is the
    # cues' own, also in a file that does not start at 0.
    seek = ("-seek_timestamp", "1", "-ss", str(start_s)) if start_s else ()
    args = [
        *("-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "1"),
        # How often ffmpeg looks whether an output failed, and -y lets it write to a device.
        *("-y", "-stats_period", "0.01"),
        # Of the picture, key pictures do; from an MP4 file no others are taken.
        *("-discard:V:0", "nokey"),
        *seek,
        *("-copyts", "-i", f"file:{file}"),
        # The end is the output's: an input's own does not stop at it beside -copyts.
        *("-to", str(start_s + WINDOW_S)),
        *("-map", f"0:{index}", "-c:s", "subrip", "-f", "srt", "pipe:1"),
        # That end is seen only at the next cue, which may be hours on. So the picture, which never
        # pauses, ends the run: its first packet after the window cannot be written.
        *_copy(index, start_s + WINDOW_S + _LATE_S, _FULL),
        # ffmpeg sees the failure only between packets it wants, so an output that never starts
        # goes on wanting the picture.
        *_copy(index, _NEVER_S, "/dev/null"),
    ]
    try:
        with _on_one_core():
            done = subprocess.run(
                [ffmpeg, *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                env=_ENV,
                timeout=_TIMEOUT_S,
                check=False,
            )
    except subprocess.TimeoutExpired:
        # A busy disk alone can take this long, so one slow read says nothing against the file.
        if wait_s is not None and _slow_again(file, index):
            _failed(file, index, "too slow twice")
        logger.warning("subtitles: reading a subtitle from its file took too long")
        raise Busy("the disk is slow") from None
    except (OSError, subprocess.SubprocessError) as exc:
        _failed(file, index, type(exc).__name__)
    finally:
        _SLOTS.release()
    if done.returncode not in (0, _READ_ENOUGH) or len(done.stdout) > _MAX_BYTES:
        _failed(file, index, f"ffmpeg exit {done.returncode}")
    with _lock:
        _slow.pop((file, index), None)
    return to_webvtt(done.stdout, (start_s, start_s + WINDOW_S))


def _only_run() -> bool:
    """Take a slot if both are free, so that nobody waits for a window made ready ahead."""
    if not _SLOTS.acquire(blocking=False):
        return False
    alone = _SLOTS.acquire(blocking=False)
    _SLOTS.release()
    return alone


@contextlib.contextmanager
def _on_one_core() -> Iterator[None]:
    """Hold this thread, and so what it starts, to one core: ffmpeg's ``-threads`` limits only
    its decoders, not the threads it reads and writes with."""
    if sys.platform != "linux":
        yield
        return
    cores = os.sched_getaffinity(0)
    os.sched_setaffinity(0, {random.choice(sorted(cores))})
    try:
        yield
    finally:
        os.sched_setaffinity(0, cores)


def _copy(index: int, from_s: int, to: str) -> tuple[str, ...]:
    """An ffmpeg output that copies the picture and the subtitle, undecoded, from *from_s* on
    to the device *to*, each packet at once."""
    return (
        *("-ss", str(from_s), "-map", "0:V:0?", "-map", f"0:{index}", "-c", "copy"),
        *("-max_interleave_delta", "1", "-flush_packets", "1", "-f", "mpegts", f"file:{to}"),
    )


def _slow_again(file: str, index: int) -> bool:
    """Note a slow read somebody waited for; whether the one before it was slow too."""
    with _lock:
        now = time.monotonic()
        if _slow.pop((file, index), 0.0) > now:
            return True
        _slow[(file, index)] = now + UNREADABLE_S
        return False


def _failed(file: str, index: int, why: str) -> NoReturn:
    with _lock:
        now = time.monotonic()
        for kept in [k for k, until in _unreadable.items() if until <= now]:
            del _unreadable[kept]
        _unreadable[(file, index)] = now + UNREADABLE_S
    # The file's own name stays out of the log; Plex's stream index says which track.
    logger.warning("subtitles: a subtitle could not be read from its file (%s)", why)
    raise Unreadable(why)
