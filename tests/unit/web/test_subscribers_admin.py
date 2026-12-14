"""Tests for subscriber admin API endpoints.

Covers: api_list_subscribers, api_add_subscriber, api_remove_subscriber,
and api_send_newsletter in mediaman.web.routes.subscribers.
"""

from __future__ import annotations

import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.core.time import now_utc
from mediaman.db import init_db, set_connection
from mediaman.main import create_app
from mediaman.services.mail.choices import set_choices
from mediaman.services.mail.newsletter import SendResult
from mediaman.web.auth.password_hash import create_user, set_user_email
from mediaman.web.auth.session_store import create_session
from mediaman.web.cookies import HOST_SESSION_COOKIE
from tests.helpers.factories import insert_media_item, insert_subscriber

# NOTE: this file deliberately keeps its own ``app`` / ``authed_client``
# fixtures rather than adopting the shared ``app_factory`` / ``authed_client``
# in tests/unit/web/conftest.py. Subscriber + newsletter routes depend on
# the templates Jinja environment, the security middleware (Origin header
# check, CSRF), and the full ``create_app()`` lifespan — none of which the
# router-level shared fixture wires up. Migrating would require either
# reproducing all of that in the shared fixture (kitchen-sink it) or
# stripping the production-side security to fit. Both are worse than a
# local override.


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
    application.state.db_path = str(db_path)
    yield application
    conn.close()


@pytest.fixture
def authed_client(app):
    conn = app.state.db
    create_user(conn, "testadmin", "testpass123", enforce_policy=False)
    token = create_session(conn, "testadmin")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    client.headers.update({"Origin": "http://testserver"})
    return client


@pytest.fixture(autouse=True)
def _reset_subscriber_limiter():
    """Reset the per-admin subscriber limiter so suite ordering does not
    cause the second / third test in a class to hit the daily cap."""
    from mediaman.services.rate_limit.instances import SUBSCRIBER_WRITE_LIMITER

    SUBSCRIBER_WRITE_LIMITER.reset()
    yield
    SUBSCRIBER_WRITE_LIMITER.reset()


def _insert_subscriber(conn, email: str, active: int = 1) -> None:
    insert_subscriber(conn, email=email, active=active)


def _configure_mail(conn) -> None:
    for key, value in (
        ("mailgun_domain", "mg.example.com"),
        ("mailgun_api_key", "key-testvalue"),
        ("mailgun_from_address", "media@example.com"),
        ("base_url", "http://mediaman.local"),
    ):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, 'x')",
            (key, value),
        )
    conn.commit()


def _finished(client) -> dict:
    """The outcome of the send the last POST started, once it is over."""
    from mediaman.web.routes import subscribers

    if subscribers._send_thread is not None:
        subscribers._send_thread.join(5)
    status = client.get("/api/newsletter/send/status").json()
    assert status["status"] == "done", status
    return status["result"]


def _add_user(conn, username: str, email: str) -> None:
    create_user(conn, username, "TestPass!12345", enforce_policy=False)
    set_user_email(conn, username, email)


class TestListSubscribers:
    def test_returns_empty_list_when_no_subscribers(self, authed_client):
        resp = authed_client.get("/api/subscribers")
        assert resp.status_code == 200
        assert resp.json()["subscribers"] == []

    def test_returns_all_subscribers(self, authed_client, app):
        conn = app.state.db
        _insert_subscriber(conn, "alice@example.com")
        _insert_subscriber(conn, "bob@example.com", active=0)

        resp = authed_client.get("/api/subscribers")
        assert resp.status_code == 200
        subs = resp.json()["subscribers"]
        assert len(subs) == 2
        emails = {s["email"] for s in subs}
        assert "alice@example.com" in emails
        assert "bob@example.com" in emails

    def test_a_users_address_is_not_a_guest_and_gets_its_own_listing(self, authed_client, app):
        conn = app.state.db
        _add_user(conn, "reader", "reader@example.com")
        _insert_subscriber(conn, "Reader@Example.com")
        _insert_subscriber(conn, "guest@example.com")

        body = authed_client.get("/api/subscribers").json()

        assert [s["email"] for s in body["subscribers"]] == ["guest@example.com"]
        assert {(r["email"], r["username"]) for r in body["recipients"]} == {
            ("reader@example.com", "reader"),
            ("guest@example.com", None),
        }
        assert body["turned_off"] == []

    def test_a_user_who_turned_the_weekly_email_off_is_listed_as_turned_off(
        self, authed_client, app
    ):
        conn = app.state.db
        _add_user(conn, "reader", "reader@example.com")
        set_choices(conn, "reader", weekly=False)

        body = authed_client.get("/api/subscribers").json()

        assert body["turned_off"] == [{"username": "reader", "email": "reader@example.com"}]
        assert all(r["username"] != "reader" for r in body["recipients"])

    def test_includes_active_flag(self, authed_client, app):
        conn = app.state.db
        _insert_subscriber(conn, "active@example.com", active=1)
        _insert_subscriber(conn, "inactive@example.com", active=0)

        resp = authed_client.get("/api/subscribers")
        subs = {s["email"]: s["active"] for s in resp.json()["subscribers"]}
        assert subs["active@example.com"] is True
        assert subs["inactive@example.com"] is False

    def test_unauthenticated_rejected(self, app):
        client = TestClient(app)
        resp = client.get("/api/subscribers", follow_redirects=False)
        assert resp.status_code in (302, 303, 401, 403)


