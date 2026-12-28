"""Tests for the newsletter's admin API endpoints.

Covers: api_list_subscribers (who gets the weekly email) and api_send_newsletter in
mediaman.web.routes.newsletter.
"""

from __future__ import annotations

import threading
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user, set_user_email
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.mail.choices import set_choices
from mediaman.domain.mail.newsletter import SendResult
from mediaman.main import create_app
from mediaman.platform.db import init_db, set_connection
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from tests.helpers.factories import insert_media_item

# NOTE: this file deliberately keeps its own ``app`` / ``authed_client``
# fixtures rather than adopting the shared ``app_factory`` / ``authed_client``
# in tests/unit/web/conftest.py. The newsletter routes depend on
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


def _add_reader(conn, email: str, *, weekly: bool = True) -> None:
    """A user named after the address, who gets the weekly email unless *weekly* is False."""
    _add_user(conn, email.split("@")[0], email)
    if not weekly:
        set_choices(conn, email.split("@")[0], weekly=False)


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
    from mediaman.web.routes import newsletter

    if newsletter._send_thread is not None:
        newsletter._send_thread.join(5)
    status = client.get("/api/newsletter/send/status").json()
    assert status["status"] == "done", status
    return status["result"]


def _add_user(conn, username: str, email: str) -> None:
    create_user(conn, username, "TestPass!12345", enforce_policy=False)
    set_user_email(conn, username, email)


class TestListSubscribers:
    def test_lists_who_gets_the_weekly_email_and_nothing_else(self, authed_client, app):
        conn = app.state.db
        _add_user(conn, "reader", "reader@example.com")

        body = authed_client.get("/api/subscribers").json()

        assert body == {
            "recipients": [{"email": "reader@example.com", "username": "reader"}],
            "turned_off": [],
        }

    def test_a_user_who_turned_the_weekly_email_off_is_listed_as_turned_off(
        self, authed_client, app
    ):
        conn = app.state.db
        _add_user(conn, "reader", "reader@example.com")
        set_choices(conn, "reader", weekly=False)

        body = authed_client.get("/api/subscribers").json()

        assert body["turned_off"] == [{"username": "reader", "email": "reader@example.com"}]
        assert all(r["username"] != "reader" for r in body["recipients"])

    def test_unauthenticated_rejected(self, app):
        client = TestClient(app)
        resp = client.get("/api/subscribers", follow_redirects=False)
        assert resp.status_code in (302, 303, 401, 403)


