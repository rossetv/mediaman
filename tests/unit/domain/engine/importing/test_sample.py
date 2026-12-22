"""Samples told by runtime, and the runtime read from ffmpeg's report."""

from __future__ import annotations

import errno
import io
import subprocess
from pathlib import Path

import pytest

from mediaman.domain.engine.importing import sample
from mediaman.domain.engine.importing.sample import SampleResult, detect_sample

FILE = Path("/media/incoming/Example.Show.S01E01/abc123.mkv")


def _runs(seconds):
    return lambda _path: seconds


@pytest.mark.parametrize(
    ("expected_min", "runtime_s", "result"),
    [
        (22, 299, SampleResult.SAMPLE),
        (22, 301, SampleResult.NOT_SAMPLE),
        (45, 599, SampleResult.SAMPLE),
        (2, 20, SampleResult.NOT_SAMPLE),
    ],
)
def test_a_file_shorter_than_the_titles_floor_is_a_sample(expected_min, runtime_s, result):
    assert detect_sample(FILE, expected_min, read=_runs(runtime_s)) is result


def test_a_file_whose_runtime_cannot_be_read_is_neither():
    assert detect_sample(FILE, 45, read=_runs(None)) is SampleResult.INDETERMINATE


@pytest.mark.parametrize("unknown", [None, 0])
def test_no_runtime_is_guessed_for_a_title_whose_runtime_is_not_known(unknown):
    assert detect_sample(FILE, unknown, read=_runs(30)) is SampleResult.NOT_SAMPLE


@pytest.mark.parametrize("why", [{"expected_min": None}, {"expected_min": 45, "special": True}])
def test_a_file_no_runtime_is_asked_of_is_still_opened(monkeypatch, tmp_path, why):
    path = _zeros(tmp_path / "a.mp4")
    _ffmpeg_says(monkeypatch, _ZEROS_MP4, returncode=183)
    assert detect_sample(path, **why) is SampleResult.NOT_A_VIDEO
    _ffmpeg_says(monkeypatch, _refused(b"Permission denied"), returncode=243)
    assert detect_sample(path, **why) is SampleResult.UNCHECKED


def test_a_special_is_never_a_sample_whatever_it_runs():
    assert detect_sample(FILE, 45, special=True, read=_runs(30)) is SampleResult.NOT_SAMPLE


def _ffmpeg_says(monkeypatch, stderr: bytes, returncode: int = 1):
    monkeypatch.setattr(sample, "find_ffmpeg", lambda: "/usr/local/bin/ffmpeg")
    seen = {}

    def run(args, **kwargs):
        seen["args"] = args
        return subprocess.CompletedProcess(args, returncode, b"", stderr)

    monkeypatch.setattr(sample.subprocess, "run", run)
    return seen


def test_the_runtime_is_read_from_ffmpegs_report_though_it_exits_with_an_error(monkeypatch):
    seen = _ffmpeg_says(
        monkeypatch,
        b"Input #0, matroska,webm, from 'x.mkv':\n  Duration: 01:02:03.50, start: 0.000000\n"
        b"At least one output file must be specified\n",
    )
    assert sample.read_runtime(FILE) == pytest.approx(3723.5)
    assert seen["args"][-2:] == ["-i", str(FILE)]


def test_a_duration_in_the_files_own_metadata_is_not_taken_for_its_runtime(monkeypatch):
    _ffmpeg_says(
        monkeypatch,
        b"Input #0, matroska,webm, from 'Duration: 09:00:00.00.mkv':\n"
        b"  Metadata:\n    title           : Duration: 08:00:00.00\n"
        b"  Duration: 00:01:00.00, start: 0.000000\n",
    )
    assert sample.read_runtime(FILE) == pytest.approx(60.0)


def test_a_report_with_no_duration_gives_no_runtime(monkeypatch):
    _ffmpeg_says(monkeypatch, b"  Duration: N/A, start: 0.000000, bitrate: N/A\n")
    assert sample.read_runtime(FILE) is None


def test_no_ffmpeg_gives_no_runtime(monkeypatch):
    monkeypatch.setattr(sample, "find_ffmpeg", lambda: None)
    assert sample.read_runtime(FILE) is None


# What ffmpeg 7.1 prints for a file of zeros.
_REFUSED = (
    b"[in#0 @ 0x6000011dc400] Error opening input: %s\n"
    b"Error opening input file /x/file.\nError opening input files: %s\n"
)
_INVALID = b"Invalid data found when processing input"
_ZEROS_MP4 = (
    b"[mov,mp4,m4a,3gp,3g2,mj2 @ 0x12c306760] Format mov,mp4,m4a,3gp,3g2,mj2 detected only"
    b" with low score of 1, misdetection possible!\n"
    b"[mov,mp4,m4a,3gp,3g2,mj2 @ 0x12c306760] moov atom not found\n"
) + _REFUSED % (_INVALID, _INVALID)
_ZEROS_MKV = (
    b"[matroska,webm @ 0x153a04080] Format matroska,webm detected only with low score of 1,"
    b" misdetection possible!\n"
    b"[matroska,webm @ 0x153a04080] 0x00 at pos 0 (0x0) invalid as first byte of an EBML number\n"
    b"[matroska,webm @ 0x153a04080] EBML header parsing failed\n"
) + _REFUSED % (_INVALID, _INVALID)