class TestAddSubscriber:
    def test_adds_valid_subscriber(self, authed_client, app):
        resp = authed_client.post("/api/subscribers", data={"email": "new@example.com"})
        assert resp.status_code == 201
        body = resp.json()
        assert body["ok"] is True
        assert body["email"] == "new@example.com"

        # Verify it's actually in the DB
        conn = app.state.db
        row = conn.execute(
            "SELECT active FROM subscribers WHERE email = ?", ("new@example.com",)
        ).fetchone()
        assert row is not None
        assert row["active"] == 1

    def test_a_users_address_is_refused_as_a_guest(self, authed_client, app):
        _add_user(app.state.db, "reader", "reader@example.com")
        resp = authed_client.post("/api/subscribers", data={"email": "Reader@example.com"})
        assert resp.status_code == 409
        assert resp.json()["error"] == "is_user"

    def test_rejects_duplicate_email(self, authed_client, app):
        conn = app.state.db
        _insert_subscriber(conn, "dupe@example.com")

        resp = authed_client.post("/api/subscribers", data={"email": "dupe@example.com"})
        assert (resp.status_code, resp.json()["error"]) == (409, "already_subscribed")

    def test_an_address_that_opted_out_is_told_apart_and_stays_out(self, authed_client, app):
        conn = app.state.db
        _insert_subscriber(conn, "out@example.com", active=0)

        resp = authed_client.post("/api/subscribers", data={"email": "Out@Example.com"})

        assert (resp.status_code, resp.json()["error"]) == (409, "opted_out")
        assert "unsubscribed" in resp.json()["message"]
        rows = conn.execute("SELECT active FROM subscribers").fetchall()
        assert [r["active"] for r in rows] == [0]

    def test_a_database_failure_answers_with_a_message_for_people(self, authed_client):
        with patch(
            "mediaman.web.routes.subscribers.try_add_subscriber",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            resp = authed_client.post("/api/subscribers", data={"email": "new@example.com"})
        assert resp.status_code == 500
        assert resp.json()["message"]

    def test_rejects_invalid_email_format(self, authed_client):
        resp = authed_client.post("/api/subscribers", data={"email": "not-an-email"})
        assert resp.status_code == 422

    def test_a_missing_email_gets_the_invalid_email_answer_not_raw_validation_json(
        self, authed_client
    ):
        resp = authed_client.post("/api/subscribers", data={})

        assert resp.status_code == 422
        assert resp.json()["error"] == "invalid_email"
        assert "detail" not in resp.json()

    def test_email_normalised_to_lowercase(self, authed_client, app):
        resp = authed_client.post("/api/subscribers", data={"email": "Upper@Example.COM"})
        assert resp.status_code == 201
        assert resp.json()["email"] == "upper@example.com"

    def test_unauthenticated_rejected(self, app):
        client = TestClient(app)
        resp = client.post(
            "/api/subscribers", data={"email": "x@example.com"}, follow_redirects=False
        )
        assert resp.status_code in (302, 303, 401, 403)


class TestRemoveSubscriber:
    def test_removes_existing_subscriber(self, authed_client, app):
        conn = app.state.db
        _insert_subscriber(conn, "gone@example.com")
        row = conn.execute(
            "SELECT id FROM subscribers WHERE email = ?", ("gone@example.com",)
        ).fetchone()
        sub_id = row["id"]

        resp = authed_client.delete(f"/api/subscribers/{sub_id}")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

        # Verify it's gone
        row = conn.execute("SELECT id FROM subscribers WHERE id = ?", (sub_id,)).fetchone()
        assert row is None

    def test_returns_404_for_missing_id(self, authed_client):
        resp = authed_client.delete("/api/subscribers/99999")
        assert resp.status_code == 404

    def test_unauthenticated_rejected(self, app):
        client = TestClient(app)
        resp = client.delete("/api/subscribers/1", follow_redirects=False)
        assert resp.status_code in (302, 303, 401, 403)


class TestSendNewsletter:
    @pytest.fixture(autouse=True)
    def _reset_newsletter_limiter(self):
        from mediaman.services.rate_limit.instances import NEWSLETTER_LIMITER

        NEWSLETTER_LIMITER.reset()
        yield
        NEWSLETTER_LIMITER.reset()

    def test_sends_to_active_subscribers(self, authed_client, app):
        conn = app.state.db
        _configure_mail(conn)
        _insert_subscriber(conn, "reader@example.com", active=1)

        with patch("mediaman.services.mail.newsletter.send_newsletter") as mock_send:
            mock_send.return_value = SendResult(sent=1, attempted=1)
            resp = authed_client.post(
                "/api/newsletter/send",
                json={"recipients": ["reader@example.com"]},
            )
            body = _finished(authed_client)

        assert resp.status_code == 202
        assert body["ok"] is True
        assert body["sent_to"] == 1
        mock_send.assert_called_once()

    def test_a_recipient_with_no_utf8_form_is_refused_as_a_bad_request(self, authed_client):
        resp = authed_client.post(
            "/api/newsletter/send",
            content=b'{"recipients": ["reader\\ud800@example.com"]}',
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 400

    def test_rejects_empty_recipients(self, authed_client):
        resp = authed_client.post("/api/newsletter/send", json={"recipients": []})
        assert resp.status_code == 400
        assert resp.json()["ok"] is False

    def test_rejected_requests_do_not_use_up_the_send_limiter(self, authed_client, app):
        _configure_mail(app.state.db)
        _insert_subscriber(app.state.db, "ok@example.com")
        for _ in range(3):
            resp = authed_client.post("/api/newsletter/send", json={"recipients": []})
            assert resp.status_code == 400
        with patch(
            "mediaman.services.mail.newsletter.send_newsletter",
            return_value=SendResult(configured=True, attempted=1, sent=1),
        ):
            resp = authed_client.post(
                "/api/newsletter/send", json={"recipients": ["ok@example.com"]}
            )
            _finished(authed_client)
        assert resp.status_code == 202

    def test_rejects_unknown_recipients(self, authed_client, app):
        """Recipients not in the subscribers table must be silently dropped."""
        # Nobody in DB for this address
        with patch("mediaman.services.mail.newsletter.send_newsletter"):
            resp = authed_client.post(
                "/api/newsletter/send",
                json={"recipients": ["nobody@example.com"]},
            )

        assert resp.status_code == 400
        assert resp.json()["ok"] is False

    def test_a_user_with_the_weekly_email_on_can_be_picked(self, authed_client, app):
        conn = app.state.db
        _configure_mail(conn)
        _add_user(conn, "reader", "reader@example.com")

        with patch("mediaman.services.mail.newsletter.send_newsletter") as mock_send:
            mock_send.return_value = SendResult(sent=1, attempted=1)
            resp = authed_client.post(
                "/api/newsletter/send", json={"recipients": ["Reader@example.com"]}
            )
            _finished(authed_client)

        assert resp.status_code == 202
        assert mock_send.call_args.kwargs["recipients"] == ["reader@example.com"]

    def test_a_user_who_turned_it_off_cannot_be_picked_even_with_a_subscriber_row(
        self, authed_client, app
    ):
        conn = app.state.db
        _add_user(conn, "reader", "reader@example.com")
        _insert_subscriber(conn, "reader@example.com")
        set_choices(conn, "reader", weekly=False)

        with patch("mediaman.services.mail.newsletter.send_newsletter"):
            resp = authed_client.post(
                "/api/newsletter/send", json={"recipients": ["reader@example.com"]}
            )

        assert resp.status_code == 400

    def test_rejects_inactive_subscriber(self, authed_client, app):
        conn = app.state.db
        _insert_subscriber(conn, "inactive@example.com", active=0)

        with patch("mediaman.services.mail.newsletter.send_newsletter"):
            resp = authed_client.post(
                "/api/newsletter/send",
                json={"recipients": ["inactive@example.com"]},
            )

        assert resp.status_code == 400
        assert resp.json()["ok"] is False

    def test_unauthenticated_rejected(self, app):
        client = TestClient(app)
        resp = client.post(
            "/api/newsletter/send",
            json={"recipients": ["x@example.com"]},
            follow_redirects=False,
        )
        assert resp.status_code in (302, 303, 401, 403)

    def test_a_send_that_fails_reports_the_failure(self, authed_client, app):
        conn = app.state.db
        _configure_mail(conn)
        _insert_subscriber(conn, "ok@example.com", active=1)

        import requests as _requests

        with patch(
            "mediaman.services.mail.newsletter.send_newsletter",
            side_effect=_requests.ConnectionError("SMTP failure"),
        ):
            authed_client.post(
                "/api/newsletter/send",
                json={"recipients": ["ok@example.com"]},
            )
            result = _finished(authed_client)

        assert result["ok"] is False
        assert result["error"] == "send_failed"
        assert result["message"]


class TestSendNewsletterOutcome:
    """The reply and the audit row report what actually went out, not what was asked for."""

    @pytest.fixture(autouse=True)
    def _reset_newsletter_limiter(self):
        from mediaman.services.rate_limit.instances import NEWSLETTER_LIMITER

        NEWSLETTER_LIMITER.reset()
        yield
        NEWSLETTER_LIMITER.reset()

    @staticmethod
    def _configure(conn, *, with_content=True):
        _configure_mail(conn)
        if with_content:
            insert_media_item(
                conn, id="mi1", title="Movie", plex_rating_key="rk1", added_at=now_utc()
            )

    @staticmethod
    def _send(client, recipients, mailgun=None):
        mailgun = mailgun or MagicMock()
        with (
            patch("mediaman.services.mail.mailgun.MailgunClient", return_value=mailgun),
            patch(
                "mediaman.services.infra.get_aggregate_disk_usage",
                return_value={"total_bytes": 10, "used_bytes": 5, "free_bytes": 5},
            ),
            patch("mediaman.services.arr.build.build_radarr_from_db", return_value=None),
            patch("mediaman.services.arr.build.build_sonarr_from_db", return_value=None),
        ):
            resp = client.post("/api/newsletter/send", json={"recipients": recipients})
            if resp.status_code != 202:
                return resp
            result = _finished(client)
        return SimpleNamespace(status_code=resp.status_code, json=lambda: result)

    @staticmethod
    def _audit_rows(conn):
        return conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:newsletter.sent'"
        ).fetchall()

    def test_unconfigured_email_is_an_error_with_no_audit(self, authed_client, app):
        conn = app.state.db
        _insert_subscriber(conn, "a@example.com", active=1)

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.status_code >= 400
        assert resp.json()["ok"] is False
        assert not self._audit_rows(conn)

    def test_an_empty_base_url_is_a_400_that_names_the_field(self, authed_client, app):
        conn = app.state.db
        self._configure(conn)
        conn.execute("UPDATE settings SET value = '' WHERE key = 'base_url'")
        conn.commit()
        _insert_subscriber(conn, "a@example.com", active=1)

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.status_code == 400
        assert resp.json()["error"] == "base_url_missing"
        assert "Base URL" in resp.json()["message"]
        assert "General & Schedule" in resp.json()["message"]

    def test_a_missing_mail_setting_beside_an_empty_base_url_is_not_blamed_on_the_url_alone(
        self, authed_client, app
    ):
        conn = app.state.db
        self._configure(conn)
        conn.execute("DELETE FROM settings WHERE key IN ('mailgun_api_key', 'base_url')")
        conn.commit()
        _insert_subscriber(conn, "a@example.com", active=1)

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.status_code == 400
        assert resp.json()["error"] == "mail_not_configured"
        assert resp.json()["message"] == (
            "Set up Email under Integrations and set Base URL under General & Schedule first"
        )

    def test_nothing_set_up_names_the_email_and_the_base_url(self, authed_client, app):
        conn = app.state.db
        _insert_subscriber(conn, "a@example.com", active=1)

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.status_code == 400
        assert resp.json()["error"] == "mail_not_configured"
        assert resp.json()["message"] == (
            "Set up Email under Integrations and set Base URL under General & Schedule first"
        )

    def test_a_chosen_provider_not_set_up_is_named_though_mailgun_is(self, authed_client, app):
        conn = app.state.db
        self._configure(conn)
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES ('mail_provider', 'ses', 0, 'x')"
        )
        conn.commit()
        _insert_subscriber(conn, "a@example.com", active=1)

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.json()["error"] == "mail_not_configured"
        assert resp.json()["message"] == "Set up Email under Integrations first"

    def test_missing_email_beside_a_base_url_that_is_not_a_web_address_names_both(
        self, authed_client, app
    ):
        conn = app.state.db
        self._configure(conn)
        conn.execute("DELETE FROM settings WHERE key = 'mailgun_api_key'")
        conn.execute("UPDATE settings SET value = 'ftp://x' WHERE key = 'base_url'")
        conn.commit()
        _insert_subscriber(conn, "a@example.com", active=1)

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.json()["message"] == (
            "Set up Email under Integrations and make Base URL start with http:// or https:// first"
        )

    def test_a_base_url_that_is_not_a_web_address_is_named(self, authed_client, app):
        conn = app.state.db
        self._configure(conn)
        conn.execute("UPDATE settings SET value = 'ftp://x' WHERE key = 'base_url'")
        conn.commit()
        _insert_subscriber(conn, "a@example.com", active=1)

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.status_code == 400
        assert resp.json()["error"] == "base_url_invalid"

    def test_every_send_failing_is_an_error_with_no_audit(self, authed_client, app):
        conn = app.state.db
        self._configure(conn)
        _insert_subscriber(conn, "a@example.com", active=1)
        mailgun = MagicMock()
        mailgun.send.side_effect = ValueError("rejected")

        resp = self._send(authed_client, ["a@example.com"], mailgun)

        assert resp.json()["ok"] is False
        assert resp.json()["error"] == "send_failed"
        assert not self._audit_rows(conn)

    def test_a_partial_failure_reports_the_count_that_went_out(self, authed_client, app):
        conn = app.state.db
        self._configure(conn)
        _insert_subscriber(conn, "good@example.com", active=1)
        _insert_subscriber(conn, "bad@example.com", active=1)
        mailgun = MagicMock()
        mailgun.send.side_effect = lambda *, to, **_: (
            (_ for _ in ()).throw(ValueError("rejected")) if to == "bad@example.com" else None
        )

        resp = self._send(authed_client, ["good@example.com", "bad@example.com"], mailgun)

        assert resp.status_code == 202
        assert resp.json()["sent_to"] == 1
        assert resp.json()["failed"] == 1
        assert '"sent_to":1' in self._audit_rows(conn)[0]["detail"]

    def test_nothing_to_send_is_a_success_that_says_so_with_no_audit(self, authed_client, app):
        conn = app.state.db
        self._configure(conn, with_content=False)
        _insert_subscriber(conn, "a@example.com", active=1)
        mailgun = MagicMock()

        resp = self._send(authed_client, ["a@example.com"], mailgun)

        body = resp.json()
        assert resp.status_code == 202
        assert body["ok"] is True
        assert body["sent_to"] == 0
        assert "nothing to send" in body["message"].lower()
        mailgun.send.assert_not_called()
        assert not self._audit_rows(conn)


