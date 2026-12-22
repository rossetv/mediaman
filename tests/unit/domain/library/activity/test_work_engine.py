"""What mediaman is busy with, by who is in charge of downloads."""

from __future__ import annotations

import logging
import time
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from mediaman.domain import arr_or_engine
from mediaman.domain.engine.api import EngineError, EpisodeRef, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library import activity
from mediaman.domain.library.activity import _work

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = date(2026, 1, 1)
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)


class _Boom:
    def __getattr__(self, name: str):
        raise AssertionError(f"the engine was asked for {name}")


@pytest.fixture(autouse=True)
def _gate(monkeypatch):
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    monkeypatch.setattr(arr_or_engine, "_published", [None])


@pytest.fixture(autouse=True)
def _fresh_read(monkeypatch):
    monkeypatch.setattr(activity, "_engine_read", None)
    monkeypatch.setattr(activity, "_engine_error", "")


@pytest.fixture
def clock(monkeypatch):
    now = [1_000.0]
    monkeypatch.setattr(activity, "time", SimpleNamespace(monotonic=lambda: now[0], time=time.time))
    return now


@pytest.fixture
def arr_rows(conn):
    conn.execute(
        "INSERT INTO arr_searching_since (key, since) VALUES ('radarr:4', '2026-03-01T10:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO arr_care (key, line, needs_you, tries, first_seen)"
        " VALUES ('radarr:disk:1', 'Radarr is low on space', 1, 0, '2026-03-01T10:00:00+00:00')"
    )
    conn.commit()


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST, PAST]})
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(arr_or_engine, "_published", [engine])
    return engine


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_off_and_shadow_read_the_arr_tables_and_never_ask_the_engine(
    mode, conn, arr_rows, monkeypatch
):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    work = _work(conn)
    assert work["searching"] == {"radarr": 1}
    assert [c["line"] for c in work["care"]] == ["Radarr is low on space"]


def test_while_the_engine_starts_the_one_care_line_says_so_and_the_arr_tables_are_not_read(
    conn, arr_rows, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    work = _work(conn)
    assert work["care"] == [{"line": arr_or_engine.STARTING, "needs_you": False, "by": None}]
    assert work["searching"] == {}
    assert work["fixing"] == 0


def test_with_the_engine_on_searches_are_counted_by_what_is_searched_for(conn, arr_rows, fake):
    fake.add_title(FILM)
    fake.add_title(SHOW)
    work = _work(conn)
    assert work["searching"] == {"movies": 1, "shows": 1}
    assert work["care"] == []


def test_with_the_engine_on_what_it_cannot_do_and_a_stuck_download_are_for_an_admin(
    conn, arr_rows, fake
):
    fake.add_title(SHOW)
    release = Release(
        SHOW, "g", 1, "Indexer A", "Salt.Road.S01", "WEBDL-1080p", 1_000, 2,
        episodes=(EpisodeRef(1, 1), EpisodeRef(1, 2)),
    )  # fmt: skip
    fake.offer(release)
    fake.hold(fake.grab(release), "no space")
    fake.set_trouble("timed out")

    work = _work(conn)

    lines = [c["line"] for c in work["care"]]
    assert any("timed out" in line for line in lines)
    assert any("Salt Road needs attention" in line and "no space" in line for line in lines)
    assert all(c["needs_you"] for c in work["care"])
    assert "Radarr is low on space" not in lines


def _count_reads(fake, monkeypatch):
    reads = []
    health, queue = fake.health, fake.queue
    monkeypatch.setattr(fake, "health", lambda: reads.append("health") or health())
    monkeypatch.setattr(fake, "queue", lambda: reads.append("queue") or queue())
    return reads


def test_polls_within_a_few_seconds_share_one_read_of_the_engine(conn, fake, clock, monkeypatch):
    fake.add_title(FILM)
    reads = _count_reads(fake, monkeypatch)

    first = _work(conn)
    clock[0] += 2
    second = _work(conn)

    assert reads == ["health", "queue"]
    assert second["searching"] == first["searching"] == {"movies": 1}


def test_the_engine_is_read_again_once_the_shared_read_is_old(conn, fake, clock, monkeypatch):
    reads = _count_reads(fake, monkeypatch)
    _work(conn)
    clock[0] += 30
    fake.add_title(SHOW)
    assert _work(conn)["searching"] == {"shows": 1}
    assert reads == ["health", "queue"] * 2


def test_a_poll_cannot_change_the_care_lines_the_next_one_gets(conn, fake, clock):
    fake.set_trouble("timed out")
    _work(conn)["care"].clear()
    assert _work(conn)["care"] != []


def test_an_engine_that_keeps_failing_is_logged_once_and_again_when_the_error_changes(
    conn, fake, clock, monkeypatch, caplog
):
    said = ["disk gone"]

    def broken():
        raise EngineError(said[0])

    monkeypatch.setattr(fake, "health", broken)
    with caplog.at_level(logging.WARNING, logger=activity.logger.name):
        for _ in range(4):
            assert _work(conn)["care"] == []
            clock[0] += 20
        assert len(caplog.records) == 1
        said[0] = "disk full"
        _work(conn)
        _work(conn)
    assert len(caplog.records) == 2
