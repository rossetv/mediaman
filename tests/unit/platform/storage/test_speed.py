"""The speed of a disk and its daily clean test, over a few bytes in a temporary folder."""

from __future__ import annotations

import errno
import itertools
import os

import pytest

from mediaman.platform.storage import speed


@pytest.fixture(autouse=True)
def _small(monkeypatch):
    monkeypatch.setattr(speed, "_SPEED_SIZE", 4000)
    monkeypatch.setattr(speed, "_CLEAN_SIZE", 2500)
    monkeypatch.setattr(speed, "_CHUNK", 1000)


def _clock(monkeypatch, *durations):
    """Each timed stretch takes the next of *durations* seconds."""
    ticks = itertools.accumulate(itertools.chain.from_iterable((0, d) for d in durations))
    monkeypatch.setattr(speed.time, "monotonic", lambda: next(ticks))


def _cache(monkeypatch, *, can_drop):
    monkeypatch.setattr(speed, "drop_cache", lambda *args: can_drop)


def test_the_figure_is_the_middle_round_of_the_slower_of_writing_and_reading(tmp_path, monkeypatch):
    _cache(monkeypatch, can_drop=True)
    # write then read, three rounds: 4000 B/s by 1 s, 2000 by 2 s, 500 by 8 s
    _clock(monkeypatch, 1, 2, 8, 1, 1, 1)

    assert speed.measure(str(tmp_path), stop=lambda: False) == 2000
    assert os.listdir(tmp_path) == []


def test_where_the_cache_cannot_be_dropped_the_writing_counts_alone(tmp_path, monkeypatch):
    _cache(monkeypatch, can_drop=False)
    _clock(monkeypatch, 4, 2, 1)

    assert speed.measure(str(tmp_path), stop=lambda: False) == 2000


def test_a_small_test_writes_less(tmp_path, monkeypatch):
    _cache(monkeypatch, can_drop=False)
    # Five seconds a round for its 2500 bytes.
    _clock(monkeypatch, 5, 5, 5)

    assert speed.measure(str(tmp_path), stop=lambda: False, small=True) == 500


@pytest.mark.parametrize("run", ["measure", "clean_test"])
def test_an_error_of_the_disk_is_raised_and_the_file_goes(tmp_path, monkeypatch, run):
    def broken(fd):
        assert os.listdir(tmp_path)[0].startswith(".mediaman-speed-")
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(os, "fsync", broken)
    args = {} if run == "clean_test" else {"stop": lambda: False}

    with pytest.raises(OSError) as raised:
        getattr(speed, run)(str(tmp_path), **args)

    assert raised.value.errno == errno.EIO
    assert os.listdir(tmp_path) == []


def test_a_stop_ends_the_measurement_and_the_file_goes(tmp_path):
    asked = itertools.count()

    with pytest.raises(speed.Stopped):
        speed.measure(str(tmp_path), stop=lambda: next(asked) == 2)

    assert next(asked) == 3
    assert os.listdir(tmp_path) == []


def test_an_interrupt_leaves_no_file(tmp_path):
    def interrupted():
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        speed.measure(str(tmp_path), stop=interrupted)

    assert os.listdir(tmp_path) == []


def test_a_clean_disk_passes_the_clean_test_and_keeps_nothing(tmp_path, monkeypatch):
    real_write = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: real_write(fd, bytes(data[:333])))

    speed.clean_test(str(tmp_path))

    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize("damage", ["other bytes", "bytes missing"])
def test_a_disk_that_gives_back_something_else_fails_the_clean_test(tmp_path, monkeypatch, damage):
    real_read = os.read

    def lying(fd, length):
        data = real_read(fd, length)
        if damage == "other bytes":
            return bytes(byte ^ 1 for byte in data)
        return b""

    monkeypatch.setattr(os, "read", lying)

    with pytest.raises(OSError) as raised:
        speed.clean_test(str(tmp_path))

    assert raised.value.errno == errno.EIO
    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize("run", ["measure", "clean_test"])
def test_a_file_an_earlier_run_left_is_removed_and_no_other(tmp_path, run):
    (tmp_path / ".mediaman-speed-left").write_bytes(b"x")
    (tmp_path / "film.mkv").write_bytes(b"x")
    args = {} if run == "clean_test" else {"stop": lambda: False}

    getattr(speed, run)(str(tmp_path), **args)

    assert os.listdir(tmp_path) == ["film.mkv"]
