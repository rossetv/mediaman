"""Whether a video file is a sample, read from how long it runs.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
MediaFiles/EpisodeImport/DetectSample.cs and MediaFiles/MovieImport/DetectSample.cs,
Copyright (c) Team Sonarr and Team Radarr, GPL-3.0.

The runtime comes from ``ffmpeg -i``, which prints the container's duration; there is no
ffprobe here. A file whose runtime cannot be read is neither a sample nor not one: the caller
leaves it for a person rather than guess.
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

#: Reads a video file's runtime in seconds; None when it cannot be read.
RuntimeReader = Callable[[Path], float | None]

#: Minutes taken for an episode or movie whose runtime is not known.
DEFAULT_RUNTIME_MIN = 45
_TIMEOUT_S = 60.0
# Its own line, so a file name or a title tag holding "Duration:" is never read as it.
_DURATION = re.compile(rb"^[ \t]*Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)", re.MULTILINE)
# Flash video often reports no runtime, so it is never taken for a sample.
_NO_CHECK = frozenset({".flv"})


class SampleResult(StrEnum):
    SAMPLE = "sample"
    NOT_SAMPLE = "not_sample"
    INDETERMINATE = "indeterminate"


def read_runtime(path: Path) -> float | None:
    """The runtime of the video at *path* in seconds, from ffmpeg; None when unreadable."""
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
        return None
    hours, minutes, seconds = found.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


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
    of 0 or less, means the runtime is not known: nothing is guessed, and no file is one.
    """
    if special or path.suffix.lower() in _NO_CHECK or not expected_min or expected_min < 0:
        return SampleResult.NOT_SAMPLE
    runtime = read(path)
    if runtime is None:
        logger.warning("The runtime of %s could not be read", path)
        return SampleResult.INDETERMINATE
    return (
        SampleResult.SAMPLE
        if runtime < minimum_runtime_s(expected_min)
        else SampleResult.NOT_SAMPLE
    )
