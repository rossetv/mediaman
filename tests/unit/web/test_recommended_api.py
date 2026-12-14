"""Tests for `mediaman.web.routes.recommended.api`.

Covers share-token minting and related guards.
"""

from __future__ import annotations

import json
import sqlite3
from unittest.mock import MagicMock, patch

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mediaman.config import Config
from mediaman.crypto import validate_download_token
from mediaman.db import set_connection
from mediaman.services.arr.base import SearchUnanswered, SeasonsNotListed
from mediaman.services.infra.http import SafeHTTPError
from mediaman.web.auth.middleware import get_current_admin, get_current_user
from mediaman.web.auth.password_hash import create_user, set_user_email
from mediaman.web.routes.download import confirm
from mediaman.web.routes.recommended.api import (
    router as rec_router,
)
from tests.helpers.factories import insert_suggestion

_SECRET = "a" * 64


def _make_rec_app(conn) -> TestClient:
    """Stand up a recommended-api app with admin always authenticated."""
    app = FastAPI()
    app.include_router(rec_router)
    app.state.config = Config(secret_key=_SECRET)
    app.state.db = conn
    set_connection(conn)
    app.dependency_overrides[get_current_admin] = lambda: "admin"
    app.dependency_overrides[get_current_user] = lambda: "admin"
    return TestClient(app, raise_server_exceptions=True)


class TestMintRequiresTmdbId:
    """Share-token mint must refuse recommendations without a TMDB id."""

    def test_mint_without_tmdb_id_returns_422(self, conn):
        """Minting a share token for a suggestion without tmdb_id must return 422."""
        sid = insert_suggestion(conn, title="Test Movie", tmdb_id=None)
        client = _make_rec_app(conn)
        resp = client.post(f"/api/recommended/{sid}/share-token")
        assert resp.status_code == 422
        body = resp.json()
        assert not body.get("ok")
        assert "TMDB" in body.get("error", "")
        assert body["message"] == body["error"]

    def test_mint_with_tmdb_id_would_succeed_if_base_url_set(self, conn):
        """Minting with a tmdb_id present does not fail on the identifier check."""
        sid = insert_suggestion(conn, title="Test Movie", tmdb_id=12345)
        client = _make_rec_app(conn)
        resp = client.post(f"/api/recommended/{sid}/share-token")
        # Should NOT return 422; may return 200 or other error (e.g. missing base_url)
        assert resp.status_code != 422


class TestNewsletterSkipsMintWithoutTmdb:
    """Newsletter must skip redownload mint when no tmdb_id.

    The previous code hardcoded ``tmdb_id=None`` for evicted items, producing
    a public token whose submit fell back to ``lookup_by_term(title)``.  The
    fix is to omit the redownload URL entirely when the deleted item carries
    no stable identifier.  The template hides the button via
    ``{% if item.redownload_url %}``.
    """

    def test_evicted_item_without_tmdb_has_empty_redownload_url(self):
        from mediaman.services.mail.newsletter.subscribers import (
            _send_to_subscribers as _send_to_recipients,
        )

        captured: dict = {}

        class _FakeTemplate:
            def render(self, **kwargs):
                captured.update(kwargs)
                return "<html></html>"

        mailgun_stub = MagicMock()
        mailgun_stub.send_message.return_value = True

        deleted_no_tmdb = [{"title": "Ambiguous Title", "media_type": "movie"}]
        deleted_with_tmdb = [{"title": "Specific Film", "media_type": "movie", "tmdb_id": 12345}]

        _send_to_recipients(
            recipient_emails=["dest@example.com"],
            new_items=[],
            more_new=0,
            coming_items=[],
            evicted_items=deleted_no_tmdb + deleted_with_tmdb,
            this_week_items=[],
            storage=None,
            subject="x",
            preheader="",
            base_url="https://mm.example.com",
            secret_key=_SECRET,
            template=_FakeTemplate(),
            mailer=mailgun_stub,
            report_date="2026-05-01",
        )

        rendered_deleted = captured["evicted_items"]
        assert len(rendered_deleted) == 2
        # No tmdb_id → no redownload link, regardless of base_url.
        assert rendered_deleted[0]["redownload_url"] == ""
        # With tmdb_id → token-bearing URL.
        assert rendered_deleted[1]["redownload_url"].startswith("https://mm.example.com/download/")


