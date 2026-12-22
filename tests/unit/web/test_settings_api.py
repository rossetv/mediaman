"""Tests for settings API endpoints, specifically GET /api/plex/libraries."""

from __future__ import annotations

import json
import os
import shutil
import smtplib
import ssl
import threading
import xml.etree.ElementTree as ET
from datetime import UTC
from unittest.mock import MagicMock, patch

import pytest
import requests
from fastapi.responses import JSONResponse

from mediaman.platform.crypto import encrypt_value
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit.instances import (
    SETTINGS_TEST_LIMITER,
    SETTINGS_WRITE_LIMITER,
)
from mediaman.web.routes.settings import router
from mediaman.web.routes.settings.testers import TEST_CACHE, TESTERS
from tests.helpers.factories import insert_settings
from tests.helpers.mountinfo import container_mounts
from tests.helpers.plexapi_errors import raised_by_plexapi


def _on_other_device(monkeypatch, folder):
    """Make *folder* report a device different from everything else."""
    real = os.lstat
    target = os.path.realpath(folder)

    def lstat(path, *a, **k):
        st = real(path, *a, **k)
        if os.fspath(path) != target:
            return st
        fields = list(st)
        fields[2] += 1
        return os.stat_result(fields)

    monkeypatch.setattr(os, "lstat", lstat)


@pytest.fixture(autouse=True)
def _reset_limiters():
    """Reset shared admin limiters between tests so suite ordering does
    not cause spurious 429s. Each test starts with a clean budget. The
    service-test result cache is reset for the same reason — a stale
    cached payload would mask a tester result the next test asserts on."""
    SETTINGS_WRITE_LIMITER.reset()
    SETTINGS_TEST_LIMITER.reset()
    TEST_CACHE.clear()
    yield
    SETTINGS_WRITE_LIMITER.reset()
    SETTINGS_TEST_LIMITER.reset()
    TEST_CACHE.clear()


def _app(app_factory, conn):
    return app_factory(router, conn=conn, state_extras={"db_path": ":memory:"})


def _client(app_factory, authed_client, conn, *, with_reauth: bool = True):
    """Shorthand: build the app + an admin client. ``with_reauth`` defaults
    to True because the bulk of these tests exercise sensitive settings
    writes; the reauth-gate tests opt out explicitly."""
    return authed_client(_app(app_factory, conn), conn, with_reauth=with_reauth)


class TestPlexLibrariesEndpoint:
    def test_returns_libraries_from_plex(self, app_factory, authed_client, conn, secret_key):
        """Happy path: Plex is configured and reachable."""
        # Store Plex settings in the test DB.
        from datetime import datetime

        now = datetime.now(UTC).isoformat()
        insert_settings(conn, plex_url="http://plex:32400", updated_at=now)
        encrypted_token = encrypt_value("fake-token", secret_key, conn=conn)
        insert_settings(conn, plex_token=encrypted_token, encrypted=1, updated_at=now)

        client = _client(app_factory, authed_client, conn)

        fake_libraries = [
            {"id": "1", "type": "movie", "title": "Movies"},
            {"id": "2", "type": "show", "title": "TV Shows"},
        ]

        with patch("mediaman.web.routes.settings.api.build_plex_from_db") as mock_build:
            mock_client = MagicMock()
            mock_client.get_libraries.return_value = fake_libraries
            mock_build.return_value = mock_client

            resp = client.get("/api/plex/libraries")

        assert resp.status_code == 200
        data = resp.json()
        assert data["libraries"] == fake_libraries
        assert "error" not in data

    def test_names_the_server_and_counts_each_library_when_asked(
        self, app_factory, authed_client, conn, secret_key
    ):
        insert_settings(conn, plex_url="http://plex:32400")
        token = encrypt_value("fake-token", secret_key, conn=conn)
        insert_settings(conn, plex_token=token, encrypted=1)
        client = _client(app_factory, authed_client, conn)

        with patch("mediaman.web.routes.settings.api.build_plex_from_db") as mock_build:
            plex = mock_build.return_value
            plex.server.friendlyName = "Living room"
            plex.get_libraries.side_effect = lambda counts=False: [
                {"id": "1", "type": "movie", "title": "Films", **({"count": 3} if counts else {})}
            ]
            plain = client.get("/api/plex/libraries").json()
            counted = client.get("/api/plex/libraries?counts=1").json()

        assert plain == {
            "libraries": [{"id": "1", "type": "movie", "title": "Films"}],
            "server": "Living room",
        }
        assert counted["libraries"][0]["count"] == 3
        assert "fake-token" not in json.dumps(counted)

    def test_returns_error_when_plex_not_configured(self, app_factory, authed_client, conn):
        """No Plex settings in DB — returns empty list with an error message."""
        client = _client(app_factory, authed_client, conn)

        resp = client.get("/api/plex/libraries")

        assert resp.status_code == 200
        data = resp.json()
        assert data["libraries"] == []
        assert "error" in data
        assert data["error"]  # non-empty error string

    def test_returns_error_on_plex_exception(self, app_factory, authed_client, conn, secret_key):
        """PlexClient raises — returns empty list with error message."""
        from datetime import datetime

        now = datetime.now(UTC).isoformat()
        insert_settings(conn, plex_url="http://plex:32400", updated_at=now)
        encrypted_token = encrypt_value("fake-token", secret_key, conn=conn)
        insert_settings(conn, plex_token=encrypted_token, encrypted=1, updated_at=now)

        client = _client(app_factory, authed_client, conn)

        with patch("mediaman.web.routes.settings.api.build_plex_from_db") as mock_build:
            import requests as _requests

            mock_client = MagicMock()
            mock_client.get_libraries.side_effect = _requests.ConnectionError("unreachable")
            mock_build.return_value = mock_client

            resp = client.get("/api/plex/libraries")

        assert resp.status_code == 200
        data = resp.json()
        assert data["libraries"] == []
        assert data["error"] == "fetch_failed"

    def test_returns_fetch_failed_when_plex_url_is_refused(self, app_factory, authed_client, conn):
        from mediaman.platform.http import SSRFRefused

        client = _client(app_factory, authed_client, conn)
        with patch(
            "mediaman.web.routes.settings.api.build_plex_from_db",
            side_effect=SSRFRefused("blocked"),
        ):
            resp = client.get("/api/plex/libraries")

        assert resp.status_code == 200
        assert resp.json()["error"] == "fetch_failed"
        assert resp.json()["libraries"] == []

    def test_returns_fetch_failed_when_plex_rejects_the_token(
        self, app_factory, authed_client, conn
    ):
        from plexapi.exceptions import Unauthorized

        client = _client(app_factory, authed_client, conn)
        with patch(
            "mediaman.web.routes.settings.api.build_plex_from_db",
            side_effect=Unauthorized("401 expired token"),
        ):
            resp = client.get("/api/plex/libraries")

        assert resp.status_code == 200
        assert resp.json()["error"] == "fetch_failed"
        assert resp.json()["libraries"] == []

    def test_a_plex_that_refuses_logs_one_line_without_a_traceback(
        self, app_factory, authed_client, conn, caplog
    ):
        from plexapi.exceptions import NotFound

        client = _client(app_factory, authed_client, conn)
        with patch(
            "mediaman.web.routes.settings.api.build_plex_from_db",
            side_effect=NotFound("404 not plex"),
        ):
            client.get("/api/plex/libraries")

        records = [r for r in caplog.records if "Plex libraries" in r.getMessage()]
        assert [r.levelname for r in records] == ["WARNING"]
        assert records[0].exc_info is None

    @pytest.mark.parametrize(
        "raised",
        [
            # a web page or another service's JSON does not parse as Plex's XML
            ET.ParseError("not well-formed (invalid token): line 1, column 0"),
            # an empty 200 reads as nothing, and so does XML that is not Plex's
            raised_by_plexapi(TypeError("'NoneType' object is not iterable")),
            raised_by_plexapi(AttributeError("'NoneType' object has no attribute 'lower'")),
        ],
    )
    def test_a_reply_that_is_not_plex_logs_one_line_without_a_traceback(
        self, app_factory, authed_client, conn, caplog, raised
    ):
        client = _client(app_factory, authed_client, conn)
        with patch("mediaman.web.routes.settings.api.build_plex_from_db") as build:
            build.return_value.get_libraries.side_effect = raised
            resp = client.get("/api/plex/libraries")

        assert resp.status_code == 200
        assert (resp.json()["error"], resp.json()["libraries"]) == ("fetch_failed", [])
        records = [r for r in caplog.records if "Plex libraries" in r.getMessage()]
        assert [r.levelname for r in records] == ["WARNING"]
        assert records[0].exc_info is None

    def test_a_programming_error_in_the_library_call_is_still_raised(
        self, app_factory, authed_client, conn
    ):
        client = _client(app_factory, authed_client, conn)
        with patch("mediaman.web.routes.settings.api.build_plex_from_db") as build:
            build.return_value.get_libraries.side_effect = AttributeError(
                "'NoneType' object has no attribute 'key'"
            )
            with pytest.raises(AttributeError):
                client.get("/api/plex/libraries")