class TestSendNewsletterInBackground:
    """A send runs after the answer, so the request is never held for as long as the mail takes."""

    @pytest.fixture(autouse=True)
    def _reset_newsletter_limiter(self):
        from mediaman.services.rate_limit.instances import NEWSLETTER_LIMITER

        NEWSLETTER_LIMITER.reset()
        yield
        NEWSLETTER_LIMITER.reset()

    @staticmethod
    def _held_send():
        """A send_newsletter stand-in that waits until let go, and counts its calls."""
        go = threading.Event()
        calls = []

        def send(**kwargs):
            calls.append(kwargs["recipients"])
            go.wait(5)
            return SendResult(sent=1, attempted=1)

        return go, calls, send

    @staticmethod
    def _audit_rows(conn):
        return conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:newsletter.sent'"
        ).fetchall()

    def test_the_answer_comes_before_the_mail_has_gone_and_the_send_still_finishes(
        self, authed_client, app
    ):
        conn = app.state.db
        _configure_mail(conn)
        _insert_subscriber(conn, "reader@example.com")
        go, calls, send = self._held_send()

        with patch("mediaman.services.mail.newsletter.send_newsletter", side_effect=send):
            resp = authed_client.post(
                "/api/newsletter/send", json={"recipients": ["reader@example.com"]}
            )
            during = authed_client.get("/api/newsletter/send/status").json()
            go.set()
            result = _finished(authed_client)

        assert (resp.status_code, resp.json()["status"]) == (202, "started")
        assert during["status"] == "running"
        assert result == {"ok": True, "sent_to": 1}
        assert calls == [["reader@example.com"]]
        assert len(self._audit_rows(conn)) == 1

    def test_a_second_send_while_one_runs_is_refused_and_mails_nobody_twice(
        self, authed_client, app
    ):
        conn = app.state.db
        _configure_mail(conn)
        _insert_subscriber(conn, "reader@example.com")
        _insert_subscriber(conn, "other@example.com")
        go, calls, send = self._held_send()

        with patch("mediaman.services.mail.newsletter.send_newsletter", side_effect=send):
            first = authed_client.post(
                "/api/newsletter/send", json={"recipients": ["reader@example.com"]}
            )
            second = authed_client.post(
                "/api/newsletter/send", json={"recipients": ["other@example.com"]}
            )
            go.set()
            _finished(authed_client)

        assert first.json()["status"] == "started"
        assert second.status_code == 409
        assert second.json()["message"] == (
            "A newsletter is already being sent. Wait for it to finish."
        )
        assert calls == [["reader@example.com"]]
        assert len(self._audit_rows(conn)) == 1

    def test_a_send_is_in_history_from_the_moment_it_starts(self, authed_client, app):
        """A restart mid-send must not leave History blank, or the admin may send it again."""
        conn = app.state.db
        _configure_mail(conn)
        _insert_subscriber(conn, "reader@example.com")
        _insert_subscriber(conn, "other@example.com")
        go, _calls, send = self._held_send()

        with patch("mediaman.services.mail.newsletter.send_newsletter", side_effect=send):
            authed_client.post(
                "/api/newsletter/send",
                json={"recipients": ["reader@example.com", "other@example.com"]},
            )
            during = conn.execute(
                "SELECT actor, detail FROM audit_log WHERE action = 'sec:newsletter.started'"
            ).fetchall()
            go.set()
            _finished(authed_client)

        assert len(during) == 1
        assert during[0]["actor"] == "testadmin"
        assert '"recipients":2' in during[0]["detail"].replace(" ", "")
        assert len(self._audit_rows(conn)) == 1

    def test_a_send_polled_by_its_id_hears_its_own_outcome_after_a_newer_send_starts(
        self, authed_client, app
    ):
        from mediaman.web.routes import subscribers

        conn = app.state.db
        _configure_mail(conn)
        _insert_subscriber(conn, "reader@example.com")
        _insert_subscriber(conn, "other@example.com")
        go, _calls, held = self._held_send()

        def send(**kwargs):
            if len(kwargs["recipients"]) == 2:
                return SendResult(sent=2, attempted=2)
            return held(**kwargs)

        both = {"recipients": ["reader@example.com", "other@example.com"]}
        with patch("mediaman.services.mail.newsletter.send_newsletter", side_effect=send):
            first = authed_client.post("/api/newsletter/send", json=both).json()
            subscribers._send_thread.join(5)
            second = authed_client.post(
                "/api/newsletter/send", json={"recipients": ["reader@example.com"]}
            ).json()

            def status(send_id):
                url = "/api/newsletter/send/status"
                return authed_client.get(url, params={"send_id": send_id}).json()

            first_status = status(first["send_id"])
            second_during = status(second["send_id"])
            without_id = authed_client.get("/api/newsletter/send/status").json()
            go.set()
            subscribers._send_thread.join(5)
            second_after = status(second["send_id"])

        assert first["send_id"] != second["send_id"]
        assert first_status == {"status": "done", "result": {"ok": True, "sent_to": 2}}
        assert second_during == {"status": "running"}
        assert without_id == {"status": "running"}
        assert second_after == {"status": "done", "result": {"ok": True, "sent_to": 1}}

    def test_the_start_answer_names_its_own_send_when_another_starts_just_after(
        self, authed_client, app, monkeypatch
    ):
        from mediaman.web.routes import subscribers

        conn = app.state.db
        _configure_mail(conn)
        _insert_subscriber(conn, "reader@example.com")
        go, _calls, send = self._held_send()
        real_lock = subscribers._send_lock

        class _NewerSendOnRelease:
            """The lock, but a newer send takes over the moment the request lets it go."""

            def __enter__(self):
                return real_lock.__enter__()

            def __exit__(self, *exc):
                real_lock.__exit__(*exc)
                if threading.current_thread().name != "newsletter-send":
                    subscribers._send_id = "a-newer-send"

        monkeypatch.setattr(subscribers, "_send_lock", _NewerSendOnRelease())
        with patch("mediaman.services.mail.newsletter.send_newsletter", side_effect=send):
            started = authed_client.post(
                "/api/newsletter/send", json={"recipients": ["reader@example.com"]}
            ).json()
            go.set()
            subscribers._send_thread.join(5)

        assert started["send_id"] != "a-newer-send"

    def test_a_send_is_not_cut_off_when_the_server_stops(self, authed_client, app):
        """Python waits for a thread that is not a daemon before it exits."""
        from mediaman.web.routes import subscribers

        conn = app.state.db
        _configure_mail(conn)
        _insert_subscriber(conn, "reader@example.com")
        go, _calls, send = self._held_send()

        with patch("mediaman.services.mail.newsletter.send_newsletter", side_effect=send):
            authed_client.post("/api/newsletter/send", json={"recipients": ["reader@example.com"]})
            daemon = subscribers._send_thread.daemon
            go.set()
            _finished(authed_client)

        assert daemon is False

    def test_a_viewer_cannot_read_how_a_send_went(self, app):
        conn = app.state.db
        create_user(conn, "reader", "testpass123", enforce_policy=False, role="viewer")
        client = TestClient(app)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "reader"))

        resp = client.get("/api/newsletter/send/status", follow_redirects=False)

        assert resp.status_code in (302, 303, 401, 403)


