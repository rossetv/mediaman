"""A person's own email change waits for a link sent to the new address.

The answer to the change is the same whether another account holds the address or not, so the
form tells nobody which addresses are in use; only the link, opened from the new address,
makes the change.
"""

from __future__ import annotations

import re
from datetime import timedelta
from unittest.mock import MagicMock
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from mediaman.core.time import now_utc
from mediaman.crypto import generate_email_change_token
from mediaman.db import set_connection
from mediaman.main import create_app
from mediaman.web.auth.password_hash import create_user, get_user_email, set_user_email
from mediaman.web.auth.reauth import grant_recent_reauth
from mediaman.web.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.users import _USER_MGMT_LIMITER
from mediaman.web.routes.users import email_change as route
from tests.helpers.factories import insert_settings

_ORIGIN = {"origin": "http://testserver"}
_SITE = "https://media.example.com"


class _Mailer:
    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []

    def send(self, *, to, subject, html, unsubscribe_url=None):
        self.sent.append({"to": to, "subject": subject, "html": html})


@pytest.fixture
def mailer(monkeypatch):
    fake = _Mailer()
    monkeypatch.setattr(route, "load_mailer", lambda conn, key: fake)
    return fake


@pytest.fixture
def app(conn, secret_key, db_path):
    set_connection(conn)
    insert_settings(conn, base_url=_SITE)
    application = create_app()
    application.state.config = MagicMock(secret_key=secret_key, data_dir=str(db_path.parent))
    application.state.db = conn
    _USER_MGMT_LIMITER.reset()
    route._CONFIRM_LIMITER.reset()
    yield application
    _USER_MGMT_LIMITER.reset()
    route._CONFIRM_LIMITER.reset()


def _signed_in(app, conn, username="amy", email="amy@example.com") -> TestClient:
    create_user(conn, username, "password1234", enforce_policy=False, role="viewer")
    if email:
        set_user_email(conn, username, email)
    token = create_session(conn, username)
    grant_recent_reauth(conn, token, username)
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    return client


def _ask(client, email):
    return client.patch("/api/users/me/email", json={"email": email}, headers=_ORIGIN)


def _link(mail) -> str:
    found = re.search(
        r'href="' + re.escape(_SITE) + r'/email/confirm\?token=([^"]+)"', mail["html"]
    )
    assert found, "the mail holds no confirm link"
    return unquote(found.group(1))


def _confirm(app, token):
    # Opened from a mail, so with no session and from no page of the site.
    return TestClient(app).post("/email/confirm", data={"token": token})


def _user_id(conn, username="amy") -> int:
    return conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()[0]


class TestTheAnswer:
    def test_a_taken_address_and_a_free_one_are_answered_alike(self, app, conn, mailer):
        create_user(conn, "bob", "password1234", enforce_policy=False)
        set_user_email(conn, "bob", "bob@example.com")
        free = _ask(_signed_in(app, conn, "amy"), "new@example.com")
        taken = _ask(_signed_in(app, conn, "cat", "cat@example.com"), "bob@example.com")

        assert free.status_code == taken.status_code == 200
        assert free.json() == {"ok": True, "pending": "new@example.com"}
        assert taken.json() == {"ok": True, "pending": "bob@example.com"}

        def kept(resp):
            return {
                k: v
                for k, v in resp.headers.items()
                if k not in ("date", "content-security-policy")
            }

        assert kept(free) == kept(taken)

    def test_the_link_goes_to_a_free_address_and_nothing_to_a_taken_one(self, app, conn, mailer):
        create_user(conn, "bob", "password1234", enforce_policy=False)
        set_user_email(conn, "bob", "bob@example.com")
        _ask(_signed_in(app, conn, "amy"), "new@example.com")
        _ask(_signed_in(app, conn, "cat", "cat@example.com"), "BOB@example.com")
        assert [m["to"] for m in mailer.sent] == ["new@example.com"]

    def test_the_address_stays_until_the_link_is_opened(self, app, conn, mailer):
        client = _signed_in(app, conn)
        _ask(client, "new@example.com")
        assert get_user_email(conn, "amy") == "amy@example.com"
        notes = client.get("/api/users/me/notifications").json()
        assert notes["email"] == "amy@example.com"

    def test_a_malformed_address_is_refused_at_once(self, app, conn, mailer):
        resp = _ask(_signed_in(app, conn), "not-an-address")
        assert (resp.status_code, resp.json()["error"]) == (400, "invalid_email")
        assert mailer.sent == []

    def test_with_no_mail_set_up_the_change_is_made_at_once(self, app, conn, monkeypatch):
        monkeypatch.setattr(route, "load_mailer", lambda conn, key: None)
        resp = _ask(_signed_in(app, conn), "new@example.com")
        assert resp.json() == {"ok": True}
        assert get_user_email(conn, "amy") == "new@example.com"

    def test_a_person_with_no_address_yet_also_confirms_by_link(self, app, conn, mailer):
        _ask(_signed_in(app, conn, email=None), "first@example.com")
        assert get_user_email(conn, "amy") is None
        _confirm(app, _link(mailer.sent[0]))
        assert get_user_email(conn, "amy") == "first@example.com"


