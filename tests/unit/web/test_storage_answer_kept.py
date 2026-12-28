"""The storage figures every page asks for: kept, given at once, and read anew aside."""

from __future__ import annotations

import contextlib
import threading
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import mediaman
from mediaman.web.routes import dashboard
from mediaman.web.routes.dashboard import _data as dashboard_data
from mediaman.web.routes.dashboard import _one_read
from mediaman.web.routes.dashboard._data import Reading
from tests.helpers.factories import insert_audit_log, insert_media_item, insert_settings

URL = "/api/dashboard/stats"


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(_one_read.time, "monotonic", lambda: now[0])
    return now


@pytest.fixture
def disks(app_factory, authed_client, conn, db_path, monkeypatch):
    """The page's asks for the figures. ``answer`` is the number of the reading it shows, whether
    a newer one is under way and whether it lacks the asker's last press; ``go`` cleared, every
    reading hangs; ``fails`` set, it raises."""
    reads: list[int] = []
    go = threading.Event()
    go.set()
    state = SimpleNamespace(reads=reads, go=go, fails=False)

    def read(_conn, _key) -> Reading:
        mine = len(reads) + 1
        reads.append(mine)
        assert go.wait(10)
        if state.fails:
            raise OSError("gone")
        return Reading({"n": mine}, None, (frozenset(), frozenset()))

    monkeypatch.setattr(dashboard, "space_reading", read)
    app = app_factory(dashboard.router, conn=conn, state_extras={"db_path": str(db_path)})
    client = authed_client(app, conn)

    def answer():
        got = client.get(URL)
        body = got.json()
        return (body["n"], body["reading"], body["outdated"]) if got.is_success else got.status_code

    def ended():
        kept = app.state.storage_answer
        with kept._changed:
            assert kept._changed.wait_for(lambda: kept._began is None, 10)

    state.answer, state.ended = answer, ended
    state.reclaimable = lambda: client.get("/api/dashboard/reclaimable")
    yield state
    go.set()
    if hasattr(app.state, "storage_answer"):
        ended()


def test_asks_of_a_reading_that_hangs_hold_nothing_each_and_one_waiting_still_gets_its_own(
    monkeypatch,
):
    go = threading.Event()
    plays = iter(["a film", "a show"])

    def read() -> tuple[str, frozenset[str], str]:
        assert go.wait(10)
        playing = next(plays)
        return "now", frozenset([playing]), playing

    kept: _one_read.KeptRead[str, str] = _one_read.KeptRead(lambda answer: answer)

    def ask(mark: str = "now", playing: str | None = None):
        # what plays is a new object at each ask, as it is from a page's
        what = None if playing is None else frozenset([playing])
        return kept.get(mark, lambda _mark: True, read, plays=what)

    def joined() -> bool:
        with kept._changed:  # free only once the asker waits
            return kept._next is not None

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(ask)
        while not kept._began and not first.done():
            time.sleep(0.001)
        waiting = pool.submit(ask, playing="a show")
        while not joined() and not waiting.done():
            time.sleep(0.001)
        monkeypatch.setattr(_one_read, "WAIT_S", 0)
        tracemalloc.start()
        before = tracemalloc.get_traced_memory()[0]
        for n in range(3000):
            with contextlib.suppress(TimeoutError):
                # marks that move on meanwhile, and the figures' asks among the lists'
                ask(f"mark {n}", ("a show", None)[n % 2])
        with contextlib.suppress(TimeoutError):
            ask()  # a figures ask last, with nothing playing and the mark of the reading
        grown = tracemalloc.get_traced_memory()[0] - before
        tracemalloc.stop()
        go.set()

        assert waiting.result(10)[0] == "a show"
    assert grown < 100_000


def test_a_list_is_told_apart_from_a_failed_reading_while_one_is_under_way(disks, monkeypatch):
    monkeypatch.setattr(_one_read, "WAIT_S", 0.01)
    disks.go.clear()
    under_way = disks.reclaimable()
    disks.fails = True
    monkeypatch.setattr(_one_read, "WAIT_S", 5.0)
    disks.go.set()
    disks.ended()
    failed = disks.reclaimable()

    assert under_way.json()["detail"] == {"reading": True}
    assert failed.status_code == 503 and isinstance(failed.json()["detail"], str)


def _me(conn) -> str:
    return conn.execute("SELECT username FROM admin_users").fetchone()[0]


def test_kept_figures_are_given_at_once_while_one_new_reading_is_made_aside(
    disks, clock, conn, monkeypatch
):
    monkeypatch.setattr(_one_read, "HOLD_S", float("inf"))  # which no wait takes: it would raise
    assert disks.answer() == (1, False, False)
    clock[0] += 29
    assert disks.answer() == (1, False, False)
    disks.go.clear()
    clock[0] += 2
    assert [disks.answer() for _ in range(3)] == [(1, True, False)] * 3
    insert_audit_log(conn, action="evicted")
    conn.commit()
    assert disks.answer() == (1, True, False)
    disks.go.set()
    disks.ended()
    # the line came while the second was read, so a third was read for it
    assert (disks.answer(), len(disks.reads)) == ((3, False, False), 3)


