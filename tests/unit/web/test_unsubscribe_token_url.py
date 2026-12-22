"""Tests that unsubscribe URLs must not expose email as a query param."""

from __future__ import annotations

import re
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user, set_user_email
from mediaman.domain.mail.choices import set_choices, user_choices
from mediaman.main import create_app
from mediaman.platform.crypto import generate_unsubscribe_token
from mediaman.platform.db import init_db, set_connection
from mediaman.web.routes.newsletter import _UNSUB_LIMITER

# NOTE: this file deliberately keeps its own ``app`` / ``client`` fixtures
# rather than adopting the shared ``app_factory`` / ``authed_client``
# in tests/unit/web/conftest.py. The unsubscribe page renders via the
# full Jinja2 templates set up in ``create_app()``; stubbing them out
# would defeat the "no longer valid" markup assertion. Same trade-off
# as test_newsletter_admin.py / test_search_api.py.


@pytest.fixture
def app(db_path, secret_key):
    conn = init_db(str(db_path))
    set_connection(conn)
    application = create_app()
    application.state.config = MagicMock(
        secret_key=secret_key,
        data_dir=str(db_path.parent),
    )
    application.state.db = conn
    yield application
    conn.close()


@pytest.fixture
def client(app):
    return TestClient(app)


def _add_user(conn, username: str, email: str) -> None:
    create_user(conn, username, "TestPass!12345", enforce_policy=False)
    set_user_email(conn, username, email)


def _setup_limiter():
    _UNSUB_LIMITER.reset()


class TestUnsubscribeUrlFormat:
    """Verify that minted unsubscribe URLs contain only token=, not email=."""

    def test_unsub_url_contains_token_not_email(self, conn, secret_key):
        from datetime import UTC, datetime

        from mediaman.domain.mail.newsletter._types import Trending
        from mediaman.domain.mail.newsletter.personal import Library
        from mediaman.domain.mail.newsletter.recipients import Shared, _send_to_recipients
        from mediaman.domain.mail.newsletter.render import _get_jinja_env

        now = datetime(2026, 12, 21, 9, tzinfo=UTC)
        mailer = MagicMock()
        shared = Shared(
            conn=conn,
            now=now,
            since=now,
            library=Library([], now, frozenset()),
            library_new=[],
            trending=[Trending("Loud", 2026, "tv", "https://example.com/show/loud", "")],
            calendar={},
            picks={},
            can_invite=False,
            invited=frozenset(),
            base_url="https://example.com",
            secret_key=secret_key,
        )

        _send_to_recipients(
            recipient_emails=["user@example.com"],
            shared=shared,
            persons={},
            template=_get_jinja_env().get_template("newsletter.html"),
            mailer=mailer,
            weekly=False,
            on_sent=lambda *_: None,
        )

        mailer.send.assert_called_once()
        sent = mailer.send.call_args.kwargs
        (url,) = re.findall(r'href="([^"]*/unsubscribe[^"]*)"', sent["html"])
        for link in (url, sent["unsubscribe_url"]):
            assert link.startswith("https://example.com/unsubscribe?token=")
            assert "email=" not in link and "user@example.com" not in link