class TestTheLink:
    def test_opening_the_link_shows_a_page_and_changes_nothing(self, app, conn, mailer):
        _ask(_signed_in(app, conn), "new@example.com")
        resp = TestClient(app).get("/email/confirm", params={"token": _link(mailer.sent[0])})
        assert resp.status_code == 200
        assert 'action="/email/confirm"' in resp.text
        assert "new@example.com" in resp.text
        assert get_user_email(conn, "amy") == "amy@example.com"

    def test_confirming_makes_the_change(self, app, conn, mailer):
        _ask(_signed_in(app, conn), "new@example.com")
        resp = _confirm(app, _link(mailer.sent[0]))
        assert resp.status_code == 200
        assert get_user_email(conn, "amy") == "new@example.com"

    def test_a_link_works_once(self, app, conn, mailer):
        client = _signed_in(app, conn)
        _ask(client, "new@example.com")
        token = _link(mailer.sent[0])
        _confirm(app, token)
        # Back to the old address by hand, so the second use would be a change again.
        set_user_email(conn, "amy", "amy@example.com")
        resp = _confirm(app, token)
        assert "no longer works" in resp.text
        assert get_user_email(conn, "amy") == "amy@example.com"

    def test_a_resent_link_ends_the_one_before_it(self, app, conn, mailer):
        client = _signed_in(app, conn)
        _ask(client, "new@example.com")
        assert client.post("/api/users/me/email/resend", headers=_ORIGIN).json() == {
            "ok": True,
            "pending": "new@example.com",
        }
        first, second = (_link(m) for m in mailer.sent)
        _confirm(app, first)
        assert get_user_email(conn, "amy") == "amy@example.com"
        _confirm(app, second)
        assert get_user_email(conn, "amy") == "new@example.com"

    def test_a_link_ends_when_the_address_changes_another_way(self, app, conn, mailer):
        _ask(_signed_in(app, conn), "new@example.com")
        token = _link(mailer.sent[0])
        set_user_email(conn, "amy", "other@example.com")  # an admin changes it meanwhile
        _confirm(app, token)
        assert get_user_email(conn, "amy") == "other@example.com"

    def test_a_link_for_another_pending_address_does_nothing(self, app, conn, mailer):
        client = _signed_in(app, conn)
        _ask(client, "new@example.com")
        token = _link(mailer.sent[0])
        _ask(client, "newer@example.com")
        _confirm(app, token)
        assert get_user_email(conn, "amy") == "amy@example.com"

    def test_a_cancelled_change_cannot_be_confirmed(self, app, conn, mailer):
        client = _signed_in(app, conn)
        _ask(client, "new@example.com")
        assert client.delete("/api/users/me/email/pending", headers=_ORIGIN).status_code == 200
        _confirm(app, _link(mailer.sent[0]))
        assert get_user_email(conn, "amy") == "amy@example.com"

    def test_an_expired_link_does_nothing(self, app, conn, mailer, secret_key):
        _ask(_signed_in(app, conn), "new@example.com")
        nonce = conn.execute(
            "SELECT pending_email_nonce FROM admin_users WHERE username = 'amy'"
        ).fetchone()[0]
        token = generate_email_change_token(
            user_id=_user_id(conn),
            new_email="new@example.com",
            current_email="amy@example.com",
            nonce=nonce,
            secret_key=secret_key,
            ttl_s=-1,
        )
        resp = _confirm(app, token)
        assert "no longer works" in resp.text
        assert get_user_email(conn, "amy") == "amy@example.com"

    def test_a_change_asked_for_over_a_day_ago_cannot_be_confirmed(self, app, conn, mailer):
        _ask(_signed_in(app, conn), "new@example.com")
        conn.execute(
            "UPDATE admin_users SET pending_email_at = ? WHERE username = 'amy'",
            ((now_utc() - timedelta(hours=25)).isoformat(),),
        )
        conn.commit()
        _confirm(app, _link(mailer.sent[0]))
        assert get_user_email(conn, "amy") == "amy@example.com"

    def test_a_tampered_link_does_nothing(self, app, conn, mailer):
        _ask(_signed_in(app, conn), "new@example.com")
        token = _link(mailer.sent[0])
        payload, sig = token.split(".")
        resp = _confirm(app, payload + "." + sig[:-2] + ("AA" if sig[-2:] != "AA" else "BB"))
        assert "no longer works" in resp.text
        assert get_user_email(conn, "amy") == "amy@example.com"

    def test_an_address_taken_by_then_is_not_given(self, app, conn, mailer):
        _ask(_signed_in(app, conn), "new@example.com")
        create_user(conn, "bob", "password1234", enforce_policy=False)
        set_user_email(conn, "bob", "new@example.com")
        resp = _confirm(app, _link(mailer.sent[0]))
        assert "can’t be used" in resp.text
        assert get_user_email(conn, "amy") == "amy@example.com"


class TestTheNotice:
    def test_the_old_address_is_told_of_the_change(self, app, conn, mailer):
        _ask(_signed_in(app, conn), "new@example.com")
        _confirm(app, _link(mailer.sent[0]))
        notice = mailer.sent[-1]
        assert notice["to"] == "amy@example.com"
        assert "new@example.com" in notice["html"]
        assert "/email/confirm" not in notice["html"]

    def test_no_notice_goes_out_when_there_was_no_old_address(self, app, conn, mailer):
        _ask(_signed_in(app, conn, email=None), "first@example.com")
        _confirm(app, _link(mailer.sent[0]))
        assert [m["to"] for m in mailer.sent] == ["first@example.com"]
