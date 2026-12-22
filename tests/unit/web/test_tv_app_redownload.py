"""Download again on the TV: a film evicted for room comes back as the person chosen on the TV
asks, by the same rules as on Watch."""

# The fixtures of the TV tests are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.routes.library_api.redownload import _REDOWNLOAD_LIMITER
from tests.unit.web.test_tv import clock, lookups, person, plex  # noqa: F401
from tests.unit.web.test_tv_app_routes import app, fresh_requests, library  # noqa: F401
from tests.unit.web.test_tv_device_app import amy, bob, home, tv  # noqa: F401
from tests.unit.web.test_tv_device_app import app as device_app  # noqa: F401

_LANTERN = {"title": "Lantern", "tmdb_id": 77}
KEY = TitleKey("movie", 77)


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
def engine(monkeypatch):
    """The download engine on, knowing the film and not tracking it."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    fake = FakeEngine(now=datetime(2026, 3, 10, tzinfo=UTC))
    fake.know_movie(KEY.tmdb_id, "Lantern", year=2020)
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def test_a_viewer_brings_back_an_evicted_film_and_it_is_logged(tv, home, conn, engine):
    _evict(conn)

    resp = tv.post("app/redownload", _LANTERN)

    assert (resp.status_code, resp.json()["ok"]) == (200, True)
    assert KEY in engine.states([KEY])
    (detail,) = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'sec:tv.app.redownload' AND actor = 'amy'"
    ).fetchone()
    assert "Lantern" in detail


@pytest.mark.parametrize("held", ["deleted", "unknown"])
def test_a_viewer_cannot_bring_back_a_film_that_was_not_evicted(tv, home, conn, engine, held):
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
    assert KEY not in engine.states([KEY])


def test_download_again_needs_the_tvs_own_token(tv, home, conn, engine):
    _evict(conn)

    resp = tv.post("app/redownload", _LANTERN, token="x" * 43)

    assert (resp.status_code, resp.json()["error"]) == (404, "not_found")
    assert KEY not in engine.states([KEY])