class TestDownloadRecommendationAdminEmail:
    """``api_download_recommendation`` must resolve the admin's email before
    recording a download notification; with none set the notification is still
    recorded, with no address, for the one they add later — an email is never mandatory.
    """

    def test_movie_records_notification_with_resolved_admin_email(self, conn):
        create_user(conn, "admin", "password1234", enforce_policy=False)
        set_user_email(conn, "admin", "admin@example.com")
        sid = insert_suggestion(conn, title="Inception", tmdb_id=27205, media_type="movie")
        client = _make_rec_app(conn)
        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.return_value = None

        with patch(
            "mediaman.web.routes.recommended.api.build_radarr_from_db",
            return_value=mock_radarr,
        ):
            resp = client.post(f"/api/recommended/{sid}/download")

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        row = conn.execute(
            "SELECT email, username FROM download_notifications WHERE tmdb_id = 27205"
        ).fetchone()
        assert row is not None
        assert row["email"] == "admin@example.com"
        assert row["username"] == "admin"

    def test_a_re_monitored_movie_whose_search_got_no_answer_is_recorded_as_added(self, conn):
        create_user(conn, "admin", "password1234", enforce_policy=False)
        set_user_email(conn, "admin", "admin@example.com")
        sid = insert_suggestion(conn, title="Inception", tmdb_id=27205, media_type="movie")
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.return_value = {"id": 4, "monitored": False}
        radarr.remonitor_movie.side_effect = SearchUnanswered("no answer")

        with patch("mediaman.web.routes.recommended.api.build_radarr_from_db", return_value=radarr):
            resp = _make_rec_app(conn).post(f"/api/recommended/{sid}/download")

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert conn.execute("SELECT COUNT(*) FROM download_notifications").fetchone()[0] == 1
        actions = [r["action"] for r in conn.execute("SELECT action FROM audit_log")]
        assert actions == ["downloaded"]

    def test_movie_records_an_addressless_notification_when_admin_has_no_email(self, conn):
        create_user(conn, "admin", "password1234", enforce_policy=False)
        # No set_user_email — the admin's email is NULL.
        sid = insert_suggestion(conn, title="Inception", tmdb_id=27205, media_type="movie")
        client = _make_rec_app(conn)
        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.return_value = None

        with patch(
            "mediaman.web.routes.recommended.api.build_radarr_from_db",
            return_value=mock_radarr,
        ):
            resp = client.post(f"/api/recommended/{sid}/download")

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        mock_radarr.add_movie.assert_called_once()
        rows = conn.execute("SELECT email, username FROM download_notifications").fetchall()
        assert [tuple(r) for r in rows] == [("", "admin")]

    def test_tv_records_notification_with_resolved_admin_email(self, conn):
        create_user(conn, "admin", "password1234", enforce_policy=False)
        set_user_email(conn, "admin", "admin@example.com")
        sid = insert_suggestion(conn, title="Severance", tmdb_id=136315, media_type="tv")
        client = _make_rec_app(conn)
        mock_sonarr = MagicMock()
        mock_sonarr.lookup_by_tmdb_id.return_value = [{"tmdbId": 136315, "tvdbId": 999}]
        mock_sonarr.add_series.return_value = None
        mock_sonarr.get_series_by_tvdb.return_value = None

        with patch(
            "mediaman.web.routes.recommended.api.build_sonarr_from_db",
            return_value=mock_sonarr,
        ):
            resp = client.post(f"/api/recommended/{sid}/download")

        assert resp.status_code == 200
        assert resp.json()["message"] == "Asked for Severance"
        row = conn.execute(
            "SELECT email, username FROM download_notifications WHERE tmdb_id = 136315"
        ).fetchone()
        assert row is not None
        assert row["email"] == "admin@example.com"
        assert row["username"] == "admin"

    def test_tv_records_an_addressless_notification_when_admin_has_no_email(self, conn):
        create_user(conn, "admin", "password1234", enforce_policy=False)
        sid = insert_suggestion(conn, title="Severance", tmdb_id=136315, media_type="tv")
        client = _make_rec_app(conn)
        mock_sonarr = MagicMock()
        mock_sonarr.lookup_by_tmdb_id.return_value = [{"tmdbId": 136315, "tvdbId": 999}]
        mock_sonarr.add_series.return_value = None
        mock_sonarr.get_series_by_tvdb.return_value = None

        with patch(
            "mediaman.web.routes.recommended.api.build_sonarr_from_db",
            return_value=mock_sonarr,
        ):
            resp = client.post(f"/api/recommended/{sid}/download")

        assert resp.status_code == 200
        mock_sonarr.add_series.assert_called_once()
        rows = conn.execute("SELECT email, username FROM download_notifications").fetchall()
        assert [tuple(r) for r in rows] == [("", "admin")]


