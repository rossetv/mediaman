"""Levelling a TS segment's audio with ffmpeg: a fake ffmpeg for the plumbing, the real one if present."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
import tracemalloc
from array import array
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from mediaman.domain.library.metadata import plex_level, ts_audio
from mediaman.domain.library.metadata.plex_level import LevelError, Leveller
from mediaman.domain.library.metadata.plex_stream import SegmentRead
from tests.unit.domain.library.metadata.test_ts_audio import TICKS_48K, adts_frame, frames, segment

_FAKE = """\
#!{python} -S
import json, os, sys, time
args = sys.argv[1:]
with open({log!r}, "a") as log:
    log.write(json.dumps(args) + "\\n")
mode = {mode!r}
remux = args[-3:] == ["-f", "mpegts", "pipe:1"]
if mode == "fail":
    sys.exit(3)
if mode == "hang":
    time.sleep(60)
if mode == "garbage":
    sys.stdout.buffer.write(b"junk")
    sys.exit(0)
data = sys.stdin.buffer.read()
if not remux:
    # an encoder one frame behind: a first frame of its own, then the input
    open({log!r} + ".level", "wb").write(data)
    length = ((data[3] & 3) << 11) | (data[4] << 3) | (data[5] >> 5)
    sys.stdout.buffer.write(data[:length] + data)
    sys.exit(0)
fd = int(args[args.index("aac") + 2].split(":")[1])
with os.fdopen(fd, "rb") as audio, open({log!r} + ".audio", "wb") as kept:
    kept.write(audio.read())