@pytest.mark.parametrize("press", ["delete", "setting"])
def test_figures_asked_for_after_ones_own_press_show_it(disks, clock, conn, monkeypatch, press):
    monkeypatch.setattr(_one_read, "HOLD_S", 10.0)
    insert_media_item(conn, id="a-film", file_size_bytes=5)
    conn.commit()
    disks.answer()
    if press == "delete":
        conn.execute("DELETE FROM media_items WHERE id = 'a-film'")
        insert_audit_log(conn, media_item_id="a-film", action="deleted", actor=_me(conn))
        conn.commit()
    else:
        insert_settings(conn, keep_free_gb="30")
    assert disks.answer() == (2, False, False)


def test_a_press_that_no_reading_shows_in_time_is_told_as_missing_to_its_maker_alone(
    disks, clock, conn, monkeypatch
):
    monkeypatch.setattr(_one_read, "HOLD_S", 0.01)
    disks.answer()
    disks.go.clear()
    insert_audit_log(conn, action="kept", actor="somebody-else")
    conn.commit()
    assert disks.answer() == (1, True, False)
    insert_audit_log(conn, action="sec:login.success", actor=_me(conn))
    conn.commit()
    assert disks.answer() == (1, True, False)
    insert_audit_log(conn, action="kept", actor=_me(conn))
    conn.commit()
    assert disks.answer() == (1, True, True)


def test_the_first_figures_are_waited_for_only_so_long_and_come_by_themselves(
    disks, clock, monkeypatch
):
    monkeypatch.setattr(_one_read, "WAIT_S", 0.01)
    disks.go.clear()
    assert [disks.answer(), disks.answer()] == [503, 503]
    disks.go.set()
    disks.ended()
    assert (disks.answer(), len(disks.reads)) == ((1, False, False), 1)


@pytest.mark.parametrize("fault", ["hangs", "fails"])
def test_figures_no_reading_renews_are_told_for_a_minute_and_then_no_more(disks, clock, fault):
    disks.answer()
    clock[0] += 3600
    if fault == "hangs":
        disks.go.clear()
    else:
        disks.fails = True
    assert disks.answer()[0] == 1
    clock[0] += 59
    assert disks.answer()[0] == 1
    clock[0] += 1
    assert disks.answer() == 503
    disks.fails = False
    disks.go.set()
    disks.ended()
    # Not the last reading begun: the answer may start another aside.
    assert disks.answer()[0] > 1


def test_a_failure_long_past_does_not_take_the_kept_figures_from_the_next_who_asks(disks, clock):
    disks.answer()
    clock[0] += 60
    disks.fails = True
    disks.answer()
    disks.ended()
    disks.fails = False
    disks.go.clear()
    clock[0] += 600
    assert disks.answer() == (1, True, False)


def test_figures_older_than_an_hour_are_told_as_outdated(disks, clock):
    disks.answer()
    disks.go.clear()
    clock[0] += 3599
    assert disks.answer() == (1, True, False)
    clock[0] += 1
    assert disks.answer() == (1, True, True)


def test_the_next_day_is_read_for_at_once(disks, conn, monkeypatch):
    monkeypatch.setattr(_one_read, "HOLD_S", 10.0)
    now = [datetime(2026, 6, 1, 23, 59, 50, tzinfo=UTC)]
    monkeypatch.setattr(dashboard, "now_utc", lambda: now[0])
    insert_settings(conn, scan_timezone="UTC")
    disks.answer()
    now[0] += timedelta(seconds=20)
    assert disks.answer() == (2, False, False)


def test_more_allowed_by_another_admin_is_waited_for_by_all(disks, conn, monkeypatch):
    monkeypatch.setattr(_one_read, "HOLD_S", 10.0)
    disks.answer()
    insert_audit_log(conn, action="eviction_allowed", actor="somebody-else")
    conn.commit()
    assert disks.answer() == (2, False, False)


def test_nothing_but_what_is_shown_can_reach_the_kept_reading():
    src = Path(mediaman.__file__).parent
    names = ("storage_answer", "KeptRead", "kept-read")
    users = {
        str(path.relative_to(src))
        for path in src.rglob("*.py")
        if any(name in path.read_text(encoding="utf-8") for name in names)
    }
    assert users == {
        "web/routes/dashboard/__init__.py",
        "web/routes/dashboard/_one_read.py",
    }


def test_the_storage_figures_are_answered_where_the_note_of_them_cannot_be_written(
    monkeypatch, conn, secret_key
):
    disk = {"total_bytes": 100, "used_bytes": 40, "free_bytes": 60}
    monkeypatch.setattr(dashboard_data, "get_aggregate_disk_usage", lambda _path: disk)
    conn.execute("PRAGMA query_only = ON")
    try:
        stats = dashboard_data.space_reading(conn, secret_key).stats
    finally:
        conn.execute("PRAGMA query_only = OFF")

    assert stats["storage"]["readable"] is True
