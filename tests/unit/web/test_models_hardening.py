"""Hardening tests for ``mediaman.web.models``.

These tests cover ``extra="forbid"`` on the legacy ``LoginRequest`` /
``KeepRequest`` / ``SubscriberCreate`` models, NUL rejection in the CRLF
guard, the ``DiskThresholds.thresholds`` size cap, and the per-field
``max_length`` caps on ``SettingsUpdate``.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from mediaman.web.models import (
    ChangePasswordBody,
    CreateUserBody,
    DiskThresholds,
    KeepRequest,
    LoginRequest,
    ReauthBody,
    SettingsUpdate,
    SubscriberCreate,
    _reject_crlf,
)


class TestLoginRequestForbidsExtra:
    """``LoginRequest`` rejects unknown keys (``extra="forbid"``)."""

    def test_basic_login_passes(self):
        req = LoginRequest(username="admin", password="pw")
        assert req.username == "admin"
        assert req.password == "pw"

    def test_unknown_key_rejected(self):
        with pytest.raises(ValidationError, match="is_admin") as exc:
            LoginRequest(username="admin", password="pw", is_admin=True)
        assert "is_admin" in str(exc.value)

    def test_username_too_long_rejected(self):
        with pytest.raises(ValidationError):
            LoginRequest(username="a" * 257, password="pw")

    def test_password_too_long_rejected(self):
        with pytest.raises(ValidationError):
            LoginRequest(username="admin", password="a" * 1025)

    def test_empty_username_rejected(self):
        with pytest.raises(ValidationError):
            LoginRequest(username="", password="pw")

    def test_empty_password_rejected(self):
        with pytest.raises(ValidationError):
            LoginRequest(username="admin", password="")


class TestKeepRequestForbidsExtra:
    """``KeepRequest`` rejects unknown keys (``extra="forbid"``)."""

    def test_valid_duration_passes(self):
        req = KeepRequest(duration="7 days")
        assert req.duration == "7 days"

    def test_unknown_key_rejected(self):
        with pytest.raises(ValidationError, match="note") as exc:
            KeepRequest(duration="7 days", note="hidden")
        assert "note" in str(exc.value)

    def test_too_long_duration_rejected(self):
        """Duration max length is 32 — anything longer is bogus."""
        with pytest.raises(ValidationError):
            KeepRequest(duration="x" * 33)


class TestRejectCRLFAlsoRejectsNUL:
    """The CR/LF guard also rejects NUL bytes."""

    def test_nul_byte_rejected(self):
        with pytest.raises(ValueError, match="CR, LF, or NUL"):
            _reject_crlf("hello\x00world")

    def test_cr_still_rejected(self):
        with pytest.raises(ValueError):
            _reject_crlf("hello\rworld")

    def test_lf_still_rejected(self):
        with pytest.raises(ValueError):
            _reject_crlf("hello\nworld")

    def test_clean_string_passes(self):
        assert _reject_crlf("hello world") == "hello world"

    def test_none_passes(self):
        assert _reject_crlf(None) is None

    def test_settings_update_rejects_nul_in_strings(self):
        """Make sure the model-level CRLF validator picks up NUL too."""
        with pytest.raises(ValidationError, match="CR, LF, or NUL"):
            SettingsUpdate(nzbget_username="user\x00evil")


class TestDiskThresholdsSizeCap:
    """``DiskThresholds.thresholds`` is bounded at 64 entries."""

    def test_one_entry_passes(self):
        cfg = DiskThresholds(thresholds={"/media": 80})
        assert cfg.thresholds == {"/media": 80}

    def test_at_cap_passes(self):
        v = {f"/p/{i}": 50 for i in range(64)}
        cfg = DiskThresholds(thresholds=v)
        assert len(cfg.thresholds) == 64

    def test_over_cap_rejected(self):
        v = {f"/p/{i}": 50 for i in range(65)}
        with pytest.raises(ValidationError):
            DiskThresholds(thresholds=v)


class TestSettingsUpdateMaxLengthCaps:
    """All string fields on ``SettingsUpdate`` are bounded.  The previous
    layer only enforced length on URL fields (2048) and API-key fields
    (1024).  New caps:

    - ``nzbget_username``       128
    - ``mailgun_domain``        256
    - ``mailgun_from_address``  320
    - ``scan_day``              16
    - ``scan_time``             16
    - ``scan_timezone``         64
    """

    def test_nzbget_username_cap(self):
        with pytest.raises(ValidationError):
            SettingsUpdate(nzbget_username="a" * 129)

    def test_nzbget_username_just_under_cap_passes(self):
        update = SettingsUpdate(nzbget_username="a" * 128)
        assert update.nzbget_username == "a" * 128

    def test_mailgun_domain_cap(self):
        with pytest.raises(ValidationError):
            SettingsUpdate(mailgun_domain="a" * 257)

    def test_mailgun_from_address_cap(self):
        with pytest.raises(ValidationError):
            SettingsUpdate(mailgun_from_address="a@" + "b" * 320)

    def test_scan_day_cap(self):
        with pytest.raises(ValidationError):
            SettingsUpdate(scan_day="a" * 17)

    def test_scan_time_cap(self):
        with pytest.raises(ValidationError):
            SettingsUpdate(scan_time="a" * 17)

    def test_scan_timezone_cap(self):
        with pytest.raises(ValidationError):
            SettingsUpdate(scan_timezone="a" * 65)

    def test_plex_libraries_count_cap(self):
        """``plex_libraries`` itself is capped at 128 entries."""
        with pytest.raises(ValidationError):
            SettingsUpdate(plex_libraries=[f"L{i}" for i in range(129)])

    def test_plex_libraries_per_entry_cap(self):
        """Each entry in ``plex_libraries`` is capped at 256 chars."""
        with pytest.raises(ValidationError):
            SettingsUpdate(plex_libraries=["a" * 257])


class TestSubscriberCreateHardened:
    """``SubscriberCreate`` rejects too-long emails, invalid emails, and
    extra keys."""

    def test_valid_email_passes(self):
        req = SubscriberCreate(email="alice@example.com")
        assert req.email == "alice@example.com"

    def test_email_lowercased(self):
        req = SubscriberCreate(email="Alice@Example.COM")
        assert req.email == "alice@example.com"

    def test_invalid_email_rejected(self):
        with pytest.raises(ValidationError):
            SubscriberCreate(email="not-an-email")

    def test_email_with_crlf_rejected(self):
        with pytest.raises(ValidationError):
            SubscriberCreate(email="ok@example.com\r\nBcc: evil@evil")

    def test_email_with_nul_rejected(self):
        with pytest.raises(ValidationError):
            SubscriberCreate(email="ok\x00@example.com")

    def test_too_long_email_rejected(self):
        # 320 is the RFC 5321 max; build something larger.
        too_long = "a" * 310 + "@example.com"
        assert len(too_long) > 320
        with pytest.raises(ValidationError):
            SubscriberCreate(email=too_long)

    def test_unknown_key_rejected(self):
        with pytest.raises(ValidationError, match="active") as exc:
            SubscriberCreate(email="a@b.com", active=False)
        assert "active" in str(exc.value)


class TestUserBodyLengthCaps:
    """CreateUserBody, ChangePasswordBody, ReauthBody all cap lengths."""

    def test_create_user_username_max_length_rejected(self):
        with pytest.raises(ValidationError):
            CreateUserBody(username="a" * 257, password="pw")

    def test_create_user_password_max_length_rejected(self):
        with pytest.raises(ValidationError):
            CreateUserBody(username="admin", password="a" * 1025)

    def test_create_user_empty_username_rejected(self):
        with pytest.raises(ValidationError):
            CreateUserBody(username="", password="pw")

    def test_create_user_empty_password_rejected(self):
        with pytest.raises(ValidationError):
            CreateUserBody(username="admin", password="")

    def test_create_user_valid_passes(self):
        body = CreateUserBody(username="admin", password="s3cr3t")
        assert body.username == "admin"
        assert body.password == "s3cr3t"

    def test_change_password_old_password_max_length_rejected(self):
        with pytest.raises(ValidationError):
            ChangePasswordBody(old_password="a" * 1025, new_password="newpw")

    def test_change_password_new_password_max_length_rejected(self):
        with pytest.raises(ValidationError):
            ChangePasswordBody(old_password="oldpw", new_password="a" * 1025)

    def test_change_password_empty_old_password_rejected(self):
        with pytest.raises(ValidationError):
            ChangePasswordBody(old_password="", new_password="newpw")

    def test_change_password_empty_new_password_rejected(self):
        with pytest.raises(ValidationError):
            ChangePasswordBody(old_password="oldpw", new_password="")

    def test_reauth_password_max_length_rejected(self):
        with pytest.raises(ValidationError):
            ReauthBody(password="a" * 1025)

    def test_reauth_empty_password_rejected(self):
        with pytest.raises(ValidationError):
            ReauthBody(password="")

    def test_reauth_valid_passes(self):
        body = ReauthBody(password="correct-horse-battery-staple")
        assert body.password == "correct-horse-battery-staple"


class TestDiskThresholdsSettingsUpdateCap:
    """SettingsUpdate.disk_thresholds is capped at 256 entries."""

    def test_disk_thresholds_over_256_entries_rejected(self):
        big = {str(i): {"path": f"/p/{i}", "threshold": 50} for i in range(257)}
        with pytest.raises(ValidationError):
            SettingsUpdate(disk_thresholds=big)

    def test_disk_thresholds_exactly_256_entries_accepted(self):
        at_cap = {str(i): {"path": f"/p/{i}", "threshold": 50} for i in range(256)}
        update = SettingsUpdate(disk_thresholds=at_cap)
        assert len(update.disk_thresholds) == 256

    def test_disk_thresholds_none_accepted(self):
        update = SettingsUpdate(disk_thresholds=None)
        assert update.disk_thresholds is None


_DAY_RANGES = [("min_age_days", 1, 365), ("inactivity_days", 1, 365), ("grace_days", 1, 90)]


class TestSettingsUpdateDayRanges:
    """The cleanup day settings accept the range the Settings page offers."""

    @pytest.mark.parametrize(("field", "low", "high"), _DAY_RANGES)
    def test_both_ends_of_range_accepted(self, field, low, high):
        assert getattr(SettingsUpdate(**{field: low}), field) == low
        assert getattr(SettingsUpdate(**{field: high}), field) == high

    @pytest.mark.parametrize(("field", "low", "high"), _DAY_RANGES)
    def test_one_past_either_end_rejected(self, field, low, high):
        for value in (low - 1, high + 1):
            with pytest.raises(ValidationError, match=f"between {low} and {high}"):
                SettingsUpdate(**{field: value})

    @pytest.mark.parametrize(("field", "low", "high"), _DAY_RANGES)
    def test_a_day_count_with_a_fraction_is_refused_not_cut_down(self, field, low, high):
        with pytest.raises(ValidationError, match="integer"):
            SettingsUpdate(**{field: "30.5"})

    @pytest.mark.parametrize(("field", "low", "high"), _DAY_RANGES)
    def test_an_emptied_day_count_is_refused_with_the_range(self, field, low, high):
        with pytest.raises(ValidationError, match=f"between {low} and {high} days"):
            SettingsUpdate(**{field: "  "})


@pytest.mark.parametrize(
    "folder",
    ["/", "///", "downloads/completed", "/downloads/../etc", "/downloads/\x00x", "/a\r\nb"],
)
def test_a_downloads_folder_that_is_not_an_absolute_folder_below_the_root_is_refused(folder):
    with pytest.raises(ValidationError):
        SettingsUpdate(import_fix_folder=folder)


@pytest.mark.parametrize(
    ("folder", "kept"), [("/downloads/completed/", "/downloads/completed"), ("  ", "")]
)
def test_a_downloads_folder_is_kept_without_its_trailing_slash_or_emptied(folder, kept):
    assert SettingsUpdate(import_fix_folder=folder).import_fix_folder == kept


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("mail_provider", "sendgrid"),
        ("ses_region", "eu-west"),
        ("ses_region", "email.eu-west-1.attacker.example"),
        ("ses_region", "EU-WEST-1"),
        ("ses_access_key_id", "akia-lower/slash"),
        ("ses_secret_access_key", "secret\r\nX-Evil: 1"),
        ("ses_from_address", "media@example.com\r\nBcc: x@example.com"),
        ("ses_from_address", "not an address"),
        ("smtp_host", "smtp.example.com:25"),
        ("smtp_host", "http://smtp.example.com"),
        ("smtp_port", "0"),
        ("smtp_port", "65536"),
        ("smtp_port", "25a"),
        ("smtp_security", "none"),
        ("smtp_username", "user\r\nRCPT TO:<x@example.com>"),
        ("smtp_password", "pass\nword"),
        ("smtp_password", "pässword"),
        ("smtp_username", "jürgen@example.com"),
        ("smtp_from_address", "media"),
    ],
)
def test_a_mail_setting_that_cannot_be_used_is_refused(field, value):
    with pytest.raises(ValidationError):
        SettingsUpdate(**{field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("mail_provider", "ses"),
        ("ses_region", "eu-west-1"),
        ("ses_region", "us-gov-west-1"),
        ("ses_access_key_id", "AKIAIOSFODNN7EXAMPLE"),
        ("ses_from_address", "Media <media@example.com>"),
        ("smtp_host", "smtp.example.com"),
        ("smtp_host", "192.168.1.10"),
        ("smtp_port", "587"),
        ("smtp_port", ""),
        ("smtp_security", "tls"),
        ("smtp_from_address", "media@example.com"),
    ],
)
def test_a_usable_mail_setting_is_kept(field, value):
    assert getattr(SettingsUpdate(**{field: value}), field) == value


@pytest.mark.parametrize("field", ["mail_provider", "smtp_security"])
def test_a_blank_choice_is_not_sent(field):
    assert getattr(SettingsUpdate(**{field: ""}), field) is None