def _refused(why: bytes) -> bytes:
    return _REFUSED % (why, why)


def _zeros(path: Path, head: bytes = b"") -> Path:
    path.write_bytes(head + bytes(4096))
    return path


@pytest.mark.parametrize(("name", "says"), [("a.mp4", _ZEROS_MP4), ("a.MKV", _ZEROS_MKV)])
def test_a_file_ffmpeg_finds_no_video_in_is_not_a_video(monkeypatch, tmp_path, name, says):
    _ffmpeg_says(monkeypatch, says, returncode=183)
    assert detect_sample(_zeros(tmp_path / name), 45) is SampleResult.NOT_A_VIDEO


@pytest.mark.parametrize(
    ("says", "returncode"),
    [
        (_refused(b"Permission denied"), 243),
        (_refused(b"No such file or directory"), 254),
        (_refused(b"Input/output error"), 251),
        (_refused(b"Cannot allocate memory"), 244),
        (_ZEROS_MP4, -9),
        (b"", 1),
        (b"/x/Invalid data found when processing input.mp4: Permission denied\n", 1),
    ],
    ids=["permission", "missing", "disk", "memory", "killed", "silent", "in the file name"],
)
def test_a_fault_that_may_not_be_the_files_is_left_unclear(monkeypatch, tmp_path, says, returncode):
    _ffmpeg_says(monkeypatch, says, returncode)
    assert detect_sample(_zeros(tmp_path / "a.mp4"), 45) is SampleResult.INDETERMINATE


_AVI = b"RIFF\x00\x00\x00\x00AVI LIST"
_ASF = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
_MB = 1024 * 1024


def _sized(path: Path, head: bytes, size: int) -> Path:
    with path.open("wb") as file:
        file.write(head)
        file.truncate(size)
    return path


@pytest.mark.parametrize(
    ("name", "head"),
    [
        ("a.avi", _AVI),
        ("a.wmv", _ASF),
        ("a.ogm", b"OggS\x00"),
        ("a.mpg", b"\x00\x00\x01\xba"),
        ("a.rmvb", b".RMF"),
        ("a.mp4", _AVI),
    ],
)
def test_a_kind_of_file_the_bundled_ffmpeg_cannot_open_is_judged_by_its_size(
    monkeypatch, tmp_path, name, head
):
    _ffmpeg_says(monkeypatch, _refused(_INVALID), returncode=183)
    path = _sized(tmp_path / name, head, 71 * _MB)
    assert detect_sample(path, 45) is SampleResult.UNCHECKED
    assert detect_sample(path, 45, full_hd=True) is SampleResult.SAMPLE
    assert detect_sample(path, None) is SampleResult.UNCHECKED
    _sized(path, head, 69 * _MB)
    assert detect_sample(path, 45) is SampleResult.SAMPLE


def test_a_short_episode_is_not_a_sample_for_being_small(monkeypatch, tmp_path):
    _ffmpeg_says(monkeypatch, _refused(_INVALID), returncode=183)
    path = _sized(tmp_path / "a.avi", _AVI, 40 * _MB)
    assert detect_sample(path, 22) is SampleResult.UNCHECKED


@pytest.mark.parametrize("name", ["a.avi", "a.wmv", "a.flv"])
@pytest.mark.parametrize("head", [b"", b"RIFF\x00\x00\x00\x00WAVE"])
def test_such_a_file_without_its_containers_signature_is_left_unclear(
    monkeypatch, tmp_path, name, head
):
    _ffmpeg_says(monkeypatch, _refused(_INVALID), returncode=183)
    path = _sized(tmp_path / name, head, 200 * _MB)
    assert detect_sample(path, 45) is SampleResult.INDETERMINATE
    assert detect_sample(path, None) is SampleResult.UNCHECKED


def test_flash_video_is_never_a_sample(monkeypatch, tmp_path):
    _ffmpeg_says(monkeypatch, _refused(_INVALID), returncode=183)
    path = _sized(tmp_path / "a.flv", b"FLV\x01", 1 * _MB)
    assert detect_sample(path, 45) is SampleResult.UNCHECKED
    assert detect_sample(path, 45, read=_runs(30)) is SampleResult.NOT_SAMPLE


def test_an_empty_file_or_one_that_has_gone_is_left_unclear(monkeypatch, tmp_path):
    _ffmpeg_says(monkeypatch, _ZEROS_MP4, returncode=183)
    (tmp_path / "empty.mp4").touch()
    assert detect_sample(tmp_path / "empty.mp4", 45) is SampleResult.INDETERMINATE
    assert detect_sample(tmp_path / "gone.mp4", 45) is SampleResult.INDETERMINATE


