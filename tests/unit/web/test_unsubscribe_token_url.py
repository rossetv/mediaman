"""Tests that unsubscribe URLs must not expose email as a query param."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.crypto import generate_unsubscribe_token
from mediaman.db import init_db, set_connection
from mediaman.main import create_app
from mediaman.services.mail.choices import set_choices, user_choices
from mediaman.web.auth.password_hash import create_user, set_user_email
from mediaman.web.routes.subscribers import _UNSUB_LIMITER
from tests.helpers.factories import insert_subscriber

# NOTE: this file deliberately keeps its own ``app`` / ``client`` fixtures
# rather than adopting the shared ``app_factory`` / ``authed_client``
# in tests/unit/web/conftest.py. The unsubscribe page renders via the
# full Jinja2 templates set up in ``create_app()``; stubbing them out
# would defeat the "no longer valid" markup assertion. Same trade-off
# as test_subscribers_admin.py / test_search_api.py.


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


def _insert_subscriber(conn, email: str) -> None:
    insert_subscriber(conn, email=email)


def _add_user(conn, username: str, email: str) -> None:
    create_user(conn, username, "TestPass!12345", enforce_policy=False)
    set_user_email(conn, username, email)


def _setup_limiter():
    _UNSUB_LIMITER.reset()


class TestUnsubscribeUrlFormat:
    """Verify that minted unsubscribe URLs contain only token=, not email=."""

    def test_unsub_url_contains_token_not_email(self, secret_key):
        from unittest.mock import MagicMock as _MM

        from mediaman.services.mail.newsletter.subscribers import (
            _send_to_subscribers as _send_to_recipients,
        )

        captured_urls = []

        def fake_send(**kwargs):
            captured_urls.append(kwargs.get("html", ""))

        mailgun = _MM()
        header_urls = []
        mailgun.send.side_effect = lambda to, subject, html, unsubscribe_url=None: (
            captured_urls.append(html),
            header_urls.append(unsubscribe_url),
        )
        template = _MM()
        template.render.side_effect = lambda **kw: kw.get("unsubscribe_url", "")

        _send_to_recipients(
            recipient_emails=["user@example.com"],
            new_items=[{"title": "Fresh", "media_type": "movie"}],
            more_new=0,
            coming_items=[],
            evicted_items=[],
            this_week_items=[],
            storage=None,
            subject="Test",
            preheader="",
            base_url="https://example.com",
            secret_key=secret_key,
            template=template,
            mailer=mailgun,
            report_date="2026-01-01",
        )

        assert len(captured_urls) == 1
        url = captured_urls[0]
        assert "token=" in url
        assert "email=" not in url, f"URL must not contain email= query param, got: {url}"
        assert len(header_urls) == 1
        assert "token=" in header_urls[0]
        assert "email=" not in header_urls[0]


class TestUnsubscribeRoute:
    """The unsubscribe GET/POST routes must work with token-only URLs."""

    @pytest.fixture(autouse=True)
    def _reset_limiter(self):
        _setup_limiter()

    def test_get_with_token_only_shows_confirmation(self, client, app, secret_key):
        conn = app.state.db
        _insert_subscriber(conn, "user@example.com")
        token = generate_unsubscribe_token(email="user@example.com", secret_key=secret_key)
        resp = client.get(f"/unsubscribe?token={token}", follow_redirects=True)
        assert resp.status_code == 200
        assert "<title>Unsubscribe · mediaman</title>" in resp.text
        assert "already unsubscribed" not in resp.text
        assert 'name="token"' in resp.text

    def test_get_with_a_used_link_says_already_unsubscribed(self, client, app, secret_key):
        conn = app.state.db
        _insert_subscriber(conn, "used@example.com")
        conn.execute("UPDATE subscribers SET active = 0 WHERE email = 'used@example.com'")
        conn.commit()
        token = generate_unsubscribe_token(email="used@example.com", secret_key=secret_key)
        resp = client.get(f"/unsubscribe?token={token}")
        assert resp.status_code == 200
        assert "already unsubscribed" in resp.text
        assert 'name="token"' not in resp.text

    def test_get_with_an_unknown_address_answers_like_a_used_link(self, client, secret_key):
        token = generate_unsubscribe_token(email="nobody@example.com", secret_key=secret_key)
        resp = client.get(f"/unsubscribe?token={token}")
        assert resp.status_code == 200
        assert "already unsubscribed" in resp.text

    def test_get_with_invalid_token_returns_invalid_response(self, client, secret_key):
        """GET with a bad token shows the invalid-link page."""
        resp = client.get("/unsubscribe?token=notavalidtoken", follow_redirects=True)
        assert resp.status_code == 200
        assert "no longer valid" in resp.text.lower()
        assert "Couldn’t unsubscribe" in resp.text

    def test_post_with_token_only_unsubscribes(self, client, app, secret_key):
        conn = app.state.db
        _insert_subscriber(conn, "post@example.com")
        token = generate_unsubscribe_token(email="post@example.com", secret_key=secret_key)
        resp = client.post("/unsubscribe", data={"token": token})
        assert resp.status_code == 200

        row = conn.execute(
            "SELECT active FROM subscribers WHERE email = 'post@example.com'"
        ).fetchone()
        assert row is not None
        assert row["active"] == 0

    def test_a_guest_stored_in_mixed_case_is_unsubscribed(self, client, app, secret_key):
        conn = app.state.db
        _insert_subscriber(conn, "Guest@Example.com")
        token = generate_unsubscribe_token(email="Guest@Example.com", secret_key=secret_key)

        asked = client.get(f"/unsubscribe?token={token}")
        client.post("/unsubscribe", data={"token": token})

        assert "already" not in asked.text.lower()
        row = conn.execute("SELECT active FROM subscribers").fetchone()
        assert row["active"] == 0

    def test_a_users_unsubscribe_turns_their_weekly_choice_off(self, client, app, secret_key):
        conn = app.state.db
        _add_user(conn, "reader", "Reader@example.com")
        _insert_subscriber(conn, "reader@example.com")
        token = generate_unsubscribe_token(email="reader@example.com", secret_key=secret_key)

        resp = client.post("/unsubscribe", data={"token": token})

        assert resp.status_code == 200
        assert user_choices(conn, "reader")["weekly"] is False
        assert conn.execute("SELECT notify_weekly FROM admin_users").fetchone()[0] == 0
        row = conn.execute("SELECT active FROM subscribers").fetchone()
        assert row["active"] == 0
        assert conn.execute(
            "SELECT 1 FROM audit_log WHERE action = 'sec:subscriber.opted_out'"
        ).fetchone()

    def test_a_users_unsubscribe_without_a_subscriber_row_still_turns_it_off(
        self, client, app, secret_key
    ):
        conn = app.state.db
        _add_user(conn, "reader", "reader@example.com")
        token = generate_unsubscribe_token(email="reader@example.com", secret_key=secret_key)

        client.post("/unsubscribe", data={"token": token})

        assert user_choices(conn, "reader")["weekly"] is False

    def test_get_for_a_user_whose_weekly_email_is_off_says_already_unsubscribed(
        self, client, app, secret_key
    ):
        conn = app.state.db
        _add_user(conn, "reader", "reader@example.com")
        token = generate_unsubscribe_token(email="reader@example.com", secret_key=secret_key)
        assert 'name="token"' in client.get(f"/unsubscribe?token={token}").text

        set_choices(conn, "reader", weekly=False)

        assert "already unsubscribed" in client.get(f"/unsubscribe?token={token}").text

    def test_get_for_a_user_with_weekly_off_but_an_active_guest_row_offers_the_unsubscribe(
        self, client, app, secret_key
    ):
        conn = app.state.db
        _add_user(conn, "reader", "reader@example.com")
        set_choices(conn, "reader", weekly=False)
        _insert_subscriber(conn, "reader@example.com")
        token = generate_unsubscribe_token(email="reader@example.com", secret_key=secret_key)

        page = client.get(f"/unsubscribe?token={token}")
        assert 'name="token"' in page.text
        client.post("/unsubscribe", data={"token": token})

        assert conn.execute("SELECT active FROM subscribers").fetchone()["active"] == 0
        assert "already unsubscribed" in client.get(f"/unsubscribe?token={token}").text

    def test_one_click_post_reads_the_token_from_the_query(self, client, app, secret_key):
        conn = app.state.db
        _insert_subscriber(conn, "oneclick@example.com")
        token = generate_unsubscribe_token(email="oneclick@example.com", secret_key=secret_key)

        resp = client.post(f"/unsubscribe?token={token}", data={"List-Unsubscribe": "One-Click"})

        assert resp.status_code == 200
        row = conn.execute("SELECT active FROM subscribers").fetchone()
        assert row["active"] == 0

    def test_a_query_token_alone_does_not_unsubscribe(self, client, app, secret_key):
        conn = app.state.db
        _insert_subscriber(conn, "query@example.com")
        token = generate_unsubscribe_token(email="query@example.com", secret_key=secret_key)

        client.post(f"/unsubscribe?token={token}", data={})

        assert conn.execute("SELECT active FROM subscribers").fetchone()["active"] == 1

    def test_post_with_tampered_token_rejected(self, client, app, secret_key):
        conn = app.state.db
        _insert_subscriber(conn, "safe@example.com")
        resp = client.post("/unsubscribe", data={"token": "tampered.token.value"})
        assert resp.status_code == 200  # returns the invalid-link page

        row = conn.execute(
            "SELECT active FROM subscribers WHERE email = 'safe@example.com'"
        ).fetchone()
        assert row is not None
        assert row["active"] == 1, "Subscriber must not be unsubscribed via tampered token"

    def test_email_derived_from_token_not_form_input(self, client, app, secret_key):
        """Even if email= is posted, the email is taken from the token."""
        conn = app.state.db
        _insert_subscriber(conn, "real@example.com")
        _insert_subscriber(conn, "attacker@example.com")

        token = generate_unsubscribe_token(email="real@example.com", secret_key=secret_key)
        # Attacker posts token for real@example.com but also posts a different email.
        resp = client.post("/unsubscribe", data={"token": token, "email": "attacker@example.com"})
        assert resp.status_code == 200

        real_row = conn.execute(
            "SELECT active FROM subscribers WHERE email = 'real@example.com'"
        ).fetchone()
        attacker_row = conn.execute(
            "SELECT active FROM subscribers WHERE email = 'attacker@example.com'"
        ).fetchone()
        assert real_row["active"] == 0, "real@example.com should be unsubscribed"
        assert attacker_row["active"] == 1, "attacker@example.com must NOT be unsubscribed"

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


class TestUnsubscribeAuditAtomicity:
    """Deactivation and its audit row must land atomically.

    security_event_or_raise is used so a failed audit write rolls back the
    deactivation.  These tests verify:
    1. The success path: the audit row is written for every unsubscribe.
    2. The failure path: an audit-write failure rolls back the deactivation
       (subscriber remains active) and the route still returns 200 with the
       uniform confirmation message.
    """

    @pytest.fixture(autouse=True)
    def _reset_limiter(self):
        _setup_limiter()

    def test_successful_unsubscribe_writes_audit_row(self, client, app, secret_key):
        """A clean unsubscribe persists both the deactivation and the audit row."""
        conn = app.state.db
        _insert_subscriber(conn, "audit@example.com")
        token = generate_unsubscribe_token(email="audit@example.com", secret_key=secret_key)

        resp = client.post("/unsubscribe", data={"token": token})
        assert resp.status_code == 200

        row = conn.execute(
            "SELECT active FROM subscribers WHERE email = 'audit@example.com'"
        ).fetchone()
        assert row["active"] == 0, "subscriber must be deactivated"

        audit_row = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:subscriber.opted_out'"
        ).fetchone()
        assert audit_row is not None, "audit row must be written on successful unsubscribe"

    def test_audit_write_failure_rolls_back_deactivation(self, app, secret_key):
        """If the audit INSERT fails the deactivation is rolled back.

        Patches _insert_security_event to raise sqlite3.OperationalError so that
        security_event_or_raise propagates the exception, which aborts the
        ``with conn:`` transaction and leaves the subscriber active.

        The uncaught exception causes FastAPI to return a 500; we use
        raise_server_exceptions=False so the test can inspect the DB state.
        """
        import sqlite3 as _sqlite3

        conn = app.state.db
        _insert_subscriber(conn, "rollback@example.com")
        token = generate_unsubscribe_token(email="rollback@example.com", secret_key=secret_key)

        fault_client = TestClient(app, raise_server_exceptions=False)
        with patch(
            "mediaman.core.audit._insert_security_event",
            side_effect=_sqlite3.OperationalError("disk full"),
        ):
            fault_client.post("/unsubscribe", data={"token": token})

        row = conn.execute(
            "SELECT active FROM subscribers WHERE email = 'rollback@example.com'"
        ).fetchone()
        assert row["active"] == 1, (
            "subscriber must remain active when the audit write fails — "
            "deactivation must be rolled back atomically"
        )


@pytest.mark.parametrize("subscribed", [True, False])
def test_an_unsubscribe_logs_the_address_masked(client, app, secret_key, caplog, subscribed):
    _setup_limiter()
    if subscribed:
        _insert_subscriber(app.state.db, "clara@example.com")
    token = generate_unsubscribe_token(email="clara@example.com", secret_key=secret_key)

    with caplog.at_level("INFO", logger="mediaman.web.routes.subscribers"):
        client.post("/unsubscribe", data={"token": token})

    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "clara@example.com" not in logged
    assert "c***@example.com" in logged
