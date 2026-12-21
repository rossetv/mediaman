"""Anyone signed in brings back a film evicted for room; what an admin deleted stays theirs."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.routes.library_api import router as library_api_router
from mediaman.web.routes.library_api.redownload import _REDOWNLOAD_LIMITER


@pytest.fixture(autouse=True)
def _reset():
    _REDOWNLOAD_LIMITER.reset()


def _removed(conn, action: str, *, tmdb_id: int | None = 42, season: int | None = None) -> None:
    audit_id = log_audit(conn, "10", action, "for:Quiet Engines")
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie" if season is None else "tv_season",
        tmdb_id=tmdb_id,
        tvdb_id=None if season is None else 7,
        season_number=season,
        title="The Lantern Keepers",
    )
    conn.commit()


def _post(app_factory, viewer_client, conn, body: dict) -> tuple[int, dict, MagicMock]:
    radarr, sonarr = MagicMock(), MagicMock()
    radarr.get_movie_by_tmdb.return_value = {"id": 5, "monitored": False}
    client = viewer_client(app_factory(library_api_router, conn=conn), conn)
    with (
        patch("mediaman.domain.media_actions.requests.build_radarr_from_db", return_value=radarr),
        patch("mediaman.domain.media_actions.requests.build_sonarr_from_db", return_value=sonarr),
    ):
        reply = client.post("/api/media/redownload", json=body)
    return reply.status_code, reply.json(), radarr


def test_a_viewer_brings_back_an_evicted_film_with_one_press(app_factory, viewer_client, conn):
    _removed(conn, "evicted")

    status, body, radarr = _post(
        app_factory, viewer_client, conn, {"title": "The Lantern Keepers", "tmdb_id": 42}
    )

    assert (status, body["ok"]) == (200, True)
    radarr.remonitor_movie.assert_called_once_with(5)


def test_a_viewer_may_not_bring_back_a_film_an_admin_deleted(app_factory, viewer_client, conn):
    _removed(conn, "deleted")

    status, body, radarr = _post(
        app_factory, viewer_client, conn, {"title": "The Lantern Keepers", "tmdb_id": 42}
    )

    assert status == 403
    assert "admin" in body["message"]
    radarr.remonitor_movie.assert_not_called()


def test_a_viewer_may_not_bring_back_a_season_this_way(app_factory, viewer_client, conn):
    _removed(conn, "evicted", tmdb_id=None, season=2)

    status, _body, _radarr = _post(
        app_factory,
        viewer_client,
        conn,
        {"title": "The Long Coast", "tvdb_id": 7, "season_number": 2},
    )

    assert status == 403