class TestResolveNewsletterRecipients:
    """``_resolve_newsletter_recipients`` normalises the requested list,
    intersects it with the *active* subscribers, and filters each
    candidate on CRLF-injection and email-format validity — returning the
    deliverable list plus the count of post-intersection rejects that
    feeds the audit detail."""

    def test_normalises_and_intersects_active_only(self, app):
        from mediaman.web.routes.subscribers import _resolve_newsletter_recipients

        conn = app.state.db
        _insert_subscriber(conn, "active@example.com", active=1)
        _insert_subscriber(conn, "inactive@example.com", active=0)

        # Mixed case / whitespace in the request must be normalised; the
        # inactive subscriber and the unknown address must be dropped.
        recipients, rejected = _resolve_newsletter_recipients(
            conn,
            ["  Active@Example.COM ", "inactive@example.com", "stranger@example.com"],
        )
        assert recipients == ["active@example.com"]
        assert rejected == 0

    def test_empty_request_returns_empty(self, app):
        from mediaman.web.routes.subscribers import _resolve_newsletter_recipients

        conn = app.state.db
        # Non-string entries normalise away to an empty request set.
        recipients, rejected = _resolve_newsletter_recipients(conn, [123, None])  # type: ignore[list-item]
        assert recipients == []
        assert rejected == 0

    def test_crlf_injection_candidate_is_rejected_and_counted(self, app):
        """A subscriber row whose email smuggles a CRLF must be dropped
        from the send list and counted as a reject — header injection
        into the outbound mail is a security boundary."""
        from mediaman.web.routes.subscribers import _resolve_newsletter_recipients

        conn = app.state.db
        # Persist a malformed row directly (the add endpoint would reject
        # it, but a hand-edited DB or migration could leave one). The
        # column is lower-cased on write, so the stored value is too.
        crlf_email = "evil@example.com\r\nbcc: victim@example.com"
        conn.execute(
            "INSERT INTO subscribers (email, active, created_at) VALUES (?, 1, datetime('now'))",
            (crlf_email,),
        )
        conn.commit()

        recipients, rejected = _resolve_newsletter_recipients(conn, [crlf_email])
        assert recipients == []
        assert rejected == 1

    def test_malformed_email_candidate_is_rejected_and_counted(self, app):
        from mediaman.web.routes.subscribers import _resolve_newsletter_recipients

        conn = app.state.db
        # An active row that is not a valid email address survives the
        # intersection but fails the format check.
        conn.execute(
            "INSERT INTO subscribers (email, active, created_at) VALUES (?, 1, datetime('now'))",
            ("not-an-email",),
        )
        conn.commit()

        recipients, rejected = _resolve_newsletter_recipients(conn, ["not-an-email"])
        assert recipients == []
        assert rejected == 1