class TestSendNewsletter:
    @pytest.fixture(autouse=True)
    def _reset_newsletter_limiter(self):
        from mediaman.platform.rate_limit.instances import NEWSLETTER_LIMITER

        NEWSLETTER_LIMITER.reset()
        yield
        NEWSLETTER_LIMITER.reset()

    def test_sends_to_the_users_picked(self, authed_client, app):
        conn = app.state.db
        _configure_mail(conn)
        _add_reader(conn, "reader@example.com")

        with patch("mediaman.domain.mail.newsletter.send_newsletter") as mock_send:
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
        _add_reader(app.state.db, "ok@example.com")
        for _ in range(3):
            resp = authed_client.post("/api/newsletter/send", json={"recipients": []})
            assert resp.status_code == 400
        with patch(
            "mediaman.domain.mail.newsletter.send_newsletter",
            return_value=SendResult(configured=True, attempted=1, sent=1),
        ):
            resp = authed_client.post(
                "/api/newsletter/send", json={"recipients": ["ok@example.com"]}
            )
            _finished(authed_client)
        assert resp.status_code == 202

    def test_rejects_unknown_recipients(self, authed_client, app):
        """Recipients who do not get the weekly email must be silently dropped."""
        # Nobody in DB for this address
        with patch("mediaman.domain.mail.newsletter.send_newsletter"):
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

        with patch("mediaman.domain.mail.newsletter.send_newsletter") as mock_send:
            mock_send.return_value = SendResult(sent=1, attempted=1)
            resp = authed_client.post(
                "/api/newsletter/send", json={"recipients": ["Reader@example.com"]}
            )
            _finished(authed_client)

        assert resp.status_code == 202
        assert mock_send.call_args.kwargs["recipients"] == ["reader@example.com"]

    def test_a_user_who_turned_it_off_cannot_be_picked(self, authed_client, app):
        conn = app.state.db
        _add_reader(conn, "reader@example.com", weekly=False)

        with patch("mediaman.domain.mail.newsletter.send_newsletter"):
            resp = authed_client.post(
                "/api/newsletter/send", json={"recipients": ["reader@example.com"]}
            )

        assert resp.status_code == 400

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
        _add_reader(conn, "ok@example.com")

        import requests as _requests

        with patch(
            "mediaman.domain.mail.newsletter.send_newsletter",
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
        from mediaman.platform.rate_limit.instances import NEWSLETTER_LIMITER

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
            patch("mediaman.domain.mail.mailgun.MailgunClient", return_value=mailgun),
            patch(
                "mediaman.platform.storage.get_aggregate_disk_usage",
                return_value={"total_bytes": 10, "used_bytes": 5, "free_bytes": 5},
            ),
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
        _add_reader(conn, "a@example.com")

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.status_code >= 400
        assert resp.json()["ok"] is False
        assert not self._audit_rows(conn)

    def test_an_empty_base_url_is_a_400_that_names_the_field(self, authed_client, app):
        conn = app.state.db
        self._configure(conn)
        conn.execute("UPDATE settings SET value = '' WHERE key = 'base_url'")
        conn.commit()
        _add_reader(conn, "a@example.com")

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.status_code == 400
        assert resp.json()["error"] == "base_url_missing"
        assert "Web address" in resp.json()["message"]
        assert "Connections" in resp.json()["message"]

    def test_a_missing_mail_setting_beside_an_empty_base_url_is_not_blamed_on_the_url_alone(
        self, authed_client, app
    ):
        conn = app.state.db
        self._configure(conn)
        conn.execute("DELETE FROM settings WHERE key IN ('mailgun_api_key', 'base_url')")
        conn.commit()
        _add_reader(conn, "a@example.com")

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.status_code == 400
        assert resp.json()["error"] == "mail_not_configured"
        assert resp.json()["message"] == (
            "Set up the mail service and set a Web address under Connections first"
        )

    def test_nothing_set_up_names_the_email_and_the_base_url(self, authed_client, app):
        conn = app.state.db
        _add_reader(conn, "a@example.com")

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.status_code == 400
        assert resp.json()["error"] == "mail_not_configured"
        assert resp.json()["message"] == (
            "Set up the mail service and set a Web address under Connections first"
        )

    def test_a_chosen_provider_not_set_up_is_named_though_mailgun_is(self, authed_client, app):
        conn = app.state.db
        self._configure(conn)
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES ('mail_provider', 'ses', 0, 'x')"
        )
        conn.commit()
        _add_reader(conn, "a@example.com")

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.json()["error"] == "mail_not_configured"
        assert resp.json()["message"] == "Set up the mail service first"

    def test_missing_email_beside_a_base_url_that_is_not_a_web_address_names_both(
        self, authed_client, app
    ):
        conn = app.state.db
        self._configure(conn)
        conn.execute("DELETE FROM settings WHERE key = 'mailgun_api_key'")
        conn.execute("UPDATE settings SET value = 'ftp://x' WHERE key = 'base_url'")
        conn.commit()
        _add_reader(conn, "a@example.com")

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.json()["message"] == (
            "Set up the mail service and make the Web address start with http:// or https:// first"
        )

    def test_a_base_url_that_is_not_a_web_address_is_named(self, authed_client, app):
        conn = app.state.db
        self._configure(conn)
        conn.execute("UPDATE settings SET value = 'ftp://x' WHERE key = 'base_url'")
        conn.commit()
        _add_reader(conn, "a@example.com")

        resp = self._send(authed_client, ["a@example.com"])

        assert resp.status_code == 400
        assert resp.json()["error"] == "base_url_invalid"

    def test_every_send_failing_is_an_error_with_no_audit(self, authed_client, app):
        conn = app.state.db
        self._configure(conn)
        _add_reader(conn, "a@example.com")
        mailgun = MagicMock()
        mailgun.send.side_effect = ValueError("rejected")

        resp = self._send(authed_client, ["a@example.com"], mailgun)

        assert resp.json()["ok"] is False
        assert resp.json()["error"] == "send_failed"
        assert not self._audit_rows(conn)

    def test_a_partial_failure_reports_the_count_that_went_out(self, authed_client, app):
        conn = app.state.db
        self._configure(conn)
        _add_reader(conn, "good@example.com")
        _add_reader(conn, "bad@example.com")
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
        _add_reader(conn, "a@example.com")
        conn.execute(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES ('a', 'movie', 'Heat', ?)",
            (now_utc().isoformat(),),
        )
        conn.commit()
        mailgun = MagicMock()

        resp = self._send(authed_client, ["a@example.com"], mailgun)

        body = resp.json()
        assert resp.status_code == 202
        assert body["ok"] is True
        assert body["sent_to"] == 0
        assert "nothing to send" in body["message"].lower()
        mailgun.send.assert_not_called()
        assert not self._audit_rows(conn)

    def test_a_reader_with_no_plays_is_sent_the_check_in_invitation(self, authed_client, app):
        conn = app.state.db
        self._configure(conn, with_content=False)
        with conn:  # picks can be made, so the check-in leads to some
            conn.execute(
                "INSERT INTO settings (key, value, encrypted, updated_at)"
                " VALUES ('openai_api_key', 'sk-test', 0, 'x')"
            )
        _add_reader(conn, "a@example.com")
        mailgun = MagicMock()

        resp = self._send(authed_client, ["a@example.com"], mailgun)

        assert resp.status_code == 202
        assert resp.json()["sent_to"] == 1
        mailgun.send.assert_called_once()
        assert mailgun.send.call_args.kwargs["to"] == "a@example.com"
        assert "What do you like to watch?" in mailgun.send.call_args.kwargs["html"]
        assert len(self._audit_rows(conn)) == 1


