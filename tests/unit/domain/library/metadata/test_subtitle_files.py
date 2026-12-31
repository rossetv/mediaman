"""Reading text subtitles out of video files with ffmpeg: a fake ffmpeg for the plumbing, and a
tiny Matroska file made here for the real one, if present."""

from __future__ import annotations

import json
import os
import struct
import sys
import threading
import time
from pathlib import Path

import defusedxml.ElementTree as ET
import pytest

from mediaman.domain.library.metadata import subtitle_files
from mediaman.domain.library.metadata.subtitle_files import Busy, Unreadable
from mediaman.domain.tv.cast.tracks import tracks_of
from mediaman.platform.storage import disk_cache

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


# Reads the window from 300 s for as long as the file to go on is not there.
_FAKE_LONG = """\
#!{python} -S
import json, os, sys, time
with open({log!r}, "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
to = int(sys.argv[sys.argv.index("-to") + 1])
for _ in range(1000):
    if to != 600 or os.path.exists({go_on!r}):
        break
    time.sleep(0.01)
at = to - 100
print(f"1\\n{{at // 3600:02}}:{{at // 60 % 60:02}}:{{at % 60:02}},000 --> 09:00:00,000\\nCue\\n")
"""


def _element(id_: bytes, *children: bytes) -> bytes:
    body = b"".join(children)
    return id_ + b"\x01" + len(body).to_bytes(7, "big") + body


def _uint(id_: bytes, value: int) -> bytes:
    return _element(id_, value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big"))


def _start(length_ms: int, *others: bytes) -> tuple[bytes, bytes]:
    """The header of a Matroska file with SubRip track 1 and *others*, and what its segment
    starts with."""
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
        _element(b"\x44\x89", struct.pack(">d", float(length_ms))),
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
        *others,
    )
    return header, info + tracks


def _cue(start: int, end: int, text: str) -> bytes:
    return _element(
        b"\x1f\x43\xb6\x75",
        _uint(b"\xe7", start),
        _element(
            b"\xa0",
            _element(b"\xa1", b"\x81\x00\x00\x00" + text.encode()),
            _uint(b"\x9b", end - start),
        ),
    )


def tiny_mkv(cues: list[tuple[int, int, str]]) -> bytes:
    """A Matroska file with one SubRip track and these ``(start ms, end ms, text)`` cues."""
    header, start = _start(cues[-1][1])
    return header + _element(b"\x18\x53\x80\x67", start, *(_cue(*cue) for cue in cues))


def _track(number: int, kind: int, codec: bytes, details: bytes) -> bytes:
    return _element(
        b"\xae",
        _uint(b"\xd7", number),
        _uint(b"\x73\xc5", number),
        _uint(b"\x83", kind),
        _uint(b"\x9c", 0),
        _element(b"\x86", codec),
        details,
    )


def write_film(path: Path, cues: list[tuple[int, int, str]], first_s: int = 0) -> None:
    """An hour of film from *first_s* on, and ``(second it is stored at, start ms,
    text)`` cues: over a gigabyte to read, nearly all of it holes that take no disk."""
    header, start = _start(
        3_600_000,
        _track(
            2,
            1,
            b"V_MPEG4/ISO/ASP",
            _element(b"\xe0", _uint(b"\xb0", 640), _uint(b"\xba", 360)),
        ),
    )
    picture = 2_000_000
    with path.open("wb") as out:
        # The segment's length is left unknown, so it lasts to the end of the file.
        out.write(header + b"\x18\x53\x80\x67\x01" + b"\xff" * 7 + start)
        for second in range(first_s, 3600, 5):
            body = _uint(b"\xe7", second * 1000)
            body += b"\xa3\x01" + (picture + 4).to_bytes(7, "big") + b"\x82\x00\x00\x80"
            out.write(b"\x1f\x43\xb6\x75\x01" + (len(body) + picture).to_bytes(7, "big") + body)
            out.seek(picture, 1)
            for stored, start_ms, text in cues:
                if second <= stored < second + 5:
                    out.write(_cue(start_ms, start_ms + 500, text))
        out.truncate()


@pytest.fixture
def video(tmp_path) -> Path:
    path = tmp_path / "Film (2020).mkv"
    path.write_bytes(tiny_mkv([(2499, 6416, "Signs."), (3_600_000, 3_601_000, "End.")]))
    return path


@pytest.fixture(autouse=True)
def _forget(monkeypatch):
    monkeypatch.setattr(subtitle_files, "_unreadable", {})
    monkeypatch.setattr(subtitle_files, "_slow", {}, raising=False)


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
    assert "-ss" not in asked[: asked.index("-i")]
    assert asked[asked.index("-to") + 1] == "300"