class TestShareTokenCarriesNoEmail:
    """A share link goes to a friend, who can decode the token payload, so
    the minted token must never carry the admin's email address.
    """

    @staticmethod
    def _set_base_url(conn) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) "
            "VALUES ('base_url', 'https://mm.example.com', 0, datetime('now'))"
        )
        conn.commit()

    def test_token_payload_has_no_email_when_the_admin_has_one(self, conn):
        create_user(conn, "admin", "password1234", enforce_policy=False)
        set_user_email(conn, "admin", "admin@example.com")
        self._set_base_url(conn)
        sid = insert_suggestion(conn, title="Inception", tmdb_id=27205, media_type="movie")
        client = _make_rec_app(conn)

        resp = client.post(f"/api/recommended/{sid}/share-token")

        assert resp.status_code == 200
        payload = validate_download_token(resp.json()["token"], _SECRET)
        assert payload is not None
        assert payload["email"] is None
        assert payload["tmdb"] == 27205


class TestDownloadRecommendationAlreadyThere:
    """An Arr answering 409 says the title is already in the Arr, not on a page."""

    def test_movie_409_names_radarr(self, conn):
        create_user(conn, "admin", "password1234", enforce_policy=False)
        sid = insert_suggestion(conn, title="Inception", tmdb_id=27205, media_type="movie")
        client = _make_rec_app(conn)
        mock_radarr = MagicMock()
        mock_radarr.get_movie_by_tmdb.return_value = None
        mock_radarr.add_movie.side_effect = SafeHTTPError(409, "exists", "radarr/api/v3/movie")

        with patch(
            "mediaman.web.routes.recommended.api.build_radarr_from_db",
            return_value=mock_radarr,
        ):
            resp = client.post(f"/api/recommended/{sid}/download")

        assert resp.status_code == 409
        assert resp.json()["error"] == "'Inception' has already been added"

    def test_tv_409_says_it_has_been_added(self, conn):
        create_user(conn, "admin", "password1234", enforce_policy=False)
        sid = insert_suggestion(conn, title="Severance", tmdb_id=136315, media_type="tv")
        client = _make_rec_app(conn)
        mock_sonarr = MagicMock()
        mock_sonarr.lookup_by_tmdb_id.return_value = [{"tmdbId": 136315, "tvdbId": 999}]
        mock_sonarr.get_series_by_tvdb.return_value = None
        mock_sonarr.add_series.side_effect = SafeHTTPError(409, "exists", "sonarr/api/v3/series")

        with patch(
            "mediaman.web.routes.recommended.api.build_sonarr_from_db",
            return_value=mock_sonarr,
        ):
            resp = client.post(f"/api/recommended/{sid}/download")

        assert resp.status_code == 409
        assert resp.json()["error"] == "'Severance' has already been added"


