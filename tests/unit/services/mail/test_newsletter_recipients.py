"""Who the weekly email goes to, and the footer each copy carries."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from mediaman.db import init_db
from mediaman.services.mail.choices import set_choices
from mediaman.services.mail.newsletter import send_newsletter
from mediaman.web.auth.password_hash import create_user, set_user_email
from tests.helpers.factories import insert_media_item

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
    set_user_email(conn, username, email)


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


def test_a_user_who_turned_it_off_gets_none(conn):
    _user(conn, "ana", "ana@example.com")
    set_choices(conn, "ana", weekly=False)
    _user(conn, "bea", "bea@example.com")

    assert set(_send(conn)) == {"bea@example.com"}


def test_a_user_s_copy_links_to_notification_settings_and_unsubscribe(conn):
    _user(conn, "ana", "ana@example.com")

    mail = _send(conn)["ana@example.com"]

    assert _SETTINGS_LINK in mail["html"]
    assert "weekly email is on" in mail["html"]
    assert ">Unsubscribe</a>" in mail["html"]
    assert "/unsubscribe?token=" in mail["unsubscribe_url"]


def test_an_address_mailed_is_not_mailed_again_that_week_written_another_way(conn):
    _user(conn, "ana", "Ana@Example.com")
    first = _send(conn)
    set_user_email(conn, "ana", "ana@example.com")

    later = _send(conn, _MONDAY + timedelta(days=2))

    assert set(first) == {"Ana@Example.com"}
    assert later == {}


def _plays(conn, username: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES (?, 'movie', 'Heat', ?)",
            (username, (_MONDAY - timedelta(days=30)).isoformat()),
        )


def test_someone_who_has_played_nothing_is_asked_to_the_check_in_once(conn):
    _user(conn, "ana", "ana@example.com")

    first = _send(conn)
    insert_media_item(
        conn,
        id="mi2",
        title="Ronin",
        plex_rating_key="rk2",
        file_path="/media/ronin.mkv",
        file_size_bytes=1,
        added_at=(_MONDAY + timedelta(days=6)).isoformat(),
    )
    later = _send(conn, _MONDAY + timedelta(days=7))

    assert "profile%2Ftaste" in first["ana@example.com"]["html"]
    assert later == {}


def test_a_week_with_nothing_new_for_them_sends_nothing(conn):
    _user(conn, "ana", "ana@example.com")
    _plays(conn, "ana")
    first = _send(conn)

    later = _send(conn, _MONDAY + timedelta(days=7))

    assert "profile%2Ftaste" not in first["ana@example.com"]["html"]
    assert later == {}


def test_a_pick_s_download_link_names_the_account_and_not_the_address(conn):
    from mediaman.crypto import validate_download_token
    from tests.helpers.factories import insert_user_pick

    _user(conn, "ana", "ana@example.com")
    insert_user_pick(
        conn, "ana", title="Ronin", tmdb_id=8195, batch_id=_MONDAY.strftime("%Y-%m-%d")
    )
    ana_id = conn.execute("SELECT id FROM admin_users WHERE username = 'ana'").fetchone()[0]
    week = {}
    real = __import__(
        "mediaman.services.mail.newsletter.recipients", fromlist=["week_for"]
    ).week_for

    def keep(email, person, shared):
        week[email] = real(email, person, shared)
        return week[email]

    with (
        patch("mediaman.services.mail.newsletter.recipients.week_for", side_effect=keep),
        patch("mediaman.services.mail.newsletter.summary.disliked_titles", return_value=set()),
    ):
        _send(conn)

    (pick,) = week["ana@example.com"].picks
    token = pick.download_url.rsplit("/", 1)[1]
    payload = validate_download_token(token, _SECRET_KEY)
    assert payload["uid"] == ana_id
    assert "email" not in payload
