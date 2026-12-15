"""Tests for send_newsletter() in mediaman.services.mail.newsletter."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests

from mediaman.db import init_db
from mediaman.services.mail.newsletter import NewsletterConfigError, send_newsletter
from tests.helpers.factories import (
    insert_media_item,
    insert_suggestion,
)

_SECRET_KEY = "0123456789abcdef" * 4  # 64 hex chars — matches test conftest fixture


def _insert_setting(conn, key: str, value: str) -> None:
    """Insert a plaintext (encrypted=0) setting row."""
    now = datetime.now(UTC).isoformat()
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
        (key, value, now),
    )
    conn.commit()


def _configure_mailgun(conn) -> None:
    """Write the minimal Mailgun settings required for send_newsletter to proceed."""
    _insert_setting(conn, "mailgun_domain", "mg.example.com")
    _insert_setting(conn, "mailgun_api_key", "key-testvalue")
    _insert_setting(conn, "mailgun_from_address", "media@example.com")
    _insert_setting(conn, "base_url", "http://mediaman.local")


def _add_reader(conn, email: str) -> None:
    """A user named after *email*, who gets the weekly email."""
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at, email) VALUES (?, 'h', ?, ?)",
        (email.split("@")[0], datetime.now(UTC).isoformat(), email),
    )
    conn.commit()


def _add_new_title(conn) -> None:
    """A title that arrived this week, so the newsletter has content."""
    insert_media_item(
        conn,
        id="mi1",
        title="Test Movie",
        plex_rating_key="rk1",
        file_path="/media/test.mkv",
        file_size_bytes=5000000000,
        added_at=datetime.now(UTC).isoformat(),
    )


# Patch targets that live outside the isolated test DB
_PATCH_STORAGE = "mediaman.services.infra.storage.get_aggregate_disk_usage"
# MailgunClient is imported inside the function body from mediaman.services.mail.mailgun,
# so patch it at the source module.
_PATCH_MAILGUN = "mediaman.services.mail.mailgun.MailgunClient"
_PATCH_RADARR = "mediaman.services.arr.build.build_radarr_from_db"
_PATCH_SONARR = "mediaman.services.arr.build.build_sonarr_from_db"
_PATCH_RADARR_CACHE = "mediaman.services.arr.state.build_radarr_cache"
_PATCH_SONARR_CACHE = "mediaman.services.arr.state.build_sonarr_cache"


def _fake_disk():
    return {"total_bytes": 10 << 40, "used_bytes": 5 << 40, "free_bytes": 5 << 40}


class TestSendNewsletterNoMailgunConfig:
    def test_no_mailgun_config_sends_nothing(self, db_path):
        """When Mailgun is not configured at all, send_newsletter exits early without sending."""
        conn = init_db(str(db_path))
        _add_reader(conn, "alice@example.com")

        mock_mailgun_cls = MagicMock()
        with patch(_PATCH_MAILGUN, mock_mailgun_cls):
            send_newsletter(conn, _SECRET_KEY)

        mock_mailgun_cls.assert_not_called()

    def test_missing_from_address_raises_config_error(self, db_path):
        """When only from_address is missing, NewsletterConfigError is raised (CAN-SPAM / PECR)."""
        conn = init_db(str(db_path))
        _insert_setting(conn, "mailgun_domain", "mg.example.com")
        _insert_setting(conn, "mailgun_api_key", "key-testvalue")
        # from_address deliberately omitted
        _insert_setting(conn, "base_url", "http://mediaman.local")
        _add_reader(conn, "alice@example.com")
        _add_new_title(conn)

        mock_mailgun_cls = MagicMock()
        with (
            patch(_PATCH_MAILGUN, mock_mailgun_cls),
            patch(_PATCH_STORAGE, return_value=_fake_disk()),
            patch(_PATCH_RADARR, return_value=None),
            patch(_PATCH_SONARR, return_value=None),
            pytest.raises(NewsletterConfigError, match="mailgun_from_address"),
        ):
            send_newsletter(conn, _SECRET_KEY)

        mock_mailgun_cls.assert_not_called()

    def test_missing_base_url_raises_config_error(self, db_path):
        conn = init_db(str(db_path))
        _insert_setting(conn, "mailgun_domain", "mg.example.com")
        _insert_setting(conn, "mailgun_api_key", "key-testvalue")
        _insert_setting(conn, "mailgun_from_address", "media@example.com")
        # base_url deliberately omitted
        _add_reader(conn, "alice@example.com")
        _add_new_title(conn)

        mock_mailgun_cls = MagicMock()
        with (
            patch(_PATCH_MAILGUN, mock_mailgun_cls),
            patch(_PATCH_STORAGE, return_value=_fake_disk()),
            patch(_PATCH_RADARR, return_value=None),
            patch(_PATCH_SONARR, return_value=None),
            pytest.raises(NewsletterConfigError, match="base_url"),
        ):
            send_newsletter(conn, _SECRET_KEY)

        mock_mailgun_cls.assert_not_called()

    @pytest.mark.parametrize(
        "bad_url",
        [
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "file:///etc/passwd",
            "ftp://files.example.com",
            "//example.com",  # protocol-relative — also rejected
        ],
    )
    def test_non_http_base_url_raises_config_error(self, db_path, bad_url):
        """base_url with a non-HTTP(S) scheme must be rejected before sending.

        A javascript: or data: base_url would produce XSS-grade href values in
        the newsletter HTML, so the service must refuse to proceed.
        """
        conn = init_db(str(db_path))
        _insert_setting(conn, "mailgun_domain", "mg.example.com")
        _insert_setting(conn, "mailgun_api_key", "key-testvalue")
        _insert_setting(conn, "mailgun_from_address", "media@example.com")
        _insert_setting(conn, "base_url", bad_url)
        _add_reader(conn, "alice@example.com")
        _add_new_title(conn)

        mock_mailgun_cls = MagicMock()
        with (
            patch(_PATCH_MAILGUN, mock_mailgun_cls),
            patch(_PATCH_STORAGE, return_value=_fake_disk()),
            patch(_PATCH_RADARR, return_value=None),
            patch(_PATCH_SONARR, return_value=None),
            pytest.raises(NewsletterConfigError, match="base_url"),
        ):
            send_newsletter(conn, _SECRET_KEY)

        mock_mailgun_cls.assert_not_called()

    def test_missing_domain_only_raises_config_error(self, db_path):
        conn = init_db(str(db_path))
        _insert_setting(conn, "mailgun_api_key", "key-testvalue")
        _insert_setting(conn, "mailgun_from_address", "media@example.com")
        _insert_setting(conn, "base_url", "http://mediaman.local")
        # mailgun_domain deliberately omitted
        _add_reader(conn, "alice@example.com")
        _add_new_title(conn)

        mock_mailgun_cls = MagicMock()
        with (
            patch(_PATCH_MAILGUN, mock_mailgun_cls),
            patch(_PATCH_STORAGE, return_value=_fake_disk()),
            patch(_PATCH_RADARR, return_value=None),
            patch(_PATCH_SONARR, return_value=None),
            pytest.raises(NewsletterConfigError, match="mailgun_domain"),
        ):
            send_newsletter(conn, _SECRET_KEY)


class TestSendNewsletterNoRecipients:
    @pytest.fixture(autouse=True)
    def _patch_boundaries(self):
        with (
            patch(_PATCH_STORAGE, return_value=_fake_disk()),
            patch(_PATCH_RADARR, return_value=None),
            patch(_PATCH_SONARR, return_value=None),
        ):
            yield

    def test_no_recipients_sends_nothing(self, db_path):
        """When nobody gets the weekly email, no email is sent even if Mailgun is configured."""
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _add_new_title(conn)

        mock_mailgun_cls = MagicMock()
        with patch(_PATCH_MAILGUN, mock_mailgun_cls):
            send_newsletter(conn, _SECRET_KEY)

        mock_mailgun_cls.assert_not_called()


class TestSendNewsletterWithNewTitles:
    @pytest.fixture(autouse=True)
    def _patch_boundaries(self):
        with (
            patch(_PATCH_STORAGE, return_value=_fake_disk()),
            patch(_PATCH_RADARR, return_value=None),
            patch(_PATCH_SONARR, return_value=None),
        ):
            yield

    def test_a_new_title_triggers_the_email(self, db_path):
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _add_reader(conn, "alice@example.com")
        _add_new_title(conn)

        mock_mailgun_instance = MagicMock()
        with patch(_PATCH_MAILGUN, return_value=mock_mailgun_instance):
            send_newsletter(conn, _SECRET_KEY)

        mock_mailgun_instance.send.assert_called_once()
        call_kwargs = mock_mailgun_instance.send.call_args
        assert call_kwargs.kwargs["to"] == "alice@example.com"
        assert "Test Movie" in call_kwargs.kwargs["html"]
        assert "Test Movie" in call_kwargs.kwargs["subject"]

    def test_email_send_failure_does_not_crash(self, db_path):
        """When Mailgun raises, send_newsletter logs and goes on without propagating."""
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _add_reader(conn, "alice@example.com")
        _add_new_title(conn)

        mock_mailgun_instance = MagicMock()
        mock_mailgun_instance.send.side_effect = requests.ConnectionError("Mailgun is down")

        with patch(_PATCH_MAILGUN, return_value=mock_mailgun_instance):
            result = send_newsletter(conn, _SECRET_KEY)

        assert (result.sent, result.attempted) == (0, 1)

    def test_a_refused_address_is_logged_masked_and_the_rest_still_go(self, db_path, caplog):
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _add_reader(conn, "alice@example.com")
        _add_reader(conn, "bob@example.com")
        _add_new_title(conn)

        def send(*, to, **_kwargs):
            if to == "alice@example.com":
                raise ValueError("bad recipient")

        mock_mailgun_instance = MagicMock()
        mock_mailgun_instance.send.side_effect = send
        with (
            patch(_PATCH_MAILGUN, return_value=mock_mailgun_instance),
            caplog.at_level("DEBUG", logger="mediaman.services.mail.newsletter"),
        ):
            result = send_newsletter(conn, _SECRET_KEY)

        assert (result.sent, result.attempted) == (1, 2)
        logged = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
        assert "alice@example.com" not in logged
        assert "bob@example.com" not in logged
        assert "a***@example.com" in logged

    def test_multiple_recipients_each_get_an_email(self, db_path):
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _add_reader(conn, "alice@example.com")
        _add_reader(conn, "bob@example.com")
        _add_new_title(conn)

        mock_mailgun_instance = MagicMock()
        with patch(_PATCH_MAILGUN, return_value=mock_mailgun_instance):
            send_newsletter(conn, _SECRET_KEY)

        sent_to = {call.kwargs["to"] for call in mock_mailgun_instance.send.call_args_list}
        assert sent_to == {"alice@example.com", "bob@example.com"}

    def _history_rows(self, conn):
        return conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'sec:newsletter.sent'"
        ).fetchall()

    def test_the_weekly_send_leaves_a_history_row_with_how_many_got_it(self, db_path):
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _add_reader(conn, "alice@example.com")
        _add_reader(conn, "bob@example.com")
        _add_new_title(conn)

        with patch(_PATCH_MAILGUN, return_value=MagicMock()):
            send_newsletter(conn, _SECRET_KEY)

        (row,) = self._history_rows(conn)
        assert '"sent_to":2' in row["detail"]
        assert "alice@example.com" not in row["detail"]

    def test_a_weekly_send_that_reaches_nobody_leaves_no_row(self, db_path):
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _add_reader(conn, "alice@example.com")
        _add_new_title(conn)

        down = MagicMock()
        down.send.side_effect = requests.ConnectionError("Mailgun is down")
        with patch(_PATCH_MAILGUN, return_value=down):
            send_newsletter(conn, _SECRET_KEY)

        assert self._history_rows(conn) == []

    def test_an_admin_s_send_leaves_its_row_to_the_caller(self, db_path):
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _add_reader(conn, "alice@example.com")
        _add_new_title(conn)

        with patch(_PATCH_MAILGUN, return_value=MagicMock()):
            send_newsletter(conn, _SECRET_KEY, mark_notified=False)

        assert self._history_rows(conn) == []


class TestSendNewsletterRecipientOverride:
    @pytest.fixture(autouse=True)
    def _patch_boundaries(self):
        with (
            patch(_PATCH_STORAGE, return_value=_fake_disk()),
            patch(_PATCH_RADARR, return_value=None),
            patch(_PATCH_SONARR, return_value=None),
        ):
            yield

    def test_recipients_override_bypasses_who_gets_it(self, db_path):
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        # Nobody gets it in the DB
        _add_new_title(conn)

        mock_mailgun_instance = MagicMock()
        with patch(_PATCH_MAILGUN, return_value=mock_mailgun_instance):
            send_newsletter(
                conn,
                _SECRET_KEY,
                recipients=["override@example.com"],
            )

        mock_mailgun_instance.send.assert_called_once()
        assert mock_mailgun_instance.send.call_args.kwargs["to"] == "override@example.com"


class TestNewsletterSuggestionContext:
    """Suggestion rows must be passed to the template as explicit dicts, not raw DB rows."""

    @pytest.fixture(autouse=True)
    def _patch_boundaries(self):
        with (
            patch(_PATCH_STORAGE, return_value=_fake_disk()),
            patch(_PATCH_RADARR, return_value=None),
            patch(_PATCH_SONARR, return_value=None),
        ):
            yield

    def test_suggestion_context_contains_only_known_fields(self, db_path):
        """Suggestion items in the template context must only contain the declared fields."""
        import jinja2

        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _add_reader(conn, "alice@example.com")

        now = datetime.now(UTC).isoformat()
        # Insert a suggestion row with extra DB columns that must NOT leak into the template.
        insert_suggestion(
            conn,
            title="Test Film",
            year=2024,
            media_type="movie",
            category="trending",
            tmdb_id=12345,
            imdb_id="tt0000001",
            description="A test film.",
            reason="Great reason",
            poster_url="https://example/poster.jpg",
            trailer_url="https://youtube.com/watch?v=xyz",
            rating=8.5,
            rt_rating=90,
            tagline="A tagline",
            runtime=120,
            genres='["Action"]',
            cast_json='["Actor One"]',
            director="Director One",
            trailer_key="abckey",
            imdb_rating=7.8,
            metascore=85,
            batch_id=now[:10],
            created_at=now,
        )

        captured_context: dict = {}

        def capturing_render(self_or_ctx=None, **kwargs):
            # jinja2.Template.render is called as an instance method; the first
            # positional arg is ``self`` when used as an unbound patch.
            captured_context.update(kwargs)
            return "<html></html>"

        with (
            patch(_PATCH_MAILGUN, return_value=MagicMock()),
            patch.object(jinja2.Template, "render", capturing_render),
        ):
            send_newsletter(conn, _SECRET_KEY)

        assert "this_week_items" in captured_context
        items = captured_context["this_week_items"]
        assert len(items) == 1
        item = items[0]

        # These are the only fields the template should receive.
        allowed_keys = {
            "id",
            "title",
            "media_type",
            "category",
            "description",
            "reason",
            "poster_url",
            "tmdb_id",
            "rating",
            "rt_rating",
            "download_url",
            "download_state",
        }
        extra_keys = set(item.keys()) - allowed_keys
        assert not extra_keys, f"Unexpected keys leaked into template context: {extra_keys}"


class TestEmptyRecipientsNotFallthrough:
    """Passing recipients=[] must send to nobody, not to everyone who gets it."""

    @pytest.fixture(autouse=True)
    def _patch_boundaries(self):
        with patch(_PATCH_RADARR, return_value=None), patch(_PATCH_SONARR, return_value=None):
            yield

    def test_empty_recipients_list_sends_to_nobody(self, db_path):
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _add_reader(conn, "should-not-receive@example.com")
        _add_new_title(conn)

        mock_mailgun_instance = MagicMock()
        with patch(_PATCH_MAILGUN, return_value=mock_mailgun_instance):
            send_newsletter(conn, _SECRET_KEY, recipients=[])

        mock_mailgun_instance.send.assert_not_called()


class TestTheWeeklyMailGoesOncePerWeek:
    """The weekly mail is due on Mondays at 09:00 UTC, the default; its scan ends when it ends."""

    _MONDAY = datetime(2026, 5, 11, 9, 0, tzinfo=UTC)

    @pytest.fixture(autouse=True)
    def _patch_boundaries(self):
        with (
            patch(_PATCH_STORAGE, return_value=_fake_disk()),
            patch(_PATCH_RADARR, return_value=None),
            patch(_PATCH_SONARR, return_value=None),
        ):
            yield

    def _arrived(self, conn, title: str, at: datetime) -> None:
        insert_media_item(
            conn,
            id=title,
            title=title,
            plex_rating_key=f"rk-{title}",
            file_path=f"/media/{title}.mkv",
            file_size_bytes=1,
            added_at=at.isoformat(),
        )

    def _send(self, conn, at: datetime) -> dict[str, str]:
        """Each address mailed at *at*, with its mail."""
        mailgun = MagicMock()
        with (
            patch(_PATCH_MAILGUN, return_value=mailgun),
            patch("mediaman.services.mail.newsletter.now_utc", return_value=at),
        ):
            send_newsletter(conn, _SECRET_KEY)
        return {c.kwargs["to"]: c.kwargs["html"] for c in mailgun.send.call_args_list}

    def test_a_scan_later_in_the_week_mails_only_who_had_none(self, db_path):
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _add_reader(conn, "alice@example.com")
        self._arrived(conn, "Heat", self._MONDAY - timedelta(days=1))

        monday = self._send(conn, self._MONDAY + timedelta(minutes=30))
        _add_reader(conn, "bob@example.com")
        wednesday = self._send(conn, self._MONDAY + timedelta(days=2))
        self._arrived(conn, "Ronin", self._MONDAY + timedelta(days=3))
        next_week = self._send(conn, self._MONDAY + timedelta(days=7, minutes=30))

        assert set(monday) == {"alice@example.com"}
        assert set(wednesday) == {"bob@example.com"} and "Heat" in wednesday["bob@example.com"]
        assert set(next_week) == {"alice@example.com", "bob@example.com"}

    def test_each_title_is_in_one_mail_however_long_the_scan_took(self, db_path):
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _add_reader(conn, "alice@example.com")
        self._arrived(conn, "Heat", self._MONDAY + timedelta(minutes=20))

        first = self._send(conn, self._MONDAY + timedelta(minutes=30))
        self._arrived(conn, "Ronin", self._MONDAY + timedelta(minutes=45))
        # A week on, the scan ends sooner than it did.
        second = self._send(conn, self._MONDAY + timedelta(days=7, minutes=5))

        assert "Heat" in first["alice@example.com"]
        assert "Heat" not in second["alice@example.com"]
        assert "Ronin" in second["alice@example.com"]


@pytest.mark.parametrize("mode", ["trial", "off"])
def test_last_week_s_evictions_are_mailed_whatever_the_mode_is_now(db_path, mode):
    from tests.helpers.factories import insert_audit_log

    conn = init_db(str(db_path))
    _configure_mailgun(conn)
    _add_reader(conn, "alice@example.com")
    _insert_setting(conn, "eviction_mode", mode)
    insert_media_item(
        conn,
        id="mi9",
        title="Ronin",
        plex_rating_key="rk9",
        file_path="/m/r.mkv",
        file_size_bytes=1,
    )
    insert_audit_log(
        conn,
        media_item_id="mi9",
        action="evicted",
        detail="keep_free:/media/movies",
        created_at=datetime.now(UTC).isoformat(),
    )

    mailgun = MagicMock()
    with (
        patch(_PATCH_MAILGUN, return_value=mailgun),
        patch(_PATCH_STORAGE, return_value=_fake_disk()),
        patch(_PATCH_RADARR, return_value=None),
        patch(_PATCH_SONARR, return_value=None),
    ):
        send_newsletter(conn, _SECRET_KEY)

    assert "Evicted this week" in mailgun.send.call_args.kwargs["html"]


_PATCH_SES = "mediaman.services.mail.ses.SesClient"
_PATCH_SMTP = "mediaman.services.mail.smtp.SmtpClient"


def _configure_ses(conn) -> None:
    _insert_setting(conn, "mail_provider", "ses")
    _insert_setting(conn, "ses_region", "eu-west-1")
    _insert_setting(conn, "ses_access_key_id", "AKIAIOSFODNN7EXAMPLE")
    _insert_setting(conn, "ses_secret_access_key", "ses-secret-test")
    _insert_setting(conn, "ses_from_address", "media@example.com")
    _insert_setting(conn, "base_url", "http://mediaman.local")


class TestSendNewsletterThroughTheChosenProvider:
    @pytest.fixture(autouse=True)
    def _patch_boundaries(self):
        with (
            patch(_PATCH_STORAGE, return_value=_fake_disk()),
            patch(_PATCH_RADARR, return_value=None),
            patch(_PATCH_SONARR, return_value=None),
        ):
            yield

    def test_amazon_ses_sends_it_and_mailgun_is_left_alone(self, db_path):
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _configure_ses(conn)
        _add_reader(conn, "alice@example.com")
        _add_new_title(conn)

        ses = MagicMock()
        mailgun_cls = MagicMock()
        with patch(_PATCH_SES, return_value=ses) as ses_cls, patch(_PATCH_MAILGUN, mailgun_cls):
            result = send_newsletter(conn, _SECRET_KEY)

        ses_cls.assert_called_once_with(
            "eu-west-1", "AKIAIOSFODNN7EXAMPLE", "ses-secret-test", "media@example.com"
        )
        mailgun_cls.assert_not_called()
        assert ses.send.call_args.kwargs["to"] == "alice@example.com"
        assert ses.send.call_args.kwargs["unsubscribe_url"]
        assert (result.sent, result.attempted) == (1, 1)

    def test_a_chosen_provider_half_set_up_names_what_it_lacks(self, db_path):
        conn = init_db(str(db_path))
        _configure_mailgun(conn)
        _configure_ses(conn)
        conn.execute("DELETE FROM settings WHERE key = 'ses_secret_access_key'")
        conn.commit()
        _add_reader(conn, "alice@example.com")
        _add_new_title(conn)

        with (
            patch(_PATCH_SES) as ses_cls,
            pytest.raises(NewsletterConfigError, match="ses_secret_access_key"),
        ):
            send_newsletter(conn, _SECRET_KEY)
        ses_cls.assert_not_called()

    def test_a_chosen_provider_with_nothing_set_up_is_not_configured(self, db_path):
        conn = init_db(str(db_path))
        _insert_setting(conn, "mail_provider", "smtp")
        _add_reader(conn, "alice@example.com")
        _add_new_title(conn)

        with patch(_PATCH_SMTP) as smtp_cls:
            result = send_newsletter(conn, _SECRET_KEY)
        assert result.configured is False
        smtp_cls.assert_not_called()

    def test_a_mail_server_failing_for_one_recipient_does_not_stop_the_rest(self, db_path, caplog):
        import smtplib

        from mediaman.services.mail.sending import MailTransportError

        conn = init_db(str(db_path))
        _insert_setting(conn, "mail_provider", "smtp")
        _insert_setting(conn, "smtp_host", "smtp.example.com")
        _insert_setting(conn, "smtp_from_address", "media@example.com")
        _insert_setting(conn, "base_url", "http://mediaman.local")
        _add_reader(conn, "alice@example.com")
        _add_reader(conn, "bob@example.com")
        _add_new_title(conn)

        def send(*, to, **_kwargs):
            if to == "alice@example.com":
                refused = smtplib.SMTPRecipientsRefused({to: (550, b"<alice@example.com> no")})
                raise MailTransportError("SMTPRecipientsRefused") from refused

        smtp = MagicMock()
        smtp.send.side_effect = send
        with patch(_PATCH_SMTP, return_value=smtp):
            result = send_newsletter(conn, _SECRET_KEY)

        assert smtp.send.call_count == 2
        assert (result.sent, result.attempted) == (1, 2)
        [record] = [r for r in caplog.records if "newsletter.send_failed" in r.getMessage()]
        assert record.getMessage() == (
            "newsletter.send_failed recipient=a***@example.com reply=550 <a***@example.com> no"
        )
        assert record.exc_info is None
        assert "alice@example.com" not in caplog.text

    def test_an_amazon_ses_refusal_logs_one_masked_line_and_the_rest_still_go(
        self, db_path, caplog
    ):
        from mediaman.services.infra import SafeHTTPError

        conn = init_db(str(db_path))
        _configure_ses(conn)
        _add_reader(conn, "alice@example.com")
        _add_reader(conn, "bob@example.com")
        _add_new_title(conn)

        def send(*, to, **_kwargs):
            if to == "bob@example.com":
                raise SafeHTTPError(
                    400,
                    '{"message":"Email address is not verified. The following identities '
                    'failed the check in region EU-WEST-1: bob@example.com"}',
                    "https://email.eu-west-1.amazonaws.com/v2/email/outbound-emails",
                )

        ses = MagicMock()
        ses.send.side_effect = send
        with patch(_PATCH_SES, return_value=ses):
            result = send_newsletter(conn, _SECRET_KEY)

        assert (result.sent, result.attempted) == (1, 2)
        [record] = [r for r in caplog.records if "newsletter.send_failed" in r.getMessage()]
        assert "reply=HTTP 400" in record.getMessage()
        assert "EU-WEST-1: b***@example.com" in record.getMessage()
        assert record.exc_info is None
        assert "bob@example.com" not in caplog.text
