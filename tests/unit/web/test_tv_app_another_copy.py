"""Another copy of a Dolby Vision title, asked for on the TV as the person chosen on it."""

# The fixtures of the TV tests are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import defusedxml.ElementTree as ET
import pytest

from mediaman.services.infra import SafeHTTPError
from mediaman.services.media_meta.plex_watch import PlexWatch
from mediaman.services.rate_limit import RateLimiter
from mediaman.web.auth import tv_viewer
from mediaman.web.routes.search import download
from mediaman.web.routes.watch import another_copy_api
from tests.unit.web.test_tv import clock, lookups, person, plex  # noqa: F401
from tests.unit.web.test_tv_app_routes import app  # noqa: F401
from tests.unit.web.test_tv_device_app import amy, bob, home, tv  # noqa: F401
from tests.unit.web.test_tv_device_app import app as device_app  # noqa: F401
from tests.unit.web.watch.test_watch_another_copy_api import FakeArr, _item


@pytest.fixture
def arr(app, conn, monkeypatch):
    """Radarr, faked, holding the film 401 whose Plex file is Dolby Vision Profile 5."""
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " radarr_id, tmdb_id, added_at, file_path, file_size_bytes)"
        " VALUES ('401', 'Film', 'movie', 1, '401', 55, 603, datetime('now'), '/m', 1)"
    )
    conn.commit()
    fake = FakeArr()
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks=False: _item(key, set()))
    monkeypatch.setattr(
        PlexWatch, "_metadata", lambda self, key, query="": (None, ET.fromstring("<Video/>"))
    )
    monkeypatch.setattr(download, "_DOWNLOAD_ADMIN_LIMITER", RateLimiter(60, 60, key="actor"))
    monkeypatch.setattr(another_copy_api, "_SEARCH_LIMITER", RateLimiter(60, 60, key="actor"))
    monkeypatch.setattr(another_copy_api, "_asked", {})
    for name in ("build_radarr_from_db", "build_sonarr_from_db"):
        monkeypatch.setattr(another_copy_api, name, lambda conn, secret: fake)
    return fake


def _said(conn):
    rows = conn.execute("SELECT action, actor FROM audit_log ORDER BY id").fetchall()
    return [tuple(r) for r in rows]


def test_the_copy_is_swapped_as_the_person_chosen_on_the_tv(tv, home, arr, conn):
    resp = tv.post("app/another-copy/401", {})

    assert resp.status_code == 200, resp.text
    assert arr.done == [("delete", 801), ("grab", "hdr10")]
    said = _said(conn)
    assert ("delete_replaced", "amy") in said and ("downloaded", "amy") in said
    assert ("sec:tv.app.another_copy", "amy") in said


def test_a_service_that_cannot_be_reached_changes_nothing(tv, home, arr, conn):
    def down(**ids):
        raise SafeHTTPError(503, "down", "http://radarr.test/api/v3/release")

    arr.find_releases = down

    resp = tv.post("app/another-copy/401", {})

    assert (resp.status_code, resp.json()["error"]) == (502, "unreachable")
    assert arr.done == []


def test_a_tv_with_nobody_chosen_or_no_pairing_asks_for_nothing(tv, home, arr, conn):
    conn.execute("UPDATE tvs SET viewer_id = NULL")
    conn.commit()
    assert tv.post("app/another-copy/401", {}).status_code == 409
    assert tv.post("app/another-copy/401", {}, token="x" * 43).status_code == 404
    assert arr.done == []


def _logged(conn):
    rows = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'sec:tv.app.another_copy' ORDER BY id"
    ).fetchall()
    return [row["detail"] for row in rows]


def test_every_ask_from_the_tv_is_logged_with_what_came_of_it(tv, home, arr, conn):
    def down(**ids):
        raise SafeHTTPError(503, "down", "http://radarr.test/api/v3/release")

    real = arr.find_releases
    arr.find_releases = down
    tv.post("app/another-copy/401", {})
    arr.find_releases = real
    tv.post("app/another-copy/401", {})

    unreachable, asked = _logged(conn)
    assert '"outcome":"unreachable"' in unreachable and "401" in unreachable
    assert '"outcome":"asked"' in asked


def test_a_tv_that_asks_too_often_is_held_back_before_anything_is_asked(
    tv, home, arr, conn, monkeypatch
):
    monkeypatch.setattr(
        tv_viewer, "REQUESTS", RateLimiter(max_attempts=1, window_seconds=60, key="actor")
    )
    assert tv.post("app/another-copy/401", {}).status_code == 200
    arr.has_file = True

    resp = tv.post("app/another-copy/401", {})

    assert resp.status_code == 429 and resp.headers["Retry-After"]
    assert arr.searched == [{"movieId": 55}]
