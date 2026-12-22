"""The Engine check route: the engine's health problems."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.engine import state
from mediaman.domain.engine.library import store
from mediaman.web.routes.settings.engine_check import router


@pytest.fixture(autouse=True)
def _nothing_remembered():
    from mediaman.domain.engine import read_cache

    read_cache.forget_all()


@pytest.fixture
def api(app_factory, authed_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    return authed_client(app_factory(router, conn=conn), conn)


def test_the_check_is_absent_while_the_engine_is_off(app_factory, authed_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    client = authed_client(app_factory(router, conn=conn), conn)
    assert client.get("/api/engine/health").status_code == 404


def test_a_visitor_without_a_session_is_refused(app_factory, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    client = TestClient(app_factory(router, conn=conn))
    assert client.get("/api/engine/health").status_code == 401


def test_health_says_held_downloads_once_by_title_not_by_release_name(api, conn, monkeypatch):
    from mediaman.domain.engine import health_check

    monkeypatch.setattr(health_check, "download_gaps", lambda conn: [])
    show = store.add_series(conn, tmdb_id=9, title="Example Show", now="2026-01-01T00:00:00+00:00")
    for n, reason in enumerate(("no room", "no room", "no folder"), start=1):
        episode = store.add_episode(conn, show, 1, n)
        conn.commit()
        state.begin_grab(
            conn, tracking_id=f"t{n}", kind="tv", title_id=show,
            release_title=f"Show.S01E0{n}-GRP", origin="press",
            now="2026-01-01T00:00:00+00:00", episode_ids=[episode],
        )  # fmt: skip
        conn.execute(
            "UPDATE engine_grabs SET state = 'held', our_fault = 1, last_error = ?"
            " WHERE tracking_id = ?",
            (reason, f"t{n}"),
        )
    conn.commit()
    body = api.get("/api/engine/health").json()
    assert body["problems"] == []
    assert body["held"] == [
        {"title": "Example Show", "episodes": ["S01E01", "S01E02"], "reason": "no room"},
        {"title": "Example Show", "episodes": ["S01E03"], "reason": "no folder"},
    ]


def test_the_settings_package_mounts_the_check(app_factory, authed_client, conn, monkeypatch):
    from mediaman.web.routes.settings import router as settings_router

    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    client = authed_client(app_factory(settings_router, conn=conn), conn)
    assert client.get("/api/engine/health").status_code == 200


def test_health_names_what_the_running_engine_sees_such_as_a_paused_download_client(
    app_factory, authed_client, conn, monkeypatch
):
    from mediaman.domain.engine.api import CLIENT_PAUSED, Health

    class _Engine:
        def health(self):
            return Health((CLIENT_PAUSED,))

    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    app = app_factory(router, conn=conn, state_extras={"engine": _Engine()})
    body = authed_client(app, conn).get("/api/engine/health").json()
    assert body["problems"] == [CLIENT_PAUSED]
