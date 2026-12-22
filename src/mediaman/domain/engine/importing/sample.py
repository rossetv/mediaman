"""Whether a video file is a sample, read from how long it runs.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
MediaFiles/EpisodeImport/DetectSample.cs and MediaFiles/MovieImport/DetectSample.cs,
Copyright (c) Team Sonarr and Team Radarr, GPL-3.0.

The runtime comes from ``ffmpeg -i``, which prints the container's duration; there is no
ffprobe here. A file whose runtime cannot be read is neither a sample nor not one: the caller
leaves it for a person rather than guess. Only when ffmpeg read the file and says it holds
nothing it can open is the file no video.
"""

from __future__ import annotations

import logging
import re
import subprocess
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path

from mediaman.domain.library.metadata.subtitle_files import find_ffmpeg

logger = logging.getLogger(__name__)

#: Reads a video file's runtime in seconds; None when it cannot be read. Raises NotAVideo.
RuntimeReader = Callable[[Path], float | None]

_TIMEOUT_S = 60.0
# Its own line, so a file name or a title tag holding "Duration:" is never read as it.
_DURATION = re.compile(rb"^[ \t]*Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)", re.MULTILINE)
# ffmpeg's verdict on what is in the file, not on reaching it; its own line, without the name.
_REFUSED = re.compile(
    rb"^\[in#0[^\]\n]*\] Error opening input: Invalid data found when processing input\s*$",
    re.MULTILINE,
)
# The bundled ffmpeg opens only these containers, and refuses any other in the same words.
_JUDGED = frozenset({".mkv", ".webm", ".mp4", ".m4v", ".mov"})
# How the others begin (AVI, ASF, FLV, Ogg, MPEG-PS, RealMedia), whatever the file is named.
_OTHER_CONTAINERS = (
    b"RIFF", b"\x30\x26\xb2\x75", b"FLV", b"OggS", b"\x00\x00\x01\xba", b".RMF",
)  # fmt: skip
# Flash video often reports no runtime, so it is never taken for a sample.
_NO_CHECK = frozenset({".flv"})


class NotAVideo(Exception):
    """The file was read, and holds no video ffmpeg can open."""


class SampleResult(StrEnum):
    SAMPLE = "sample"
    NOT_SAMPLE = "not_sample"
    INDETERMINATE = "indeterminate"
    #: Nothing says how long the file should run, nor whether it is a video at all.
    UNCHECKED = "unchecked"
    #: ffmpeg read the file and found no video in it.
    NOT_A_VIDEO = "not_a_video"


def read_runtime(path: Path) -> float | None:
    """The runtime of the video at *path* in seconds, from ffmpeg; None when it cannot be told.
    Raises NotAVideo when ffmpeg says the file's content is no video."""
    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        return None
    try:
        # With no output named ffmpeg exits non-zero after printing what it read.
        done = subprocess.run(
            [ffmpeg, "-hide_banner", "-nostdin", "-i", str(path)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("ffmpeg could not read the runtime of %s", path, exc_info=True)
        return None
    found = _DURATION.search(done.stderr)
    if found is None:
        # A negative exit code is a signal: ffmpeg was stopped.
        if done.returncode > 0 and _REFUSED.search(done.stderr) and _can_be_judged(path):
            raise NotAVideo(path)
        return None
    hours, minutes, seconds = found.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _can_be_judged(path: Path) -> bool:
    """Whether ffmpeg's verdict on the file at *path* is about its content: it is a kind the
    bundled ffmpeg opens, and every byte of it can be read. ffmpeg takes a disk error part-way
    for the end of the file, and then says the same as of a bad file."""
    if path.suffix.lower() not in _JUDGED:
        return False
    try:
        with path.open("rb", buffering=0) as file:
            head = file.read(16)
            if not head or head.startswith(_OTHER_CONTAINERS):
                return False
            while file.read(1024 * 1024):
                pass
    except OSError as exc:
        logger.warning("%s could not be read to its end: %s", path, exc)
        return False
    return True


def minimum_runtime_s(expected_min: int) -> int:
    """The shortest a file may run, in seconds, before it is taken for a sample."""
    if expected_min <= 3:  # anime shorts
        return 15
    if expected_min <= 10:  # webisodes
        return 90
    if expected_min <= 30:
        return 300
    return 600


def detect_sample(
    path: Path,
    expected_min: int | None,
    *,
    special: bool = False,
    read: RuntimeReader = read_runtime,
) -> SampleResult:
    """Whether the file at *path* is a sample of a title that runs *expected_min* minutes.

    A special is never taken for one: specials run any length. An *expected_min* of None, or
    of 0 or less, means the runtime is not known: nothing is guessed, and no file is one. The
    file is opened all the same, since one that is no video is not to be imported.
    """
    if path.suffix.lower() in _NO_CHECK:
        return SampleResult.NOT_SAMPLE
    floor = None
    if not special and expected_min is not None and expected_min > 0:
        floor = minimum_runtime_s(expected_min)
    try:
        runtime = read(path)
    except NotAVideo:
        logger.warning("%s is not a video ffmpeg can open", path)
        return SampleResult.NOT_A_VIDEO
    if runtime is None:
        logger.warning("The runtime of %s could not be read", path)
        return SampleResult.UNCHECKED if floor is None else SampleResult.INDETERMINATE
    if floor is not None and runtime < floor:
        return SampleResult.SAMPLE
    return SampleResult.NOT_SAMPLE