class TestUnsubscribeRoute:
    """The unsubscribe GET/POST routes must work with token-only URLs."""

    @pytest.fixture(autouse=True)
    def _reset_limiter(self):
        _setup_limiter()

    def test_get_with_token_only_shows_confirmation(self, client, app, secret_key):
        conn = app.state.db
        _add_user(conn, "reader", "user@example.com")
        token = generate_unsubscribe_token(email="user@example.com", secret_key=secret_key)
        resp = client.get(f"/unsubscribe?token={token}", follow_redirects=True)
        assert resp.status_code == 200
        assert "<title>Unsubscribe · mediaman</title>" in resp.text
        assert "already unsubscribed" not in resp.text
        assert 'name="token"' in resp.text

    def test_get_with_invalid_token_returns_invalid_response(self, client, secret_key):
        """GET with a bad token shows the invalid-link page."""
        resp = client.get("/unsubscribe?token=notavalidtoken", follow_redirects=True)
        assert resp.status_code == 200
        assert "no longer valid" in resp.text.lower()
        assert "Couldn’t unsubscribe" in resp.text

    def test_a_users_unsubscribe_turns_their_weekly_choice_off(self, client, app, secret_key):
        conn = app.state.db
        _add_user(conn, "reader", "Reader@example.com")
        token = generate_unsubscribe_token(email="reader@example.com", secret_key=secret_key)

        resp = client.post("/unsubscribe", data={"token": token})

        assert resp.status_code == 200
        assert user_choices(conn, "reader")["weekly"] is False
        assert conn.execute("SELECT notify_weekly FROM admin_users").fetchone()[0] == 0

    def test_get_for_a_user_whose_weekly_email_is_off_says_already_unsubscribed(
        self, client, app, secret_key
    ):
        conn = app.state.db
        _add_user(conn, "reader", "reader@example.com")
        token = generate_unsubscribe_token(email="reader@example.com", secret_key=secret_key)
        assert 'name="token"' in client.get(f"/unsubscribe?token={token}").text

        set_choices(conn, "reader", weekly=False)

        page = client.get(f"/unsubscribe?token={token}")
        assert page.status_code == 200
        assert "already unsubscribed" in page.text
        assert 'name="token"' not in page.text

    def test_one_click_post_reads_the_token_from_the_query(self, client, app, secret_key):
        conn = app.state.db
        _add_user(conn, "reader", "oneclick@example.com")
        token = generate_unsubscribe_token(email="oneclick@example.com", secret_key=secret_key)

        resp = client.post(f"/unsubscribe?token={token}", data={"List-Unsubscribe": "One-Click"})

        assert resp.status_code == 200
        assert user_choices(conn, "reader")["weekly"] is False

    def test_a_query_token_alone_does_not_unsubscribe(self, client, app, secret_key):
        conn = app.state.db
        _add_user(conn, "reader", "query@example.com")
        token = generate_unsubscribe_token(email="query@example.com", secret_key=secret_key)

        client.post(f"/unsubscribe?token={token}", data={})

        assert user_choices(conn, "reader")["weekly"] is True

    def test_post_with_tampered_token_rejected(self, client, app, secret_key):
        conn = app.state.db
        _add_user(conn, "reader", "safe@example.com")
        resp = client.post("/unsubscribe", data={"token": "tampered.token.value"})
        assert resp.status_code == 200  # returns the invalid-link page

        assert user_choices(conn, "reader")["weekly"] is True, (
            "a tampered token must not unsubscribe anyone"
        )

    def test_email_derived_from_token_not_form_input(self, client, app, secret_key):
        """Even if email= is posted, the email is taken from the token."""
        conn = app.state.db
        _add_user(conn, "real", "real@example.com")
        _add_user(conn, "attacker", "attacker@example.com")

        token = generate_unsubscribe_token(email="real@example.com", secret_key=secret_key)
        # Attacker posts token for real@example.com but also posts a different email.
        resp = client.post("/unsubscribe", data={"token": token, "email": "attacker@example.com"})
        assert resp.status_code == 200

        assert user_choices(conn, "real")["weekly"] is False, "real@example.com is unsubscribed"
        assert user_choices(conn, "attacker")["weekly"] is True, (
            "attacker@example.com must NOT be unsubscribed"
        )

    @pytest.mark.parametrize(("method", "retries"), [("GET", True), ("POST", False)])
    def test_too_many_requests_offer_the_link_again_where_it_still_holds_the_token(
        self, client, method, retries
    ):
        with patch.object(_UNSUB_LIMITER, "check", return_value=False):
            resp = client.request(method, "/unsubscribe?token=x")

        assert resp.status_code == 429
        assert "One moment" in resp.text and "Couldn’t unsubscribe" not in resp.text
        assert ("data-count" in resp.text) is retries
        assert resp.headers["Retry-After"] == "60"


