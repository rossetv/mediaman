"""What mediaman is busy with, by who is in charge of downloads."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from mediaman.domain import arr_or_engine
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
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
