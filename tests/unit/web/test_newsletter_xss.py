"""Tests for HTML escaping in unsubscribe pages and newsletter recipient validation."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.mail.newsletter import SendResult
from mediaman.web.routes import newsletter as newsletter_module
from mediaman.web.routes.newsletter import _validate_email
from mediaman.web.routes.newsletter import (
    router as newsletter_router,
)
from tests.helpers.factories import insert_settings

_TEMPLATE_DIR = (
    Path(__file__).parent.parent.parent.parent / "src" / "mediaman" / "web" / "templates"
)


def _templates_state() -> dict[str, object]:
    """The newsletter routes render via app.state.templates; the shared factory
    does not wire one up by default, so pass it as ``state_extras``."""
    return {"templates": Jinja2Templates(directory=str(_TEMPLATE_DIR))}


def _add_reader(conn, username: str, email: str) -> None:
    """A user with *email* written straight in, as a tampered database could hold it."""
    create_user(conn, username, "TestPass!12345", enforce_policy=False)
    conn.execute("UPDATE admin_users SET email = ? WHERE username = ?", (email, username))
    conn.commit()


class TestUnsubscribeHtmlEscaping:
    """The Jinja2 templates auto-escape ``{{ email }}`` and ``{{ token }}``,
    so an attacker who lands a malicious payload in the unsubscribe URL
    cannot inject HTML/JS into the rendered confirmation page.

    The routes render via Jinja2 templates directly. We exercise the live route
    so a regression in the template (e.g. someone replaces ``{{ email }}``
    with ``{{ email | safe }}``) is caught.
    """

    _KEY = "0123456789abcdef" * 4

    def _signed_token_for(self, email: str) -> str:
        from mediaman.platform.crypto import generate_unsubscribe_token

        return generate_unsubscribe_token(email=email, secret_key=self._KEY)

    def test_confirm_page_escapes_email_from_token(self, app_factory, conn):
        """A malicious email payload baked into a valid token must be
        HTML-escaped by the Jinja2 template — no raw ``<script>`` ever
        reaches the rendered page."""
        app = app_factory(newsletter_router, conn=conn, state_extras=_templates_state())
        client = TestClient(app)

        malicious = '"><script>alert(1)</script>@evil.com'
        _add_reader(conn, "mallory", malicious)
        token = self._signed_token_for(malicious)
        resp = client.get(f"/unsubscribe?token={token}")

        # The address is on the page, escaped, and never as a raw ``<script>``.
        assert "<script>alert(1)" not in resp.text
        assert "&lt;script&gt;alert(1)" in resp.text
        # Defensive: confirm the response renders normally rather than
        # 500ing.
        assert resp.status_code == 200

    def test_result_page_escapes_message(self, app_factory, conn):
        """The unsubscribe result page must HTML-escape the rendered
        message so an attacker cannot land an ``<img onerror>`` in the
        confirmation banner."""
        app = app_factory(newsletter_router, conn=conn, state_extras=_templates_state())

        # Render the result template directly to assert the auto-escape
        # behaviour without needing to manufacture a 429 path.
        from fastapi import Request

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/unsubscribe",
            "headers": [],
            "app": app,
        }
        request = Request(scope)
        templates = app.state.templates
        rendered = templates.TemplateResponse(
            request,
            "subscribers/unsubscribe_result.html",
            {"message": "<img src=x onerror=alert(1)>@evil.com", "success": True},
        )
        body = bytes(rendered.body).decode()
        assert "<img" not in body
        assert "&lt;img" in body


class TestNewsletterRecipientHeaderInjection:
    """/api/newsletter/send must reject recipients containing CR/LF."""

    _KEY = "0123456789abcdef" * 4

    @pytest.fixture(autouse=True)
    def _reset_limiter(self):
        from mediaman.web.routes.newsletter import _NEWSLETTER_LIMITER

        _NEWSLETTER_LIMITER.reset()

    def test_crlf_recipient_rejected_but_valid_still_sent(
        self, app_factory, authed_client, conn, db_path
    ):
        """A user address with embedded \\r\\n is skipped; clean ones still send."""
        insert_settings(
            conn,
            mailgun_domain="mg.example.com",
            mailgun_api_key="key-testvalue",
            mailgun_from_address="media@example.com",
            base_url="http://mediaman.local",
        )
        # Clean address
        _add_reader(conn, "good", "good@example.com")
        # Poisoned address — simulates a DB compromise writing CRLF into the email.
        _add_reader(conn, "evil", "evil@example.com\r\nBcc: attacker@evil.com")

        app = app_factory(
            newsletter_router,
            conn=conn,
            state_extras={**_templates_state(), "db_path": str(db_path)},
        )
        client = authed_client(app, conn)

        captured: dict = {}

        def _fake_send(*, conn, secret_key, recipients, mark_notified):
            captured["recipients"] = list(recipients)
            return SendResult(sent=len(recipients), attempted=len(recipients))

        with patch("mediaman.domain.mail.newsletter.send_newsletter", side_effect=_fake_send):
            resp = client.post(
                "/api/newsletter/send",
                json={
                    "recipients": ["good@example.com", "evil@example.com\r\nBcc: attacker@evil.com"]
                },
            )
            newsletter_module._send_thread.join(5)

        # The clean recipient must still get the send — the poisoned row
        # is skipped but does not abort the flow.
        assert resp.status_code == 202
        assert captured["recipients"] == ["good@example.com"]
        for email in captured["recipients"]:
            assert "\r" not in email
            assert "\n" not in email

    def test_only_poisoned_recipient_returns_400(self, app_factory, authed_client, conn):
        """If every matching row is poisoned, caller gets 400 — no send."""
        _add_reader(conn, "evil", "evil@example.com\r\nBcc: attacker@evil.com")
        app = app_factory(newsletter_router, conn=conn, state_extras=_templates_state())
        client = authed_client(app, conn)

        resp = client.post(
            "/api/newsletter/send",
            json={"recipients": ["evil@example.com\r\nBcc: attacker@evil.com"]},
        )
        assert resp.status_code == 400

    def test_validate_email_rejects_crlf(self):
        """The shared validator never accepts a CRLF-laden address."""
        assert not _validate_email("ok@ok.com\r\nBcc: x@y.com")
        assert not _validate_email("ok@ok.com\nX-Header: y")


class TestWeeklyMailEscaping:
    """Titles and reasons come from Plex, TMDB and the AI: none of them may write markup."""

    def _html(self) -> str:
        from dataclasses import replace

        from tests.unit.domain.mail.test_mail_templates import _render, _week

        bad = '<script>alert(1)</script>" onmouseover="x'
        week = _week()
        return _render(
            replace(
                week,
                up_next=(replace(week.up_next[0], title=bad, episode_title=bad),),
                picks=(replace(week.picks[2], title=bad, reason="<img src=x onerror=alert(1)>"),),
                asked=(replace(week.asked[0], title=bad),),
                trending=(replace(week.trending[0], title=bad),),
            )
        )

    def test_no_title_or_reason_becomes_markup(self):
        html = self._html()

        assert "<script" not in html and "<img src=x" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
        assert "&lt;img src=x onerror=alert(1)&gt;" in html

    def test_a_quote_in_a_title_cannot_leave_its_attribute(self):
        html = self._html()

        assert ' onmouseover="x' not in html
        assert 'alt="&lt;script&gt;alert(1)&lt;/script&gt;&#34; onmouseover=&#34;x"' in html
