"""GET /api/engine/turned-down: who may read it, and each title's last and next look."""

from __future__ import annotations

import json
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.downloads import titles
from mediaman.domain.engine import current
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc
from mediaman.web.routes.settings import router
from mediaman.web.routes.settings.engine_turned_down import turned_down_titles

PATH = "/api/engine/turned-down"


@pytest.fixture
def api(app_factory, authed_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    parts = RuntimeParts(
        mode="on", connect=get_db, runner=SimpleNamespace(problems=list, waited_for=frozenset),  # type: ignore[arg-type]
        grabber=None, watcher=None, workers=None, client_for=lambda: None, mapper=PathMapper([]),
        slots={},
    )  # fmt: skip
    monkeypatch.setattr(current, "_published", [LiveEngine(parts, clock=now_utc)])
    titles.reset()
    yield authed_client(app_factory(router, conn=conn), conn)
    titles.reset()


def _films(conn, count: int) -> None:
    """Films nobody has, each searched for an hour ago, with a copy below the lowest quality."""
    now = now_utc()
    profile = conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES ('Example', 'movie', 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p')"
    ).lastrowid
    for number in range(1, count + 1):
        film = store.add_movie(
            conn, tmdb_id=number, title=f"Film {number:03}", year=2020, now=now.isoformat(),
            profile_id=profile,
        )  # fmt: skip
        searched = (now - timedelta(hours=1)).isoformat()
        conn.execute(
            "INSERT INTO engine_search_jobs (kind, title_id, reason, created_at, started_at,"
            " finished_at, outcome) VALUES ('movie', ?, 'wanted', ?, ?, ?, 'none_taken')",
            (film, searched, searched, searched),
        )
        conn.execute(
            "INSERT INTO turned_down VALUES ('movie', ?, -1, -1, 'SDTV', 'r', 1, 100, 0, '[]', ?)",
            (film, now.isoformat()),
        )
    conn.commit()


def test_each_title_says_when_it_was_looked_for_and_when_it_is_next(api, conn):
    _films(conn, 1)

    body = api.get(PATH).json()

    [item] = body["items"]
    assert (body["ok"], item["ref"], item["rule"]) == (True, "tmdb-movie-1", "lo")
    assert item["looked"] in (60, 61)
    assert item["next"] is not None and item["next"] >= 0


def test_300_titles_take_a_handful_of_statements(api, conn):
    _films(conn, 300)
    run: list[str] = []
    conn.set_trace_callback(run.append)
    started = time.perf_counter()

    # Called here, not over HTTP: a request runs on a thread whose connection is not traced.
    body = json.loads(bytes(turned_down_titles().body))

    took = time.perf_counter() - started
    conn.set_trace_callback(None)
    print(f"300 titles: {len(run)} statements, {took:.2f} s")
    assert len(body["items"]) == 300 and body["items"][-1]["looked"] is not None
    assert len(run) < 100


def test_the_route_is_absent_while_downloading_is_off(api, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

    assert api.get(PATH).status_code == 404


def test_a_visitor_without_a_session_is_refused(app_factory, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")

    assert TestClient(app_factory(router, conn=conn)).get(PATH).status_code == 401
