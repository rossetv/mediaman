"""The Profile pane: a view for each of its places, and what rests while mediaman does not answer."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.app import create_app
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE

_PLACES = (
    "profile",
    "profile/picture",
    "profile/password",
    "profile/plex",
    "profile/devices",
    "profile/notifications",
    "profile/audio",
    "profile/subtitles",
    "profile/subtitles/language",
    "profile/security",
    "profile/security/two-step",
    "profile/security/codes",
    "profile/claude",
)
_CHANGING = (
    "account-row-claude",
    "account-skip",
    "account-history",
    "account-auto",
    "account-tonight",
    "account-clear-searches",
    "pic-save",
    "account-email",
    "account-submit-email",
    "account-email-resend",
    "account-email-cancel",
    "account-submit-password",
    "account-revoke-others",
    "sec-add",
    "sec-two-tog",
    "account-new-codes",
    "sec-turn-on",
    "sec-codes-done",
    "claude-stop",
    "plex-moved-dismiss",
    "plex-start",
    "plex-cancel",
    "plex-confirm",
    "plex-decline",
    "plex-retry",
    "plex-unlink",
)


@pytest.fixture
def pane(conn, monkeypatch, secret_key):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    set_connection(conn)
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)

    def get(role: str) -> str:
        create_user(conn, role, "Correct-Horse-9-battery", enforce_policy=False, role=role)
        client = TestClient(app, follow_redirects=False)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, role))
        got = client.get("/pane/profile")
        assert got.status_code == 200
        return got.text

    return get


def _tag(html: str, ident: str) -> str:
    found = re.search(rf'<[a-z]+[^>]*\sid="{ident}"[^>]*>', html)
    assert found, ident
    return found[0]


@pytest.mark.parametrize("role", ["admin", "viewer"])
def test_every_place_of_profile_has_its_view_and_every_change_rests(pane, role: str) -> None:
    html = pane(role)
    assert set(re.findall(r'class="you-view" data-view="([^"]+)"', html)) == set(_PLACES)
    for ident in _CHANGING:
        assert "data-changes" in _tag(html, ident), ident


def test_only_an_admin_is_led_to_the_email_page_and_to_everybodys_tvs(pane) -> None:
    admin, viewer = pane("admin"), pane("viewer")
    assert "Everybody’s TVs" in admin and "Everybody’s TVs" not in viewer
    assert 'id="account-notify-why" data-admin' in admin
    assert "data-admin>" not in _tag(viewer, "account-notify-why")


@pytest.mark.parametrize(
    ("role", "to"),
    [("admin", "/?you=history&amp;h=user%3Dadmin"), ("viewer", "/?you=history")],
)
def test_your_activity_leads_to_one_s_own(pane, role: str, to: str) -> None:
    assert f'href="{to}">Your activity</a>' in pane(role)
