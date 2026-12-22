"""Asking for a title from search notes it as the asker's own download; a refused ask does not."""

# ruff: noqa: F811

from __future__ import annotations

from unittest.mock import patch

import pytest

from mediaman.domain.engine.api import TitleKey
from tests.helpers.factories import insert_suggestion
from tests.unit.web.test_recommended_api import _make_rec_app
from tests.unit.web.test_search_download_rate_limit import (  # noqa: F401
    _setup_limiters,
    _valid_body,
    app,
    authed_client,
    engine,
)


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


def test_a_film_asked_for_from_search_is_the_asker_s(authed_client, app, engine):
    assert authed_client.post("/api/search/download", json=_valid_body(tmdb_id=7)).is_success
    assert _asked(app) == [("admin", "movie", 7)]


def test_a_refused_ask_is_nobody_s_request(authed_client, app, engine):
    reply = authed_client.post("/api/search/download", json=_valid_body(tmdb_id=12345))
    assert reply.status_code == 404
    assert _asked(app) == []


def test_a_recommendation_asked_for_is_the_asker_s_and_one_refused_is_not(conn, engine):
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('admin', 'h', '2026')"
    )
    engine.know_movie(27205, "Inception", year=2010)
    asked = insert_suggestion(conn, title="Inception", tmdb_id=27205, media_type="movie")
    unknown = insert_suggestion(conn, title="Nowhere", tmdb_id=99, media_type="tv")
    client = _make_rec_app(conn)
    assert client.post(f"/api/recommended/{asked}/download").json()["ok"] is True
    # A show the engine cannot look up: refused, though answered 200.
    assert client.post(f"/api/recommended/{unknown}/download").json()["ok"] is False
    rows = conn.execute("SELECT media_type, tmdb_id FROM user_download_requests").fetchall()
    assert [tuple(r) for r in rows] == [("movie", 27205)]


def test_asking_again_from_recommended_after_cancelling_lists_it_and_owes_the_mail(conn, engine):
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('admin', 'h', '2026')"
    )
    conn.execute(
        "INSERT INTO cancelled_requests (user_id, media_type, tmdb_id, cancelled_at)"
        " SELECT id, 'movie', 27205, '2026-01-01T00:00:00+00:00' FROM admin_users"
    )
    conn.commit()
    engine.know_movie(27205, "Inception", year=2010)
    engine.add_title(TitleKey("movie", 27205))  # another still waits for it
    suggestion = insert_suggestion(conn, title="Inception", tmdb_id=27205, media_type="movie")

    reply = _make_rec_app(conn).post(f"/api/recommended/{suggestion}/download")

    assert reply.status_code == 409
    listed = conn.execute("SELECT media_type, tmdb_id FROM user_download_requests").fetchall()
    assert [tuple(r) for r in listed] == [("movie", 27205)]
    owed = conn.execute("SELECT username, tmdb_id, notified FROM download_notifications")
    assert [tuple(r) for r in owed] == [("admin", 27205, 0)]


def test_pressing_download_on_a_title_already_on_its_way_makes_it_the_asker_s_too(
    authed_client, app, engine
):
    engine.add_title(TitleKey("movie", 7))
    reply = authed_client.post("/api/search/download", json=_valid_body(tmdb_id=7))
    assert reply.status_code == 409
    assert _asked(app) == [("admin", "movie", 7)]


def test_an_id_too_big_to_store_is_refused_before_the_engine_is_asked(authed_client, app, engine):
    with patch.object(engine, "add_title") as add:
        resp = authed_client.post("/api/search/download", json=_valid_body(tmdb_id=2**63))
    assert resp.status_code == 422
    add.assert_not_called()
