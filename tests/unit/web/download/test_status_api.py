"""What GET /api/download/status answers, through the download router."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mediaman.config import Config
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import current
from mediaman.domain.engine.api import Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.platform.db import init_db, set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import download as download_mod
from mediaman.web.routes.download import router as download_router


@pytest.fixture(autouse=True)
def _the_library_holds_every_title(monkeypatch):
    """A title its service has the file of is in the library here, to be played."""
    monkeypatch.setattr("mediaman.web.routes.download.status.library_title", lambda *a: "movie-1")


def _make_download_app(conn, secret_key: str) -> FastAPI:
    app = FastAPI()
    app.include_router(download_router)
    app.state.config = Config(secret_key=secret_key)
    app.state.db = conn
    set_connection(conn)
    return app


def _authed_client(db_path, secret_key):
    """Return an authenticated TestClient against the download router."""
    conn = init_db(str(db_path))
    app = _make_download_app(conn, secret_key)
    create_user(conn, "admin", "password1234", enforce_policy=False)
    token = create_session(conn, "admin")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    return client


FILM = TitleKey("movie", 123)


@pytest.fixture(autouse=True)
def _fresh():
    download_mod.reset_download_caches()
    download_mod.reset_download_limiters()


@pytest.fixture
def engine(monkeypatch):
    fake = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    fake.know_movie(FILM.tmdb_id, "Dune", year=2021)
    fake.add_title(FILM)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _get(client, service: str = "radarr"):
    return client.get(f"/api/download/status?service={service}&tmdb_id={FILM.tmdb_id}")


def test_status_invalid_service_returns_422(db_path, secret_key):
    assert _get(_authed_client(db_path, secret_key), "other").status_code == 422


@pytest.mark.parametrize("mode", ["off", "on"])
def test_downloads_off_or_starting_is_an_unknown_state_not_a_500(
    db_path, secret_key, monkeypatch, mode
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(current, "_published", [None])
    resp = _get(_authed_client(db_path, secret_key))
    assert (resp.status_code, resp.json()["state"]) == (200, "unknown")


def test_an_admin_is_rate_limited_too(db_path, secret_key, engine):
    client = _authed_client(db_path, secret_key)
    for _ in range(download_mod._DOWNLOAD_STATUS_LIMITER._max_attempts):
        assert _get(client).status_code == 200
    refused = _get(client)
    assert (refused.status_code, refused.json()["error"]) == (429, "too_many_requests")


@pytest.mark.parametrize(("held", "state"), [(None, "almost_ready"), ("movie-1", "ready")])
def test_a_film_the_engine_has_is_ready_only_once_the_library_holds_it(
    db_path, secret_key, engine, monkeypatch, held, state
):
    monkeypatch.setattr("mediaman.web.routes.download.status.library_title", lambda *a: held)
    release = Release(
        key=FILM,
        guid="d1",
        indexer_id=1,
        indexer="Indexer A",
        name="Dune.2021.1080p.WEB-DL-d1",
        quality="WEBDL-1080p",
        size_bytes=1_000,
        age_days=2,
    )
    engine.offer(release)
    engine.finish(engine.grab(release))
    assert _get(_authed_client(db_path, secret_key)).json()["state"] == state
