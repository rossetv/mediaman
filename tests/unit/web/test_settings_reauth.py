"""Reauth-gate and audit-in-transaction tests for the settings PUT route.

Covers sensitive settings requiring recent reauth and the audit
write happens in the same transaction as the settings mutation; if the
audit fails for sensitive keys the whole write rolls back).
"""

from __future__ import annotations

import pytest

from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.platform.rate_limit.instances import (
    SETTINGS_WRITE_LIMITER as _SETTINGS_WRITE_LIMITER,
)
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.settings import router
from mediaman.web.routes.settings.secrets import SECRET_FIELDS, SENSITIVE_KEYS


@pytest.fixture(autouse=True)
def _clear_settings_limiter():
    _SETTINGS_WRITE_LIMITER.reset()
    yield
    _SETTINGS_WRITE_LIMITER.reset()


def _client(app_factory, authed_client, conn, *, with_reauth: bool = False):
    """Return a TestClient. Reauth NOT granted by default — opt-in only."""
    app = app_factory(router, conn=conn)
    return authed_client(app, conn, with_reauth=with_reauth)


class TestSensitiveKeySetMembership:
    def test_every_secret_field_is_sensitive(self):
        for key in SECRET_FIELDS:
            assert key in SENSITIVE_KEYS, f"secret {key!r} missing from SENSITIVE_KEYS"

    def test_every_url_field_is_sensitive(self):
        for key in (
            "plex_url",
            "plex_public_url",
            "sonarr_url",
            "sonarr_public_url",
            "radarr_url",
            "radarr_public_url",
            "nzbget_url",
            "nzbget_public_url",
            "base_url",
        ):
            assert key in SENSITIVE_KEYS, f"URL {key!r} missing from SENSITIVE_KEYS"

    def test_mail_fields_are_sensitive(self):
        from mediaman.domain.mail.provider import MAIL_SETTING_KEYS

        for key in MAIL_SETTING_KEYS:
            assert key in SENSITIVE_KEYS, f"{key!r} missing from SENSITIVE_KEYS"

    def test_deletion_settings_are_sensitive(self):
        for key in ("grace_days", "min_age_days", "inactivity_days", "dry_run"):
            assert key in SENSITIVE_KEYS, f"{key!r} missing from SENSITIVE_KEYS"

    def test_eviction_settings_are_sensitive(self):
        from mediaman.web.routes.settings.secrets import ALL_KEYS

        for key in (
            "eviction_mode",
            "keep_free_gb",
            "daily_limit_gb",
            "daily_limit_on",
            "evict_only_recoverable",
        ):
            assert key in SENSITIVE_KEYS, f"{key!r} missing from SENSITIVE_KEYS"
            assert key in ALL_KEYS

    def test_scan_scope_settings_need_reauth(self):
        from mediaman.web.routes.settings.secrets import has_sensitive_key_changes

        assert has_sensitive_key_changes({"disk_thresholds": {}})
        assert has_sensitive_key_changes({"plex_libraries": ["1"]})

    def test_low_impact_keys_are_not_sensitive(self):
        """Don't gate harmless UI-only knobs behind reauth."""
        for key in ("scan_day", "scan_time"):
            assert key not in SENSITIVE_KEYS