class TestDownloadRecommendationAsksTheArrFirst:
    """Radarr and Sonarr answer 400, not 409, for a title they hold."""

    @staticmethod
    def _post(conn, kind, tmdb_id, arr):
        if not conn.execute("SELECT 1 FROM admin_users WHERE username='admin'").fetchone():
            create_user(conn, "admin", "password1234", enforce_policy=False)
        title = "Inception" if kind == "movie" else "Severance"
        sid = insert_suggestion(conn, title=title, tmdb_id=tmdb_id, media_type=kind)
        builder = "build_radarr_from_db" if kind == "movie" else "build_sonarr_from_db"
        with patch(f"mediaman.web.routes.recommended.api.{builder}", return_value=arr):
            return _make_rec_app(conn).post(f"/api/recommended/{sid}/download")

    def test_a_movie_radarr_holds_is_already_there_without_an_add(self, conn):
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.return_value = {"id": 4, "monitored": True}

        resp = self._post(conn, "movie", 27205, radarr)

        assert resp.status_code == 409
        assert resp.json()["error"] == "'Inception' has already been added"
        radarr.add_movie.assert_not_called()

    def test_a_series_sonarr_tracks_is_already_there_without_an_add(self, conn):
        sonarr = MagicMock()
        sonarr.lookup_by_tmdb_id.return_value = [{"tmdbId": 136315, "tvdbId": 999}]
        sonarr.get_series_by_tvdb.return_value = {"tvdbId": 999}

        resp = self._post(conn, "tv", 136315, sonarr)

        assert resp.status_code == 409
        assert resp.json()["error"] == "'Severance' has already been added"
        sonarr.add_series.assert_not_called()

    def test_a_movie_add_that_races_with_a_400_ends_as_already_there(self, conn):
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.side_effect = [None, {"id": 4, "monitored": True}]
        radarr.add_movie.side_effect = SafeHTTPError(400, "has already been added", "radarr/m")

        resp = self._post(conn, "movie", 27205, radarr)

        assert resp.status_code == 409
        assert resp.json()["error"] == "'Inception' has already been added"

    def test_a_series_add_that_races_with_a_400_ends_as_already_there(self, conn):
        sonarr = MagicMock()
        sonarr.lookup_by_tmdb_id.return_value = [{"tmdbId": 136315, "tvdbId": 999}]
        sonarr.get_series_by_tvdb.side_effect = [None, {"tvdbId": 999}]
        sonarr.add_series.side_effect = SafeHTTPError(400, "has already been added", "sonarr/s")

        resp = self._post(conn, "tv", 136315, sonarr)

        assert resp.status_code == 409

    def test_a_400_for_a_title_the_arr_does_not_hold_stays_a_failure(self, conn):
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.return_value = None
        radarr.add_movie.side_effect = SafeHTTPError(400, "Invalid root folder", "radarr/m")

        resp = self._post(conn, "movie", 27205, radarr)

        assert resp.status_code == 502
        assert resp.json()["error"] == "Couldn’t add it to downloads. Try again."

    def test_a_movie_radarr_holds_unmonitored_is_remonitored_like_search(self, conn):
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.return_value = {"id": 4, "monitored": False}
        create_user(conn, "admin", "password1234", enforce_policy=False)
        set_user_email(conn, "admin", "admin@example.com")

        resp = self._post(conn, "movie", 27205, radarr)

        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "message": "Asked for Inception"}
        radarr.remonitor_movie.assert_called_once_with(4)
        radarr.add_movie.assert_not_called()
        row = conn.execute("SELECT downloaded_at FROM suggestions").fetchone()
        assert row["downloaded_at"] is not None
        audit = conn.execute("SELECT detail FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
        assert audit["detail"] == "Added 'Inception' to Radarr by admin"
        note = conn.execute("SELECT email, service FROM download_notifications").fetchone()
        assert (note["email"], note["service"]) == ("admin@example.com", "radarr")

    def test_an_unmonitored_movie_with_no_usable_id_is_a_failure_not_a_dead_end_409(self, conn):
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.return_value = {"id": None, "monitored": False}

        resp = self._post(conn, "movie", 27205, radarr)

        assert resp.status_code == 502
        radarr.remonitor_movie.assert_not_called()

    @pytest.mark.parametrize("status", [400, 409, 422])
    def test_a_failed_remonitor_ends_as_a_failure_and_records_nothing(self, conn, status):
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.return_value = {"id": 4, "monitored": False}
        radarr.remonitor_movie.side_effect = SafeHTTPError(status, "refused", "radarr/m")

        resp = self._post(conn, "movie", 27205, radarr)

        assert resp.status_code == 502
        assert resp.json()["error"] == "Couldn’t add it to downloads. Try again."
        assert conn.execute("SELECT downloaded_at FROM suggestions").fetchone()[0] is None
        radarr.unmonitor_movie.assert_called_once_with(4, max_retries=1)
        assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0

    @pytest.mark.parametrize("status", [409, 422])
    def test_a_refused_read_of_the_arr_is_not_read_as_already_there(self, conn, status):
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.side_effect = SafeHTTPError(status, "refused", "radarr/m")

        resp = self._post(conn, "movie", 27205, radarr)

        assert resp.status_code == 502

    def test_a_refused_read_of_sonarr_is_not_read_as_already_there(self, conn):
        sonarr = MagicMock()
        sonarr.lookup_by_tmdb_id.return_value = [{"tmdbId": 136315, "tvdbId": 999}]
        sonarr.get_series_by_tvdb.side_effect = SafeHTTPError(409, "refused", "sonarr/s")

        resp = self._post(conn, "tv", 136315, sonarr)

        assert resp.status_code == 502

    @pytest.mark.parametrize("kind", ["movie", "tv"])
    def test_an_add_with_no_answer_that_landed_is_a_success_and_mails_the_person(self, conn, kind):
        arr = MagicMock()
        arr.get_movie_by_tmdb.side_effect = [None, {"id": 4, "monitored": True}]
        arr.lookup_by_tmdb_id.return_value = [{"tmdbId": 136315, "tvdbId": 999}]
        arr.get_series_by_tvdb.side_effect = [None, {"tvdbId": 999, "monitored": True}]
        arr.add_movie.side_effect = arr.add_series.side_effect = SafeHTTPError(0, "timeout", "a/b")
        create_user(conn, "admin", "password1234", enforce_policy=False)
        set_user_email(conn, "admin", "admin@example.com")

        resp = self._post(conn, kind, 136315, arr)

        assert resp.status_code == 200
        assert conn.execute("SELECT downloaded_at FROM suggestions").fetchone()[0] is not None
        note = conn.execute("SELECT email FROM download_notifications").fetchone()
        assert note["email"] == "admin@example.com"

    def test_an_add_with_no_answer_that_did_not_land_is_a_failure(self, conn):
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.return_value = None
        radarr.add_movie.side_effect = SafeHTTPError(0, "timeout", "a/b")

        resp = self._post(conn, "movie", 27205, radarr)

        assert resp.status_code == 502
        assert conn.execute("SELECT downloaded_at FROM suggestions").fetchone()[0] is None

    def test_a_refused_connection_is_a_failure_answer_not_a_crash(self, conn):
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.side_effect = requests.ConnectionError("refused")

        resp = self._post(conn, "movie", 27205, radarr)

        assert resp.status_code == 502

    def test_the_emailed_page_forgets_its_arr_list_when_a_pick_is_added(self, conn):
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.return_value = None
        confirm._RADARR_CACHE["key"] = (0.0, {"radarr_movies": {}})

        self._post(conn, "movie", 27205, radarr)

        assert confirm._RADARR_CACHE == {}


class TestDownloadSeasonsOfARecommendation:
    """The seasons a recommendation is downloaded with, checked as search checks them."""

    @staticmethod
    def _post(conn, sonarr, kind="tv", builder="build_sonarr_from_db", **request):
        create_user(conn, "admin", "password1234", enforce_policy=False)
        sid = insert_suggestion(conn, title="Severance", tmdb_id=136315, media_type=kind)
        with patch(f"mediaman.web.routes.recommended.api.{builder}", return_value=sonarr):
            return _make_rec_app(conn).post(f"/api/recommended/{sid}/download", **request)

    @staticmethod
    def _sonarr():
        sonarr = MagicMock()
        sonarr.lookup_by_tmdb_id.return_value = [{"tmdbId": 136315, "tvdbId": 999}]
        sonarr.get_series_by_tvdb.return_value = None
        return sonarr

    @pytest.mark.parametrize(
        "body",
        [
            {"search_seasons": [2], "monitored_seasons": [1, 2]},
            {"monitored_seasons": [2]},
        ],
    )
    def test_only_the_seasons_named_are_added(self, conn, body):
        sonarr = self._sonarr()

        resp = self._post(conn, sonarr, json=body)

        assert resp.status_code == 200
        sonarr.add_series_with_seasons.assert_called_once_with(999, "Severance", [2])
        sonarr.add_series.assert_not_called()
        assert conn.execute("SELECT downloaded_at FROM suggestions").fetchone()[0] is not None

    @pytest.mark.parametrize("request_body", [{}, {"json": {}}, {"json": None}])
    def test_with_no_seasons_the_whole_show_is_added(self, conn, request_body):
        sonarr = self._sonarr()

        assert self._post(conn, sonarr, **request_body).status_code == 200
        sonarr.add_series.assert_called_once_with(999, "Severance")

    def test_a_season_sonarr_does_not_list_is_a_422_and_nothing_is_recorded(self, conn):
        sonarr = self._sonarr()
        sonarr.add_series_with_seasons.side_effect = SeasonsNotListed([3])

        resp = self._post(conn, sonarr, json={"search_seasons": [2, 3]})

        assert resp.status_code == 422
        assert "Season 3" in resp.json()["error"] and "Untick it" in resp.json()["error"]
        assert conn.execute("SELECT downloaded_at FROM suggestions").fetchone()[0] is None

    @pytest.mark.parametrize(
        ("body", "status"),
        [
            ({"search_seasons": []}, 400),
            ({"search_seasons": ["x"]}, 422),
            ({"search_seasons": list(range(101))}, 422),
            ({"seasons": [1]}, 422),
        ],
    )
    def test_a_bad_list_is_refused_before_anything_is_added(self, conn, body, status):
        sonarr = self._sonarr()

        assert self._post(conn, sonarr, json=body).status_code == status
        sonarr.add_series.assert_not_called()
        sonarr.add_series_with_seasons.assert_not_called()

    def test_a_movie_takes_no_notice_of_seasons(self, conn):
        radarr = MagicMock()
        radarr.get_movie_by_tmdb.return_value = None

        resp = self._post(
            conn, radarr, "movie", "build_radarr_from_db", json={"search_seasons": []}
        )

        assert resp.status_code == 200
        radarr.add_movie.assert_called_once_with(136315, "Severance")


@pytest.mark.parametrize(
    ("kind", "said"),
    [
        ("radarr", "There’s no TMDB id for this film."),
        ("sonarr", "There’s no TMDB id for this show."),
    ],
)
def test_a_suggestion_with_no_tmdb_id_says_so_as_a_sentence(kind: str, said: str) -> None:
    from types import SimpleNamespace

    from mediaman.web.routes.recommended import api

    add = getattr(api, f"_add_rec_to_{kind}")
    with patch.object(api, f"build_{kind}_from_db", return_value=MagicMock()):
        resp = add(
            MagicMock(),
            notify_email=None,
            actor="admin",
            row=SimpleNamespace(tmdb_id=None, title="X"),
            mark=lambda: None,
            secret_key="k",
            picks=None,
        )
    assert json.loads(resp.body)["error"] == said


def _arr(kind: str, *, holds: bool) -> MagicMock:
    arr = MagicMock()
    arr.get_movie_by_tmdb.return_value = {"id": 4, "monitored": True} if holds else None
    arr.lookup_by_tmdb_id.return_value = [{"tmdbId": 136315, "tvdbId": 999}]
    arr.get_series_by_tvdb.return_value = {"tvdbId": 999} if holds else None
    return arr


def _post_rec(conn, kind: str, arr: MagicMock):
    create_user(conn, "admin", "password1234", enforce_policy=False)
    sid = insert_suggestion(conn, title="Severance", tmdb_id=136315, media_type=kind)
    builder = "build_radarr_from_db" if kind == "movie" else "build_sonarr_from_db"
    with patch(f"mediaman.web.routes.recommended.api.{builder}", return_value=arr):
        return _make_rec_app(conn).post(f"/api/recommended/{sid}/download")


class TestAnAlreadyAddedRecommendationIsMarked:
    """A title the service already holds is marked as sent, so its card stops offering it."""

    @pytest.mark.parametrize("kind", ["movie", "tv"])
    def test_a_title_the_service_holds_is_marked_downloaded(self, conn, kind):
        resp = _post_rec(conn, kind, _arr(kind, holds=True))

        assert resp.status_code == 409
        assert conn.execute("SELECT downloaded_at FROM suggestions").fetchone()[0] is not None

    @pytest.mark.parametrize("kind", ["movie", "tv"])
    def test_an_add_that_races_to_a_409_is_marked_downloaded(self, conn, kind):
        arr = _arr(kind, holds=False)
        arr.add_movie.side_effect = arr.add_series.side_effect = SafeHTTPError(409, "exists", "a/b")

        resp = _post_rec(conn, kind, arr)

        assert resp.status_code == 409
        assert conn.execute("SELECT downloaded_at FROM suggestions").fetchone()[0] is not None


class TestAWriteThatFailsAfterTheAdd:
    """The service took the add; a database that fails afterwards does not turn it into a crash."""

    @pytest.mark.parametrize("kind", ["movie", "tv"])
    def test_a_failed_record_after_the_add_still_answers_that_it_was_asked_for(self, conn, kind):
        with patch(
            "mediaman.web.routes.recommended.api.log_audit",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            resp = _post_rec(conn, kind, _arr(kind, holds=False))

        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "message": "Asked for Severance"}

    def test_a_failed_note_of_who_asked_still_answers_that_it_was_asked_for(self, conn):
        with patch(
            "mediaman.services.downloads.requested.record",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            resp = _post_rec(conn, "movie", _arr("movie", holds=False))

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