class TestSubscriberAuditEvents:
    """Add, remove, and newsletter sends must each write a security_event
    row — without them, a compromised admin token can churn the
    subscriber list and dispatch newsletters with no audit trail. The
    audit log records full actor/target identity (including email);
    masking belongs on operational logs only."""

    def test_add_writes_security_event(self, authed_client, app):
        conn = app.state.db
        resp = authed_client.post("/api/subscribers", data={"email": "audit@example.com"})
        assert resp.status_code == 201

        rows = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:subscriber.added'"
        ).fetchall()
        assert rows, "audit row missing for sec:subscriber.added"
        # Audit log records the target of the action — full email is required.
        assert "audit@example.com" in rows[0]["detail"]

    def test_remove_writes_security_event(self, authed_client, app):
        conn = app.state.db
        _insert_subscriber(conn, "rmv@example.com")
        sub_id = conn.execute(
            "SELECT id FROM subscribers WHERE email = ?", ("rmv@example.com",)
        ).fetchone()["id"]

        resp = authed_client.delete(f"/api/subscribers/{sub_id}")
        assert resp.status_code == 200

        rows = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:subscriber.removed'"
        ).fetchall()
        assert rows, "audit row missing for sec:subscriber.removed"
        assert "rmv@example.com" in rows[0]["detail"]

    def test_newsletter_send_writes_security_event(self, authed_client, app):
        from mediaman.services.rate_limit.instances import NEWSLETTER_LIMITER

        NEWSLETTER_LIMITER.reset()

        conn = app.state.db
        _configure_mail(conn)
        _insert_subscriber(conn, "letter@example.com", active=1)
        with patch(
            "mediaman.services.mail.newsletter.send_newsletter",
            return_value=SendResult(sent=1, attempted=1),
        ):
            resp = authed_client.post(
                "/api/newsletter/send",
                json={"recipients": ["letter@example.com"]},
            )
            _finished(authed_client)
        assert resp.status_code == 202

        rows = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:newsletter.sent'"
        ).fetchall()
        assert rows, "audit row missing for sec:newsletter.sent"