class TestSensitiveSettingsRequireReauth:
    def test_secret_field_without_reauth_is_403(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn, with_reauth=False)

        resp = client.put(
            "/api/settings",
            json={"plex_token": "leak-this-elsewhere"},
        )
        assert resp.status_code == 403
        assert resp.json()["reauth_required"] is True

        # Critically — the value was NOT persisted.
        row = conn.execute("SELECT value FROM settings WHERE key = 'plex_token'").fetchone()
        assert row is None

    def test_url_field_without_reauth_is_403(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn, with_reauth=False)

        resp = client.put(
            "/api/settings",
            json={"sonarr_url": "https://attacker.example.com"},
        )
        assert resp.status_code == 403
        row = conn.execute("SELECT value FROM settings WHERE key = 'sonarr_url'").fetchone()
        assert row is None

    def test_no_address_is_looked_up_for_a_save_without_reauth(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        looked_up = []

        def refuse(url):
            looked_up.append(url)
            return False

        monkeypatch.setattr("mediaman.web.routes.settings.core.is_safe_outbound_url", refuse)
        body = {"sonarr_url": "https://sonarr.example.com"}
        client = _client(app_factory, authed_client, conn, with_reauth=False)
        resp = client.put("/api/settings", json=body)
        assert (resp.status_code, resp.json()["error"]) == (403, "reauth_required")
        assert looked_up == []

        grant_recent_reauth(conn, client.cookies[HOST_SESSION_COOKIE], "admin")
        resp = client.put("/api/settings", json=body)
        assert (resp.status_code, resp.json()["error"]) == (400, "ssrf_blocked")
        assert looked_up == [body["sonarr_url"]]

    def test_base_url_change_without_reauth_is_403(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn, with_reauth=False)

        resp = client.put(
            "/api/settings",
            json={"base_url": "https://attacker.example.com"},
        )
        assert resp.status_code == 403

    def test_mailgun_change_without_reauth_is_403(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn, with_reauth=False)

        resp = client.put(
            "/api/settings",
            json={"mailgun_from_address": "bad@example.com"},
        )
        assert resp.status_code == 403

    @pytest.mark.parametrize(
        "body",
        [
            {"mail_provider": "smtp"},
            {"ses_secret_access_key": "new-secret"},
            {"smtp_password": "new-password"},
            {"smtp_host": "smtp.attacker.example"},
            {"ses_from_address": "x@attacker.example"},
        ],
    )
    def test_a_mail_change_without_reauth_is_403(self, app_factory, authed_client, conn, body):
        client = _client(app_factory, authed_client, conn, with_reauth=False)
        assert client.put("/api/settings", json=body).status_code == 403
        assert (
            conn.execute("SELECT 1 FROM settings WHERE key = ?", (next(iter(body)),)).fetchone()
            is None
        )

    def test_low_impact_key_works_without_reauth(self, app_factory, authed_client, conn):
        """A scan-day tweak does not need a fresh reauth."""
        client = _client(app_factory, authed_client, conn, with_reauth=False)

        resp = client.put("/api/settings", json={"scan_day": "mon"})
        assert resp.status_code == 200
        row = conn.execute("SELECT value FROM settings WHERE key = 'scan_day'").fetchone()
        assert row["value"] == "mon"

    def test_mixed_payload_rejected_atomically(self, app_factory, authed_client, conn):
        """A body with one sensitive + one non-sensitive key must reject
        the WHOLE request — not partial-write the harmless half."""
        client = _client(app_factory, authed_client, conn, with_reauth=False)

        resp = client.put(
            "/api/settings",
            json={
                "scan_day": "mon",
                "plex_token": "should-not-land",
            },
        )
        assert resp.status_code == 403
        # Both keys must be absent from the DB.
        for key in ("scan_day", "plex_token"):
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            assert row is None, f"key {key!r} should not have been written"

    def test_unchanged_secret_placeholder_does_not_require_reauth(
        self, app_factory, authed_client, conn
    ):
        """The "****" sentinel for unchanged secrets should not flip the
        gate on — the route already ignores the value, so demanding a
        reauth would be friction with no security benefit."""
        client = _client(app_factory, authed_client, conn, with_reauth=False)

        resp = client.put("/api/settings", json={"plex_token": "****"})
        assert resp.status_code == 200

    def test_the_tv_keys_a_page_left_open_still_sends_are_ignored(
        self, app_factory, authed_client, conn
    ):
        client = _client(app_factory, authed_client, conn, with_reauth=False)
        old = {"older_tvs_enabled": True, "older_tvs_http": True, "tv_address": "http://localhost"}

        resp = client.put("/api/settings", json={"scan_day": "mon", **old})
        assert resp.status_code == 200
        assert set(resp.json()["ignored"]) == set(old)
        stored = {row["key"] for row in conn.execute("SELECT key FROM settings")}
        assert "scan_day" in stored and stored.isdisjoint(old)

    def test_with_reauth_succeeds(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn, with_reauth=True)

        resp = client.put(
            "/api/settings",
            json={"plex_token": "real-token-1234"},
        )
        assert resp.status_code == 200
        row = conn.execute(
            "SELECT value, encrypted FROM settings WHERE key = 'plex_token'"
        ).fetchone()
        assert row is not None
        assert row["encrypted"] == 1


class TestSettingsAuditInTransaction:
    def test_settings_write_records_security_audit_row(self, app_factory, authed_client, conn):
        client = _client(app_factory, authed_client, conn, with_reauth=True)

        resp = client.put("/api/settings", json={"plex_url": "https://plex.example.com"})
        assert resp.status_code == 200

        rows = conn.execute(
            "SELECT action, detail FROM audit_log WHERE action = 'sec:settings.write'"
        ).fetchall()
        assert len(rows) == 1
        # Sensitive-keys list is included in the detail blob.
        assert "plex_url" in rows[0]["detail"]
        assert "sensitive_keys" in rows[0]["detail"]

    def test_audit_failure_rolls_back_sensitive_write(
        self, app_factory, authed_client, conn, monkeypatch
    ):
        """If the audit insert blows up, the settings change must roll back.

        A "settings changed but no one knows" outcome is exactly the
        scenario the audit system exists to prevent — fail closed.
        """
        client = _client(app_factory, authed_client, conn, with_reauth=True)

        import sqlite3 as _sqlite3

        from mediaman.shared import audit as audit_module

        def boom(*_args, **_kwargs):
            raise _sqlite3.OperationalError("simulated audit failure")

        # Audit is called via lazy ``from mediaman.shared.audit import
        # security_event_or_raise`` inside write_settings — patch the
        # source so the patched function intercepts the call.
        monkeypatch.setattr(audit_module, "security_event_or_raise", boom)

        resp = client.put("/api/settings", json={"plex_url": "https://plex.example.com"})
        assert resp.status_code == 500
        # The settings row must NOT have been persisted — the
        # transaction rolled back with the failed audit insert.
        row = conn.execute("SELECT value FROM settings WHERE key = 'plex_url'").fetchone()
        assert row is None


class TestEvictionSettingsValidation:
    def test_values_outside_their_range_are_refused(self):
        import pydantic

        from mediaman.web.models.settings import SettingsUpdate

        for bad in (
            {"keep_free_gb": 0},
            {"keep_free_gb": 1001},
            {"daily_limit_gb": 9},
            {"daily_limit_gb": 10001},
            {"eviction_mode": "maybe"},
        ):
            with pytest.raises(pydantic.ValidationError):
                SettingsUpdate(**bad)

    def test_values_in_range_are_accepted(self):
        from mediaman.web.models.settings import SettingsUpdate

        m = SettingsUpdate(
            eviction_mode="off",
            keep_free_gb=20,
            daily_limit_gb=250,
            daily_limit_on=False,
            evict_only_recoverable=True,
        )
        assert m.eviction_mode == "off"