def test_a_file_ffmpeg_fails_on_is_unreadable_and_not_tried_again(tmp_path, monkeypatch, video):
    log = _fake(tmp_path, monkeypatch, fail=True)

    with pytest.raises(Unreadable):
        subtitle_files.window(str(video), 3, 0)

    assert subtitle_files.readable(str(video), 3) is False
    assert subtitle_files.readable(str(video), 4) is True
    assert len(_calls(log)) == 1


def _slow_at(tmp_path, monkeypatch, *ends: int) -> None:
    """An ffmpeg that runs past its time on a window that ends at one of *ends* seconds."""
    script = tmp_path / "ffmpeg"
    script.write_text(
        f"#!{sys.executable} -S\nimport sys, time\n"
        f"if int(sys.argv[sys.argv.index('-to') + 1]) in {ends}:\n    time.sleep(30)\n"
    )
    script.chmod(0o755)
    monkeypatch.setattr(subtitle_files, "find_ffmpeg", lambda: str(script))
    # Long enough for the fake to start and end on a loaded machine.
    monkeypatch.setattr(subtitle_files, "_TIMEOUT_S", 3.0)


def test_only_a_second_slow_read_in_a_row_marks_a_track_unreadable(tmp_path, monkeypatch, video):
    _slow_at(tmp_path, monkeypatch, 300, 900, 1200)

    with pytest.raises(Busy):
        subtitle_files.window(str(video), 3, 0)
    assert subtitle_files.readable(str(video), 3) is True
    subtitle_files.window(str(video), 3, 300)
    with pytest.raises(Busy):
        subtitle_files.window(str(video), 3, 600)
    with pytest.raises(Unreadable):
        subtitle_files.window(str(video), 3, 900)

    assert subtitle_files.readable(str(video), 3) is False


def test_a_slow_read_made_ahead_never_counts_against_the_track(tmp_path, monkeypatch, video):
    disk_cache.init(tmp_path / "cache")
    monkeypatch.setattr(disk_cache, "sync", True)
    _slow_at(tmp_path, monkeypatch, 600, 1500)

    # The window after this one is made ready, and that read runs out of time.
    subtitle_files.window(str(video), 3, 0)
    assert subtitle_files.readable(str(video), 3) is True
    with pytest.raises(Busy):
        subtitle_files.window(str(video), 3, 1200)


@pytest.mark.skipif(sys.platform != "linux", reason="cores are given out on Linux only")
def test_ffmpeg_is_held_to_one_core_and_the_thread_that_ran_it_is_not(tmp_path, monkeypatch, video):
    cores = os.sched_getaffinity(0)
    out = tmp_path / "cores"
    script = tmp_path / "ffmpeg"
    script.write_text(
        f"#!{sys.executable} -S\nimport os\n"
        f"open({str(out)!r}, 'w').write(str(len(os.sched_getaffinity(0))))\n"
    )
    script.chmod(0o755)
    monkeypatch.setattr(subtitle_files, "find_ffmpeg", lambda: str(script))

    subtitle_files.window(str(video), 3, 0)

    assert out.read_text() == "1"
    assert os.sched_getaffinity(0) == cores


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


@pytest.mark.parametrize(("film", "start_s"), [("Other (2021).mkv", 0), ("Film (2020).mkv", 3600)])
def test_a_long_read_ahead_keeps_no_other_film_and_no_jump_waiting(
    tmp_path, monkeypatch, video, film, start_s
):
    disk_cache.init(tmp_path / "cache")
    monkeypatch.setattr(disk_cache, "sync", False)
    monkeypatch.setattr(subtitle_files, "_WAIT_S", 0.5)
    log = tmp_path / "calls"
    go_on = tmp_path / "go on"
    script = tmp_path / "ffmpeg"
    script.write_text(_FAKE_LONG.format(python=sys.executable, log=str(log), go_on=str(go_on)))
    script.chmod(0o755)
    monkeypatch.setattr(subtitle_files, "find_ffmpeg", lambda: str(script))
    asked = tmp_path / film
    asked.write_bytes(video.read_bytes())
    try:
        subtitle_files.window(str(video), 3, 0)
        for _ in range(500):
            if len(_calls(log)) == 2:
                break
            time.sleep(0.01)

        assert "Cue" in subtitle_files.window(str(asked), 3, start_s)
        assert len(_calls(log)) == 3
    finally:
        go_on.touch()
    # The one made ready is the one its viewer then gets.
    assert "Cue" in subtitle_files.window(str(video), 3, 300)
    ends = [call[call.index("-to") + 1] for call in _calls(log)]
    assert ends.count("600") == 1


