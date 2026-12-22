"""Tests for `mediaman.web.routes.recommended.api`.

Covers a recommendation's download and what it records.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mediaman.config import Config
from mediaman.domain.auth.middleware import get_current_admin, get_current_user
from mediaman.domain.auth.password_hash import create_user, set_user_email
from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.platform.db import set_connection
from mediaman.web.routes.recommended.api import (
    router as rec_router,
)
from tests.helpers.factories import insert_suggestion

_SECRET = "a" * 64
_FILM = 27205
_SHOW = 136315


@pytest.fixture(autouse=True)
def _set_up(monkeypatch):
    """The words asserted are those of a finished setup."""
    monkeypatch.setattr("mediaman.domain.setup.progress.download_gaps", lambda conn: [])


@pytest.fixture(autouse=True)
def engine(monkeypatch):
    fake = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    fake.know_movie(_FILM, "Inception", year=2010)
    fake.know_show(_SHOW, "Severance", tvdb_id=999, seasons={1: [None], 2: [None]})
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _make_rec_app(conn) -> TestClient:
    """Stand up a recommended-api app with admin always authenticated."""
    app = FastAPI()
    app.include_router(rec_router)
    app.state.config = Config(secret_key=_SECRET)
    app.state.db = conn
    set_connection(conn)
    app.dependency_overrides[get_current_admin] = lambda: "admin"
    app.dependency_overrides[get_current_user] = lambda: "admin"
    return TestClient(app, raise_server_exceptions=True)


def _key(kind: str) -> TitleKey:
    return TitleKey("movie", _FILM) if kind == "movie" else TitleKey("tv", _SHOW)


def _post_rec(conn, kind: str = "movie", **request):
    create_user(conn, "admin", "password1234", enforce_policy=False)
    title = "Inception" if kind == "movie" else "Severance"
    sid = insert_suggestion(conn, title=title, tmdb_id=_key(kind).tmdb_id, media_type=kind)
    return _make_rec_app(conn).post(f"/api/recommended/{sid}/download", **request)


def _marked(conn) -> bool:
    return conn.execute("SELECT downloaded_at FROM suggestions").fetchone()[0] is not None


@pytest.mark.parametrize("kind", ["movie", "tv"])
@pytest.mark.parametrize("email", ["", "admin@example.com"])
def test_a_download_is_noted_with_the_admins_address_where_they_have_one(conn, kind, email):
    create_user(conn, "admin", "password1234", enforce_policy=False)
    if email:
        set_user_email(conn, "admin", email)
    title = "Inception" if kind == "movie" else "Severance"
    sid = insert_suggestion(conn, title=title, tmdb_id=_key(kind).tmdb_id, media_type=kind)

    resp = _make_rec_app(conn).post(f"/api/recommended/{sid}/download")

    assert (resp.status_code, resp.json()["message"]) == (200, f"Asked for {title}")
    rows = conn.execute("SELECT email, username FROM download_notifications").fetchall()
    assert [tuple(r) for r in rows] == [(email, "admin")]
    assert _marked(conn)


@pytest.mark.parametrize("kind", ["movie", "tv"])
def test_a_title_the_engine_has_on_its_way_is_joined_and_marked(conn, engine, kind):
    engine.add_title(_key(kind))

    resp = _post_rec(conn, kind)

    assert (resp.status_code, resp.json()["ok"]) == (200, True)
    assert _marked(conn)


def test_a_title_the_engine_cannot_look_up_is_answered_200_and_not_marked(conn):
    create_user(conn, "admin", "password1234", enforce_policy=False)
    sid = insert_suggestion(conn, title="Nowhere", tmdb_id=99, media_type="movie")
    resp = _make_rec_app(conn).post(f"/api/recommended/{sid}/download")
    assert (resp.status_code, resp.json()["ok"]) == (200, False)
    assert not _marked(conn)


@pytest.mark.parametrize(
    ("mode", "said"), [("off", current.DOWNLOADS_OFF), ("on", current.STARTING)]
)
def test_downloads_off_or_starting_is_told_in_the_engines_words(conn, monkeypatch, mode, said):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(current, "_published", [None])
    resp = _post_rec(conn)
    assert (resp.status_code, resp.json()["error"]) == (503, said)
    assert not _marked(conn)


@pytest.mark.parametrize(
    ("body", "wanted"),
    [
        ({"search_seasons": [2], "monitored_seasons": [1, 2]}, {2}),
        ({"monitored_seasons": [2]}, {2}),
        (None, {1, 2}),
    ],
)
def test_only_the_seasons_named_are_added(conn, engine, body, wanted):
    assert _post_rec(conn, "tv", json=body).status_code == 200
    seasons = engine.states([_key("tv")])[_key("tv")].seasons
    assert {s.number for s in seasons if s.wanted} == wanted


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"search_seasons": []}, 400),
        ({"search_seasons": ["x"]}, 422),
        ({"search_seasons": list(range(101))}, 422),
        ({"seasons": [1]}, 422),
    ],
)
def test_a_bad_list_is_refused_before_anything_is_added(conn, engine, body, status):
    assert _post_rec(conn, "tv", json=body).status_code == status
    assert engine.states([_key("tv")]) == {}


def test_a_movie_takes_no_notice_of_seasons(conn, engine):
    assert _post_rec(conn, "movie", json={"search_seasons": []}).status_code == 200
    assert _key("movie") in engine.states([_key("movie")])


@pytest.mark.parametrize(
    "broken",
    [
        "mediaman.domain.media_actions.requests.log_audit",
        "mediaman.domain.downloads.requested.record",
    ],
)
def test_a_failed_note_after_the_add_still_answers_that_it_was_asked_for(conn, broken):
    with patch(broken, side_effect=sqlite3.OperationalError("database is locked")):
        resp = _post_rec(conn)

    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "message": "Asked for Inception"}


@pytest.mark.parametrize(("kind", "noun"), [("movie", "film"), ("tv", "show")])
def test_a_suggestion_with_no_tmdb_id_says_so_as_a_sentence(kind: str, noun: str) -> None:
    from types import SimpleNamespace

    from mediaman.web.routes.recommended import api

    resp = api._download(
        MagicMock(),
        MagicMock(),
        "admin",
        SimpleNamespace(tmdb_id=None, title="X", media_type=kind),
        lambda: None,
        api.SeasonPicks(),
    )
    assert json.loads(resp.body)["error"] == f"There’s no TMDB id for this {noun}."
