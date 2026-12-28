"""Who may ask for titles: with it switched off, every way of asking answers the same sentence
and adds and records nothing."""

# The fixtures of the TV and languages tests are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads.notifications import record_download_notification
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey, TitleStatus
from mediaman.domain.library.catalog import clear_library_index
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions import taken_back
from mediaman.platform.crypto import generate_download_token
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.download import submit
from mediaman.web.routes.library_api import redownload
from mediaman.web.routes.recommended import api as recommended
from mediaman.web.routes.search import download as search_download
from mediaman.web.routes.watch import manage_api
from tests.helpers.factories import insert_admin_user, insert_suggestion, insert_user_pick
from tests.helpers.fake_engine import FakeEngine
from tests.unit.web.test_tv import clock, lookups, person, plex  # noqa: F401
from tests.unit.web.test_tv_app_routes import app, fresh_requests, library  # noqa: F401
from tests.unit.web.test_tv_device_app import amy, bob, home, tv  # noqa: F401
from tests.unit.web.test_tv_device_app import app as device_app  # noqa: F401
from tests.unit.web.watch.test_watch_languages_api import (  # noqa: F401
    _ask_episode,
    _going,
    engine,
    manager,
)
from tests.unit.web.watch.test_watch_languages_api import app as languages_app  # noqa: F401

SAID = "Asking for titles is switched off for you."
FILM = TitleKey("movie", 77)


@pytest.fixture(autouse=True)
def _nothing_stopped():
    # A switch off made by one test would be another's to undo.
    taken_back._notes.clear()


def _switch_off(conn, username: str) -> None:
    conn.execute("UPDATE admin_users SET may_ask = 0 WHERE username = ?", (username,))
    conn.commit()


def _film_engine(monkeypatch) -> FakeEngine:
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    fake = FakeEngine(now=datetime(2026, 3, 10, tzinfo=UTC))
    fake.know_movie(FILM.tmdb_id, "Monsoon Hotel", year=2020)
    fake.know_show(601, "Salt Road", tvdb_id=9701, seasons={1: [date(2025, 1, 1)]})
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _wanted(fake: FakeEngine, key: TitleKey = FILM) -> bool:
    state = fake.states([key]).get(key)
    return state is not None and state.status is not TitleStatus.NOT_WANTED


def _recorded(conn) -> list[int]:
    return [
        conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("download_notifications", "user_download_requests", "audit_log")
    ]


@pytest.fixture
def web(app_factory, conn, monkeypatch, secret_key):
    """amy, an admin, signed in to every way of asking on the web."""
    fake = _film_engine(monkeypatch)
    for limiter in (
        media_requests.DOWNLOAD_ADMIN_LIMITER,
        media_requests.DOWNLOAD_IP_LIMITER,
        media_requests.REDOWNLOAD_LIMITER,
        recommended._DOWNLOAD_ACTION_LIMITER,
        submit._DOWNLOAD_LIMITER_POST,
    ):
        limiter.reset()
    media_requests._reset_download_dedup_for_tests()
    clear_library_index()
    forget_built()
    insert_admin_user(conn, username="amy")
    conn.execute("UPDATE admin_users SET email = 'amy@example.com'")
    conn.commit()
    routers = (search_download, recommended, redownload, manage_api, submit)
    client = TestClient(app_factory(*(r.router for r in routers), conn=conn))
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "amy"))
    yield client, fake
    clear_library_index()
    forget_built()


def _search(client, conn, fake, secret_key):
    body = {"media_type": "movie", "tmdb_id": 77, "title": "Monsoon Hotel"}
    return lambda: client.post("/api/search/download", json=body)


def _recommendation(client, conn, fake, secret_key):
    row = insert_suggestion(conn, title="Monsoon Hotel", tmdb_id=77)
    return lambda: client.post(f"/api/recommended/{row}/download")


def _pick(client, conn, fake, secret_key):
    row = insert_user_pick(conn, "amy", title="Monsoon Hotel", tmdb_id=77)
    return lambda: client.post(f"/api/watch/picks/{row}/download")