class TestSendNewsletterInBackground:
    """A send runs after the answer, so the request is never held for as long as the mail takes."""

    @pytest.fixture(autouse=True)
    def _reset_newsletter_limiter(self):
        from mediaman.platform.rate_limit.instances import NEWSLETTER_LIMITER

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
        _add_reader(conn, "reader@example.com")
        go, calls, send = self._held_send()

        with patch("mediaman.domain.mail.newsletter.send_newsletter", side_effect=send):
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
        _add_reader(conn, "reader@example.com")
        _add_reader(conn, "other@example.com")
        go, calls, send = self._held_send()

        with patch("mediaman.domain.mail.newsletter.send_newsletter", side_effect=send):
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
        _add_reader(conn, "reader@example.com")
        _add_reader(conn, "other@example.com")
        go, _calls, send = self._held_send()

        with patch("mediaman.domain.mail.newsletter.send_newsletter", side_effect=send):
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
        from mediaman.web.routes import newsletter

        conn = app.state.db
        _configure_mail(conn)
        _add_reader(conn, "reader@example.com")
        _add_reader(conn, "other@example.com")
        go, _calls, held = self._held_send()

        def send(**kwargs):
            if len(kwargs["recipients"]) == 2:
                return SendResult(sent=2, attempted=2)
            return held(**kwargs)

        both = {"recipients": ["reader@example.com", "other@example.com"]}
        with patch("mediaman.domain.mail.newsletter.send_newsletter", side_effect=send):
            first = authed_client.post("/api/newsletter/send", json=both).json()
            newsletter._send_thread.join(5)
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
            newsletter._send_thread.join(5)
            second_after = status(second["send_id"])

        assert first["send_id"] != second["send_id"]
        assert first_status == {"status": "done", "result": {"ok": True, "sent_to": 2}}
        assert second_during == {"status": "running"}
        assert without_id == {"status": "running"}
        assert second_after == {"status": "done", "result": {"ok": True, "sent_to": 1}}

    def test_the_start_answer_names_its_own_send_when_another_starts_just_after(
        self, authed_client, app, monkeypatch
    ):
        from mediaman.web.routes import newsletter

        conn = app.state.db
        _configure_mail(conn)
        _add_reader(conn, "reader@example.com")
        go, _calls, send = self._held_send()
        real_lock = newsletter._send_lock

        class _NewerSendOnRelease:
            """The lock, but a newer send takes over the moment the request lets it go."""

            def __enter__(self):
                return real_lock.__enter__()

            def __exit__(self, *exc):
                real_lock.__exit__(*exc)
                if threading.current_thread().name != "newsletter-send":
                    newsletter._send_id = "a-newer-send"

        monkeypatch.setattr(newsletter, "_send_lock", _NewerSendOnRelease())
        with patch("mediaman.domain.mail.newsletter.send_newsletter", side_effect=send):
            started = authed_client.post(
                "/api/newsletter/send", json={"recipients": ["reader@example.com"]}
            ).json()
            go.set()
            newsletter._send_thread.join(5)

        assert started["send_id"] != "a-newer-send"

    def test_a_send_is_not_cut_off_when_the_server_stops(self, authed_client, app):
        """Python waits for a thread that is not a daemon before it exits."""
        from mediaman.web.routes import newsletter

        conn = app.state.db
        _configure_mail(conn)
        _add_reader(conn, "reader@example.com")
        go, _calls, send = self._held_send()

        with patch("mediaman.domain.mail.newsletter.send_newsletter", side_effect=send):
            authed_client.post("/api/newsletter/send", json={"recipients": ["reader@example.com"]})
            daemon = newsletter._send_thread.daemon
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
    intersects it with who gets the weekly email, and filters each
    candidate on CRLF-injection and email-format validity — returning the
    deliverable list plus the count of post-intersection rejects that
    feeds the audit detail."""

    def test_normalises_and_intersects_active_only(self, app):
        from mediaman.web.routes.newsletter import _resolve_newsletter_recipients

        conn = app.state.db
        _add_reader(conn, "active@example.com")
        _add_reader(conn, "inactive@example.com", weekly=False)

        # Mixed case / whitespace in the request must be normalised; the
        # user who turned it off and the unknown address must be dropped.
        recipients, rejected = _resolve_newsletter_recipients(
            conn,
            ["  Active@Example.COM ", "inactive@example.com", "stranger@example.com"],
        )
        assert recipients == ["active@example.com"]
        assert rejected == 0

    def test_empty_request_returns_empty(self, app):
        from mediaman.web.routes.newsletter import _resolve_newsletter_recipients

        conn = app.state.db
        # Non-string entries normalise away to an empty request set.
        recipients, rejected = _resolve_newsletter_recipients(conn, [123, None])  # type: ignore[list-item]
        assert recipients == []
        assert rejected == 0

    def test_crlf_injection_candidate_is_rejected_and_counted(self, app):
        """A user whose email smuggles a CRLF must be dropped
        from the send list and counted as a reject — header injection
        into the outbound mail is a security boundary."""
        from mediaman.web.routes.newsletter import _resolve_newsletter_recipients

        conn = app.state.db
        # Persist a malformed address directly (setting an email would reject
        # it, but a hand-edited DB or migration could leave one).
        crlf_email = "evil@example.com\r\nbcc: victim@example.com"
        create_user(conn, "evil", "TestPass!12345", enforce_policy=False)
        conn.execute("UPDATE admin_users SET email = ? WHERE username = 'evil'", (crlf_email,))
        conn.commit()

        recipients, rejected = _resolve_newsletter_recipients(conn, [crlf_email])
        assert recipients == []
        assert rejected == 1

    def test_malformed_email_candidate_is_rejected_and_counted(self, app):
        from mediaman.web.routes.newsletter import _resolve_newsletter_recipients

        conn = app.state.db
        # A user whose address is not a valid email address survives the
        # intersection but fails the format check.
        create_user(conn, "odd", "TestPass!12345", enforce_policy=False)
        conn.execute("UPDATE admin_users SET email = 'not-an-email' WHERE username = 'odd'")
        conn.commit()

        recipients, rejected = _resolve_newsletter_recipients(conn, ["not-an-email"])
        assert recipients == []
        assert rejected == 1


class TestNewsletterAuditEvents:
    """A newsletter send must write a security_event row — without it, a
    compromised admin token can dispatch newsletters with no audit trail."""

    def test_newsletter_send_writes_security_event(self, authed_client, app):
        from mediaman.platform.rate_limit.instances import NEWSLETTER_LIMITER

        NEWSLETTER_LIMITER.reset()

        conn = app.state.db
        _configure_mail(conn)
        _add_reader(conn, "letter@example.com")
        with patch(
            "mediaman.domain.mail.newsletter.send_newsletter",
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


class TestLastSent:
    """The line beside the send button: when the last weekly email went, and to how many."""

    @pytest.fixture(autouse=True)
    def _reset_newsletter_limiter(self):
        from mediaman.platform.rate_limit.instances import NEWSLETTER_LIMITER

        NEWSLETTER_LIMITER.reset()
        yield
        NEWSLETTER_LIMITER.reset()

    def test_there_is_none_before_the_first_one(self, authed_client):
        assert authed_client.get("/api/newsletter/last").json() == {"last": None}

    def test_a_send_by_hand_is_told_as_a_time_and_a_number_and_no_address(self, authed_client, app):
        conn = app.state.db
        _configure_mail(conn)
        _add_reader(conn, "reader@example.com")
        insert_media_item(conn, added_at=now_utc().isoformat())
        before = now_utc()

        with patch("mediaman.domain.mail.mailgun.MailgunClient"):
            authed_client.post("/api/newsletter/send", json={"recipients": ["reader@example.com"]})
            assert _finished(authed_client)["sent_to"] == 1

        answer = authed_client.get("/api/newsletter/last")
        assert answer.json()["last"]["to"] == 1
        assert datetime.fromisoformat(answer.json()["last"]["at"]) >= before
        assert "@" not in answer.text

    def test_a_viewer_cannot_read_it(self, app, viewer_client):
        for client in (TestClient(app), viewer_client(app, app.state.db)):
            resp = client.get("/api/newsletter/last", follow_redirects=False)
            assert resp.status_code in (302, 303, 401, 403)


class TestNextNewsletter:
    def test_it_is_the_asking_admin_s_own_with_no_email_address_needed(self, authed_client, app):
        conn = app.state.db
        _add_user(conn, "amy", "amy@example.com")
        insert_media_item(
            conn,
            id="mi1",
            title="Monsoon Hotel",
            plex_rating_key="rk1",
            added_at=now_utc().isoformat(),
        )

        letter = authed_client.get("/api/newsletter/next").json()["letter"]

        assert "Monsoon Hotel" in letter["subject"] + letter["html"]

    def test_it_is_null_with_nothing_new(self, authed_client, app):
        conn = app.state.db
        conn.execute(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES ('testadmin', 'movie', 'Earlier', '2026-01-01T00:00:00+00:00')"
        )
        conn.commit()

        assert authed_client.get("/api/newsletter/next").json() == {"letter": None}

    def test_a_viewer_is_refused(self, app):
        conn = app.state.db
        create_user(conn, "bob", "testpass123", enforce_policy=False, role="viewer")
        client = TestClient(app)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "bob"))

        assert client.get("/api/newsletter/next").status_code == 403