def test_a_window_is_not_made_ready_beside_another_read_and_is_read_when_asked_for(
    tmp_path, monkeypatch, video
):
    disk_cache.init(tmp_path / "cache")
    monkeypatch.setattr(disk_cache, "sync", True)
    log = _fake(tmp_path, monkeypatch)
    subtitle_files._SLOTS.acquire()
    try:
        subtitle_files.window(str(video), 3, 0)
        assert len(_calls(log)) == 1

        assert "In it." in subtitle_files.window(str(video), 3, 300)
        assert len(_calls(log)) == 2
    finally:
        subtitle_files._SLOTS.release()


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
    ("listed", "found"), [("matroska,webm mov,mp4 subrip srt mpegts", True), ("mov,mp4", False)]
)
def test_an_ffmpeg_is_used_only_where_it_reads_subtitles_out_of_files(
    tmp_path, monkeypatch, listed, found
):
    script = tmp_path / "ffmpeg"
    script.write_text(f"#!/bin/sh\necho ' D  {listed}'\n")
    script.chmod(0o755)
    monkeypatch.setattr(subtitle_files.shutil, "which", lambda name, path: str(script))
    # A device that only Linux has; any file that is there stands for it.
    monkeypatch.setattr(subtitle_files, "_FULL", str(script), raising=False)
    subtitle_files.find_ffmpeg.cache_clear()
    try:
        assert (subtitle_files.find_ffmpeg() == str(script)) is found
    finally:
        subtitle_files.find_ffmpeg.cache_clear()


def test_no_ffmpeg_is_used_where_no_device_ends_its_read(tmp_path, monkeypatch):
    script = tmp_path / "ffmpeg"
    script.write_text("#!/bin/sh\necho ' D  matroska,webm mov,mp4 subrip srt mpegts'\n")
    script.chmod(0o755)
    monkeypatch.setattr(subtitle_files.shutil, "which", lambda name, path: str(script))
    monkeypatch.setattr(subtitle_files, "_FULL", str(tmp_path / "full"), raising=False)
    subtitle_files.find_ffmpeg.cache_clear()
    try:
        assert subtitle_files.find_ffmpeg() is None
    finally:
        subtitle_files.find_ffmpeg.cache_clear()


real_ffmpeg = pytest.mark.skipif(
    subtitle_files.find_ffmpeg() is None, reason="no ffmpeg that reads subtitles"
)


@real_ffmpeg
def test_the_real_ffmpeg_reads_a_window_of_a_matroska_file_at_its_own_times(video):
    assert subtitle_files.window(str(video), 0, 0) == (
        "WEBVTT\n\n00:00:02.499 --> 00:00:06.416\nSigns.\n\n"
    )
    assert subtitle_files.window(str(video), 0, 3700) == (
        "WEBVTT\n\n01:00:00.000 --> 01:00:01.000\nEnd.\n\n"
    )


def _told(vtt: str) -> list[str]:
    return [line for line in vtt.splitlines() if line.startswith("Cue ")]


@real_ffmpeg
@pytest.mark.parametrize("start_s", [0, 300])
def test_a_window_with_few_cues_does_not_read_the_rest_of_the_file(tmp_path, start_s):
    path = tmp_path / "film.mkv"
    at = start_s + 10
    # Only a read that goes on to near the file's end meets the second.
    write_film(path, [(at, at * 1000, "Cue 1"), (3500, at * 1000 + 2000, "Cue 2")])

    assert _told(subtitle_files.window(str(path), 0, start_s)) == ["Cue 1"]


@real_ffmpeg
def test_a_file_that_does_not_start_at_zero_has_each_cue_in_one_window(tmp_path):
    path = tmp_path / "film.mkv"
    write_film(
        path,
        [(s, s * 1000, f"Cue {s}") for s in (12, 298, 301, 306, 598, 603)],
        first_s=7,
    )

    windows = [_told(subtitle_files.window(str(path), 0, start)) for start in (0, 300, 600)]

    assert windows == [["Cue 12", "Cue 298"], ["Cue 301", "Cue 306", "Cue 598"], ["Cue 603"]]


def test_a_subtitle_is_read_from_the_version_whose_file_is_there(tmp_path, monkeypatch, video):
    _fake(tmp_path, monkeypatch)
    stream = '<Stream id="31" streamType="3" index="2" codec="srt"/>'
    node = ET.fromstring(
        f'<Video><Media><Part file="/disks/Passport/film.mkv" exists="0">{stream}</Part></Media>'
        f'<Media><Part file="{video}">{stream}</Part></Media></Video>'
    )
    _, subtitles = tracks_of(node)

    assert subtitle_files.sources(node, subtitles) == {"31": {"file": str(video), "index": 2}}
