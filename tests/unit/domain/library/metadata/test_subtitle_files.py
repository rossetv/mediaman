"""Reading text subtitles out of video files with ffmpeg: a fake ffmpeg for the plumbing, and a
tiny Matroska file made here for the real one, if present."""

from __future__ import annotations

import json
import struct
import sys
import threading
from pathlib import Path

import defusedxml.ElementTree as ET
import pytest

from mediaman.domain.library.metadata import subtitle_files
from mediaman.domain.library.metadata.subtitle_files import Busy, Unreadable
from mediaman.domain.tv.cast.tracks import tracks_of

SRT_OUT = (
    "1\n00:04:58,000 --> 00:04:59,000\nBefore the window.\n\n"
    "2\n00:05:01,250 --> 00:05:03,000\nIn it.\n\n"
    "3\n00:10:00,000 --> 00:10:01,000\nAfter it.\n"
)

_FAKE = """\
#!{python} -S
import json, sys
with open({log!r}, "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if {fail!r}:
    sys.exit(1)
sys.stdout.write({out!r})
"""


def _element(id_: bytes, *children: bytes) -> bytes:
    body = b"".join(children)
    return id_ + b"\x01" + len(body).to_bytes(7, "big") + body


def _uint(id_: bytes, value: int) -> bytes:
    return _element(id_, value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big"))


def tiny_mkv(cues: list[tuple[int, int, str]]) -> bytes:
    """A Matroska file with one SubRip track and these ``(start ms, end ms, text)`` cues."""
    header = _element(
        b"\x1a\x45\xdf\xa3",
        _uint(b"\x42\x86", 1),
        _uint(b"\x42\xf7", 1),
        _uint(b"\x42\xf2", 4),
        _uint(b"\x42\xf3", 8),
        _element(b"\x42\x82", b"matroska"),
        _uint(b"\x42\x87", 4),
        _uint(b"\x42\x85", 2),
    )
    info = _element(
        b"\x15\x49\xa9\x66",
        _uint(b"\x2a\xd7\xb1", 1_000_000),
        _element(b"\x44\x89", struct.pack(">d", float(cues[-1][1]))),
        _element(b"\x4d\x80", b"test"),
        _element(b"\x57\x41", b"test"),
    )
    tracks = _element(
        b"\x16\x54\xae\x6b",
        _element(
            b"\xae",
            _uint(b"\xd7", 1),
            _uint(b"\x73\xc5", 1),
            _uint(b"\x83", 0x11),
            _uint(b"\x9c", 0),
            _element(b"\x86", b"S_TEXT/UTF8"),
            _element(b"\x22\xb5\x9c", b"eng"),
        ),
    )
    clusters = [
        _element(
            b"\x1f\x43\xb6\x75",
            _uint(b"\xe7", start),
            _element(
                b"\xa0",
                _element(b"\xa1", b"\x81\x00\x00\x00" + text.encode()),
                _uint(b"\x9b", end - start),
            ),
        )
        for start, end, text in cues
    ]
    return header + _element(b"\x18\x53\x80\x67", info, tracks, *clusters)


@pytest.fixture
def video(tmp_path) -> Path:
    path = tmp_path / "Film (2020).mkv"
    path.write_bytes(tiny_mkv([(2499, 6416, "Signs."), (3_600_000, 3_601_000, "End.")]))
    return path


@pytest.fixture(autouse=True)
def _forget(monkeypatch):
    monkeypatch.setattr(subtitle_files, "_unreadable", {})


def _fake(tmp_path, monkeypatch, *, fail: bool = False) -> Path:
    log = tmp_path / "calls"
    script = tmp_path / "ffmpeg"
    script.write_text(_FAKE.format(python=sys.executable, log=str(log), fail=fail, out=SRT_OUT))
    script.chmod(0o755)
    monkeypatch.setattr(subtitle_files, "find_ffmpeg", lambda: str(script))
    return log


def _calls(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_a_window_reads_only_its_stretch_of_the_file_and_keeps_cue_times(
    tmp_path, monkeypatch, video
):
    log = _fake(tmp_path, monkeypatch)

    vtt = subtitle_files.window(str(video), 3, 420)

    assert vtt == "WEBVTT\n\n00:05:01.250 --> 00:05:03.000\nIn it.\n\n"
    asked = _calls(log)[0]
    assert asked.index("-ss") < asked.index("-i")
    assert asked[asked.index("-ss") + 1] == "300"
    # Beside -copyts, only an end given to the output stops the read there.
    assert "-copyts" in asked and "-t" not in asked
    assert asked.index("-to") > asked.index("-i")
    assert asked[asked.index("-to") + 1] == "600"
    assert asked[asked.index("-i") + 1] == f"file:{video}"
    assert asked[asked.index("-map") + 1] == "0:3"


def test_the_first_window_is_read_from_the_start_without_a_seek(tmp_path, monkeypatch, video):
    log = _fake(tmp_path, monkeypatch)

    subtitle_files.window(str(video), 3, 120)

    asked = _calls(log)[0]
    assert "-ss" not in asked
    assert asked[asked.index("-to") + 1] == "300"


def test_a_file_ffmpeg_fails_on_is_unreadable_and_not_tried_again(tmp_path, monkeypatch, video):
    log = _fake(tmp_path, monkeypatch, fail=True)

    with pytest.raises(Unreadable):
        subtitle_files.window(str(video), 3, 0)

    assert subtitle_files.readable(str(video), 3) is False
    assert subtitle_files.readable(str(video), 4) is True
    assert len(_calls(log)) == 1


def test_a_file_that_is_not_there_or_not_named_whole_is_unreadable(tmp_path, monkeypatch):
    _fake(tmp_path, monkeypatch)

    assert subtitle_files.readable(str(tmp_path / "gone.mkv"), 0) is False
    assert subtitle_files.readable("relative/film.mkv", 0) is False
    with pytest.raises(Unreadable):
        subtitle_files.window(str(tmp_path / "gone.mkv"), 0, 0)


def test_only_so_many_files_are_read_at_once(tmp_path, monkeypatch, video):
    _fake(tmp_path, monkeypatch)
    monkeypatch.setattr(subtitle_files, "_SLOTS", threading.BoundedSemaphore(1))
    monkeypatch.setattr(subtitle_files, "_WAIT_S", 0.01)
    subtitle_files._SLOTS.acquire()

    with pytest.raises(Busy):
        subtitle_files.window(str(video), 3, 0)


def test_sources_say_where_each_text_subtitle_is_read_from(tmp_path, monkeypatch, video):
    _fake(tmp_path, monkeypatch)
    node = ET.fromstring(
        f'<Video><Media><Part file="{video}">'
        '<Stream id="1" streamType="1" index="0"/>'
        '<Stream id="31" streamType="3" index="2" codec="srt"/>'
        '<Stream id="32" streamType="3" index="3" codec="pgs"/>'
        '<Stream id="33" streamType="3" codec="srt" key="/library/streams/33"/>'
        '<Stream id="34" streamType="3" codec="ass"/>'
        "</Part></Media></Video>"
    )
    _, subtitles = tracks_of(node)

    assert subtitle_files.sources(node, subtitles) == {
        "31": {"file": str(video), "index": 2},
        "33": {"external": "srt"},
    }


@pytest.mark.parametrize(
    ("listed", "found"), [("matroska,webm mov,mp4 subrip srt", True), ("mov,mp4", False)]
)
def test_an_ffmpeg_is_used_only_where_it_reads_subtitles_out_of_files(
    tmp_path, monkeypatch, listed, found
):
    script = tmp_path / "ffmpeg"
    script.write_text(f"#!/bin/sh\necho ' D  {listed}'\n")
    script.chmod(0o755)
    monkeypatch.setattr(subtitle_files.shutil, "which", lambda name, path: str(script))
    subtitle_files.find_ffmpeg.cache_clear()
    try:
        assert (subtitle_files.find_ffmpeg() == str(script)) is found
    finally:
        subtitle_files.find_ffmpeg.cache_clear()


@pytest.mark.skipif(subtitle_files.find_ffmpeg() is None, reason="no ffmpeg that reads subtitles")
def test_the_real_ffmpeg_reads_a_window_of_a_matroska_file_at_its_own_times(video):
    assert subtitle_files.window(str(video), 0, 0) == (
        "WEBVTT\n\n00:00:02.499 --> 00:00:06.416\nSigns.\n\n"
    )
    assert subtitle_files.window(str(video), 0, 3700) == (
        "WEBVTT\n\n01:00:00.000 --> 01:00:01.000\nEnd.\n\n"
    )
