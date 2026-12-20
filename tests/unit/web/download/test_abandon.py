"""Tests for POST /api/downloads/{dl_id}/abandon.

Covers mediaman.web.routes.downloads:
- movie happy path → abandon_movie called, 200
- series happy path with seasons → abandon_seasons called, 200
- upcoming series → abandon_series called (no seasons body), 200
- unknown dl_id → 404
- empty seasons list on series → 400
- unauthenticated request → 401/403
- _lookup_dl_item uses the 'id' field from build_item (integration)
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from mediaman.config import Config
from mediaman.domain.acquisition.fetcher import FetchResult
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import init_db, set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.downloads import router as downloads_router

DAY = 24 * 3600.0


def _make_downloads_app(conn, secret_key: str) -> FastAPI:
    app = FastAPI()
    app.include_router(downloads_router)
    app.state.config = Config(secret_key=secret_key)
    app.state.db = conn
    set_connection(conn)
    return app


class TestAbandonEndpoint:
    """POST /api/downloads/{dl_id}/abandon"""

    def _make_client(self, db_path, secret_key):
        conn = init_db(str(db_path))
        app = _make_downloads_app(conn, secret_key)
        create_user(conn, "admin", "password1234", enforce_policy=False)
        token = create_session(conn, "admin")
        client = TestClient(app)
        client.cookies.set(HOST_SESSION_COOKIE, token)
        return client

    def test_an_abandon_drops_the_held_queue_exactly_once(self, db_path, secret_key, monkeypatch):
        from mediaman.domain.downloads.abandon import AbandonResult
        from mediaman.domain.media_actions import jobs

        monkeypatch.setattr(
            "mediaman.domain.media_actions.jobs.abandon_movie",
            lambda conn, sk, *, arr_id, dl_id: AbandonResult(
                kind="movie", succeeded=[0], dl_id=dl_id
            ),
        )
        monkeypatch.setattr(
            "mediaman.web.routes.downloads._lookup_dl_item",
            lambda c, sk, dl_id, arr_id=None: {
                "kind": "movie",
                "arr_id": 42,
                "state": "searching",
                "abandon_visible": True,
            },
        )
        client = self._make_client(db_path, secret_key)
        before = jobs.built_generation()

        assert client.post("/api/downloads/radarr%3ATenet/abandon", json={}).status_code == 200

        assert jobs.built_generation() == before + 1

    def test_movie_happy_path(self, db_path, secret_key, monkeypatch):
        """POST with no seasons on a movie item → 200, abandon_movie called once."""
        called = {}

        def fake_abandon_movie(conn, sk, *, arr_id, dl_id):
            called["arr_id"] = arr_id
            called["dl_id"] = dl_id
            from mediaman.domain.downloads.abandon import AbandonResult

            return AbandonResult(kind="movie", succeeded=[0], dl_id=dl_id)

        monkeypatch.setattr("mediaman.domain.media_actions.jobs.abandon_movie", fake_abandon_movie)
        monkeypatch.setattr(
            "mediaman.web.routes.downloads.build_downloads_response",
            lambda c, sk: {"queue": [], "hero": None, "upcoming": [], "recent": []},
        )
        monkeypatch.setattr(
            "mediaman.web.routes.downloads._lookup_dl_item",
            lambda c, sk, dl_id, arr_id=None: {
                "kind": "movie",
                "arr_id": 42,
                "dl_id": dl_id,
                "state": "searching",
                "abandon_visible": True,
            },
        )

        client = self._make_client(db_path, secret_key)
        resp = client.post(
            "/api/downloads/radarr%3ATenet/abandon",
            json={},
        )
        assert resp.status_code == 200
        assert called == {"arr_id": 42, "dl_id": "radarr:Tenet"}
        body = resp.json()
        assert body["ok"] is True
        assert body["abandoned"]["kind"] == "movie"

    def test_a_failed_abandon_still_drops_the_emailed_pages_arr_lists(
        self, db_path, secret_key, monkeypatch
    ):
        from mediaman.domain.downloads.abandon import AbandonResult
        from mediaman.web.routes.download import confirm

        monkeypatch.setitem(confirm._RADARR_CACHE, "held", (0.0, MagicMock()))
        monkeypatch.setattr(
            "mediaman.domain.media_actions.jobs.abandon_movie",
            lambda conn, sk, *, arr_id, dl_id: AbandonResult(
                kind="movie", failed=[arr_id], dl_id=dl_id
            ),
        )
        monkeypatch.setattr(
            "mediaman.web.routes.downloads.build_downloads_response",
            lambda c, sk: {"queue": [], "hero": None, "upcoming": [], "recent": []},
        )
        monkeypatch.setattr(
            "mediaman.web.routes.downloads._lookup_dl_item",
            lambda c, sk, dl_id, arr_id=None: {
                "kind": "movie",
                "arr_id": 42,
                "dl_id": dl_id,
                "state": "searching",
                "abandon_visible": True,
            },
        )

        resp = self._make_client(db_path, secret_key).post(
            "/api/downloads/radarr%3ATenet/abandon", json={}
        )

        assert resp.status_code == 502
        assert confirm._RADARR_CACHE == {}

    def test_series_happy_path(self, db_path, secret_key, monkeypatch):
        """POST with seasons on a series item → 200, abandon_seasons called with correct numbers."""
        called = {}

        def fake_abandon_seasons(conn, sk, *, series_id, season_numbers, dl_id):
            called["series_id"] = series_id
            called["season_numbers"] = season_numbers
            called["dl_id"] = dl_id
            from mediaman.domain.downloads.abandon import AbandonResult

            return AbandonResult(kind="series", succeeded=season_numbers, dl_id=dl_id)

        monkeypatch.setattr(
            "mediaman.domain.media_actions.jobs.abandon_seasons", fake_abandon_seasons
        )
        monkeypatch.setattr(
            "mediaman.web.routes.downloads.build_downloads_response",
            lambda c, sk: {"queue": [], "hero": None, "upcoming": [], "recent": []},
        )
        monkeypatch.setattr(
            "mediaman.web.routes.downloads._lookup_dl_item",
            lambda c, sk, dl_id, arr_id=None: {
                "kind": "series",
                "arr_id": 7,
                "dl_id": dl_id,
                "state": "searching",
                "abandon_visible": True,
            },
        )

        client = self._make_client(db_path, secret_key)
        resp = client.post(
            "/api/downloads/sonarr%3ASeverance/abandon",
            json={"seasons": [21, 22]},
        )
        assert resp.status_code == 200
        assert called["series_id"] == 7
        assert called["season_numbers"] == [21, 22]
        body = resp.json()
        assert body["ok"] is True
        assert body["abandoned"]["kind"] == "series"

    def test_upcoming_series_dispatches_to_abandon_series(self, db_path, secret_key, monkeypatch):
        """Upcoming series in the "Coming soon" list → abandon_series, no seasons body needed."""
        called = {}

        def fake_abandon_series(conn, sk, *, series_id, dl_id):
            called["series_id"] = series_id
            called["dl_id"] = dl_id
            from mediaman.domain.downloads.abandon import AbandonResult

            return AbandonResult(kind="series", succeeded=[1, 2], dl_id=dl_id)

        monkeypatch.setattr(
            "mediaman.domain.media_actions.jobs.abandon_series", fake_abandon_series
        )
        monkeypatch.setattr(
            "mediaman.web.routes.downloads.build_downloads_response",
            lambda c, sk: {"queue": [], "hero": None, "upcoming": [], "recent": []},
        )
        monkeypatch.setattr(
            "mediaman.web.routes.downloads._lookup_dl_item",
            lambda c, sk, dl_id, arr_id=None: {
                "kind": "series",
                "arr_id": 7,
                "state": "upcoming",
                "dl_id": dl_id,
            },
        )

        client = self._make_client(db_path, secret_key)
        resp = client.post(
            "/api/downloads/sonarr%3AFutureShow/abandon",
            json={},  # no seasons body
        )
        assert resp.status_code == 200
        assert called == {"series_id": 7, "dl_id": "sonarr:FutureShow"}
        body = resp.json()
        assert body["ok"] is True
        assert body["abandoned"]["kind"] == "series"

    def test_unknown_dl_id_returns_404(self, db_path, secret_key, monkeypatch):
        """POST for a dl_id not in the queue → 404."""
        monkeypatch.setattr(
            "mediaman.web.routes.downloads._lookup_dl_item",
            lambda c, sk, dl_id, arr_id=None: None,
        )

        client = self._make_client(db_path, secret_key)
        resp = client.post(
            "/api/downloads/radarr%3ADoesNotExist/abandon",
            json={},
        )
        assert resp.status_code == 404

    def test_empty_seasons_on_series_returns_400(self, db_path, secret_key, monkeypatch):
        """POST with empty seasons list on a series item → 400."""
        monkeypatch.setattr(
            "mediaman.web.routes.downloads._lookup_dl_item",
            lambda c, sk, dl_id, arr_id=None: {
                "kind": "series",
                "arr_id": 7,
                "dl_id": dl_id,
                "state": "searching",
                "abandon_visible": True,
            },
        )

        client = self._make_client(db_path, secret_key)
        resp = client.post(
            "/api/downloads/sonarr%3ASeverance/abandon",
            json={"seasons": []},
        )
        assert resp.status_code == 400

    def test_unauthenticated_request_is_rejected(self, db_path, secret_key):
        """POST without a session cookie → 401 or 403."""
        conn = init_db(str(db_path))
        app = _make_downloads_app(conn, secret_key)
        client = TestClient(app)  # no cookie set

        resp = client.post(
            "/api/downloads/radarr%3ATenet/abandon",
            json={},
        )
        assert resp.status_code in (401, 403)

    def test_lookup_uses_real_payload_id_field(self, db_path, secret_key, monkeypatch):
        """Integration: _lookup_dl_item must find items via the canonical 'id'
        field produced by build_item, not the missing 'dl_id' key.

        Does NOT monkey-patch _lookup_dl_item — verifies the whole stack from
        POST through lookup, payload key matching, and abandon dispatch.
        """
        called = {}

        def fake_abandon_movie(conn, sk, *, arr_id, dl_id):
            called["arr_id"] = arr_id
            called["dl_id"] = dl_id
            from mediaman.domain.downloads.abandon import AbandonResult

            return AbandonResult(kind="movie", succeeded=[0], dl_id=dl_id)

        monkeypatch.setattr("mediaman.domain.media_actions.jobs.abandon_movie", fake_abandon_movie)

        # A searching movie item — matches what fetch_arr_queue_result returns for a
        # monitored Radarr title that has no NZBGet match.
        searching_item = {
            "kind": "movie",
            "dl_id": "radarr:Tenet",
            "title": "Tenet",
            "source": "Radarr",
            "poster_url": "",
            "progress": 0,
            "size": 0,
            "sizeleft": 0,
            "size_str": "0 B",
            "done_str": "0 B",
            "timeleft": "",
            "status": "searching",
            "arr_id": 42,
            "added_at": 0.0,
            "searching_since": time.time() - DAY,
            "is_upcoming": False,
            "release_label": "",
        }

        monkeypatch.setattr(
            "mediaman.domain.downloads.queue.fetch_arr_queue_result",
            lambda c, _sk, **_: FetchResult(cards=[searching_item]),
        )
        monkeypatch.setattr(
            "mediaman.domain.downloads.queue.build_nzbget_from_db",
            lambda c, _sk: None,
        )
        monkeypatch.setattr(
            "mediaman.domain.downloads.queue.maybe_trigger_search",
            lambda *a, **kw: None,
        )

        client = self._make_client(db_path, secret_key)
        resp = client.post(
            "/api/downloads/radarr%3ATenet/abandon",
            json={},
        )

        assert resp.status_code == 200, (
            f"Expected 200 but got {resp.status_code} — "
            "likely _lookup_dl_item is still comparing against 'dl_id' instead of 'id'"
        )
        assert called.get("arr_id") == 42
        assert called.get("dl_id") == "radarr:Tenet"

    def _queue_holds_tenet(self, monkeypatch, *, status: str, searching_for: float) -> list[int]:
        """Radarr's queue holds one film, Tenet, as *status*, searching for *searching_for*
        seconds; returns the arr ids abandon_movie is asked to unmonitor."""
        from mediaman.domain.downloads.abandon import AbandonResult

        unmonitored: list[int] = []

        def fake_abandon_movie(conn, sk, *, arr_id, dl_id):
            unmonitored.append(arr_id)
            return AbandonResult(kind="movie", succeeded=[arr_id], dl_id=dl_id)

        card = {
            "kind": "movie",
            "dl_id": "radarr:Tenet",
            "title": "Tenet",
            "source": "Radarr",
            "poster_url": "",
            "progress": 0,
            "size": 0,
            "sizeleft": 0,
            "size_str": "0 B",
            "done_str": "0 B",
            "timeleft": "",
            "status": status,
            "arr_id": 42,
            "added_at": 0.0,
            "searching_since": time.time() - searching_for,
            "is_upcoming": False,
            "release_label": "",
        }
        monkeypatch.setattr("mediaman.domain.media_actions.jobs.abandon_movie", fake_abandon_movie)
        monkeypatch.setattr(
            "mediaman.domain.downloads.queue.fetch_arr_queue_result",
            lambda c, _sk, **_: FetchResult(cards=[card]),
        )
        monkeypatch.setattr(
            "mediaman.domain.downloads.queue.build_nzbget_from_db",
            lambda c, _sk: None,
        )
        monkeypatch.setattr(
            "mediaman.domain.downloads.queue.maybe_trigger_search",
            lambda *a, **kw: None,
        )
        return unmonitored

    def test_a_title_that_started_downloading_is_not_abandoned(
        self, db_path, secret_key, monkeypatch
    ):
        unmonitored = self._queue_holds_tenet(monkeypatch, status="downloading", searching_for=DAY)

        resp = self._make_client(db_path, secret_key).post(
            "/api/downloads/radarr%3ATenet/abandon", json={"arr_id": 42}
        )

        assert resp.status_code == 409
        assert resp.json()["error"]
        assert unmonitored == []

    def test_a_title_searching_too_briefly_to_offer_abandon_is_not_abandoned(
        self, db_path, secret_key, monkeypatch
    ):
        unmonitored = self._queue_holds_tenet(monkeypatch, status="searching", searching_for=60)

        resp = self._make_client(db_path, secret_key).post(
            "/api/downloads/radarr%3ATenet/abandon", json={"arr_id": 42}
        )

        assert resp.status_code == 409
        assert unmonitored == []

    def test_a_title_searching_past_the_threshold_is_abandoned(
        self, db_path, secret_key, monkeypatch
    ):
        unmonitored = self._queue_holds_tenet(monkeypatch, status="searching", searching_for=DAY)

        resp = self._make_client(db_path, secret_key).post(
            "/api/downloads/radarr%3ATenet/abandon", json={"arr_id": 42}
        )

        assert resp.status_code == 200
        assert unmonitored == [42]

    def test_a_viewer_cannot_abandon(self, db_path, secret_key, monkeypatch):
        unmonitored = self._queue_holds_tenet(monkeypatch, status="searching", searching_for=DAY)
        client = self._make_client(db_path, secret_key)
        conn = client.app.state.db
        create_user(conn, "vera", "password1234", enforce_policy=False)
        conn.execute("UPDATE admin_users SET role = 'viewer' WHERE username = 'vera'")
        conn.commit()
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "vera"))

        resp = client.post("/api/downloads/radarr%3ATenet/abandon", json={"arr_id": 42})

        assert resp.status_code == 403
        assert unmonitored == []

    def test_searching_show_is_abandoned_with_the_seasons_its_card_offers(
        self, db_path, secret_key, monkeypatch
    ):
        series = {
            "id": 3,
            "title": "Show",
            "monitored": True,
            "added": "2024-01-01T00:00:00Z",
            "statistics": {"episodeFileCount": 0},
            "seasons": [
                {"seasonNumber": 1, "monitored": True, "statistics": {"episodeCount": 8}},
                {"seasonNumber": 2, "monitored": True},
            ],
        }
        sonarr = MagicMock()
        sonarr.get_queue.return_value = []
        sonarr.get_series.return_value = [series]
        sonarr.get_episodes.return_value = [{"airDateUtc": "2020-01-01T00:00:00Z"}]

        def unmonitor_seasons(series_id, numbers):
            for season in series["seasons"]:
                if season["seasonNumber"] in numbers:
                    # Sonarr counts monitored episodes only.
                    season.update(monitored=False, statistics={"episodeCount": 0})

        sonarr.unmonitor_seasons.side_effect = unmonitor_seasons
        for module in (
            "domain.acquisition.build",
            "domain.acquisition.search_trigger",
            "domain.downloads.abandon",
        ):
            monkeypatch.setattr(f"mediaman.{module}.build_sonarr_from_db", lambda *a: sonarr)

        client = self._make_client(db_path, secret_key)
        client.get("/api/downloads")
        # Its seasons have searched for two days, so its card offers Abandon.
        conn = client.app.state.db
        conn.execute("UPDATE arr_searching_since SET since = datetime('now', '-2 days')")
        conn.commit()
        hero = client.get("/api/downloads").json()["hero"]
        assert hero["abandon_visible"]
        resp = client.post(
            "/api/downloads/sonarr%3AShow/abandon",
            json={"seasons": [s["number"] for s in hero["stuck_seasons"]]},
        )

        assert resp.status_code == 200
        assert resp.json()["abandoned"]["succeeded"] == [1, 2]
        assert client.get("/api/downloads").json()["hero"] is None