def _redownload(client, conn, fake, secret_key):
    audit_id = log_audit(conn, "201", "deleted", "by admin")
    record_deleted_media(
        conn, audit_id, media_type="movie", tmdb_id=77, tvdb_id=None, season_number=None,
        title="Monsoon Hotel",
    )  # fmt: skip
    conn.commit()
    body = {"title": "Monsoon Hotel", "tmdb_id": 77}
    return lambda: client.post("/api/media/redownload", json=body)


def _emailed_link(client, conn, fake, secret_key):
    token = generate_download_token(
        email="amy@example.com", action="download", title="Monsoon Hotel", media_type="movie",
        tmdb_id=77, recommendation_id=None, secret_key=secret_key,
    )  # fmt: skip
    # Signed out, as from a mail program.
    client.cookies.clear()
    return lambda: client.post(f"/download/{token}")


def _wanted_press(client, conn, fake, secret_key):
    fake.add_title(FILM)
    fake.set_wanted(FILM, False)
    return lambda: client.post("/api/watch/manage/tmdb-movie-77/wanted", json={"wanted": True})


_WAYS = [_search, _recommendation, _pick, _redownload, _emailed_link, _wanted_press]


@pytest.mark.parametrize("way", _WAYS, ids=lambda way: way.__name__.strip("_"))
def test_switched_off_the_way_is_refused_and_adds_and_records_nothing(web, conn, secret_key, way):
    client, fake = web
    ask = way(client, conn, fake, secret_key)
    _switch_off(conn, "amy")
    before = _recorded(conn)

    answer = ask()

    assert answer.status_code == 403, answer.text
    assert (answer.json()["message"], answer.json()["reason"]) == (SAID, "asking_off")
    assert not _wanted(fake)
    assert _recorded(conn) == before


@pytest.mark.parametrize("way", _WAYS, ids=lambda way: way.__name__.strip("_"))
def test_switched_on_the_way_works(web, conn, secret_key, way):
    client, fake = web

    answer = way(client, conn, fake, secret_key)()

    assert answer.status_code == 200, answer.text
    assert _wanted(fake)


def test_switched_off_wanted_can_still_be_switched_off(web, conn):
    client, fake = web
    fake.add_title(FILM)
    _switch_off(conn, "amy")

    answer = client.post("/api/watch/manage/tmdb-movie-77/wanted", json={"wanted": False})

    assert answer.status_code == 200, answer.text
    assert not _wanted(fake)


def test_an_ask_made_before_and_cut_short_is_still_carried_out(web, conn):
    _client, fake = web
    with conn:
        record_download_notification(
            conn, email="amy@example.com", title="Monsoon Hotel", media_type="movie", tmdb_id=77,
            service="radarr", username="amy",
        )  # fmt: skip
        media_requests.mark_unread_ask(conn, "movie", 77, "amy@example.com", "amy", "null")
    _switch_off(conn, "amy")

    media_requests.finish_unread_asks(conn, fake)

    assert _wanted(fake)


@pytest.fixture
def speaker(languages_app, conn, authed_client):
    """alice, at the languages of a title."""
    return authed_client(languages_app, conn, username="alice")


def test_a_copy_in_another_language_of_a_title_that_is_there_is_still_taken(speaker, engine, conn):
    _switch_off(conn, "alice")

    _ask_episode(speaker)

    assert _going(engine)


@pytest.mark.parametrize("allowed", [False, True])
@pytest.mark.parametrize("path", ["app/request", "app/redownload"])
def test_the_tv_asks_only_for_who_may(tv, home, conn, monkeypatch, path, allowed):
    fake = _film_engine(monkeypatch)
    media_requests.REDOWNLOAD_LIMITER.reset()
    audit_id = log_audit(conn, "201", "evicted", "for:Quiet Engines")
    record_deleted_media(
        conn, audit_id, media_type="movie", tmdb_id=77, tvdb_id=None, season_number=None,
        title="Monsoon Hotel",
    )  # fmt: skip
    conn.commit()
    if not allowed:
        _switch_off(conn, "amy")
    body = {"tmdb_id": 77, "title": "Monsoon Hotel"}
    if path == "app/request":
        body["media_type"] = "movie"

    answer = tv.post(path, body)

    assert _wanted(fake) is allowed, answer.text
    if allowed:
        assert answer.status_code == 200, answer.text
    else:
        assert (answer.status_code, answer.json()["message"]) == (403, SAID)