class TestDiskUsageAPI:
    def test_returns_disk_usage_for_valid_path(self, app_factory, authed_client, conn):
        """Happy path: returns total_bytes, used_bytes, free_bytes, usage_pct."""
        client = _client(app_factory, authed_client, conn)

        fake_usage = type(shutil.disk_usage("/"))(1000, 400, 600)

        with patch(
            "mediaman.web.routes.settings.api.shutil.disk_usage",
            return_value=fake_usage,
        ):
            resp = client.get("/api/settings/disk-usage?path=/media/movies")

        assert resp.status_code == 200
        data = resp.json()
        assert data["total_bytes"] == 1000
        assert data["used_bytes"] == 400
        assert data["free_bytes"] == 600
        assert data["usage_pct"] == 40.0

    def test_returns_error_for_missing_path_param(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)

        resp = client.get("/api/settings/disk-usage")

        assert resp.status_code == 400
        assert "error" in resp.json()

    def test_rejects_path_outside_allowlist(self, app_factory, authed_client, conn):
        """A path outside the allow-list is refused the same way whether or not it
        exists, so the endpoint cannot be used as a path-existence oracle."""
        client = _client(app_factory, authed_client, conn)

        missing = client.get("/api/settings/disk-usage?path=/nonexistent")
        there = client.get("/api/settings/disk-usage?path=/usr")
        assert missing.status_code == there.status_code == 403
        assert missing.json() == there.json()
        assert missing.json().get("error") == "not_allowed"

    def test_returns_error_for_nonexistent_allowlisted_path(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        """When the path IS in the allow-list but stat fails, response is generic 404."""
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", "/nonexistent-but-allowed")
        client = _client(app_factory, authed_client, conn)

        with patch(
            "mediaman.web.routes.settings.api.shutil.disk_usage",
            side_effect=FileNotFoundError("not found"),
        ):
            resp = client.get("/api/settings/disk-usage?path=/nonexistent-but-allowed")

        assert resp.status_code == 404
        assert resp.json().get("error") == "not_found"
        assert resp.json().get("message") == "Folder not found."

    @pytest.mark.parametrize("stuck", ["resolve_safe_readonly_path", "disk_usage_allowed_roots"])
    def test_a_folder_that_hangs_is_reported_and_not_read_again(
        self, app_factory, authed_client, conn, monkeypatch, stuck
    ):
        from mediaman.platform.storage import disk_reads

        monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.1)
        release, calls = threading.Event(), []

        def hang(*_args):
            calls.append(1)
            release.wait(30)
            return []

        monkeypatch.setattr(f"mediaman.web.routes.settings.api.{stuck}", hang)
        client = _client(app_factory, authed_client, conn)
        try:
            for _ in range(2):
                resp = client.get("/api/settings/disk-usage?path=/media/movies")
                assert resp.json()["error"] == "fetch_failed"
        finally:
            release.set()

        assert len(calls) == 1

    def test_rejects_symlink_path(self, app_factory, authed_client, conn, tmp_path, monkeypatch):
        """A path that is or contains a symlink is refused, and not called missing."""
        # Create a real dir inside an allowed root candidate, then a symlink to it.
        real_dir = tmp_path / "real"
        real_dir.mkdir()
        link = tmp_path / "link"
        link.symlink_to(real_dir)

        # Make the parent tmp_path an allowed root.
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
        client = _client(app_factory, authed_client, conn)

        resp = client.get(f"/api/settings/disk-usage?path={link}")
        assert resp.status_code == 403
        assert resp.json().get("error") == "not_allowed"

    def test_says_whether_mediaman_may_delete_where_the_files_are(
        self, app_factory, authed_client, conn, tmp_path, monkeypatch
    ):
        """Each folder the files are in is judged against the delete roots, the folder read
        when none is given; a root itself counts as inside."""
        root, outside = tmp_path / "library", tmp_path / "elsewhere"
        root.mkdir()
        outside.mkdir()
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
        client = _client(app_factory, authed_client, conn)

        at_root = client.get("/api/settings/disk-usage", params={"path": str(root)})
        above = client.get(
            "/api/settings/disk-usage",
            params={"path": str(tmp_path), "files": [f"{root}/anime", f"{outside}/anime"]},
        )

        assert at_root.json()["deletable"] == {str(root): "yes"}
        assert above.json()["deletable"] == {f"{root}/anime": "yes", f"{outside}/anime": "no"}

    def test_a_folder_under_a_delete_root_that_cannot_be_used_is_told_apart(
        self, app_factory, authed_client, conn, tmp_path, monkeypatch
    ):
        real = tmp_path / "real"
        real.mkdir()
        (tmp_path / "link").symlink_to(real)
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path / "link"))
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
        client = _client(app_factory, authed_client, conn)

        resp = client.get(
            "/api/settings/disk-usage",
            params={"path": str(tmp_path), "files": [f"{tmp_path}/link/anime", "/elsewhere"]},
        )

        assert resp.json()["deletable"] == {
            f"{tmp_path}/link/anime": "unusable",
            "/elsewhere": "no",
        }

    def test_a_folder_on_another_disk_than_its_delete_root_is_told_apart(
        self, app_factory, authed_client, conn, tmp_path, monkeypatch
    ):
        root = tmp_path / "library"
        (root / "movies").mkdir(parents=True)
        (root / "tv").mkdir()
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
        _on_other_device(monkeypatch, root / "movies")
        client = _client(app_factory, authed_client, conn)

        resp = client.get(
            "/api/settings/disk-usage",
            params={"path": str(tmp_path), "files": [f"{root}/movies", f"{root}/tv"]},
        )

        assert resp.json()["deletable"] == {
            f"{root}/movies": "other_disk",
            f"{root}/tv": "yes",
        }

    def test_a_bind_mount_of_another_disk_inside_a_delete_root_is_told_apart(
        self, app_factory, authed_client, conn, tmp_path, monkeypatch
    ):
        root = tmp_path / "library"
        (root / "movies").mkdir(parents=True)
        (root / "tv").mkdir()
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
        container_mounts(
            monkeypatch,
            tmp_path,
            "31 20 0:52 /Volumes/Disk2/Movies {base}/library/movies rw - virtiofs share rw",
        )
        client = _client(app_factory, authed_client, conn)

        resp = client.get(
            "/api/settings/disk-usage",
            params={"path": str(tmp_path), "files": [f"{root}/movies", f"{root}/tv"]},
        )

        assert resp.json()["deletable"] == {
            f"{root}/movies": "other_disk",
            f"{root}/tv": "yes",
        }

    def test_a_folder_kept_as_its_own_root_beside_its_parent_is_judged_against_itself(
        self, app_factory, authed_client, conn, tmp_path, monkeypatch
    ):
        media = tmp_path / "media"
        (media / "movies").mkdir(parents=True)
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", f"{media},{media / 'movies'}")
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
        _on_other_device(monkeypatch, media / "movies")
        client = _client(app_factory, authed_client, conn)

        resp = client.get(
            "/api/settings/disk-usage",
            params={"path": str(tmp_path), "files": [f"{media}/movies"]},
        )

        assert resp.json()["deletable"] == {f"{media}/movies": "yes"}

    def test_a_folder_that_links_to_another_disk_is_told_apart(
        self, app_factory, authed_client, conn, tmp_path, monkeypatch
    ):
        root = tmp_path / "library"
        (root / "movies").mkdir(parents=True)
        (root / "link").symlink_to(root / "movies")
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
        _on_other_device(monkeypatch, root / "movies")
        client = _client(app_factory, authed_client, conn)

        resp = client.get(
            "/api/settings/disk-usage",
            params={"path": str(tmp_path), "files": [f"{root}/link"]},
        )

        assert resp.json()["deletable"] == {f"{root}/link": "other_disk"}

    def test_refuses_too_many_folders_to_judge(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)
        resp = client.get(
            "/api/settings/disk-usage",
            params={"path": "/media/movies", "files": [f"/media/{i}" for i in range(17)]},
        )
        assert resp.status_code == 400


class TestSettingsPutSsrfGuard:
    """PUT /api/settings must refuse URLs that point at cloud metadata
    or link-local addresses. LAN addresses stay allowed — that is the
    common self-hosted deployment."""

    def test_rejects_aws_metadata_url(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)

        resp = client.put(
            "/api/settings",
            json={"radarr_url": "http://169.254.169.254/latest/meta-data/"},
        )

        assert resp.status_code == 400
        assert "blocked" in resp.json().get("error", "").lower()

    def test_rejects_gcp_metadata_hostname(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)

        resp = client.put(
            "/api/settings",
            json={"sonarr_url": "http://metadata.google.internal/"},
        )

        assert resp.status_code == 400

    def test_rejects_file_scheme(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)

        resp = client.put(
            "/api/settings",
            json={"plex_url": "file:///etc/passwd"},
        )

        # file:// is now caught at the Pydantic model layer (422) before
        # the route's URL validation (400) has a chance to run. Either
        # status signals rejection — what matters is it is not 200.
        assert resp.status_code in (400, 422)

    def test_allows_lan_address(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)

        resp = client.put(
            "/api/settings",
            json={"radarr_url": "http://192.168.1.50:7878"},
        )

        assert resp.status_code == 200


