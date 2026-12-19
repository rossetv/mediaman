"""A service's Test checks what is typed in its card, laid over what is saved."""

from __future__ import annotations

import pytest
from fastapi.responses import JSONResponse

from mediaman.platform.crypto import encrypt_value
from mediaman.platform.rate_limit.instances import SETTINGS_TEST_LIMITER
from mediaman.web.routes.settings import router
from mediaman.web.routes.settings.testers import TEST_CACHE, TESTERS
from tests.helpers.factories import insert_settings

SAVED_URL = "http://10.0.0.5:32400"
NEW_URL = "http://10.0.0.9:32400"


@pytest.fixture(autouse=True)
def _clean():
    SETTINGS_TEST_LIMITER.reset()
    TEST_CACHE.clear()
    yield
    SETTINGS_TEST_LIMITER.reset()
    TEST_CACHE.clear()


@pytest.fixture
def seen(monkeypatch):
    """What each tester run was handed; the plex and email testers pass."""
    runs: list[dict[str, object]] = []

    def tester(settings: dict[str, object]) -> JSONResponse:
        runs.append(dict(settings))
        return JSONResponse({"ok": True})

    monkeypatch.setitem(TESTERS, "plex", tester)
    monkeypatch.setitem(TESTERS, "email", tester)
    return runs


def _client(app_factory, authed_client, conn, *, with_reauth: bool = False):
    app = app_factory(router, conn=conn, state_extras={"db_path": ":memory:"})
    return authed_client(app, conn, with_reauth=with_reauth)


def _save_plex(conn, secret_key, *, url: str = SAVED_URL, token: str = "saved-token") -> None:
    insert_settings(conn, plex_url=url)
    insert_settings(
        conn, plex_token=encrypt_value(token, secret_key, conn=conn, aad=b"plex_token"), encrypted=1
    )


def test_typed_values_are_tested_when_nothing_is_saved(app_factory, authed_client, conn, seen):
    client = _client(app_factory, authed_client, conn)
    resp = client.post(
        "/api/settings/test/plex", json={"plex_url": NEW_URL, "plex_token": "typed-token"}
    )
    assert resp.status_code == 200 and resp.json()["ok"] is True
    assert seen[-1]["plex_url"] == NEW_URL
    assert seen[-1]["plex_token"] == "typed-token"


@pytest.mark.parametrize("masked", ["****", ""])
def test_a_masked_or_blank_secret_keeps_the_saved_one(
    app_factory, authed_client, conn, secret_key, seen, masked
):
    _save_plex(conn, secret_key)
    client = _client(app_factory, authed_client, conn)
    resp = client.post(
        "/api/settings/test/plex", json={"plex_url": SAVED_URL, "plex_token": masked}
    )
    assert resp.status_code == 200
    assert seen[-1]["plex_token"] == "saved-token"


def test_a_saved_secret_sent_to_a_new_address_needs_the_password(
    app_factory, authed_client, conn, secret_key, seen
):
    _save_plex(conn, secret_key)
    client = _client(app_factory, authed_client, conn)
    resp = client.post("/api/settings/test/plex", json={"plex_url": NEW_URL, "plex_token": "****"})
    assert resp.status_code == 403
    assert resp.json()["reauth_required"] is True
    assert seen == []


def test_a_saved_secret_goes_to_a_new_address_after_a_recent_reauth(
    app_factory, authed_client, conn, secret_key, seen
):
    _save_plex(conn, secret_key)
    client = _client(app_factory, authed_client, conn, with_reauth=True)
    resp = client.post("/api/settings/test/plex", json={"plex_url": NEW_URL, "plex_token": "****"})
    assert resp.status_code == 200
    assert seen[-1] == {"plex_url": NEW_URL, "plex_token": "saved-token"}


def test_a_new_address_with_a_typed_secret_needs_no_password(
    app_factory, authed_client, conn, secret_key, seen
):
    _save_plex(conn, secret_key)
    client = _client(app_factory, authed_client, conn)
    resp = client.post(
        "/api/settings/test/plex", json={"plex_url": NEW_URL, "plex_token": "other-token"}
    )
    assert resp.status_code == 200
    assert seen[-1] == {"plex_url": NEW_URL, "plex_token": "other-token"}


def test_a_saved_mail_password_sent_to_a_new_mail_host_needs_the_password(
    app_factory, authed_client, conn, secret_key, seen
):
    insert_settings(conn, mail_provider="smtp", smtp_host="mail.example.com")
    insert_settings(
        conn,
        smtp_password=encrypt_value("pw", secret_key, conn=conn, aad=b"smtp_password"),
        encrypted=1,
    )
    client = _client(app_factory, authed_client, conn)
    resp = client.post(
        "/api/settings/test/email",
        json={"mail_provider": "smtp", "smtp_host": "other.example.com", "smtp_password": "****"},
    )
    assert resp.status_code == 403 and resp.json()["reauth_required"] is True
    assert seen == []


