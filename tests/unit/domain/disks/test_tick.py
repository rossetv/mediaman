"""The minute's tick: every part over a real database and real folders, with only Plex acted."""

from __future__ import annotations

import logging
import threading

import pytest

from mediaman.domain.disks import (
    absence,
    adding,
    emptying,
    faults,
    measuring,
    moves,
    plex_folders,
    tick,
    trash,
)
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.platform.storage import speed
from tests.unit.domain.disks.test_emptying import KEY, Emptied

_PARTS = (
    (absence, "look"),
    (plex_folders, "settle"),
    (adding, "carry_on"),
    (measuring, "note_sizes"),
    (measuring, "due"),
    (moves, "plan_for_speed"),
    (moves, "run_one"),
    (emptying, "carry_on"),
    (faults, "look"),
    (trash, "look"),
)


@pytest.fixture
def disks(conn, tmp_path, monkeypatch):
    emptied = Emptied(conn, tmp_path, monkeypatch)
    monkeypatch.setattr(speed, "measure", lambda folder, **kwargs: 100)
    tick.start()
    yield emptied
    tick.stop()


@pytest.fixture
def reached(monkeypatch):
    """The names of the parts the tick has been to; each still does its own work."""
    seen: list[str] = []
    for module, name in _PARTS:
        monkeypatch.setattr(module, name, _noted(seen, _said(module, name), getattr(module, name)))
    return seen


def _said(module, name):
    return f"{module.__name__.rpartition('.')[2]}.{name}"


def _noted(seen, said, real):
    def part(*args, **kwargs):
        seen.append(said)
        return real(*args, **kwargs)

    return part


def minute(disks):
    tick.run(disks.conn, KEY)
    if tick._mover is not None:
        tick._mover.join(20)
        assert not tick._mover.is_alive()


def _failures(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


def test_each_part_is_reached_and_a_disk_is_emptied(disks, reached, caplog):
    film = disks.film("Night Ferry", 1, day="01-05")
    disks.rig.show()

    minute(disks)
    assert set(reached) == {_said(module, name) for module, name in _PARTS}
    disks.stop()
    for _ in range(12):
        minute(disks)

    assert _failures(caplog) == []
    assert not film.exists() and disks.moved("Night Ferry").exists()
    assert disks.row()["state"] == "empty"
    assert ("unplug", "media") in disks.sent
    # Its folders are off the Plex libraries.
    assert str(disks.rig.top / "media/films") not in disks.rig.fake.sections["1"].folders


def test_a_part_that_raises_holds_up_none_after_it(disks, reached, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("broken")

    monkeypatch.setattr(plex_folders, "settle", broken)

    minute(disks)

    assert "trash.look" in reached and "emptying.carry_on" in reached
    assert any("part=plex_folders" in line for line in _failures(caplog))


def test_with_one_disk_it_only_looks_at_it(disks, reached):
    conn, other = disks.conn, disks.rig.disks["archive"]
    conn.execute("DELETE FROM engine_root_folders WHERE disk_id = ?", (other,))
    conn.execute("DELETE FROM engine_disks WHERE id = ?", (other,))
    conn.commit()
    film = disks.film("Night Ferry", 1, day="01-05")
    disks.rig.fake.calls.clear()

    minute(disks)

    assert disks.rig.fake.calls == []
    assert reached == ["absence.look", "faults.look"]
    assert film.exists()


def test_a_long_copy_holds_up_neither_the_tick_nor_starts_a_second(disks, monkeypatch):
    began, finish = threading.Event(), threading.Event()
    runs = []

    def long_copy(*args, **kwargs):
        runs.append(1)
        began.set()
        assert finish.wait(10)

    monkeypatch.setattr(moves, "run_one", long_copy)

    tick.run(disks.conn, KEY)
    assert began.wait(5)
    tick.run(disks.conn, KEY)
    finish.set()
    tick._mover.join(5)

    assert runs == [1]


def test_with_the_engine_off_nothing_is_done(disks, reached, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

    minute(disks)

    assert reached == []


def test_back_on_one_disk_plexs_trash_is_still_emptied(disks, reached):
    disks.conn.execute("DELETE FROM engine_root_folders WHERE disk_id != 1")
    disks.conn.execute("DELETE FROM engine_disks WHERE id != 1")
    disks.conn.execute("INSERT INTO engine_meta (key, value) VALUES ('disks:trash_off', '1')")
    disks.conn.commit()

    minute(disks)

    assert reached == ["absence.look", "faults.look", "trash.look"]


def test_no_move_for_speed_is_queued_while_a_disk_is_emptied(disks, reached):
    disks.stop()

    minute(disks)

    assert "moves.plan_for_speed" not in reached and "emptying.carry_on" in reached


def test_a_stop_ends_the_tick_after_its_part_and_waits_for_the_move(disks, reached, monkeypatch):
    began, ended = threading.Event(), []

    def move(*args, stop, **kwargs):
        began.set()
        assert tick._stopping.wait(10)
        ended.append(stop())

    monkeypatch.setattr(moves, "run_one", move)
    monkeypatch.setattr(emptying, "carry_on", lambda *a, **k: (began.wait(10), tick.stop()))

    tick.run(disks.conn, KEY)

    assert ended == [True]
    assert "trash.look" not in reached


@pytest.mark.parametrize("watching", [True, False])
def test_a_speed_is_not_measured_while_somebody_watches(disks, monkeypatch, watching):
    asked = []
    session = PlexSession(rating_key="9")
    monkeypatch.setattr(tick, "plex_sessions", lambda *a: [session] if watching else [])
    monkeypatch.setattr(measuring, "run", lambda conn, disk, stop: asked.append(stop()))

    minute(disks)

    assert asked == [watching]