class TestSettingsPutPersistsEveryDeclaredKey:
    """PUT /api/settings must persist every key declared in SettingsUpdate.

    This is the regression guard: previously, keys missing from
    SettingsUpdate were silently dropped by Pydantic before reaching the
    route handler, so the UI's save returned 200 but changed nothing.
    """

    # Non-secret, non-URL fields that round-trip as plain strings / ints / bools.
    _PLAIN_FIELDS: dict = {
        "nzbget_username": "nzbuser",
        "mailgun_domain": "mg.example.com",
        "mailgun_from_address": "no-reply@example.com",
        "mail_provider": "ses",
        "ses_region": "eu-west-1",
        "ses_access_key_id": "AKIAIOSFODNN7EXAMPLE",
        "ses_from_address": "Media <no-reply@example.com>",
        "smtp_host": "smtp.example.com",
        "smtp_security": "tls",
        "smtp_username": "media",
        "smtp_from_address": "no-reply@example.com",
        "scan_day": "mon",
        "scan_time": "03:00",
        "scan_timezone": "Europe/London",
        "library_sync_interval": 30,
        "min_age_days": 30,
        "inactivity_days": 60,
        "grace_days": 7,
        "eviction_mode": "off",
        "keep_free_gb": 40,
        "daily_limit_gb": 100,
        "daily_limit_on": False,
        "dry_run": True,
        "suggestions_enabled": False,
        "openai_model": "gpt-6-luna",
        "ai_questions_per_day": 35,
        "ai_everyone_per_day": 0,
    }

    # URL fields validated for http(s) scheme.
    _URL_FIELDS: dict = {
        "plex_url": "http://plex.lan:32400",
        "plex_public_url": "http://plex.example.com:32400",
        "sonarr_url": "http://sonarr.lan:8989",
        "sonarr_public_url": "http://sonarr.example.com",
        "radarr_url": "http://radarr.lan:7878",
        "radarr_public_url": "http://radarr.example.com",
        "nzbget_url": "http://nzbget.lan:6789",
        "nzbget_public_url": "http://nzbget.example.com",
        "base_url": "https://media.example.com",
    }

    # Secret fields — stored encrypted, returned as "****" by GET.
    _SECRET_FIELDS: dict = {
        "plex_token": "fake-plex-token-1234",
        "sonarr_api_key": "sonarr-key-abcd",
        "radarr_api_key": "radarr-key-efgh",
        "nzbget_password": "nzbpassword",
        "mailgun_api_key": "mg-key-ijkl",
        "ses_secret_access_key": "ses-secret-test",
        "smtp_password": "smtp-password-test",
        "tmdb_api_key": "tmdb-key-mnop",
        "tmdb_read_token": "tmdb-read-qrst",
        "openai_api_key": "sk-openai-uvwx",
        "omdb_api_key": "omdb-key-yz01",
    }

    def _put_and_get(self, app_factory, authed_client, conn, payload: dict):
        client = _client(app_factory, authed_client, conn)
        put_resp = client.put("/api/settings", json=payload)
        assert put_resp.status_code == 200, put_resp.json()
        get_resp = client.get("/api/settings")
        assert get_resp.status_code == 200
        return get_resp.json()

    def test_put_persists_plain_fields(self, app_factory, authed_client, conn):
        """All plain (non-secret, non-URL) keys round-trip correctly."""
        data = self._put_and_get(app_factory, authed_client, conn, self._PLAIN_FIELDS)
        for key, expected in self._PLAIN_FIELDS.items():
            assert key in data, f"key {key!r} missing from GET response"
            assert data[key] == expected, f"{key}: expected {expected!r}, got {data[key]!r}"

    def test_put_persists_url_fields(self, app_factory, authed_client, conn):
        """All URL-shaped settings keys round-trip correctly."""
        data = self._put_and_get(app_factory, authed_client, conn, self._URL_FIELDS)
        for key, expected in self._URL_FIELDS.items():
            assert key in data, f"key {key!r} missing from GET response"
            assert data[key] == expected, f"{key}: expected {expected!r}, got {data[key]!r}"

    def test_put_persists_secret_fields_as_masked(self, app_factory, authed_client, conn):
        """Secret keys are stored; GET returns '****' for each non-empty one."""
        data = self._put_and_get(app_factory, authed_client, conn, self._SECRET_FIELDS)
        for key in self._SECRET_FIELDS:
            assert key in data, f"secret key {key!r} missing from GET response"
            assert data[key] == "****", (
                f"secret key {key!r} should be masked as '****' in GET, got {data[key]!r}"
            )

    def test_mail_secrets_are_stored_encrypted(self, app_factory, authed_client, conn):
        self._put_and_get(app_factory, authed_client, conn, self._SECRET_FIELDS)
        for key in ("ses_secret_access_key", "smtp_password"):
            row = conn.execute(
                "SELECT value, encrypted FROM settings WHERE key = ?", (key,)
            ).fetchone()
            assert row["encrypted"] == 1
            assert self._SECRET_FIELDS[key] not in row["value"]

    def test_a_masked_mail_secret_sent_back_keeps_the_stored_one(
        self, app_factory, authed_client, conn, secret_key
    ):
        from mediaman.domain.mail.provider import read_mail_settings

        client = _client(app_factory, authed_client, conn)
        assert client.put("/api/settings", json=self._SECRET_FIELDS).status_code == 200
        masked = {"ses_secret_access_key": "****", "smtp_password": "****"}
        assert client.put("/api/settings", json=masked).status_code == 200
        insert_settings(conn, mail_provider="ses")
        _, values = read_mail_settings(conn, secret_key)
        assert values["ses_secret_access_key"] == "ses-secret-test"
        conn.execute("UPDATE settings SET value = 'smtp' WHERE key = 'mail_provider'")
        assert read_mail_settings(conn, secret_key)[1]["smtp_password"] == "smtp-password-test"

    def test_an_smtp_port_is_read_back_as_the_number_it_is(
        self, app_factory, authed_client, conn, secret_key
    ):
        from mediaman.domain.mail.provider import read_mail_settings

        data = self._put_and_get(
            app_factory, authed_client, conn, {"mail_provider": "smtp", "smtp_port": "2525"}
        )
        assert data["smtp_port"] == 2525
        assert read_mail_settings(conn, secret_key)[1]["smtp_port"] == "2525"

    def test_mail_settings_left_blank_save(self, app_factory, authed_client, conn):
        blank = {
            "mail_provider": "",
            "ses_region": "",
            "ses_access_key_id": "",
            "ses_secret_access_key": "",
            "ses_from_address": "",
            "smtp_host": "",
            "smtp_port": "",
            "smtp_security": "",
            "smtp_username": "",
            "smtp_password": "",
            "smtp_from_address": "",
        }
        data = self._put_and_get(app_factory, authed_client, conn, blank)
        assert data.get("mail_provider") in (None, "")

    def test_put_persists_plex_libraries(self, app_factory, authed_client, conn):
        """plex_libraries (a list) round-trips correctly."""
        payload = {"plex_libraries": ["1", "2", "3"]}
        data = self._put_and_get(app_factory, authed_client, conn, payload)
        assert data.get("plex_libraries") == ["1", "2", "3"]

    @pytest.mark.parametrize(
        ("sent", "stored"),
        [
            # another page has since taken 1 and 3 out and put 4 in
            (["1", "2", "3"], ["2", "4"]),
            (["2", "3"], ["2", "4"]),
            (["2", "3", "5"], ["2", "4", "5"]),
            ([], ["4"]),
        ],
    )
    def test_put_does_to_the_stored_libraries_only_what_the_page_changed(
        self, app_factory, authed_client, conn, sent, stored
    ):
        """A selected library is scanned, so an old page may not select one again."""
        insert_settings(conn, plex_libraries='["2", "4"]')
        data = self._put_and_get(
            app_factory,
            authed_client,
            conn,
            {"plex_libraries": sent, "plex_libraries_base": ["1", "2", "3"]},
        )
        assert data["plex_libraries"] == stored
        assert "plex_libraries_base" not in data

    def test_put_replies_with_the_libraries_and_thresholds_now_stored(
        self, app_factory, authed_client, conn
    ):
        """A save is laid over what another page stored, so the page cannot tell the outcome alone."""
        movies = {"path": "/srv/movies", "threshold": 85}
        anime = {"path": "/srv/anime", "threshold": 90}
        insert_settings(conn, plex_libraries='["1", "4"]', disk_thresholds=json.dumps({"4": anime}))
        client = _client(app_factory, authed_client, conn)
        payload = {
            "plex_libraries": ["1", "2"],
            "plex_libraries_base": ["1"],
            "disk_thresholds": {"1": movies},
        }
        merged = client.put("/api/settings", json=payload).json()
        assert merged["plex_libraries"] == ["1", "4", "2"]
        assert merged["disk_thresholds"] == {"4": anime, "1": movies}
        # whatever was saved
        other = client.put("/api/settings", json={"grace_days": 20}).json()
        assert other["plex_libraries"] == merged["plex_libraries"]
        assert other["disk_thresholds"] == merged["disk_thresholds"]

    def test_put_persists_disk_thresholds(self, app_factory, authed_client, conn):
        """disk_thresholds (nested {lib_id: {path, threshold}}) round-trips."""
        payload = {
            "disk_thresholds": {
                "1": {"path": "/srv/movies", "threshold": 85},
                "2": {"path": "/srv/anime", "threshold": 90},
            }
        }
        data = self._put_and_get(app_factory, authed_client, conn, payload)
        assert data.get("disk_thresholds") == payload["disk_thresholds"]

    def test_put_stores_a_folder_whose_disk_cannot_be_read_yet(
        self, app_factory, authed_client, conn, tmp_path
    ):
        """A folder not mounted yet is saved: eviction leaves its disk alone until it can be read."""
        gone = str(tmp_path / "gone")
        client = _client(app_factory, authed_client, conn)
        sent = {"1": {"path": gone, "threshold": 0}}
        assert client.put("/api/settings", json={"disk_thresholds": sent}).status_code == 200
        assert client.get("/api/settings").json()["disk_thresholds"] == sent

    def test_put_saves_what_has_no_folder_to_read_and_what_does_not_send_one(
        self, app_factory, authed_client, conn, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
        gone = str(tmp_path / "gone")
        insert_settings(conn, disk_thresholds=json.dumps({"1": {"path": gone, "threshold": 80}}))
        client = _client(app_factory, authed_client, conn)

        assert client.put("/api/settings", json={"grace_days": 20}).status_code == 200
        empty = {"2": {"path": "", "threshold": 0}, "3": {"threshold": 0}}
        assert client.put("/api/settings", json={"disk_thresholds": empty}).status_code == 200
        assert client.get("/api/settings").json()["grace_days"] == 20

    @staticmethod
    def _put_thresholds(client):
        def put(thresholds, **others):
            resp = client.put("/api/settings", json={"disk_thresholds": thresholds, **others})
            assert resp.status_code == 200, resp.json()
            return client.get("/api/settings").json()["disk_thresholds"]

        return put

    def test_put_keeps_the_threshold_of_a_library_it_does_not_name(
        self, app_factory, authed_client, conn
    ):
        """A library without a threshold is always scanned, so a save may not lose one."""
        movies = {"path": "/srv/movies", "threshold": 85}
        anime = {"path": "/srv/anime", "threshold": 90}
        put = self._put_thresholds(_client(app_factory, authed_client, conn))
        put({"1": movies})
        both = put({"2": anime})
        assert both == {"1": movies, "2": anime}
        assert put({}) == both
        assert put(None, grace_days=20) == both

    def test_a_library_folder_that_cannot_be_read_is_refused_and_not_saved(
        self, app_factory, authed_client, conn, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
        (tmp_path / "movies").mkdir()
        client = _client(app_factory, authed_client, conn)
        typo = str(tmp_path / "movies-typo")

        resp = client.put("/api/settings", json={"disk_thresholds": {"1": {"path": typo}}})

        assert resp.status_code == 422
        body = resp.json()
        assert body["error"] == "disk_path_unreadable"
        assert body["detail"][0]["loc"] == ["body", "dt-path-1"]
        assert typo in body["message"]
        assert client.get("/api/settings").json().get("disk_thresholds") in ({}, None)
        good = {"1": {"path": str(tmp_path / "movies")}}
        assert client.put("/api/settings", json={"disk_thresholds": good}).status_code == 200

    def test_put_that_clears_nothing_leaves_unreadable_thresholds_alone(
        self, app_factory, authed_client, conn
    ):
        """No folder is read while they cannot be read: clearing nothing does not mend them."""
        insert_settings(conn, disk_thresholds="[1]", plex_libraries='["1"]')
        put = self._put_thresholds(_client(app_factory, authed_client, conn))
        assert put({"1": None}) == [1]

    @pytest.mark.parametrize(
        ("selected", "others"),
        [
            ('["1", "2"]', {}),
            # a library the same save takes out needs no limit
            (
                '["1", "2", "3"]',
                {"plex_libraries": ["1", "2"], "plex_libraries_base": ["1", "2", "3"]},
            ),
        ],
    )
    def test_put_mends_unreadable_thresholds_with_the_folders_sent(
        self, app_factory, authed_client, conn, selected, others
    ):
        insert_settings(conn, plex_libraries=selected, disk_thresholds='"odd"')
        put = self._put_thresholds(_client(app_factory, authed_client, conn))
        both = {"1": {"path": "/a", "threshold": 80}, "2": {"path": "/b", "threshold": 70}}
        assert put(both, **others) == both

    @pytest.mark.parametrize("cleared", [None, {}, {"path": "", "threshold": 0}])
    def test_put_removes_a_threshold_that_was_cleared(
        self, app_factory, authed_client, conn, cleared
    ):
        kept = {"path": "/srv/anime", "threshold": 90}
        put = self._put_thresholds(_client(app_factory, authed_client, conn))
        put({"1": {"path": "/srv/movies", "threshold": 85}, "2": kept})
        assert put({"1": cleared}) == {"2": kept}

    def test_put_rejects_unknown_key_with_422(self, app_factory, authed_client, conn):
        """Unknown key must be rejected at the Pydantic layer (HTTP 422)."""
        client = _client(app_factory, authed_client, conn)
        resp = client.put("/api/settings", json={"not_a_real_setting": "oops"})
        assert resp.status_code == 422

    def test_put_rejects_crlf_in_plain_string(self, app_factory, authed_client, conn):
        """CR/LF in a plain string field must be rejected (HTTP 422)."""
        client = _client(app_factory, authed_client, conn)
        resp = client.put(
            "/api/settings",
            json={"scan_day": "Monday\r\nX-Injected: evil"},
        )
        assert resp.status_code == 422

    def test_put_rejects_crlf_in_api_key(self, app_factory, authed_client, conn):
        """CR/LF in a secret field must be rejected (HTTP 422)."""
        client = _client(app_factory, authed_client, conn)
        resp = client.put(
            "/api/settings",
            json={"openai_api_key": "sk-valid\nevil"},
        )
        assert resp.status_code == 422

    def test_put_rejects_invalid_timezone(self, app_factory, authed_client, conn):
        """An unrecognised IANA timezone must be rejected (HTTP 422)."""
        client = _client(app_factory, authed_client, conn)
        resp = client.put(
            "/api/settings",
            json={"scan_timezone": "Moon/FarSide"},
        )
        assert resp.status_code == 422

    def test_put_out_of_range_day_setting_names_field_and_range(
        self, app_factory, authed_client, conn
    ):
        """The Settings page shows the 422 detail as the reason a save failed,
        so it must say which setting is wrong and what range it accepts."""
        client = _client(app_factory, authed_client, conn)
        resp = client.put("/api/settings", json={"grace_days": 0})
        assert resp.status_code == 422
        (error,) = resp.json()["detail"]
        assert error["loc"] == ["body", "grace_days"]
        assert "Grace period" in error["msg"]
        assert "1 and 90" in error["msg"]
        assert conn.execute("SELECT 1 FROM settings WHERE key = 'grace_days'").fetchone() is None

    def test_put_rejects_openai_model_outside_allowlist(self, app_factory, authed_client, conn):
        """openai_model must reject anything outside the fixed allowlist (HTTP 422).

        Defence-in-depth — the UI ``<select>`` is the primary constraint
        but the API cannot trust the client.
        """
        client = _client(app_factory, authed_client, conn)
        resp = client.put("/api/settings", json={"openai_model": "gpt-evil"})
        assert resp.status_code == 422

    @pytest.mark.parametrize("sent", ["gpt-6.3-astra", "gpt-6.2-astra"])
    def test_put_saves_astra_as_the_latest_one(self, app_factory, authed_client, conn, sent):
        client = _client(app_factory, authed_client, conn)
        assert client.put("/api/settings", json={"openai_model": sent}).status_code == 200
        assert client.get("/api/settings").json()["openai_model"] == "gpt-6.3-astra"

    @pytest.mark.parametrize(("value", "status"), [("gpt-evil", 422), ("", 200)])
    def test_put_takes_the_search_model_only_from_the_allowlist_or_empty(
        self, app_factory, authed_client, conn, value, status
    ):
        client = _client(app_factory, authed_client, conn)
        resp = client.put("/api/settings", json={"openai_search_model": value})
        assert resp.status_code == status
        if status == 200:
            assert client.get("/api/settings").json().get("openai_search_model") == ""

    def test_put_with_only_model_change_preserves_existing_api_key(
        self, app_factory, authed_client, conn
    ):
        """Saving only the model with the API-key field as '****' must NOT clobber
        the stored OpenAI key.

        The settings page renders the saved key as the ``****`` sentinel and
        the write layer skips that row when the posted value equals the
        sentinel (repository/settings.py:204-206). This test pins that the
        invariant survives the new model field being saved alongside.
        """
        client = _client(app_factory, authed_client, conn)

        # Seed an existing OpenAI key.
        seed = client.put(
            "/api/settings",
            json={"openai_api_key": "sk-original-key-do-not-clobber"},
        )
        assert seed.status_code == 200, seed.json()

        # Change ONLY the model; the API-key field still posts the sentinel.
        change = client.put(
            "/api/settings",
            json={"openai_model": "gpt-6-luna", "openai_api_key": "****"},
        )
        assert change.status_code == 200, change.json()

        # The stored key must still decrypt to the original value, not be
        # blanked or overwritten with the sentinel.
        from mediaman.domain.ai.client import get_openai_key

        config = client.app.state.config  # type: ignore[attr-defined]
        stored = get_openai_key(conn, secret_key=config.secret_key)
        assert stored == "sk-original-key-do-not-clobber"

        # And the model must have been persisted.
        get_resp = client.get("/api/settings")
        assert get_resp.status_code == 200
        assert get_resp.json().get("openai_model") == "gpt-6-luna"

    def test_put_rejects_library_sync_interval_out_of_range(self, app_factory, authed_client, conn):
        """library_sync_interval outside 0–1440 minutes must be rejected (HTTP 422)."""
        client = _client(app_factory, authed_client, conn)
        resp = client.put("/api/settings", json={"library_sync_interval": 1441})
        assert resp.status_code == 422

    def test_a_cleared_schedule_input_keeps_the_stored_value_and_saves_the_rest(
        self, app_factory, authed_client, conn
    ):
        client = _client(app_factory, authed_client, conn)
        assert client.put("/api/settings", json={"scan_time": "07:15"}).status_code == 200

        resp = client.put(
            "/api/settings",
            json={"scan_day": "", "scan_time": "", "nzbget_username": "nzbuser", "grace_days": 14},
        )

        assert resp.status_code == 200
        data = client.get("/api/settings").json()
        assert data["scan_time"] == "07:15"
        assert data["nzbget_username"] == "nzbuser"
        assert data["grace_days"] == 14

    @pytest.mark.parametrize(("key", "value"), [("scan_time", "25:99"), ("scan_day", "monday")])
    def test_put_refuses_a_schedule_value_the_scheduler_cannot_parse(
        self, app_factory, authed_client, conn, key, value
    ):
        client = _client(app_factory, authed_client, conn)

        resp = client.put("/api/settings", json={key: value})

        assert resp.status_code == 422
        assert conn.execute("SELECT 1 FROM settings WHERE key = ?", (key,)).fetchone() is None


class TestSettingsPutReschedulesRunningScheduler:
    """A saved schedule change must reach the live scheduler, not wait for a restart."""

    @pytest.fixture
    def scheduler(self):
        from mediaman.domain.library.scanner import scheduler as sched

        running = sched.start_scheduler(
            scan_fn=lambda: None,
            hour=9,
            minute=0,
            sync_fn=lambda: None,
            sync_interval_minutes=30,
            secret_key="k",
        )
        yield running
        sched.stop_scheduler()

    @staticmethod
    def _cron_field(job, name):
        return str(next(f for f in job.trigger.fields if f.name == name))

    def test_new_scan_time_moves_the_weekly_scan(self, app_factory, authed_client, conn, scheduler):
        client = _client(app_factory, authed_client, conn)

        resp = client.put("/api/settings", json={"scan_time": "14:30"})

        assert resp.status_code == 200
        job = scheduler.get_job("weekly_scan")
        assert self._cron_field(job, "hour") == "14"
        assert self._cron_field(job, "minute") == "30"

    def test_new_timezone_alone_moves_the_weekly_scan(
        self, app_factory, authed_client, conn, scheduler
    ):
        client = _client(app_factory, authed_client, conn)

        resp = client.put("/api/settings", json={"scan_timezone": "Asia/Tokyo"})

        assert resp.status_code == 200
        assert str(scheduler.get_job("weekly_scan").trigger.timezone) == "Asia/Tokyo"

    def test_disabling_library_sync_removes_the_job_and_enabling_adds_it_back(
        self, app_factory, authed_client, conn, scheduler
    ):
        client = _client(app_factory, authed_client, conn)

        client.put("/api/settings", json={"library_sync_interval": 0})
        assert scheduler.get_job("library_sync") is None
        assert scheduler.get_job("weekly_scan") is not None

        client.put("/api/settings", json={"library_sync_interval": 15})
        assert scheduler.get_job("library_sync").trigger.interval.total_seconds() == 15 * 60

    def test_unrelated_setting_leaves_the_schedule_alone(
        self, app_factory, authed_client, conn, scheduler
    ):
        client = _client(app_factory, authed_client, conn)
        before = scheduler.get_job("weekly_scan")

        resp = client.put("/api/settings", json={"grace_days": 14})

        assert resp.status_code == 200
        assert scheduler.get_job("weekly_scan").trigger is before.trigger

    def test_saving_the_page_unchanged_keeps_the_library_sync_countdown(
        self, app_factory, authed_client, conn, scheduler
    ):
        client = _client(app_factory, authed_client, conn)
        page_payload = {
            "scan_day": "mon",
            "scan_time": "09:00",
            "scan_timezone": "UTC",
            "library_sync_interval": "30",
            "grace_days": 14,
        }
        assert client.put("/api/settings", json=page_payload).status_code == 200
        next_sync = scheduler.get_job("library_sync").next_run_time

        resp = client.put("/api/settings", json=page_payload)

        assert resp.status_code == 200
        assert scheduler.get_job("library_sync").next_run_time == next_sync

    def test_new_scan_time_keeps_the_library_sync_countdown(
        self, app_factory, authed_client, conn, scheduler
    ):
        client = _client(app_factory, authed_client, conn)
        next_sync = scheduler.get_job("library_sync").next_run_time

        client.put("/api/settings", json={"scan_time": "14:30"})

        assert scheduler.get_job("library_sync").next_run_time == next_sync

    def test_a_failing_reschedule_does_not_undo_the_save(
        self, app_factory, authed_client, conn, scheduler
    ):
        import sqlite3

        client = _client(app_factory, authed_client, conn)

        with patch(
            "mediaman.web.routes.settings.api.reschedule_scan_jobs",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            resp = client.put("/api/settings", json={"scan_time": "14:30"})

        assert resp.status_code == 200
        row = conn.execute("SELECT value FROM settings WHERE key = 'scan_time'").fetchone()
        assert row["value"] == "14:30"

    def test_a_save_that_changes_nothing_still_applies_a_schedule_the_live_jobs_missed(
        self, app_factory, authed_client, conn, scheduler
    ):
        """An overlapping save can commit a time without applying it; the next save must."""
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) "
            "VALUES ('scan_time', '14:30', 0, '2026-01-01T00:00:00+00:00')"
        )
        conn.commit()
        client = _client(app_factory, authed_client, conn)

        client.put("/api/settings", json={"scan_time": "14:30"})

        assert self._cron_field(scheduler.get_job("weekly_scan"), "hour") == "14"

    def test_saving_a_schedule_with_no_scheduler_running_still_succeeds(
        self, app_factory, authed_client, conn
    ):
        client = _client(app_factory, authed_client, conn)

        resp = client.put("/api/settings", json={"scan_time": "14:30"})

        assert resp.status_code == 200
        assert resp.json()["written"] == ["scan_time"]


class TestApiTestServiceOpenAiTmdbOmdb:
    """api_test_service for openai/tmdb/omdb must use SafeHTTPClient and
    validate API-key character set before placing the key in a header."""

    def _store_setting(self, conn, key, value):
        from datetime import datetime

        now = datetime.now(UTC).isoformat()
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value, encrypted=0, updated_at=excluded.updated_at",
            (key, value, now),
        )
        conn.commit()

    def test_openai_missing_key_returns_error(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)
        resp = client.post("/api/settings/test/openai")
        assert resp.status_code == 200
        assert resp.json()["ok"] is False
        assert "required" in resp.json()["error"].lower()
        assert resp.json()["message"] == resp.json()["error"]

    def test_tmdb_missing_key_returns_error(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)
        resp = client.post("/api/settings/test/tmdb")
        assert resp.status_code == 200
        assert resp.json()["ok"] is False

    def test_omdb_missing_key_returns_error(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)
        resp = client.post("/api/settings/test/omdb")
        assert resp.status_code == 200
        assert resp.json()["ok"] is False

    def test_openai_invalid_key_charset_rejected(self, app_factory, authed_client, conn):
        """Non-ASCII characters in an OpenAI key must be caught before the header is set."""
        self._store_setting(conn, "openai_api_key", "sk-\x00evil")
        client = _client(app_factory, authed_client, conn)
        resp = client.post("/api/settings/test/openai")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is False
        assert "auth_failed" in data["error"]

    def test_tmdb_invalid_key_charset_rejected(self, app_factory, authed_client, conn):
        self._store_setting(conn, "tmdb_read_token", "bad\nevil")
        client = _client(app_factory, authed_client, conn)
        resp = client.post("/api/settings/test/tmdb")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is False
        assert "auth_failed" in data["error"]

    def test_omdb_invalid_key_charset_rejected(self, app_factory, authed_client, conn):
        self._store_setting(conn, "omdb_api_key", "bad\x00key")
        client = _client(app_factory, authed_client, conn)
        resp = client.post("/api/settings/test/omdb")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is False
        assert "auth_failed" in data["error"]

    def _omdb_answer(self, app_factory, authed_client, conn, payload):
        from unittest.mock import MagicMock, patch

        self._store_setting(conn, "omdb_api_key", "omdbkey1234")
        client = _client(app_factory, authed_client, conn)
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = payload
        mock_resp.headers = {}
        with patch("mediaman.platform.http.client._core._dispatch", return_value=mock_resp):
            return client.post("/api/settings/test/omdb")

    def test_a_good_omdb_test_clears_the_refusal_of_that_key(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        from mediaman.domain.library.metadata import omdb

        monkeypatch.setattr(omdb, "_refused", ("omdbkey1234", omdb._clock() + 3600))

        resp = self._omdb_answer(app_factory, authed_client, conn, {"Response": "True"})

        assert resp.json()["ok"] is True
        assert not omdb.is_key_refused("omdbkey1234")

    def test_omdb_error_sentence_is_sent_as_message_too(self, app_factory, authed_client, conn):
        resp = self._omdb_answer(
            app_factory,
            authed_client,
            conn,
            {"Response": "False", "Error": "Invalid API key!"},
        )
        assert resp.json() == {
            "ok": False,
            "error": "Invalid API key!",
            "message": "Invalid API key!",
        }

    def test_omdb_without_error_sentence_sends_code_only(self, app_factory, authed_client, conn):
        resp = self._omdb_answer(app_factory, authed_client, conn, {"Response": "False"})
        data = resp.json()
        assert data["ok"] is False
        assert set(data) == {"ok", "error", "message"}
        assert data["error"] == "auth_failed"
        assert "rejected" in data["message"]

    def test_openai_success_via_safe_http_client(self, app_factory, authed_client, conn):
        """A 200 from the SafeHTTPClient returns ok=True."""
        self._store_setting(conn, "openai_api_key", "sk-validkey1234")
        client = _client(app_factory, authed_client, conn)

        from unittest.mock import MagicMock, patch

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp._content = b"{}"
        mock_resp._content_consumed = True
        mock_resp.headers = {}

        with patch("mediaman.platform.http.client._core._dispatch", return_value=mock_resp):
            resp = client.post("/api/settings/test/openai")

        assert resp.json()["ok"] is True

    def test_openai_auth_failure_classified(self, app_factory, authed_client, conn):
        """A 401 from the backend must be classified as auth_failed."""
        self._store_setting(conn, "openai_api_key", "sk-badkey9999")
        client = _client(app_factory, authed_client, conn)

        from unittest.mock import patch

        from mediaman.platform.http import SafeHTTPError

        with patch(
            "mediaman.platform.http.client._core._dispatch",
            side_effect=SafeHTTPError(401, "Unauthorized", "https://api.openai.com/v1/models"),
        ):
            resp = client.post("/api/settings/test/openai")

        data = resp.json()
        assert data["ok"] is False
        assert "auth_failed" in data["error"]

    def test_openai_connection_error_classified(self, app_factory, authed_client, conn):
        self._store_setting(conn, "openai_api_key", "sk-goodkey1234")
        client = _client(app_factory, authed_client, conn)

        from unittest.mock import patch

        from mediaman.platform.http import SafeHTTPError

        with patch(
            "mediaman.platform.http.client._core._dispatch",
            side_effect=SafeHTTPError(
                0, "transport error: ConnectionError", "https://api.openai.com/v1/models"
            ),
        ):
            resp = client.post("/api/settings/test/openai")

        data = resp.json()
        assert data["ok"] is False
        assert "connection_refused" in data["error"]

    def test_openai_ssrf_classified(self, app_factory, authed_client, conn):
        """SSRF guard refusal must surface as ssrf_refused."""
        self._store_setting(conn, "openai_api_key", "sk-goodkey1234")
        client = _client(app_factory, authed_client, conn)

        from unittest.mock import patch

        from mediaman.platform.http import SafeHTTPError

        with patch(
            "mediaman.platform.http.client._core._dispatch",
            side_effect=SafeHTTPError(
                0, "refused by SSRF guard", "https://api.openai.com/v1/models"
            ),
        ):
            resp = client.post("/api/settings/test/openai")

        data = resp.json()
        assert data["ok"] is False
        assert "ssrf_refused" in data["error"]


class TestTesterFailureMessages:
    """Every failed connection test carries a plain message that tells the failure kinds apart,
    beside the machine code the page does not show."""

    @pytest.mark.parametrize(
        ("raised", "code", "words"),
        [
            (SafeHTTPError(401, "Unauthorized", "u"), "auth_failed", "rejected"),
            (SafeHTTPError(0, "refused by SSRF guard", "u"), "ssrf_refused", "allowed"),
            (SafeHTTPError(0, "transport error: timeout", "u"), "timeout", "in time"),
            (
                SafeHTTPError(0, "transport error: ConnectionError", "u"),
                "connection_refused",
                "reach",
            ),
            (SafeHTTPError(500, "boom", "u"), "other: HTTP 500", "HTTP 500"),
        ],
    )
    def test_each_failure_kind_has_its_own_message(
        self, app_factory, authed_client, conn, raised, code, words
    ):
        insert_settings(conn, openai_api_key="sk-goodkey1234")
        client = _client(app_factory, authed_client, conn)
        with patch("mediaman.platform.http.client._core._dispatch", side_effect=raised):
            data = client.post("/api/settings/test/openai").json()
        assert data["ok"] is False
        assert data["error"] == code
        assert words in data["message"]

    def test_invalid_key_characters_have_a_message(self, app_factory, authed_client, conn):
        insert_settings(conn, tmdb_read_token="bad\nevil")
        client = _client(app_factory, authed_client, conn)
        data = client.post("/api/settings/test/tmdb").json()
        assert data["ok"] is False
        assert data["error"].startswith("auth_failed")
        assert "characters" in data["message"]

    def test_plex_transport_failures_have_a_message(self, app_factory, authed_client, conn):
        insert_settings(conn, plex_url="http://plex:32400", plex_token="tok")
        client = _client(app_factory, authed_client, conn)
        with patch(
            "mediaman.domain.library.metadata.plex.PlexClient",
            side_effect=requests.Timeout("timed out"),
        ):
            data = client.post("/api/settings/test/plex").json()
        assert data["ok"] is False
        assert data["error"] == "timeout"
        assert "in time" in data["message"]

    def test_a_cap_timeout_has_the_same_message_as_a_tester_timeout(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        import threading

        from mediaman.web.routes.settings import api as settings_api

        def slow_tester(_settings):
            threading.Event().wait(timeout=0.3)
            return JSONResponse({"ok": True})

        monkeypatch.setattr(settings_api, "_TESTER_TIMEOUT_SECONDS", 0.1)
        monkeypatch.setitem(settings_api._SERVICE_TESTERS, "plex", slow_tester)
        client = _client(app_factory, authed_client, conn)

        data = client.post("/api/settings/test/plex").json()
        assert data["ok"] is False
        assert data["error"] == "timeout"
        assert "in time" in data["message"]

    def test_an_unreadable_saved_key_says_to_save_it_again(self, app_factory, authed_client, conn):
        ct = encrypt_value("tok", "fedcba9876543210" * 4, conn=conn, aad=b"plex_token")
        insert_settings(conn, plex_url="http://plex:32400")
        insert_settings(conn, plex_token=ct, encrypted=1)
        client = _client(app_factory, authed_client, conn)

        resp = client.post("/api/settings/test/plex")
        data = resp.json()
        assert resp.status_code == 200
        assert data["ok"] is False
        assert data["error"] == "decrypt_failed: plex_token"
        assert "Save it again" in data["message"]


class TestEmailTester:
    """The Email card's check, for the provider chosen."""

    _SES = {
        "mail_provider": "ses",
        "ses_region": "eu-west-1",
        "ses_access_key_id": "AKIAIOSFODNN7EXAMPLE",
        "ses_secret_access_key": "ses-secret-test",
        "ses_from_address": "media@example.com",
    }
    _SMTP = {
        "mail_provider": "smtp",
        "smtp_host": "smtp.example.com",
        "smtp_port": 2525,
        "smtp_from_address": "media@example.com",
    }

    def _test(self, app_factory, authed_client, conn, **settings):
        insert_settings(conn, **settings)
        client = _client(app_factory, authed_client, conn)
        return client.post("/api/settings/test/email").json()

    def test_ses_passes_when_amazon_takes_the_key_and_refuses_the_empty_request(
        self, app_factory, authed_client, conn, fake_http, fake_response
    ):
        no_content = (
            '{"message":"1 validation error detected: Value at \'content\' failed to satisfy '
            'constraint: Member must not be null"}'
        )
        fake_http.queue("POST", fake_response(status=400, text=no_content))
        data = self._test(app_factory, authed_client, conn, **self._SES)
        assert data["ok"] is True
        assert "keys and the region" in data["message"]
        assert "first email" in data["message"]
        [(method, url, kwargs)] = fake_http.calls
        assert (method, url) == (
            "POST",
            "https://email.eu-west-1.amazonaws.com/v2/email/outbound-emails",
        )
        assert kwargs["data"] == b"{}"

    def test_ses_with_a_refused_key_fails(
        self, app_factory, authed_client, conn, fake_http, fake_response
    ):
        body = '{"message":"The security token included in the request is invalid."}'
        fake_http.queue("POST", fake_response(status=403, text=body))
        data = self._test(app_factory, authed_client, conn, **self._SES)
        assert (data["ok"], data["error"]) == (False, "auth_failed")
        assert data["message"] == "Amazon SES doesn’t know this access key ID."

    def test_ses_with_another_400_fails_with_what_ses_said(
        self, app_factory, authed_client, conn, fake_http, fake_response
    ):
        fake_http.queue("POST", fake_response(status=400, text='{"message":"Account paused"}'))
        data = self._test(app_factory, authed_client, conn, **self._SES)
        assert (data["ok"], data["error"]) == (False, "other: HTTP 400")
        assert data["message"] == "Amazon SES answered HTTP 400: Account paused"

    def test_ses_not_set_up_names_what_it_needs(self, app_factory, authed_client, conn):
        data = self._test(
            app_factory, authed_client, conn, **{**self._SES, "ses_secret_access_key": ""}
        )
        assert data["ok"] is False
        assert "secret access key" in data["error"]

    def test_ses_with_a_region_that_is_none_says_so(self, app_factory, authed_client, conn):
        data = self._test(
            app_factory, authed_client, conn, **{**self._SES, "ses_region": "nowhere-1"}
        )
        assert (data["ok"], data["error"]) == (False, "invalid_settings")

    def test_smtp_passes_when_the_server_answers(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        from mediaman.domain.mail import smtp

        seen = []
        monkeypatch.setattr(smtp.SmtpClient, "check_reachable", lambda self: seen.append(self))
        data = self._test(app_factory, authed_client, conn, **self._SMTP)
        assert data == {"ok": True}
        assert (seen[0]._port, seen[0]._security) == (2525, "starttls")

    @pytest.mark.parametrize(
        ("cause", "code"),
        [
            (smtplib.SMTPAuthenticationError(535, b"no"), "auth_failed"),
            (TimeoutError("timed out"), "timeout"),
            (ssl.SSLCertVerificationError("bad cert"), "tls_failed"),
            (smtplib.SMTPNotSupportedError("no STARTTLS"), "not_supported"),
            (ConnectionRefusedError("refused"), "connection_refused"),
            (None, "ssrf_refused"),
            ("host not found", "host_not_found"),
        ],
    )
    def test_smtp_failures_are_told_apart(
        self, app_factory, authed_client, conn, monkeypatch, cause, code
    ):
        from mediaman.domain.mail import smtp
        from mediaman.domain.mail.sending import MailTransportError

        def fail(self):
            if cause is None:
                raise MailTransportError("refused by SSRF guard")
            if isinstance(cause, str):
                raise MailTransportError(cause)
            raise MailTransportError(type(cause).__name__) from cause

        monkeypatch.setattr(smtp.SmtpClient, "check_reachable", fail)
        data = self._test(app_factory, authed_client, conn, **self._SMTP)
        assert (data["ok"], data["error"]) == (False, code)
        assert data["message"]


class TestSettingsTestServiceRateLimit:
    """Service-test endpoint must be admin-keyed rate-limited so a leaked
    session cookie cannot chain test calls to flood Plex / Mailgun."""

    def test_eleventh_call_in_window_is_429(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)
        # Limiter is 10/min — eleventh call must be throttled.
        # Clear the result cache between calls so each one hits the
        # tester (and therefore the limiter) rather than returning the
        # cached 200 — the cache short-circuits limiter accounting by
        # design.
        for _ in range(10):
            TEST_CACHE.clear()
            resp = client.post("/api/settings/test/openai")
            assert resp.status_code == 200
        TEST_CACHE.clear()
        resp = client.post("/api/settings/test/openai")
        assert resp.status_code == 429


class TestSettingsTestServiceTimeout:
    """Each tester runs under a hard wall-clock cap so an unreachable
    Plex cannot pin the request thread for 35+ seconds."""

    def test_long_running_tester_returns_timeout(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        import threading

        from mediaman.web.routes.settings import api as settings_api

        def slow_tester(_settings):
            # Block long enough that the production timeout (0.1 s) fires
            # before this returns, but exit promptly so the ThreadPoolExecutor
            # shutdown does not stall the test.  0.3 s is 3× the cap —
            # generous margin without adding real wall-clock cost.
            threading.Event().wait(timeout=0.3)
            from fastapi.responses import JSONResponse

            return JSONResponse({"ok": True})

        # ``_run_tester_with_timeout`` reads the cap from its own module
        # (``settings.api``); patch it there.
        monkeypatch.setattr(settings_api, "_TESTER_TIMEOUT_SECONDS", 0.1)
        monkeypatch.setitem(TESTERS, "plex", slow_tester)

        client = _client(app_factory, authed_client, conn)

        resp = client.post("/api/settings/test/plex")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is False
        assert data["error"] == "timeout"

    def test_timed_out_test_is_not_cached(self, app_factory, authed_client, conn, monkeypatch):
        import threading

        from fastapi.responses import JSONResponse

        from mediaman.web.routes.settings import api as settings_api

        calls = []

        def tester(_settings):
            calls.append(1)
            if len(calls) == 1:
                threading.Event().wait(timeout=0.3)
            return JSONResponse({"ok": True})

        monkeypatch.setattr(settings_api, "_TESTER_TIMEOUT_SECONDS", 0.1)
        monkeypatch.setitem(TESTERS, "plex", tester)
        client = _client(app_factory, authed_client, conn)

        first = client.post("/api/settings/test/plex")
        second = client.post("/api/settings/test/plex")

        assert first.json()["ok"] is False
        assert first.json()["error"] == "timeout"
        assert second.json() == {"ok": True}
        assert len(calls) == 2

    def test_hung_tester_does_not_hold_the_response_past_the_cap(self, monkeypatch):
        import threading
        import time

        from fastapi.responses import JSONResponse

        from mediaman.web.routes.settings import api as settings_api

        release = threading.Event()

        def hung_tester(_settings):
            release.wait(timeout=5)
            return JSONResponse({"ok": True})

        monkeypatch.setattr(settings_api, "_TESTER_TIMEOUT_SECONDS", 0.1)
        try:
            start = time.monotonic()
            resp = settings_api._run_tester_with_timeout("plex", hung_tester, {})
            elapsed = time.monotonic() - start
        finally:
            release.set()

        assert elapsed < 1.0
        body = json.loads(bytes(resp.body))
        assert body["ok"] is False
        assert set(body) == {"ok", "error", "message"}
        assert body["error"] == "timeout"


class TestSettingsTestServiceScopedDecryption:
    """A single-service test must NOT decrypt every other secret in
    the DB. The route restricts ``_load_settings`` to the keys that
    tester actually needs."""

    def test_openai_test_does_not_touch_plex_token(
        self, app_factory, authed_client, conn, secret_key, monkeypatch
    ):
        """Patch the decrypt function and assert it's only called for
        ``openai_api_key`` when the openai tester runs."""
        from datetime import datetime

        # Seed a real encrypted plex_token + openai_api_key so the test
        # can prove only one is touched.
        now = datetime.now(UTC).isoformat()
        ct_plex = encrypt_value("plex-secret", secret_key, conn=conn, aad=b"plex_token")
        ct_openai = encrypt_value("sk-openai", secret_key, conn=conn, aad=b"openai_api_key")
        insert_settings(conn, plex_token=ct_plex, encrypted=1, updated_at=now)
        insert_settings(conn, openai_api_key=ct_openai, encrypted=1, updated_at=now)

        # Decryption now happens inside web.repository.settings — patch the
        # name on that module so the recording callable intercepts the call.
        from mediaman.web.repository import settings as settings_repo

        seen_keys: list[bytes] = []
        original_decrypt = settings_repo.decrypt_value

        def recording_decrypt(value, sk, *, conn=None, aad=None):
            if aad is not None:
                seen_keys.append(aad)
            return original_decrypt(value, sk, conn=conn, aad=aad)

        monkeypatch.setattr(settings_repo, "decrypt_value", recording_decrypt)

        client = _client(app_factory, authed_client, conn)

        # Stub the actual SafeHTTP call so we don't hit the network.
        with patch(
            "mediaman.platform.http.client._core._dispatch",
            return_value=MagicMock(status_code=200, headers={}, content=b"{}"),
        ):
            resp = client.post("/api/settings/test/openai")
        assert resp.status_code == 200

        # The openai tester only needs openai_api_key. plex_token
        # MUST NOT have been decrypted.
        assert b"plex_token" not in seen_keys, (
            f"plex_token should not be decrypted by an openai test; saw aad={seen_keys}"
        )
        assert b"openai_api_key" in seen_keys


class TestSettingsLoadDistinguishesDecryptFromMissing:
    """``_load_settings`` must surface ``ConfigDecryptError`` for rows that
    exist but cannot be decrypted, so callers can distinguish "secret
    rotated" from "secret never set"."""

    def test_decrypt_failure_raises_config_decrypt_error(self, conn, secret_key):
        from datetime import datetime

        from mediaman.shared.settings_reader import ConfigDecryptError
        from mediaman.web.repository.settings import load_settings as _load_settings

        # Write a ciphertext encrypted under one key, then attempt to
        # decrypt under a different key.
        other_key = "fedcba9876543210" * 4
        ct = encrypt_value("plex-secret", other_key, conn=conn, aad=b"plex_token")

        now = datetime.now(UTC).isoformat()
        insert_settings(conn, plex_token=ct, encrypted=1, updated_at=now)

        with pytest.raises(ConfigDecryptError):
            _load_settings(conn, secret_key, keys={"plex_token"})


class TestSettingsApiGetSkipsDecryption:
    """GET /api/settings should never attempt to decrypt secrets — they
    are masked as '****' regardless of plaintext, so the decryption
    cost is wasted and a needless plaintext exposure window."""

    def test_get_does_not_decrypt_secrets(
        self, app_factory, authed_client, conn, secret_key, monkeypatch
    ):
        from datetime import datetime

        # Decryption lives in web.repository.settings; patch the symbol there.
        from mediaman.web.repository import settings as settings_repo

        now = datetime.now(UTC).isoformat()
        ct = encrypt_value("very-secret", secret_key, conn=conn, aad=b"plex_token")
        insert_settings(conn, plex_token=ct, encrypted=1, updated_at=now)

        seen: list[bytes] = []
        original = settings_repo.decrypt_value

        def recording(value, sk, *, conn=None, aad=None):
            if aad is not None:
                seen.append(aad)
            return original(value, sk, conn=conn, aad=aad)

        monkeypatch.setattr(settings_repo, "decrypt_value", recording)

        client = _client(app_factory, authed_client, conn)

        resp = client.get("/api/settings")
        assert resp.status_code == 200
        assert resp.json().get("plex_token") == "****"
        assert b"plex_token" not in seen, (
            f"GET /api/settings should not decrypt secrets; saw {seen}"
        )


class TestSettingsClearSentinel:
    """Sending the ``__CLEAR__`` sentinel for a secret field deletes the
    row — without it, a stored credential cannot be erased through the
    UI."""

    def test_clear_sentinel_deletes_secret_row(self, app_factory, authed_client, conn):
        # Seed a stored secret.
        client = _client(app_factory, authed_client, conn, with_reauth=True)

        resp = client.put("/api/settings", json={"plex_token": "real-token-1234"})
        assert resp.status_code == 200
        row = conn.execute("SELECT value FROM settings WHERE key='plex_token'").fetchone()
        assert row is not None

        # Clear it.
        resp = client.put("/api/settings", json={"plex_token": "__CLEAR__"})
        assert resp.status_code == 200
        row = conn.execute("SELECT value FROM settings WHERE key='plex_token'").fetchone()
        assert row is None

    def test_clear_sentinel_requires_reauth(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn, with_reauth=False)

        resp = client.put("/api/settings", json={"plex_token": "__CLEAR__"})
        assert resp.status_code == 403


class TestSettingsThrottleAuditLog:
    """When the settings-write rate limiter fires, an audit row must be
    written so operators can see the throttled attempt — not just a log
    line in app stdout."""

    def test_throttled_write_records_security_event(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)

        # Burn through the burst window (20/min).
        for _ in range(20):
            resp = client.put("/api/settings", json={"scan_day": "mon"})
            assert resp.status_code == 200

        resp = client.put("/api/settings", json={"scan_day": "mon"})
        assert resp.status_code == 429

        rows = conn.execute(
            "SELECT action, detail FROM audit_log WHERE action = 'sec:settings.write.throttled'"
        ).fetchall()
        assert rows, "throttle path must write a security_event audit row"


class TestSsrfBlockedLogScrubs:
    """SSRF-blocked URLs must not be logged verbatim — userinfo and
    query strings can carry credentials and the candidate is
    user-controlled."""

    def test_userinfo_stripped_from_log(self, app_factory, authed_client, conn, caplog):
        # Force the URL into the SSRF-blocked path by stubbing
        # is_safe_outbound_url to refuse it.
        with patch("mediaman.web.routes.settings.core.is_safe_outbound_url", return_value=False):
            client = _client(app_factory, authed_client, conn)
            with caplog.at_level("WARNING"):
                resp = client.put(
                    "/api/settings",
                    json={"radarr_url": "http://admin:s3cr3t@evil.example.com/path?api_key=leaked"},
                )
        assert resp.status_code == 400

        joined = " ".join(rec.getMessage() for rec in caplog.records)
        # Neither the userinfo nor the query string can appear verbatim.
        assert "s3cr3t" not in joined
        assert "leaked" not in joined
        # Host should still be logged for triage value.
        assert "evil.example.com" in joined


class TestAutoAbandonSetting:
    """auto_abandon_enabled is the new boolean replacing the three count-based knobs."""

    def test_round_trip_enabled(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)
        put_resp = client.put("/api/settings", json={"auto_abandon_enabled": "true"})
        assert put_resp.status_code == 200, put_resp.json()
        response = client.get("/api/settings")
        assert response.status_code == 200
        # PUT stores the string "true"; json.loads("true") == True, so the GET
        # response deserialises the stored row back to a JSON boolean.
        assert response.json().get("auto_abandon_enabled") is True

    def test_default_when_unset(self, app_factory, authed_client, conn):
        # Fresh DB, no setting written — the route either omits the key or returns a falsy default.
        client = _client(app_factory, authed_client, conn)
        response = client.get("/api/settings")
        assert response.status_code == 200
        val = response.json().get("auto_abandon_enabled")
        assert val in (None, False, "false", "0", ""), f"unexpected default: {val!r}"

    def test_deprecated_keys_are_rejected(self, app_factory, authed_client, conn):
        # The three legacy keys are not fields of SettingsUpdate (extra="forbid"),
        # so sending them returns 422 — they are never persisted.
        client = _client(app_factory, authed_client, conn)
        for key in (
            "abandon_search_visible_at",
            "abandon_search_escalate_at",
            "abandon_search_auto_multiplier",
        ):
            response = client.put("/api/settings", json={key: 99})
            assert response.status_code == 422, (
                f"{key} should be rejected (422) after removal from SettingsUpdate"
            )


class TestAiLimits:
    @pytest.mark.parametrize(
        ("stored", "shown"),
        [
            ({}, (20, 100)),
            ({"ai_questions_per_day": "abc", "ai_everyone_per_day": ""}, (20, 100)),
            ({"ai_questions_per_day": "-4", "ai_everyone_per_day": "99999"}, (0, 500)),
            ({"ai_questions_per_day": "0", "ai_everyone_per_day": "7"}, (0, 7)),
        ],
    )
    def test_the_page_shows_the_limits_in_force(
        self, app_factory, authed_client, conn, templates_stub, stored, shown
    ):
        insert_settings(conn, **stored)
        app = app_factory(router, conn=conn, state_extras={"templates": templates_stub})
        found = authed_client(app, conn).get("/settings?pane=1").json()["settings"]
        assert (found["ai_questions_per_day"], found["ai_everyone_per_day"]) == shown

    @pytest.mark.parametrize(
        ("key", "high"), [("ai_questions_per_day", 200), ("ai_everyone_per_day", 500)]
    )
    @pytest.mark.parametrize("value", [-1, "high + 1", "", "ten", 1.5])
    def test_a_limit_out_of_bounds_or_no_whole_number_is_refused(
        self, app_factory, authed_client, conn, key, high, value
    ):
        client = _client(app_factory, authed_client, conn)
        value = high + 1 if value == "high + 1" else value
        assert client.put("/api/settings", json={key: value}).status_code == 422
        assert client.put("/api/settings", json={key: high}).status_code == 200
        assert client.get("/api/settings").json()[key] == high

    def test_a_change_of_a_limit_is_in_the_history_and_asks_for_no_password(
        self, app_factory, authed_client, conn
    ):
        client = _client(app_factory, authed_client, conn, with_reauth=False)
        assert client.put("/api/settings", json={"ai_questions_per_day": 0}).status_code == 200
        row = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:settings.write'"
        ).fetchone()
        assert "ai_questions_per_day" in row["detail"]


class TestAiOptions:
    def test_the_page_shows_each_option_in_force_held_to_its_range(
        self, app_factory, authed_client, conn, templates_stub
    ):
        insert_settings(conn, ai_picks_per_person="99", ai_people_per_scan="abc", ai_phrases="-3")
        app = app_factory(router, conn=conn, state_extras={"templates": templates_stub})
        found = authed_client(app, conn).get("/settings?pane=1").json()["settings"]
        assert (found["ai_picks_per_person"], found["ai_people_per_scan"], found["ai_phrases"]) == (
            40,
            10,
            0,
        )
        assert (found["ai_refresh_every_days"], found["ai_answer_titles"]) == (7, 24)

    @pytest.mark.parametrize(
        ("key", "low", "high"),
        [
            ("ai_picks_per_person", 6, 40),
            ("ai_people_per_scan", 1, 50),
            ("ai_refresh_every_days", 1, 30),
            ("ai_refreshes_per_day", 0, 50),
            ("ai_history_titles", 20, 100),
            ("ai_answer_titles", 8, 60),
            ("ai_phrases", 0, 12),
        ],
    )
    def test_an_option_outside_its_range_or_no_whole_number_is_refused(
        self, app_factory, authed_client, conn, key, low, high
    ):
        client = _client(app_factory, authed_client, conn)
        for value in (low - 1, high + 1, "", "ten", 1.5):
            assert client.put("/api/settings", json={key: value}).status_code == 422, value
        assert client.put("/api/settings", json={key: str(low)}).status_code == 200
        assert client.put("/api/settings", json={key: high}).status_code == 200
        assert client.get("/api/settings").json()[key] == high

    def test_how_often_picks_are_made_takes_only_the_choices_offered(
        self, app_factory, authed_client, conn
    ):
        client = _client(app_factory, authed_client, conn)
        for value in (0, 2, 5, 30, "", "weekly", True):
            assert client.put("/api/settings", json={"ai_picks_every_days": value}).status_code == (
                422
            ), value
        assert client.put("/api/settings", json={"ai_picks_every_days": "3"}).status_code == 200
        assert client.get("/api/settings").json()["ai_picks_every_days"] == 3

    def test_a_refused_option_names_its_range_in_words(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)
        detail = client.put("/api/settings", json={"ai_picks_per_person": 41}).json()["detail"]
        assert "between 6 and 40" in json.dumps(detail)


class TestCleanupSettings:
    """Cleanup's switch, reserve, daily limit and check: password-gated, and the check needs an *arr."""

    def _put(self, client, **body):
        return client.put("/api/settings", json=body)

    def test_a_change_asks_for_the_password(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn, with_reauth=False)
        for body in (
            {"eviction_mode": "off"},
            {"keep_free_gb": 30},
            {"daily_limit_gb": 500},
            {"daily_limit_on": False},
            {"evict_only_recoverable": False},
        ):
            resp = self._put(client, **body)
            assert resp.status_code == 403 and resp.json()["reauth_required"] is True, body

    def test_values_outside_their_range_are_refused(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)
        for body in (
            {"eviction_mode": "sometimes"},
            {"keep_free_gb": 0},
            {"keep_free_gb": 1001},
            {"daily_limit_gb": 9},
            {"daily_limit_gb": 10001},
        ):
            assert self._put(client, **body).status_code == 422, body

    def test_the_check_cannot_be_turned_on_with_no_radarr_or_sonarr(
        self, app_factory, authed_client, conn
    ):
        client = _client(app_factory, authed_client, conn)

        resp = self._put(client, evict_only_recoverable=True, keep_free_gb=30)

        assert resp.status_code == 422
        [refused] = resp.json()["detail"]
        assert refused["loc"] == ["body", "evict_only_recoverable"]
        assert resp.json()["error"] == "arr_not_configured"
        # nothing of the refused save is kept
        assert "keep_free_gb" not in client.get("/api/settings").json()
        # turning it off, or leaving it alone, is no business of Radarr's
        assert self._put(client, evict_only_recoverable=False).status_code == 200

    def test_the_check_can_be_turned_on_with_the_download_engine_on(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        client = _client(app_factory, authed_client, conn)

        resp = self._put(client, evict_only_recoverable=True, keep_free_gb=30)

        assert resp.status_code == 200

    def test_a_url_with_no_key_is_no_arr(self, app_factory, authed_client, conn):
        insert_settings(conn, radarr_url="http://radarr:7878", sonarr_api_key="enc", encrypted=1)
        client = _client(app_factory, authed_client, conn)
        assert self._put(client, evict_only_recoverable=True).status_code == 422

    def test_the_check_can_be_turned_on_once_an_arr_is_set_up(
        self, app_factory, authed_client, conn, secret_key
    ):
        insert_settings(conn, radarr_url="http://radarr:7878")
        insert_settings(
            conn,
            radarr_api_key=encrypt_value("key", secret_key, conn=conn, aad=b"radarr_api_key"),
            encrypted=1,
        )
        client = _client(app_factory, authed_client, conn)
        assert self._put(client, evict_only_recoverable=True).status_code == 200
        # a mask or a blank in the same save keeps what is stored
        both = self._put(client, evict_only_recoverable=True, radarr_api_key="****")
        assert both.status_code == 200 and "evict_only_recoverable" in both.json()["written"]

    def test_the_arr_the_same_save_sets_up_counts(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn)
        resp = self._put(
            client,
            evict_only_recoverable=True,
            sonarr_url="http://sonarr:8989",
            sonarr_api_key="a-new-key",
        )
        assert resp.status_code == 200, resp.json()

    def test_the_arr_the_same_save_removes_does_not_count(
        self, app_factory, authed_client, conn, secret_key
    ):
        insert_settings(conn, radarr_url="http://radarr:7878")
        insert_settings(
            conn,
            radarr_api_key=encrypt_value("key", secret_key, conn=conn, aad=b"radarr_api_key"),
            encrypted=1,
        )
        client = _client(app_factory, authed_client, conn)
        for removal in ({"radarr_api_key": "__CLEAR__"}, {"radarr_url": ""}):
            resp = self._put(client, evict_only_recoverable=True, **removal)
            assert resp.status_code == 422, removal


class TestSettingsTestResultCache:
    """Only a passing test is cached; a failure is re-run on the next press."""

    def test_failure_is_not_cached_so_a_recovered_service_passes(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        from fastapi.responses import JSONResponse

        results = [JSONResponse({"ok": False, "error": "down"}), JSONResponse({"ok": True})]
        monkeypatch.setitem(TESTERS, "plex", lambda _s: results.pop(0))
        client = _client(app_factory, authed_client, conn)

        assert client.post("/api/settings/test/plex").json()["ok"] is False
        assert client.post("/api/settings/test/plex").json()["ok"] is True

    def test_cached_success_replays_its_status_and_body(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        from fastapi.responses import JSONResponse

        calls = []

        def tester(_s):
            calls.append(1)
            return JSONResponse({"ok": True, "note": "x"}, status_code=202)

        monkeypatch.setitem(TESTERS, "plex", tester)
        client = _client(app_factory, authed_client, conn)

        first = client.post("/api/settings/test/plex")
        second = client.post("/api/settings/test/plex")

        assert len(calls) == 1
        assert (second.status_code, second.json()) == (first.status_code, first.json())
        assert second.status_code == 202


_TESTER_SETTINGS = {
    "sonarr": ("GET", {"sonarr_url": "http://sonarr.lan:8989", "sonarr_api_key": "sonarrkey123"}),
    "radarr": ("GET", {"radarr_url": "http://radarr.lan:7878", "radarr_api_key": "radarrkey123"}),
    "nzbget": ("POST", {"nzbget_url": "http://nzbget.lan:6789", "nzbget_password": "pw-secret"}),
    "mailgun": (
        "GET",
        {
            "mailgun_domain": "mg.example.com",
            "mailgun_api_key": "mgkey-secret-123",
            "mailgun_from_address": "no-reply@example.com",
        },
    ),
    "ses": (
        "POST",
        {
            "mail_provider": "ses",
            "ses_region": "eu-west-1",
            "ses_access_key_id": "AKIAEXAMPLEEXAMPLE00",
            "ses_secret_access_key": "ses-secret-123",
            "ses_from_address": "no-reply@example.com",
        },
    ),
}
# Email is one card, and one test, whichever provider sends it.
_TESTER_PATH = {"mailgun": "email", "ses": "email"}
_OK_BODY = {
    "sonarr": {"version": "4"},
    "radarr": {"version": "5"},
    "nzbget": {"result": {"ServerStandBy": False}},
    "mailgun": {"domain": {"name": "mg.example.com"}},
    "ses": {},
}


class TestConnectionTestsSayWhy:
    """The Sonarr, Radarr, NZBGet, Mailgun and Amazon SES tests name the cause of a failure."""

    @pytest.fixture(autouse=True)
    def _no_retry_wait(self, monkeypatch):
        monkeypatch.setattr("mediaman.platform.http.retry.time.sleep", lambda _: None)
        monkeypatch.setattr("mediaman.platform.http.retry.random.uniform", lambda _a, _b: 0.0)

    @staticmethod
    def _run(app_factory, authed_client, conn, fake_http, service):
        verb, settings = _TESTER_SETTINGS[service]
        insert_settings(conn, **settings)
        path = _TESTER_PATH.get(service, service)
        return verb, _client(app_factory, authed_client, conn).post(f"/api/settings/test/{path}")

    # Amazon SES's check passes only on one answer of its own; TestEmailTester has it.
    @pytest.mark.parametrize("service", [s for s in _TESTER_SETTINGS if s != "ses"])
    def test_success(self, app_factory, authed_client, conn, fake_http, fake_response, service):
        fake_http.default(fake_response(json_data=_OK_BODY[service]))
        _, resp = self._run(app_factory, authed_client, conn, fake_http, service)
        assert resp.json() == {"ok": True}

    @pytest.mark.parametrize("service", [s for s in _TESTER_SETTINGS if s != "ses"])
    @pytest.mark.parametrize("status", [401, 403])
    def test_rejected_credentials(
        self, app_factory, authed_client, conn, fake_http, fake_response, service, status
    ):
        fake_http.default(fake_response(status=status, text="denied"))
        _, resp = self._run(app_factory, authed_client, conn, fake_http, service)
        assert resp.json() == {
            "ok": False,
            "error": "auth_failed",
            "message": "The service rejected the credentials.",
        }

    @pytest.mark.parametrize("service", list(_TESTER_SETTINGS))
    def test_http_error(self, app_factory, authed_client, conn, fake_http, fake_response, service):
        fake_http.default(fake_response(status=500, text="boom"))
        _, resp = self._run(app_factory, authed_client, conn, fake_http, service)
        assert resp.json() == {
            "ok": False,
            "error": "other: HTTP 500",
            "message": "The service answered with an error (HTTP 500).",
        }

    @pytest.mark.parametrize("service", list(_TESTER_SETTINGS))
    def test_address_not_allowed(self, app_factory, authed_client, conn, fake_http, service):
        verb, _ = _TESTER_SETTINGS[service]
        fake_http.raise_on(
            verb, SafeHTTPError(0, "refused by SSRF guard", "http://169.254.169.254/")
        )
        _, resp = self._run(app_factory, authed_client, conn, fake_http, service)
        assert resp.json() == {
            "ok": False,
            "error": "ssrf_refused",
            "message": "That address isn’t allowed.",
        }

    @pytest.mark.parametrize("service", list(_TESTER_SETTINGS))
    def test_no_answer_in_time(self, app_factory, authed_client, conn, fake_http, service):
        verb, _ = _TESTER_SETTINGS[service]
        fake_http.raise_on(verb, requests.Timeout("secret-host timed out"))
        _, resp = self._run(app_factory, authed_client, conn, fake_http, service)
        assert resp.json() == {
            "ok": False,
            "error": "timeout",
            "message": "The service didn’t answer in time.",
        }

    @pytest.mark.parametrize("service", list(_TESTER_SETTINGS))
    def test_could_not_reach(self, app_factory, authed_client, conn, fake_http, service):
        verb, _ = _TESTER_SETTINGS[service]
        fake_http.raise_on(verb, requests.ConnectionError("secret-host refused"))
        _, resp = self._run(app_factory, authed_client, conn, fake_http, service)
        assert resp.json() == {
            "ok": False,
            "error": "connection_refused",
            "message": "Couldn’t reach the service.",
        }

    @pytest.mark.parametrize("service", list(_TESTER_SETTINGS))
    def test_a_bare_request_error_reads_as_unreachable_and_a_timeout_as_slow(
        self, app_factory, authed_client, conn, service
    ):
        client_cls = {
            "sonarr": "mediaman.domain.acquisition.base.ArrClient",
            "radarr": "mediaman.domain.acquisition.base.ArrClient",
            "nzbget": "mediaman.domain.downloads.nzbget.NzbgetClient",
            "mailgun": "mediaman.domain.mail.mailgun.MailgunClient",
            "ses": "mediaman.domain.mail.ses.SesClient",
        }[service]
        insert_settings(conn, **_TESTER_SETTINGS[service][1])
        client = _client(app_factory, authed_client, conn)
        for exc, code in (
            (requests.Timeout("x"), "timeout"),
            (requests.RequestException("x"), "connection_refused"),
        ):
            TEST_CACHE.clear()
            with patch(f"{client_cls}.check_reachable", side_effect=exc):
                resp = client.post(f"/api/settings/test/{_TESTER_PATH.get(service, service)}")
            assert resp.json()["error"] == code

    def test_nzbget_reply_that_is_not_nzbget_gets_its_own_sentence(
        self, app_factory, authed_client, conn, fake_http, fake_response
    ):
        fake_http.default(fake_response(json_data=["nope"]))
        _, resp = self._run(app_factory, authed_client, conn, fake_http, "nzbget")
        assert resp.json() == {
            "ok": False,
            "error": "bad_reply",
            "message": "The service sent a reply that wasn’t recognised.",
        }

    def test_nzbget_html_reply_is_not_recognised_rather_than_unreachable(
        self, app_factory, authed_client, conn, fake_http, fake_response
    ):
        reply = fake_response(text="<html>not nzbget</html>")

        def _not_json():
            raise requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)

        reply.json = _not_json
        fake_http.default(reply)
        _, resp = self._run(app_factory, authed_client, conn, fake_http, "nzbget")
        assert resp.json() == {
            "ok": False,
            "error": "bad_reply",
            "message": "The service sent a reply that wasn’t recognised.",
        }

    @pytest.mark.parametrize("service", ["sonarr", "radarr"])
    def test_arr_html_reply_is_not_recognised_rather_than_unreachable(
        self, app_factory, authed_client, conn, fake_http, fake_response, service
    ):
        reply = fake_response(text="<html>proxy login</html>")

        def _not_json():
            raise requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)

        reply.json = _not_json
        fake_http.default(reply)
        _, resp = self._run(app_factory, authed_client, conn, fake_http, service)
        assert resp.json() == {
            "ok": False,
            "error": "bad_reply",
            "message": "The service sent a reply that wasn’t recognised.",
        }

    @pytest.mark.parametrize("service", list(_TESTER_SETTINGS))
    def test_no_secret_or_host_reaches_the_message(
        self, app_factory, authed_client, conn, fake_http, service
    ):
        verb, settings = _TESTER_SETTINGS[service]
        fake_http.raise_on(verb, requests.ConnectionError("secret-host refused"))
        _, resp = self._run(app_factory, authed_client, conn, fake_http, service)
        body = resp.text
        for secret in [*settings.values(), "secret-host"]:
            assert secret not in body


class TestAiBudget:
    @pytest.mark.parametrize("value", [-1, 100001, "", "lots", 1.5, True])
    def test_a_budget_that_is_no_whole_dollar_amount_in_range_is_refused(
        self, app_factory, authed_client, conn, value
    ):
        client = _client(app_factory, authed_client, conn)
        assert client.put("/api/settings", json={"ai_monthly_budget": value}).status_code == 422

    @pytest.mark.parametrize("value", [0, 50, "75", 100000])
    def test_a_budget_in_range_is_saved_and_shown(self, app_factory, authed_client, conn, value):
        client = _client(app_factory, authed_client, conn)
        assert client.put("/api/settings", json={"ai_monthly_budget": value}).status_code == 200
        assert client.get("/api/settings").json()["ai_monthly_budget"] == int(value)