@pytest.mark.parametrize("bad_mb", [0, 150, 299], ids=["start", "middle", "end"])
def test_a_disk_error_ffmpeg_took_for_bad_data_is_left_unclear(monkeypatch, tmp_path, bad_mb):
    class Failing(io.FileIO):
        def read(self, size=-1):
            if self.tell() <= bad_mb * _MB < self.tell() + 8 * _MB:
                raise OSError(errno.EIO, "Input/output error")
            return super().read(size)

    _ffmpeg_says(monkeypatch, _ZEROS_MP4, returncode=183)
    path = _sized(tmp_path / "a.mp4", b"", 300 * _MB)
    monkeypatch.setattr(Path, "open", lambda self, *_a, **_kw: Failing(self))
    assert detect_sample(path, 45) is SampleResult.INDETERMINATE


def test_only_a_part_of_a_large_bad_file_is_read(monkeypatch, tmp_path):
    read = []

    class Counting(io.FileIO):
        def read(self, size=-1):
            found = super().read(size)
            read.append(len(found))
            return found

    _ffmpeg_says(monkeypatch, _ZEROS_MP4, returncode=183)
    path = _sized(tmp_path / "a.mp4", b"", 1000 * _MB)
    monkeypatch.setattr(Path, "open", lambda self, *_a, **_kw: Counting(self))
    assert detect_sample(path, 45) is SampleResult.NOT_A_VIDEO
    assert 60 * _MB < sum(read) < 70 * _MB


def test_a_file_ffmpeg_reads_on_its_second_try_has_that_runtime(monkeypatch, tmp_path):
    says = [_ZEROS_MP4, b"  Duration: 01:00:00.00, start: 0.000000\n"]
    monkeypatch.setattr(sample, "find_ffmpeg", lambda: "/usr/local/bin/ffmpeg")
    monkeypatch.setattr(
        sample.subprocess,
        "run",
        lambda args, **_kw: subprocess.CompletedProcess(args, 183, b"", says.pop(0)),
    )
    assert detect_sample(_zeros(tmp_path / "a.mp4"), 45) is SampleResult.NOT_SAMPLE


@pytest.mark.parametrize(
    "second",
    [_refused(b"Input/output error"), b""],
    ids=["cannot reach it", "says nothing"],
)
def test_a_verdict_ffmpeg_does_not_give_twice_is_left_unclear(monkeypatch, tmp_path, second):
    says = [_ZEROS_MP4, second]
    monkeypatch.setattr(sample, "find_ffmpeg", lambda: "/usr/local/bin/ffmpeg")
    monkeypatch.setattr(
        sample.subprocess,
        "run",
        lambda args, **_kw: subprocess.CompletedProcess(args, 183, b"", says.pop(0)),
    )
    assert detect_sample(_zeros(tmp_path / "a.mp4"), 45) is SampleResult.INDETERMINATE


def test_an_ffmpeg_that_takes_too_long_is_left_unclear(monkeypatch, tmp_path):
    def run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 60, stderr=_ZEROS_MP4)

    monkeypatch.setattr(sample, "find_ffmpeg", lambda: "/usr/local/bin/ffmpeg")
    monkeypatch.setattr(sample.subprocess, "run", run)
    assert detect_sample(_zeros(tmp_path / "a.mp4"), 45) is SampleResult.INDETERMINATE


_MB = 1 << 20
_EBML = b"\x1a\x45\xdf\xa3\x84mkv!\x18\x53\x80\x67\x01"
_FTYP = (16).to_bytes(4, "big") + b"ftypisom\0\0\0\0"


@pytest.mark.parametrize(
    ("name", "head", "says", "whole"),
    [
        ("a.mkv", _EBML, (8 * _MB).to_bytes(7, "big"), False),
        ("a.mkv", _EBML, (4 * _MB).to_bytes(7, "big"), True),
        # Written live: no length was known.
        ("a.mkv", _EBML, b"\xff" * 7, True),
        ("a.mp4", _FTYP, (8 * _MB).to_bytes(4, "big") + b"mdat", False),
        ("a.mp4", _FTYP, b"\0\0\0\1mdat" + (8 * _MB).to_bytes(8, "big"), False),
        ("a.mp4", _FTYP, (4 * _MB).to_bytes(4, "big") + b"mdat", True),
        # Something put after its end is no part of it.
        ("a.mp4", _FTYP + (16).to_bytes(4, "big") + b"moovmmmmmmmm", b"TAG \0word", True),
        # To the end of the file, however long that is.
        ("a.mp4", _FTYP, b"\0\0\0\0mdat", True),
        ("a.ts", b"\x47", b"@\0", True),
    ],
)
def test_a_file_shorter_than_its_own_header_says_is_no_whole_video(
    tmp_path, monkeypatch, name, head, says, whole
):
    monkeypatch.setattr(sample, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(sample, "_ask", lambda _ffmpeg, _path: 3000.0)
    path = tmp_path / name
    with path.open("wb") as file:
        file.write(head + says)
        file.truncate(4 * _MB + len(head + says))

    if whole:
        assert sample.read_runtime(path) == 3000.0
    else:
        with pytest.raises(sample.CutShort):
            sample.read_runtime(path)
