"""Whether a video file is a sample, read from how long it runs.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
MediaFiles/EpisodeImport/DetectSample.cs and MediaFiles/MovieImport/DetectSample.cs,
Copyright (c) Team Sonarr and Team Radarr, GPL-3.0.

The runtime comes from ``ffmpeg -i``, which prints the container's duration; there is no
ffprobe here. A file whose runtime cannot be read is neither a sample nor not one: the caller
decides by what else it knows. Only when ffmpeg read the file and says it holds
nothing it can open is the file no video.

The bundled ffmpeg opens Matroska, MP4 and MPEG-TS only. A file that begins as another video
container does is judged by its size, as Sonarr did where it could not read a runtime. The
size is scaled to the title's own runtime here, so a short episode is not taken for a sample.
Such a file is never more than unchecked: a header and a size do not make a video.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import subprocess
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import BinaryIO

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
# How the others begin, whatever the file is named: AVI, ASF, FLV, Ogg, MPEG-PS and MPEG
# video, and RealMedia.
_OTHER_CONTAINERS = re.compile(
    rb"RIFF.{4}AVI |\x30\x26\xb2\x75\x8e\x66\xcf\x11\xa6\xd9\x00\xaa\x00\x62\xce\x6c"
    rb"|FLV\x01|OggS|\x00\x00\x01[\xb3\xba]|\.RMF",
    re.DOTALL,
)
# Below this a file whose runtime cannot be read is a sample, of a title whose sample would
# run under _SIZED_RUNTIME_S; twice it in 1080p and up.
_SAMPLE_BYTES = 70 * 1024 * 1024
_SIZED_RUNTIME_S = 600
# How much of a file is read to tell a bad file from a bad disk: 64 MB in all.
_PART_BYTES = 1024 * 1024
_PARTS = 64
#: How much of a file may be missing before it is called cut short.
_CUT_BYTES = 1024 * 1024
_EBML, _SEGMENT = b"\x1a\x45\xdf\xa3", b"\x18\x53\x80\x67"
# The parts an MP4 file is made of; anything else after them was put there since.
_KNOWN_BOXES = frozenset(
    {b"ftyp", b"moov", b"mdat", b"moof", b"free", b"skip", b"wide", b"mfra", b"sidx", b"ssix"}
    | {b"styp", b"meta", b"uuid", b"udta", b"pdin", b"prft", b"emsg", b"pnot"}
)
# The most parts of an MP4 file walked through.
_BOXES = 10_000
# Flash video often reports no runtime, so it is never taken for a sample.
_NO_CHECK = frozenset({".flv"})


class NotAVideo(Exception):
    """The file was read, and holds no video ffmpeg can open."""


class CutShort(NotAVideo):
    """The file ends long before its own header says it does."""


class SampleResult(StrEnum):
    SAMPLE = "sample"
    NOT_SAMPLE = "not_sample"
    INDETERMINATE = "indeterminate"
    #: Not seen to be short, but nothing shows it to be a video either: its runtime is not
    #: known, or only its first bytes and its size speak for it.
    UNCHECKED = "unchecked"
    #: ffmpeg read the file and found no video in it.
    NOT_A_VIDEO = "not_a_video"


def read_runtime(path: Path) -> float | None:
    """The runtime of the video at *path* in seconds, from ffmpeg; None when it cannot be told.
    Raises NotAVideo when ffmpeg says twice that the file's content is no video, and the file
    could be read in between, and CutShort for one that is not all there: its header still tells
    the whole runtime."""
    if is_cut_short(path):
        raise CutShort(path)
    ffmpeg = find_ffmpeg()
    if ffmpeg is None:
        return None
    try:
        return _ask(ffmpeg, path)
    except NotAVideo:
        # A disk that failed under ffmpeg and is back by now gives a better answer the second
        # time, or none to go by.
        return _ask(ffmpeg, path) if _can_be_judged(path) else None


def is_cut_short(path: Path) -> bool:
    """Whether over ``_CUT_BYTES`` of the file at *path* are missing by the lengths written in it,
    as when it was moved to a disk that was full. Only Matroska and MP4 tell; one written without
    its length, or that cannot be read, is not called so."""
    try:
        with path.open("rb") as file:
            size = file.seek(0, os.SEEK_END)
            file.seek(0)
            return _length_told(file, size) > size + _CUT_BYTES
    except OSError:
        return False


def is_all_there(path: Path) -> bool:
    """Whether the file at *path* is just as long as it says itself. One that is still written says
    no length yet, or another, though its header may tell the whole runtime by then."""
    try:
        with path.open("rb") as file:
            size = file.seek(0, os.SEEK_END)
            file.seek(0)
            return 0 < size == _length_told(file, size)
    except OSError:
        return False


def _length_told(file: BinaryIO, size: int) -> int:
    """How long the *file* of *size* bytes is by its own word; 0 where it does not say."""
    start = file.read(64)
    if start.startswith(_EBML):
        # The header, then the one element that holds all the rest.
        header = _number(start, len(_EBML))
        if header is None or header[0] is None:
            return 0
        segment = header[1] + header[0]
        rest = start[segment:]
        told = _number(rest, len(_SEGMENT)) if rest.startswith(_SEGMENT) else None
        return 0 if told is None or told[0] is None else segment + told[1] + told[0]
    if start[4:8] != b"ftyp":
        return 0
    end = 0
    for _ in range(_BOXES):
        file.seek(end)
        head = file.read(16)
        if len(head) < 8:
            break
        length = int.from_bytes(head[:4], "big")
        if length == 1:
            length = int.from_bytes(head[8:], "big")
        if length < 8 or head[4:8] not in _KNOWN_BOXES:  # to the end of the file, or no box
            break
        end += length
        if end >= size:
            break
    return end


def _number(data: bytes, at: int) -> tuple[int | None, int] | None:
    """The Matroska length at *at* in *data*, None where it says it is not known, and where it
    ends; None when there is none."""
    if at >= len(data) or not data[at]:
        return None
    width = 9 - data[at].bit_length()
    raw = data[at : at + width]
    value = int.from_bytes(raw, "big") & ((1 << 7 * width) - 1)
    known = value != (1 << 7 * width) - 1
    return (value if known else None, at + width) if len(raw) == width else None


def _ask(ffmpeg: str, path: Path) -> float | None:
    """One run of ffmpeg on *path*: the runtime it reads, or None. Raises NotAVideo when it
    says the content is no video."""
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
        if done.returncode > 0 and _REFUSED.search(done.stderr):
            raise NotAVideo(path)
        return None
    hours, minutes, seconds = found.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _can_be_judged(path: Path) -> bool:
    """Whether ffmpeg's verdict on the file at *path* is about its content: it is a kind the
    bundled ffmpeg opens, and its start, its end and parts between can be read. ffmpeg takes a
    disk error part-way for the end of the file, and then says the same as of a bad file."""
    if path.suffix.lower() not in _JUDGED:
        return False
    try:
        with path.open("rb", buffering=0) as file:
            head = file.read(16)
        if not head or _OTHER_CONTAINERS.match(head):
            return False
        read_parts(path)
    except OSError as exc:
        logger.warning("%s could not be read: %s", path, exc)
        return False
    return True


def read_parts(path: Path) -> None:
    """Read the start, the end and parts between of the file at *path*. Raises OSError where its
    disk does not give them."""
    with path.open("rb", buffering=0) as file:
        size = file.seek(0, os.SEEK_END)
        for offset in _parts(size):
            file.seek(offset)
            if len(file.read(_PART_BYTES)) != min(_PART_BYTES, size - offset):
                raise OSError(errno.EIO, os.strerror(errno.EIO), str(path))


def _parts(size: int) -> list[int]:
    """Where the parts to read of a file of *size* bytes start: all of a small file, else
    _PARTS of them, a quarter at each end and the rest spread evenly between."""
    count = -(-size // _PART_BYTES)
    if count <= _PARTS:
        return [n * _PART_BYTES for n in range(count)]
    edge = _PARTS // 4
    between = _PARTS - 2 * edge
    middle = [edge + n * (count - 2 * edge) // between for n in range(between)]
    return [n * _PART_BYTES for n in (*range(edge), *middle, *range(count - edge, count))]


def _other_container_size(path: Path) -> int | None:
    """The size of the file at *path* when it begins as a video container the bundled ffmpeg
    cannot open; None for any other file, and for one that cannot be read."""
    try:
        with path.open("rb", buffering=0) as file:
            if _OTHER_CONTAINERS.match(file.read(16)) is None:
                return None
            return os.fstat(file.fileno()).st_size
    except OSError:
        return None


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
    full_hd: bool = False,
    read: RuntimeReader = read_runtime,
) -> SampleResult:
    """Whether the file at *path* is a sample of a title that runs *expected_min* minutes.

    A special is never taken for one: specials run any length. An *expected_min* of None, or
    of 0 or less, means the runtime is not known: nothing is guessed, and no file is one. The
    file is opened all the same, since one that is no video is not to be imported. *full_hd*
    says the release is 1080p or more, which only a file judged by its size needs.
    """
    floor = None
    if not special and expected_min is not None and expected_min > 0:
        floor = minimum_runtime_s(expected_min)
    flash = path.suffix.lower() in _NO_CHECK
    try:
        runtime = read(path)
    except NotAVideo:
        logger.warning("%s is not a video ffmpeg can open", path)
        return SampleResult.NOT_A_VIDEO
    if runtime is not None:
        if floor is not None and runtime < floor and not flash:
            return SampleResult.SAMPLE
        return SampleResult.NOT_SAMPLE
    if (size := _other_container_size(path)) is not None:
        limit = _SAMPLE_BYTES * (2 if full_hd else 1)
        if floor is not None and size < limit * floor / _SIZED_RUNTIME_S and not flash:
            return SampleResult.SAMPLE
        return SampleResult.UNCHECKED
    logger.warning("The runtime of %s could not be read", path)
    return SampleResult.UNCHECKED if floor is None else SampleResult.INDETERMINATE