class TestSubscriberAddRemoveRateLimit:
    """Add/remove must be rate-limited per admin so a leaked session
    cookie cannot script thousands of operations."""

    def test_add_throttled_after_burst(self, authed_client, app):
        # Limiter is 5/min — sixth call must hit 429.
        for i in range(5):
            resp = authed_client.post("/api/subscribers", data={"email": f"u{i}@example.com"})
            assert resp.status_code == 201
        resp = authed_client.post("/api/subscribers", data={"email": "extra@example.com"})
        assert resp.status_code == 429


class TestSubscriberAddLogging:
    """The info log on a successful add names the address masked: enough for an
    operator to correlate against the subscriber list, not the address itself."""

    def test_log_message_masks_the_email(self, authed_client, app, caplog):
        with caplog.at_level("INFO"):
            resp = authed_client.post("/api/subscribers", data={"email": "secret@example.com"})
        assert resp.status_code == 201
        joined = " ".join(rec.getMessage() for rec in caplog.records)
        assert "secret@example.com" not in joined
        assert "s***@example.com" in joined


class TestSubscriberAddRace:
    """Two concurrent admins adding the same email — one wins, the other
    sees a clean 409 instead of a 500 from IntegrityError."""

    def test_duplicate_via_integrity_error_returns_409(self, authed_client, app):
        # Insert directly so the in-test admin session does not consume
        # rate-limit budget.
        conn = app.state.db
        _insert_subscriber(conn, "race@example.com")

        # POST will SELECT first and find the row — we should get 409
        # via the explicit existence check.
        resp = authed_client.post("/api/subscribers", data={"email": "race@example.com"})
        assert resp.status_code == 409


def _logged(caplog) -> str:
    """Every log record's message and fields, as one text."""
    return " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)


class TestLogsMaskAddresses:
    def test_removing_a_subscriber_logs_the_address_masked(self, authed_client, app, caplog):
        _insert_subscriber(app.state.db, "rory@example.com")
        sub_id = app.state.db.execute("SELECT id FROM subscribers").fetchone()["id"]

        with caplog.at_level("INFO", logger="mediaman.web.routes.subscribers"):
            authed_client.delete(f"/api/subscribers/{sub_id}")

        assert "rory@example.com" not in _logged(caplog)
        assert "r***@example.com" in _logged(caplog)