class TestAnOldGuestLink:
    """A link mailed to an address nobody holds any more answers as a used link does, so it
    neither fails nor tells whether the address was ever listed."""

    @pytest.fixture(autouse=True)
    def _reset_limiter(self):
        _setup_limiter()

    @pytest.fixture
    def old_link(self, secret_key):
        return generate_unsubscribe_token(email="old-guest@example.com", secret_key=secret_key)

    def test_opening_it_says_already_unsubscribed(self, client, old_link):
        resp = client.get(f"/unsubscribe?token={old_link}")

        assert resp.status_code == 200
        assert "already unsubscribed" in resp.text
        assert 'name="token"' not in resp.text

    def test_a_one_click_post_answers_as_it_does_for_a_user_already_unsubscribed(
        self, client, app, secret_key, old_link
    ):
        conn = app.state.db
        _add_user(conn, "reader", "reader@example.com")
        set_choices(conn, "reader", weekly=False)
        users_link = generate_unsubscribe_token(email="reader@example.com", secret_key=secret_key)
        users = client.post(
            f"/unsubscribe?token={users_link}", data={"List-Unsubscribe": "One-Click"}
        )

        resp = client.post(f"/unsubscribe?token={old_link}", data={"List-Unsubscribe": "One-Click"})

        assert resp.status_code == 200
        assert resp.text == users.text
        assert "Couldn’t unsubscribe" not in resp.text


class TestUnsubscribeAuditAtomicity:
    """Turning the weekly email off and its audit row must land atomically.

    security_event_or_raise is used so a failed audit write rolls back the
    choice.  These tests verify:
    1. The success path: the audit row is written for every unsubscribe.
    2. The failure path: an audit-write failure rolls back the choice
       (the weekly email stays on).
    """

    @pytest.fixture(autouse=True)
    def _reset_limiter(self):
        _setup_limiter()

    def test_successful_unsubscribe_writes_audit_row(self, client, app, secret_key):
        """A clean unsubscribe persists both the choice and the audit row."""
        conn = app.state.db
        _add_user(conn, "reader", "audit@example.com")
        token = generate_unsubscribe_token(email="audit@example.com", secret_key=secret_key)

        resp = client.post("/unsubscribe", data={"token": token})
        assert resp.status_code == 200

        assert user_choices(conn, "reader")["weekly"] is False

        audit_row = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:subscriber.opted_out'"
        ).fetchone()
        assert audit_row is not None, "audit row must be written on successful unsubscribe"

    def test_audit_write_failure_rolls_back_deactivation(self, app, secret_key):
        """If the audit INSERT fails the choice is rolled back.

        Patches _insert_security_event to raise sqlite3.OperationalError so that
        security_event_or_raise propagates the exception, which aborts the
        ``with conn:`` transaction and leaves the weekly email on.

        The uncaught exception causes FastAPI to return a 500; we use
        raise_server_exceptions=False so the test can inspect the DB state.
        """
        import sqlite3 as _sqlite3

        conn = app.state.db
        _add_user(conn, "reader", "rollback@example.com")
        token = generate_unsubscribe_token(email="rollback@example.com", secret_key=secret_key)

        fault_client = TestClient(app, raise_server_exceptions=False)
        with patch(
            "mediaman.shared.audit._insert_security_event",
            side_effect=_sqlite3.OperationalError("disk full"),
        ):
            fault_client.post("/unsubscribe", data={"token": token})

        assert user_choices(conn, "reader")["weekly"] is True, (
            "the weekly email must stay on when the audit write fails — "
            "the choice must be rolled back atomically"
        )


@pytest.mark.parametrize("a_user", [True, False])
def test_an_unsubscribe_logs_the_address_masked(client, app, secret_key, caplog, a_user):
    _setup_limiter()
    if a_user:
        _add_user(app.state.db, "clara", "clara@example.com")
    token = generate_unsubscribe_token(email="clara@example.com", secret_key=secret_key)

    with caplog.at_level("INFO", logger="mediaman.web.routes.newsletter"):
        client.post("/unsubscribe", data={"token": token})

    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "clara@example.com" not in logged
    assert "c***@example.com" in logged
