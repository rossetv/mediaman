"""The Engine check route: the engine's health problems."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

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


def test_health_lists_the_problems_in_words(api, conn):
    conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state,"
        " state_since, our_fault, last_error, created_at, updated_at)"
        " VALUES ('t1', 'tv', 1, 'Show.S01E01-GRP', 'rss', 'held', 'x', 1, 'no room', 'x', 'x')"
    )
    conn.commit()
    body = api.get("/api/engine/health").json()
    assert body["ok"] is True
    assert len(body["problems"]) == 1 and "Show.S01E01-GRP" in body["problems"][0]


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