@pytest.mark.parametrize(
    ("saved", "typed", "secret", "aad"),
    [
        (
            {"mail_provider": "smtp", "smtp_host": "mail.example.com", "smtp_port": "587"},
            {"mail_provider": "smtp", "smtp_host": "mail.example.com", "smtp_port": "2525"},
            "smtp_password",
            "smtp_password",
        ),
        (
            {"mail_provider": "smtp", "smtp_host": "mail.example.com", "smtp_security": "starttls"},
            {"mail_provider": "smtp", "smtp_host": "mail.example.com", "smtp_security": "tls"},
            "smtp_password",
            "smtp_password",
        ),
        (
            {"mail_provider": "ses", "ses_region": "eu-west-1"},
            {"mail_provider": "ses", "ses_region": "us-east-1"},
            "ses_secret_access_key",
            "ses_secret_access_key",
        ),
    ],
)
def test_a_saved_mail_secret_sent_to_another_destination_needs_the_password(
    app_factory, authed_client, conn, secret_key, seen, saved, typed, secret, aad
):
    insert_settings(conn, **saved)
    insert_settings(
        conn,
        **{secret: encrypt_value("pw", secret_key, conn=conn, aad=aad.encode())},
        encrypted=1,
    )
    client = _client(app_factory, authed_client, conn)
    resp = client.post("/api/settings/test/email", json={**typed, secret: "****"})
    assert resp.status_code == 403 and resp.json()["reauth_required"] is True
    assert seen == []


def test_a_typed_address_is_checked_only_after_the_rate_limit(
    app_factory, authed_client, conn, seen, monkeypatch
):
    from mediaman.platform.rate_limit import RateLimiter
    from mediaman.web.routes.settings import api as settings_api

    checked: list[dict[str, str]] = []

    def record(typed: dict[str, str]):
        checked.append(dict(typed))
        return None

    monkeypatch.setattr(settings_api, "_validate_url_fields", record)
    monkeypatch.setattr(settings_api, "_SETTINGS_TEST_LIMITER", RateLimiter(1, 60, key="actor"))
    client = _client(app_factory, authed_client, conn)
    typed = {"plex_url": NEW_URL, "plex_token": "typed-token"}

    assert client.post("/api/settings/test/plex", json=typed).status_code == 200
    assert checked
    checked.clear()
    assert client.post("/api/settings/test/plex", json=typed).status_code == 429
    assert checked == []


def test_a_typed_url_the_save_would_refuse_is_refused_before_any_test(
    app_factory, authed_client, conn, seen
):
    client = _client(app_factory, authed_client, conn)
    resp = client.post(
        "/api/settings/test/plex",
        json={"plex_url": "http://169.254.169.254/", "plex_token": "typed-token"},
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "ssrf_blocked"
    assert seen == []


def test_a_typed_test_neither_reads_nor_fills_the_cache(
    app_factory, authed_client, conn, secret_key, seen
):
    _save_plex(conn, secret_key)
    client = _client(app_factory, authed_client, conn)
    client.post("/api/settings/test/plex")
    assert len(seen) == 1
    typed = {"plex_url": SAVED_URL, "plex_token": "other-token"}
    client.post("/api/settings/test/plex", json=typed)
    assert len(seen) == 2 and seen[-1]["plex_token"] == "other-token"

    TEST_CACHE.clear()
    client.post("/api/settings/test/plex", json=typed)
    client.post("/api/settings/test/plex")
    assert len(seen) == 4 and seen[-1]["plex_token"] == "saved-token"


def test_typed_tests_count_against_the_test_limit(app_factory, authed_client, conn, seen):
    client = _client(app_factory, authed_client, conn)
    typed = {"plex_url": NEW_URL, "plex_token": "typed-token"}
    for _ in range(10):
        assert client.post("/api/settings/test/plex", json=typed).status_code == 200
    assert client.post("/api/settings/test/plex", json=typed).status_code == 429


def test_a_cleared_address_needs_no_password_and_is_tested_as_missing(
    app_factory, authed_client, conn, secret_key, seen
):
    _save_plex(conn, secret_key)
    client = _client(app_factory, authed_client, conn)
    resp = client.post("/api/settings/test/plex", json={"plex_url": "", "plex_token": "****"})
    assert resp.status_code == 200
    assert seen[-1]["plex_url"] == ""
