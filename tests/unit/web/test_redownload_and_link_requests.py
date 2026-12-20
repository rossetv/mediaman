"""A re-download and an emailed download link are the asker's own downloads too."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.platform.crypto import generate_download_token
from mediaman.web.routes.download import reset_used_tokens
from mediaman.web.routes.download.submit import _DOWNLOAD_LIMITER_POST
from mediaman.web.routes.download.submit import router as submit_router
from mediaman.web.routes.library_api import router as library_api_router
from mediaman.web.routes.library_api.redownload import _REDOWNLOAD_LIMITER


@pytest.fixture(autouse=True)
def _reset():
    _REDOWNLOAD_LIMITER.reset()
    _DOWNLOAD_LIMITER_POST.reset()
    reset_used_tokens()


def _rows(conn) -> list[tuple[str, str, int]]:
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT u.username, r.media_type, r.tmdb_id FROM user_download_requests r"
            " JOIN admin_users u ON u.id = r.user_id"
        )
    ]


def test_a_film_downloaded_again_is_the_asker_s(app_factory, authed_client, conn):
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = None
    client = authed_client(app_factory(library_api_router, conn=conn), conn)
    with patch("mediaman.domain.media_actions.requests.build_radarr_from_db", return_value=radarr):
        reply = client.post("/api/media/redownload", json={"title": "Dune", "tmdb_id": 42})
    assert reply.json()["ok"] is True
    assert _rows(conn) == [("admin", "movie", 42)]


def test_a_season_downloaded_again_is_the_asker_s_by_its_show(
    app_factory,
    authed_client,
    conn,
):
    sonarr = MagicMock()
    sonarr.get_series_by_tvdb.return_value = {
        "id": 3,
        "tmdbId": 77,
        "seasons": [{"seasonNumber": 1, "statistics": {"episodeFileCount": 0}}],
    }
    client = authed_client(app_factory(library_api_router, conn=conn), conn)
    with patch("mediaman.domain.media_actions.requests.build_sonarr_from_db", return_value=sonarr):
        reply = client.post(
            "/api/media/redownload",
            json={"title": "Severance", "tvdb_id": 999, "season_number": 1},
        )
    assert reply.json()["ok"] is True
    assert _rows(conn) == [("admin", "tv", 77)]


def _emailed(secret_key: str, email: str) -> str:
    return generate_download_token(
        email=email,
        action="download",
        title="Dune",
        media_type="movie",
        tmdb_id=42,
        recommendation_id=None,
        secret_key=secret_key,
    )


def test_an_emailed_link_opened_by_nobody_signed_in_is_its_recipient_s(
    app_factory, conn, secret_key
):
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, email, created_at)"
        " VALUES ('vera', 'h', 'vera@example.com', '2026')"
    )
    conn.commit()
    client = TestClient(app_factory(submit_router, conn=conn))
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = None
    with patch("mediaman.web.routes.download.submit.build_radarr_from_db", return_value=radarr):
        assert client.post(f"/download/{_emailed(secret_key, 'vera@example.com')}").is_success
        assert client.post(f"/download/{_emailed(secret_key, 'ghost@example.com')}").is_success
    assert _rows(conn) == [("vera", "movie", 42)]


def test_an_emailed_link_opened_signed_in_is_the_signed_in_person_s(
    app_factory,
    authed_client,
    conn,
    secret_key,
):
    client = authed_client(app_factory(submit_router, conn=conn), conn)
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = None
    with patch("mediaman.web.routes.download.submit.build_radarr_from_db", return_value=radarr):
        assert client.post(f"/download/{_emailed(secret_key, 'vera@example.com')}").is_success
    assert _rows(conn) == [("admin", "movie", 42)]


def test_an_emailed_link_for_a_title_added_already_is_the_asker_s_too(
    app_factory, authed_client, conn, secret_key
):
    client = authed_client(app_factory(submit_router, conn=conn), conn)
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = {"id": 3, "monitored": True, "hasFile": False}
    with patch("mediaman.web.routes.download.submit.build_radarr_from_db", return_value=radarr):
        reply = client.post(f"/download/{_emailed(secret_key, 'vera@example.com')}")
    assert reply.status_code == 409
    assert _rows(conn) == [("admin", "movie", 42)]


def test_an_emailed_link_still_asks_when_its_asker_cannot_be_noted(
    app_factory, authed_client, conn, secret_key
):
    conn.execute("DROP TABLE user_download_requests")
    client = authed_client(app_factory(submit_router, conn=conn), conn)
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = None
    with patch("mediaman.web.routes.download.submit.build_radarr_from_db", return_value=radarr):
        assert client.post(f"/download/{_emailed(secret_key, 'vera@example.com')}").is_success
    radarr.add_movie.assert_called_once()
