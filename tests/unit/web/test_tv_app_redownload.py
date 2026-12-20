"""Download again on the TV: a film evicted for room comes back as the person chosen on the TV
asks, by the same rules as on Watch."""

# The fixtures of the TV tests are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.routes.library_api.redownload import _REDOWNLOAD_LIMITER
from tests.unit.web.test_tv import clock, lookups, person, plex  # noqa: F401
from tests.unit.web.test_tv_app_routes import app, fresh_requests, library  # noqa: F401
from tests.unit.web.test_tv_device_app import amy, bob, home, tv  # noqa: F401
from tests.unit.web.test_tv_device_app import app as device_app  # noqa: F401

_LANTERN = {"title": "Lantern", "tmdb_id": 77}


@pytest.fixture(autouse=True)
def _fresh_limits():
    _REDOWNLOAD_LIMITER.reset()


def _evict(conn, key: str = "201", tmdb_id: int = 77) -> None:
    audit_id = log_audit(conn, key, "evicted", "for:Quiet Engines", space_bytes=8 << 30)
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie",
        tmdb_id=tmdb_id,
        tvdb_id=None,
        season_number=None,
        title="Lantern",
    )
    conn.commit()


@pytest.fixture
def radarr():
    fake = MagicMock()
    fake.get_movie_by_tmdb.return_value = None
    with patch("mediaman.domain.media_actions.requests.build_radarr_from_db", return_value=fake):
        yield fake


def test_a_viewer_brings_back_an_evicted_film_and_it_is_logged(tv, home, conn, radarr):
    _evict(conn)

    resp = tv.post("app/redownload", _LANTERN)

    assert (resp.status_code, resp.json()["ok"]) == (200, True)
    assert radarr.add_movie.called
    (detail,) = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'sec:tv.app.redownload' AND actor = 'amy'"
    ).fetchone()
    assert "Lantern" in detail


@pytest.mark.parametrize("held", ["deleted", "unknown"])
def test_a_viewer_cannot_bring_back_a_film_that_was_not_evicted(tv, home, conn, radarr, held):
    if held == "deleted":
        audit_id = log_audit(conn, "201", "deleted", "by admin")
        record_deleted_media(
            conn,
            audit_id,
            media_type="movie",
            tmdb_id=77,
            tvdb_id=None,
            season_number=None,
            title="Lantern",
        )
        conn.commit()

    resp = tv.post("app/redownload", _LANTERN)

    assert (resp.status_code, resp.json()["error"]) == (403, "admins_only")
    assert not radarr.add_movie.called


def test_download_again_needs_the_tvs_own_token(tv, home, conn, radarr):
    _evict(conn)

    resp = tv.post("app/redownload", _LANTERN, token="x" * 43)

    assert (resp.status_code, resp.json()["error"]) == (404, "not_found")
    assert not radarr.add_movie.called