served = {served!r}
sys.stdout.buffer.write(open(served, "rb").read() if served else data)
"""


def _fake(tmp_path: Path, mode: str = "echo", served: Path | None = None) -> tuple[Leveller, Path]:
    log = tmp_path / "calls"
    script = tmp_path / "ffmpeg"
    script.write_text(
        _FAKE.format(python=sys.executable, log=str(log), mode=mode, served=str(served or ""))
    )
    script.chmod(0o755)
    return Leveller(str(script)), log


def _calls(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


SOURCE_FRAMES = frames(5)
SOURCE = segment([(126000, SOURCE_FRAMES[:3]), (126000 + 3 * TICKS_48K, SOURCE_FRAMES[3:])])


def test_levelled_segment_keeps_the_input_frames_one_behind_the_warm_up(tmp_path):
    leveller, log = _fake(tmp_path)
    warm = frames(4, 100)

    out = leveller.level(SOURCE, warm)

    assert out.data == SOURCE
    assert out.tail == tuple(SOURCE_FRAMES)
    kept = (log.parent / "calls.audio").read_bytes()
    assert kept == b"".join([warm[-1], *SOURCE_FRAMES[:-1]])


def test_only_the_last_second_of_warm_up_goes_in(tmp_path):
    leveller, log = _fake(tmp_path)
    warm = frames(plex_level.WARM_UP_FRAMES + 10, 100)

    leveller.level(SOURCE, warm)

    expected = b"".join(warm[-plex_level.WARM_UP_FRAMES :] + SOURCE_FRAMES)
    assert (log.parent / "calls.level").read_bytes() == expected


def test_warm_up_of_another_format_is_left_out(tmp_path):
    leveller, log = _fake(tmp_path)

    leveller.level(SOURCE, [adts_frame(rate_index=4)] * 3)

    # no warm-up: the encoder's own first frame leads
    assert (log.parent / "calls.audio").read_bytes() == b"".join(
        [SOURCE_FRAMES[0], *SOURCE_FRAMES[:-1]]
    )


def test_ffmpeg_gets_only_pipes_and_explicit_formats(tmp_path):
    leveller, log = _fake(tmp_path)

    leveller.level(SOURCE)

    calls = _calls(log)
    assert len(calls) == 2
    for args in calls:
        inputs = [i for i, arg in enumerate(args) if arg == "-i"]
        assert inputs
        previous = 0
        for i in inputs:
            assert args[i + 1].startswith("pipe:")
            assert args[i - 2] == "-f"
            own = args[previous:i]
            assert own[own.index("-protocol_whitelist") + 1] == "pipe"
            previous = i
        assert not any("/" in arg or "://" in arg or "http" in arg for arg in args)
    remux = calls[1]
    assert remux[remux.index("-mpegts_pmt_start_pid") + 1] == "4096"
    assert "0:256" in remux and "1:257" in remux
    assert remux[remux.index("-itsoffset") + 1] == "1.400000"


@pytest.mark.parametrize("mode", ["fail", "garbage"])
def test_a_failing_ffmpeg_raises(tmp_path, mode):
    leveller, _ = _fake(tmp_path, mode)

    with pytest.raises(LevelError) as raised:
        leveller.level(SOURCE)

    if mode == "fail":
        assert raised.value.code == 3


#: Two segments of h264 and AAC stereo, cut by ffmpeg as Plex's transcoder cuts them.
_SEGMENTS = Path(__file__).parents[4] / "fixtures" / "level"


def test_segments_cut_by_ffmpeg_pass_the_checks_on_what_comes_back(tmp_path):
    leveller, log = _fake(tmp_path)
    first, second = ((_SEGMENTS / f"0000{n}.ts").read_bytes() for n in (0, 1))

    out = leveller.level(second, leveller.level(first).tail)

    assert out.data == second
    assert len(_calls(log)) == 4


def test_a_segment_it_cannot_read_never_reaches_ffmpeg(tmp_path):
    leveller, log = _fake(tmp_path)

    with pytest.raises(LevelError):
        leveller.level(SOURCE[:-1])

    assert _calls(log) == []


def _wrong_outputs() -> dict[str, bytes]:
    later = 126000 + TICKS_48K
    return {
        "audio a frame late": segment(
            [(later, SOURCE_FRAMES[:3]), (later + 3 * TICKS_48K, SOURCE_FRAMES[3:])]
        ),
        "a frame missing": segment(
            [(126000, SOURCE_FRAMES[:3]), (126000 + 3 * TICKS_48K, SOURCE_FRAMES[3:4])]
        ),
        "a video frame missing": segment(
            [(126000, SOURCE_FRAMES[:3]), (126000 + 3 * TICKS_48K, SOURCE_FRAMES[3:])],
            video_pts=(126000,),
        ),
        "another PMT PID": segment(
            [(126000, SOURCE_FRAMES[:3]), (126000 + 3 * TICKS_48K, SOURCE_FRAMES[3:])],
            pmt_pid=0x1001,
        ),
    }


@pytest.mark.parametrize("served", _wrong_outputs().values(), ids=_wrong_outputs().keys())
def test_output_that_does_not_match_the_input_raises(tmp_path, served):
    path = tmp_path / "served.ts"
    path.write_bytes(served)
    leveller, _ = _fake(tmp_path, served=path)

    with pytest.raises(LevelError, match="output"):
        leveller.level(SOURCE)


def test_ffmpegs_output_is_held_once(tmp_path):
    padding = (b"\x47\x1f\xff\x10" + bytes(184)) * 40_000
    big = SOURCE + padding
    leveller, _ = _fake(tmp_path)

    tracemalloc.start()
    try:
        out = leveller.level(big)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert out.data == big
    assert peak < len(big) * 1.6


def test_the_input_frames_are_heard_before_the_wait_for_a_turn(busy, monkeypatch):
    monkeypatch.setattr(plex_level, "TURN_WAIT_SECONDS", 0.01)
    leveller, _, _, _ = busy
    heard = []

    leveller.level(SOURCE, heard=heard.append)

    assert heard == [tuple(SOURCE_FRAMES)]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_hung_ffmpeg_is_killed_at_the_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(plex_level, "_LEVEL_TIMEOUT", 0.3)
    leveller, _ = _fake(tmp_path, "hang")
    held: list[subprocess.Popen[bytes]] = []

    with pytest.raises(LevelError, match="timeout"):
        leveller.level(SOURCE, hold=held.append)

    assert held[0].returncode is not None and not _alive(held[0].pid)


def test_killing_the_held_process_ends_the_levelling_at_once(tmp_path):
    leveller, _ = _fake(tmp_path, "hang")

    def cancel_soon(proc: subprocess.Popen[bytes]) -> None:
        threading.Timer(0.2, proc.kill).start()

    began = time.monotonic()
    with pytest.raises(LevelError, match="exit"):
        leveller.level(SOURCE, hold=cancel_soon)

    assert time.monotonic() - began < 3


def _until(condition) -> None:
    for _ in range(1000):
        if condition():
            return
        time.sleep(0.005)
    pytest.fail("never came true")


@pytest.fixture
def busy(tmp_path):
    """A leveller with as many segments under way as may be; the reads they are for, the log of
    its ffmpegs, and a pool to ask for more in."""
    leveller, log = _fake(tmp_path, "hang")
    reads = [SegmentRead("stream", "alice") for _ in range(plex_level.MAX_AT_ONCE)]
    with ThreadPoolExecutor(4) as pool:
        for read in reads:
            pool.submit(leveller.level, SOURCE, (), read.hold_process)
        _until(lambda: len(_calls(log)) == 2)
        yield leveller, reads, log, pool
        for read in reads:
            read.cancel()


def test_a_third_segment_starts_no_ffmpeg_until_one_of_two_is_done(busy):
    leveller, reads, log, pool = busy
    reads.append(SegmentRead("stream", "bob"))
    third = pool.submit(leveller.level, SOURCE, (), reads[-1].hold_process)
    time.sleep(0.2)
    before = len(_calls(log))

    reads[0].cancel()

    _until(lambda: len(_calls(log)) == 3)
    assert before == 2
    assert not third.done()


def test_a_segment_whose_viewer_leaves_while_it_waits_gives_its_place_up(busy, monkeypatch):
    monkeypatch.setattr(plex_level, "TURN_WAIT_SECONDS", 60)
    leveller, reads, log, pool = busy
    leaving = SegmentRead("stream", "bob")
    waiting = pool.submit(leveller.level, SOURCE, (), leaving.hold_process)
    _until(lambda: leaving._process is not None)

    leaving.cancel()

    with pytest.raises(LevelError, match="given up"):
        waiting.result(5)
    assert len(_calls(log)) == 2
    reads.append(SegmentRead("stream", "carol"))
    pool.submit(leveller.level, SOURCE, (), reads[-1].hold_process)
    reads[0].cancel()
    _until(lambda: len(_calls(log)) == 3)


def test_a_segment_whose_turn_does_not_come_in_time_is_given_back_as_it_is(busy, monkeypatch):
    monkeypatch.setattr(plex_level, "TURN_WAIT_SECONDS", 0.01)
    leveller, _, log, _ = busy

    out = leveller.level(SOURCE)

    assert (out.data, out.tail) == (SOURCE, tuple(SOURCE_FRAMES))
    assert out.waited_out
    assert len(_calls(log)) == 2


def test_an_ffmpeg_that_times_out_gives_its_place_back(tmp_path, monkeypatch):
    monkeypatch.setattr(plex_level, "_LEVEL_TIMEOUT", 0.1)
    monkeypatch.setattr(plex_level, "TURN_WAIT_SECONDS", 0.01)
    leveller, _ = _fake(tmp_path, "hang")

    for _ in range(plex_level.MAX_AT_ONCE + 1):
        with pytest.raises(LevelError, match="timeout"):
            leveller.level(SOURCE)


def test_no_leveller_without_ffmpeg(monkeypatch):
    monkeypatch.setattr(plex_level.shutil, "which", lambda *_a, **_k: None)

    assert plex_level.find_leveller() is None


def test_ffmpeg_is_looked_for_in_the_images_place_and_runs_with_a_fixed_path(tmp_path, monkeypatch):
    looked_in: list[str] = []
    ran_with: list[dict[str, str]] = []

    def which(name, path=None):
        looked_in.append(path)
        return str(tmp_path / "ffmpeg")

    def run(args, **kwargs):
        ran_with.append(kwargs["env"])
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(plex_level.shutil, "which", which)
    monkeypatch.setattr(plex_level.subprocess, "run", run)

    assert plex_level.find_leveller() is not None
    assert "/usr/local/bin" in looked_in[0].split(":")
    assert ran_with == [{"PATH": looked_in[0]}]


# The real ffmpeg, where there is one: segments cut by ffmpeg itself, as Plex's transcoder cuts them.

_REAL = shutil.which("ffmpeg")
_RATE = 48000
_QUIET, _LOUD = 0.0447, 0.282  # sine peaks: -30 and -14 dBFS RMS


def _ffmpeg(*args: str, data: bytes | None = None) -> bytes:
    assert _REAL is not None
    return subprocess.run(
        [_REAL, "-hide_banner", "-loglevel", "error", *args],
        input=data,
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout


def _pcm(data: bytes, fmt: str) -> array:
    samples = array(
        "f",
        _ffmpeg(
            "-f",
            fmt,
            "-i",
            "pipe:0",
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-f",
            "f32le",
            "pipe:1",
            data=data,
        ),
    )
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def _rms_db(samples: array, start: float, end: float) -> float:
    part = samples[int(start * _RATE) : int(end * _RATE)]
    return 10 * math.log10(sum(x * x for x in part) / len(part))


@pytest.mark.skipif(_REAL is None, reason="no ffmpeg on this machine")
def test_real_ffmpeg_levels_loud_parts_and_joins_segments_without_a_tick(tmp_path):
    loud = f"if(between(t\\,1.5\\,3)\\,{_LOUD}\\,{_QUIET})*sin(2*PI*440*t)"
    _ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24:duration=6",
        "-f", "lavfi", "-i", f"aevalsrc={loud}|{loud}:s={_RATE}:d=6",
        "-c:v", "libx264", "-g", "48", "-keyint_min", "48", "-sc_threshold", "0",
        "-c:a", "aac", "-b:a", "192k", "-ar", str(_RATE), "-ac", "2",
        "-f", "hls", "-hls_time", "2", "-hls_segment_type", "mpegts", "-hls_list_size", "0",
        str(tmp_path / "index.m3u8"),
    )  # fmt: skip
    names = [line for line in (tmp_path / "index.m3u8").read_text().split() if line.endswith(".ts")]
    sources = [(tmp_path / name).read_bytes() for name in names]
    leveller = Leveller(_REAL)

    levelled = []
    tail: tuple[bytes, ...] = ()
    for source in sources:
        out = leveller.level(source, tail)
        levelled.append(out.data)
        tail = out.tail
    whole = leveller.level(b"".join(sources)).data

    assert len(sources) == 3
    for source, out in zip(sources, levelled, strict=True):
        before, after = ts_audio.parse(source), ts_audio.parse(out)
        assert after.video_pts == before.video_pts
        assert len(after.audio.frames) == len(before.audio.frames)
        assert abs(after.first_pts - before.first_pts) <= 1
    original = _pcm(b"".join(sources), "mpegts")
    pieces = _pcm(b"".join(levelled), "mpegts")
    continuous = _pcm(whole, "mpegts")
    late = ts_audio.FRAME_SAMPLES / _RATE
    assert abs(_rms_db(pieces, 0.3 + late, 1.3 + late) - _rms_db(original, 0.3, 1.3)) < 1
    assert _rms_db(pieces, 2.0 + late, 2.9 + late) - _rms_db(original, 2.0, 2.9) < -6
    join = 0
    for source in sources[:-1]:
        join += len(ts_audio.parse(source).audio.frames) * ts_audio.FRAME_SAMPLES
        worst = max(
            abs(a - b)
            for a, b in zip(
                pieces[join - 2048 : join + 2048],
                continuous[join - 2048 : join + 2048],
                strict=True,
            )
        )
        assert worst < 10 ** (-50 / 20), f"join at {join}: {20 * math.log10(worst):.1f} dBFS"
