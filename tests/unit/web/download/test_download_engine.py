"""The emailed download link, its page's state and the status poll while the engine is on."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from mediaman.domain import arr_or_engine
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey, TitleStatus
from mediaman.domain.engine.fake import FakeEngine
from mediaman.platform.crypto import generate_download_token
from mediaman.web.routes.download import confirm, reset_download_caches, reset_used_tokens
from mediaman.web.routes.download import status as status_routes
from mediaman.web.routes.download.confirm import router as confirm_router
from mediaman.web.routes.download.submit import _DOWNLOAD_LIMITER_POST
from mediaman.web.routes.download.submit import router as submit_router
from tests.unit.web.download.test_status_api import _authed_client

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = NOW.date() - timedelta(days=30)
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)
_ARR = (
    "mediaman.web.routes.download.submit.build_radarr_from_db",
    "mediaman.web.routes.download.submit.build_sonarr_from_db",
    "mediaman.web.routes.download.confirm.build_radarr_from_db",
    "mediaman.web.routes.download.confirm.build_sonarr_from_db",
    "mediaman.web.routes.download.status.build_radarr_from_db",
    "mediaman.web.routes.download.status.build_sonarr_from_db",
)


class _Boom:
    def __getattr__(self, name: str):
        raise AssertionError(f"the engine was asked for {name}")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    reset_used_tokens()
    reset_download_caches()
    _DOWNLOAD_LIMITER_POST.reset()
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    monkeypatch.setattr(arr_or_engine, "_published", [None])
    monkeypatch.setattr(status_routes, "library_title", lambda *a: "movie-1")


@pytest.fixture
def no_arr():
    patches = [patch(target) for target in _ARR]
    mocks = [p.start() for p in patches]
    yield
    for p in patches:
        p.stop()
    for mock in mocks:
        mock.assert_not_called()


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST], 2: [PAST]})
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(arr_or_engine, "_published", [engine])
    return engine


def _film() -> Release:
    return Release(
        key=FILM,
        guid="f1",
        indexer_id=1,
        indexer="Indexer A",
        name="Paper.Lanterns.2024.1080p.WEB-DL-f1",
        quality="WEBDL-1080p",
        size_bytes=4_000,
        age_days=2,
    )


def _token(secret_key: str, media_type: str = "movie", tmdb_id: int = FILM.tmdb_id) -> str:
    return generate_download_token(
        email="viewer@example.com",
        action="download",
        title="Paper Lanterns" if media_type == "movie" else "Salt Road",
        media_type=media_type,
        tmdb_id=tmdb_id,
        recommendation_id=None,
        secret_key=secret_key,
    )


def _post(app_factory, conn, token: str):
    return TestClient(app_factory(submit_router, conn=conn)).post(f"/download/{token}")


def _status(engine: FakeEngine, key: TitleKey) -> TitleStatus | None:
    found = engine.states([key]).get(key)
    return found.status if found else None


# --- the emailed link -----------------------------------------------------------------------


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_off_and_shadow_send_the_link_to_radarr(app_factory, conn, secret_key, monkeypatch, mode):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    with patch("mediaman.web.routes.download.submit.build_radarr_from_db") as build:
        build.return_value.get_movie_by_tmdb.return_value = None
        resp = _post(app_factory, conn, _token(secret_key))
    assert resp.status_code == 200
    build.return_value.add_movie.assert_called_once()


def test_while_the_engine_starts_the_link_says_so_and_stays_usable(
    app_factory, conn, secret_key, monkeypatch, no_arr
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    token = _token(secret_key)
    resp = _post(app_factory, conn, token)
    assert resp.status_code == 503
    assert resp.json()["error"] == arr_or_engine.STARTING
    monkeypatch.setattr(arr_or_engine, "_published", [FakeEngine(now=NOW)])
    assert _post(app_factory, conn, token).status_code != 409


def test_the_link_asks_the_engine_for_the_film_and_notes_the_mail(
    app_factory, conn, secret_key, fake, no_arr
):
    resp = _post(app_factory, conn, _token(secret_key))
    assert resp.status_code == 200
    assert resp.json()["poll_token"]
    assert _status(fake, FILM) is TitleStatus.QUEUED
    row = conn.execute("SELECT service, tmdb_id FROM download_notifications").fetchone()
    assert tuple(row) == ("radarr", FILM.tmdb_id)


def test_the_link_for_a_film_on_its_way_says_so_and_mails_when_it_lands(
    app_factory, conn, secret_key, fake
):
    fake.add_title(FILM)
    resp = _post(app_factory, conn, _token(secret_key))
    assert resp.status_code == 409
    assert (resp.json()["download_state"], resp.json()["notify_by_email"]) == ("queued", True)


def test_the_link_for_an_evicted_film_wants_it_again(app_factory, conn, secret_key, fake):
    fake.add_title(FILM)
    fake.forget_files(FILM)
    assert _post(app_factory, conn, _token(secret_key)).status_code == 200
    assert _status(fake, FILM) is TitleStatus.QUEUED


def test_the_link_for_a_show_adds_it_with_its_tvdb_id(app_factory, conn, secret_key, fake):
    assert _post(app_factory, conn, _token(secret_key, "tv", SHOW.tmdb_id)).status_code == 200
    row = conn.execute("SELECT service, tvdb_id FROM download_notifications").fetchone()
    assert tuple(row) == ("sonarr", 9701)


def test_the_link_for_a_title_the_engine_cannot_look_up_is_released(
    app_factory, conn, secret_key, fake
):
    token = _token(secret_key, tmdb_id=999)
    assert _post(app_factory, conn, token).status_code == 404
    assert _post(app_factory, conn, token).status_code == 404


# --- the page's state -----------------------------------------------------------------------


def test_the_page_reads_a_film_on_its_way_from_the_engine(conn, secret_key, fake, no_arr):
    fake.add_title(FILM)
    state, held = confirm.read_download_state(
        conn, secret_key, "movie", tmdb_id=FILM.tmdb_id, season_number=None, tvdb_id=None
    )
    assert state == "queued"
    assert held is not None and held.get("title") == "Paper Lanterns"


def test_the_page_of_a_link_for_a_film_on_its_way_says_so(
    app_factory, conn, secret_key, templates_stub, fake, no_arr
):
    fake.add_title(FILM)
    app = app_factory(confirm_router, conn=conn, state_extras={"templates": templates_stub})
    ctx = TestClient(app).get(f"/download/{_token(secret_key)}").json()
    assert ctx["item"]["download_state"] == "queued"


def test_the_page_reads_a_show_with_nothing_wanted_as_tracked(conn, secret_key, fake):
    fake.add_title(SHOW, frozenset({1}))
    fake.set_wanted(SHOW, False)
    state, _held = confirm.read_download_state(
        conn, secret_key, "tv", tmdb_id=SHOW.tmdb_id, season_number=None, tvdb_id=None
    )
    assert state == "tracked"


def test_the_page_reads_a_season_by_its_tvdb_id(conn, secret_key, fake):
    fake.add_title(SHOW, frozenset({2}))
    state, _held = confirm.read_download_state(
        conn, secret_key, "tv", tmdb_id=4242, season_number=2, tvdb_id=9701
    )
    assert state == "queued"


# --- the status poll ------------------------------------------------------------------------


def test_the_poll_shows_the_engine_download_with_its_progress(db_path, secret_key, fake, no_arr):
    client = _authed_client(db_path, secret_key)
    fake.add_title(FILM)
    fake.offer(_film())
    fake.progress(fake.grab(_film()), 1_000, bytes_per_second=100)
    data = client.get(f"/api/download/status?service=radarr&tmdb_id={FILM.tmdb_id}").json()
    assert (data["state"], data["progress"], data["title"]) == ("downloading", 75, "Paper Lanterns")


def test_the_poll_shows_a_season_the_engine_holds_as_ready(db_path, secret_key, fake):
    client = _authed_client(db_path, secret_key)
    fake.add_title(SHOW, frozenset({1}))
    release = Release(
        key=SHOW,
        guid="s1",
        indexer_id=1,
        indexer="Indexer A",
        name="Salt.Road.S01E01.1080p.WEB-DL-s1",
        quality="WEBDL-1080p",
        size_bytes=1_000,
        age_days=2,
        episodes=(EpisodeRef(1, 1),),
    )
    fake.offer(release)
    fake.finish(fake.grab(release))
    data = client.get(f"/api/download/status?service=sonarr&tmdb_id={SHOW.tmdb_id}").json()
    assert data["state"] == "ready"


def test_the_poll_while_the_engine_starts_is_unknown(db_path, secret_key, monkeypatch, no_arr):
    client = _authed_client(db_path, secret_key)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    data = client.get(f"/api/download/status?service=radarr&tmdb_id={FILM.tmdb_id}").json()
    assert data["state"] == "unknown"
