"""Samples told by runtime, and the runtime read from ffmpeg's report."""

from __future__ import annotations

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
    def read(path):
        raise AssertionError("the file need not be read")

    assert detect_sample(FILE, unknown, read=read) is SampleResult.NOT_SAMPLE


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
