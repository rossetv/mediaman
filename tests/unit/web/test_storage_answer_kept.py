"""The storage figures every page asks for: kept a while, and never held by a slow disk."""

from __future__ import annotations

import threading

import pytest

from mediaman.web.routes import dashboard
from mediaman.web.routes.dashboard import _one_read
from tests.helpers.factories import insert_media_item, insert_settings


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(_one_read.time, "monotonic", lambda: now[0])
    return now


@pytest.fixture
def ask(app_factory, authed_client, conn, db_path, monkeypatch):
    """Asks for the figures; ``ask.reads`` counts the readings, whose number is the answer."""
    reads = []

    def read(_conn, _key):
        reads.append(1)
        return {"n": len(reads)}

    monkeypatch.setattr(dashboard, "space_stats", read)
    app = app_factory(dashboard.router, conn=conn, state_extras={"db_path": str(db_path)})
    client = authed_client(app, conn)

    def get():
        return client.get("/api/dashboard/stats").json()["n"]

    return get


def test_the_figures_are_read_once_in_half_a_minute(ask, clock):
    answers = [ask(), ask()]
    clock[0] += 29
    answers.append(ask())
    clock[0] += 2
    assert [*answers, ask()] == [1, 1, 1, 2]


def test_a_title_that_came_or_went_and_a_changed_setting_are_read_at_once(ask, clock, conn):
    insert_media_item(conn, id="a-film", file_size_bytes=5)
    conn.commit()
    answers = [ask()]
    insert_media_item(conn, id="another", file_size_bytes=5)
    conn.commit()
    answers.append(ask())
    conn.execute("DELETE FROM media_items WHERE id = 'another'")
    conn.commit()
    answers.append(ask())
    insert_settings(conn, keep_free_gb="30")
    answers.append(ask())
    insert_settings(conn, disk_thresholds='{"1": {"path": "/media/films"}}')
    answers.append(ask())
    assert answers == [1, 2, 3, 4, 5]


def test_a_disk_that_hangs_holds_nobody_and_is_read_by_one_alone(clock, monkeypatch):
    monkeypatch.setattr(_one_read, "HOLD_S", 0.01)
    release, reads = threading.Event(), []

    def hangs():
        reads.append(1)
        release.wait(5)
        return "new"

    kept = _one_read.KeptRead[str]()
    assert kept.get("key", lambda: "old", hangs) == "old"
    clock[0] += 60
    try:
        assert [kept.get("key", hangs, hangs) for _ in range(3)] == ["old"] * 3
        assert len(reads) == 1
    finally:
        release.set()


def test_an_answer_long_past_is_not_told_as_the_last_one(clock):
    kept = _one_read.KeptRead[str]()
    kept.get("key", lambda: "old", lambda: "old")
    clock[0] += 3600
    assert kept.get("key", lambda: "new", lambda: "aside") == "new"
