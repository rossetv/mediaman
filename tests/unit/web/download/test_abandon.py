"""Who may abandon a download the engine is looking for, and when."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.web.routes.downloads_act import router as downloads_router

FILM = TitleKey("movie", 501)
_URL = f"/api/downloads/engine:search-movie-{FILM.tmdb_id}/abandon"


def _engine(monkeypatch, searching_for: timedelta) -> FakeEngine:
    engine = FakeEngine(now=datetime.now(UTC) - searching_for)
    engine.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    engine.add_title(FILM)
    engine.advance(searching_for)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    return engine


@pytest.fixture
def client(app_factory, conn, authed_client):
    return authed_client(app_factory(downloads_router, conn=conn), conn)


def test_a_title_searching_too_briefly_to_offer_abandon_is_not_abandoned(client, monkeypatch):
    engine = _engine(monkeypatch, timedelta(minutes=1))
    assert client.post(_URL, json={}).status_code == 409
    assert engine.queue() != ()


def test_a_title_no_longer_in_the_queue_is_not_found(client, monkeypatch):
    _engine(monkeypatch, timedelta(hours=11))
    gone = "/api/downloads/engine:search-movie-999/abandon"
    assert client.post(gone, json={}).status_code == 404


def test_only_a_signed_in_person_may_abandon(app_factory, conn, monkeypatch):
    engine = _engine(monkeypatch, timedelta(hours=11))
    anonymous = TestClient(app_factory(downloads_router, conn=conn))
    assert anonymous.post(_URL, json={}).status_code in (401, 403)
    assert engine.queue() != ()
