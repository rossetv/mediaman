"""Asking for a title from search notes it as the asker's own download; a refused ask does not."""

# ruff: noqa: F811

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain.acquisition import ArrError
from tests.helpers.factories import insert_suggestion
from tests.unit.web.test_recommended_api import _make_rec_app
from tests.unit.web.test_search_download_rate_limit import (  # noqa: F401
    _setup_limiters,
    _valid_body,
    app,
    authed_client,
)

_MODULE = "mediaman.domain.media_actions.requests"


@pytest.fixture(autouse=True)
def _reset():
    _setup_limiters()


def _asked(app) -> list[tuple[str, str, int]]:
    return [
        tuple(r)
        for r in app.state.db.execute(
            "SELECT u.username, r.media_type, r.tmdb_id FROM user_download_requests r"
            " JOIN admin_users u ON u.id = r.user_id"
        )
    ]


def test_a_film_asked_for_from_search_is_the_asker_s(authed_client, app):
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = None
    with patch(f"{_MODULE}.build_radarr_from_db", return_value=radarr):
        assert authed_client.post("/api/search/download", json=_valid_body(tmdb_id=7)).is_success
    assert _asked(app) == [("admin", "movie", 7)]


def test_a_refused_ask_is_nobody_s_request(authed_client, app):
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = None
    radarr.add_movie.side_effect = ArrError("boom")
    with patch(f"{_MODULE}.build_radarr_from_db", return_value=radarr):
        assert (
            authed_client.post("/api/search/download", json=_valid_body(tmdb_id=7)).status_code
            == 502
        )
    assert _asked(app) == []


def test_a_recommendation_asked_for_is_the_asker_s_and_one_refused_is_not(conn):
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('admin', 'h', '2026')"
    )
    asked = insert_suggestion(conn, title="Inception", tmdb_id=27205, media_type="movie")
    unknown = insert_suggestion(conn, title="Nowhere", tmdb_id=99, media_type="tv")
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = None
    client = _make_rec_app(conn)
    with patch("mediaman.domain.media_actions.requests.build_radarr_from_db", return_value=radarr):
        assert client.post(f"/api/recommended/{asked}/download").json()["ok"] is True
    # Sonarr is not set up: refused, though answered 200
    with patch("mediaman.domain.media_actions.requests.build_sonarr_from_db", return_value=None):
        assert client.post(f"/api/recommended/{unknown}/download").json()["ok"] is False
    rows = conn.execute("SELECT media_type, tmdb_id FROM user_download_requests").fetchall()
    assert [tuple(r) for r in rows] == [("movie", 27205)]


def test_pressing_download_on_a_title_already_on_its_way_makes_it_the_asker_s_too(
    authed_client, app
):
    radarr = MagicMock()
    radarr.get_movie_by_tmdb.return_value = {"id": 3, "monitored": True, "hasFile": False}
    with patch(f"{_MODULE}.build_radarr_from_db", return_value=radarr):
        reply = authed_client.post("/api/search/download", json=_valid_body(tmdb_id=7))
    assert reply.status_code == 409
    assert _asked(app) == [("admin", "movie", 7)]


def test_an_id_too_big_to_store_is_refused_before_radarr_is_asked(authed_client, app):
    with patch(f"{_MODULE}.build_radarr_from_db") as build:
        resp = authed_client.post("/api/search/download", json=_valid_body(tmdb_id=2**63))
    assert resp.status_code == 422
    build.assert_not_called()
