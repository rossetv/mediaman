"""Who the weekly email goes to, and the footer each copy carries."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from mediaman.db import init_db
from mediaman.services.eviction.line import Storage
from mediaman.services.mail.choices import set_choices
from mediaman.services.mail.newsletter import send_newsletter
from mediaman.services.mail.newsletter.weekly import build_storage_line
from mediaman.web.auth.password_hash import create_user, set_user_email
from tests.helpers.factories import insert_media_item, insert_subscriber

_SECRET_KEY = "0123456789abcdef" * 4
_MONDAY = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
_SETTINGS_LINK = 'href="http://mediaman.local/login?next=%2F%3Fyou%3Dprofile%2Fnotifications"'


@pytest.fixture
def conn(db_path):
    conn = init_db(str(db_path))
    for key, value in {
        "mailgun_domain": "mg.example.com",
        "mailgun_api_key": "key-testvalue",
        "mailgun_from_address": "media@example.com",
        "base_url": "http://mediaman.local",
    }.items():
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
            (key, value, _MONDAY.isoformat()),
        )
    conn.commit()
    insert_media_item(
        conn,
        id="mi1",
        title="Heat",
        plex_rating_key="rk1",
        file_path="/media/heat.mkv",
        file_size_bytes=1,
        added_at=(_MONDAY - timedelta(days=1)).isoformat(),
    )
    with (
        patch("mediaman.services.infra.storage.get_aggregate_disk_usage", return_value=None),
        patch("mediaman.services.arr.build.build_radarr_from_db", return_value=None),
        patch("mediaman.services.arr.build.build_sonarr_from_db", return_value=None),
    ):
        yield conn


def _user(conn, username: str, email: str) -> None:
    create_user(conn, username, "TestPass!12345", enforce_policy=False, role="viewer")
    set_user_email(conn, username, email, allow_subscriber=True)


def _send(conn, at: datetime = _MONDAY) -> dict[str, dict]:
    """Each address mailed, with what the mailer was given for it."""
    mailgun = MagicMock()
    with (
        patch("mediaman.services.mail.mailgun.MailgunClient", return_value=mailgun),
        patch("mediaman.services.mail.newsletter.now_utc", return_value=at),
    ):
        send_newsletter(conn, _SECRET_KEY)
    return {c.kwargs["to"]: c.kwargs for c in mailgun.send.call_args_list}


def test_a_user_with_an_email_gets_it_without_subscribing(conn):
    _user(conn, "ana", "ana@example.com")

    sent = _send(conn)

    assert set(sent) == {"ana@example.com"}


def test_a_user_who_turned_it_off_gets_none_even_with_a_subscriber_row(conn):
    _user(conn, "ana", "ana@example.com")
    insert_subscriber(conn, email="ANA@example.com")
    set_choices(conn, "ana", weekly=False)
    insert_subscriber(conn, email="guest@example.com")

    assert set(_send(conn)) == {"guest@example.com"}


def test_a_user_s_copy_links_to_notification_settings_and_unsubscribe(conn):
    _user(conn, "ana", "ana@example.com")

    mail = _send(conn)["ana@example.com"]

    assert _SETTINGS_LINK in mail["html"]
    assert "because you get the weekly email" in mail["html"]
    assert ">Unsubscribe</a>" in mail["html"]
    assert "/unsubscribe?token=" in mail["unsubscribe_url"]


def test_a_guest_s_copy_has_unsubscribe_and_no_settings_link(conn):
    insert_subscriber(conn, email="guest@example.com")

    mail = _send(conn)["guest@example.com"]

    assert "Notification settings" not in mail["html"]
    assert "because you are subscribed" in mail["html"]
    assert ">Unsubscribe</a>" in mail["html"]
    assert "/unsubscribe?token=" in mail["unsubscribe_url"]


def test_an_address_mailed_as_a_guest_is_not_mailed_again_that_week_as_a_user(conn):
    insert_subscriber(conn, email="Ana@Example.com")
    first = _send(conn)
    _user(conn, "ana", "ana@example.com")

    later = _send(conn, _MONDAY + timedelta(days=2))

    assert set(first) == {"Ana@Example.com"}
    assert later == {}


def test_storage_goes_to_admins_and_guests_but_not_to_other_users(conn):
    _user(conn, "ana", "ana@example.com")
    create_user(conn, "boss", "TestPass!12345", enforce_policy=False, role="admin")
    set_user_email(conn, "boss", "boss@example.com")
    insert_subscriber(conn, email="guest@example.com")
    line = build_storage_line(
        Storage(
            disks=(),
            total_bytes=1000 << 30,
            free_bytes=100 << 30,
            keep_free_bytes=0,
            reclaimable_bytes=200 << 30,
            available_bytes=300 << 30,
            stays_bytes=700 << 30,
            other_bytes=0,
            would_be=False,
            by_kind={},
        ),
        evicted=0,
    )

    with patch("mediaman.services.mail.newsletter.load_storage_line", return_value=line):
        sent = _send(conn)

    assert "Storage:" not in sent["ana@example.com"]["html"]
    assert "Storage:" in sent["boss@example.com"]["html"]
    assert "Storage:" in sent["guest@example.com"]["html"]
