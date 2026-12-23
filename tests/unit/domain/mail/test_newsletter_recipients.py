"""Who the weekly email goes to, and the footer each copy carries."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests

from mediaman.domain.auth.password_hash import create_user, set_user_email
from mediaman.domain.mail.choices import set_choices
from mediaman.domain.mail.newsletter import send_newsletter
from mediaman.platform.db import init_db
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
        patch("mediaman.platform.storage.get_aggregate_disk_usage", return_value=None),
    ):
        yield conn


def _user(conn, username: str, email: str) -> None:
    create_user(conn, username, "TestPass!12345", enforce_policy=False, role="viewer")
    set_user_email(conn, username, email)


def _send(conn, at: datetime = _MONDAY) -> dict[str, dict]:
    """Each address mailed, with what the mailer was given for it."""
    mailgun = MagicMock()
    with (
        patch("mediaman.domain.mail.mailgun.MailgunClient", return_value=mailgun),
        patch("mediaman.domain.mail.newsletter.now_utc", return_value=at),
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
    assert ">Stop the weekly mail</a>" in mail["html"]
    assert "/unsubscribe?token=" in mail["unsubscribe_url"]


def test_an_address_mailed_is_not_mailed_again_that_week_written_another_way(conn):
    _user(conn, "ana", "Ana@Example.com")
    first = _send(conn)
    set_user_email(conn, "ana", "ana@example.com")

    later = _send(conn, _MONDAY + timedelta(days=2))

    assert set(first) == {"Ana@Example.com"}
    assert later == {}


@pytest.mark.parametrize(
    ("failure", "sends"),
    [
        (requests.exceptions.ReadTimeout("no answer"), 1),
        (requests.exceptions.ConnectTimeout("no route"), 2),
    ],
)
def test_a_copy_is_sent_again_only_when_the_provider_surely_has_not_taken_it(conn, failure, sends):
    _user(conn, "ana", "ana@example.com")
    mailgun = MagicMock()
    mailgun.send.side_effect = [failure, None]
    with (
        patch("mediaman.domain.mail.mailgun.MailgunClient", return_value=mailgun),
        patch("mediaman.domain.mail.newsletter.now_utc", return_value=_MONDAY),
    ):
        send_newsletter(conn, _SECRET_KEY)
        send_newsletter(conn, _SECRET_KEY)

    assert mailgun.send.call_count == sends


def _plays(conn, username: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES (?, 'movie', 'Heat', ?)",
            (username, (_MONDAY - timedelta(days=30)).isoformat()),
        )


def _ai_on(conn) -> None:
    with conn:
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES ('openai_api_key', 'sk-test', 0, ?)",
            (_MONDAY.isoformat(),),
        )


_INVITE = "What do you like to watch?"


def test_someone_mediaman_knows_nothing_of_is_asked_to_the_check_in_once_then_mailed_as_usual(
    conn,
):
    _ai_on(conn)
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

    assert _INVITE in first["ana@example.com"]["html"]
    assert _INVITE not in later["ana@example.com"]["html"]
    assert "Ronin" in later["ana@example.com"]["html"]


def _no_key(conn) -> None:
    pass


def _picks_off(conn) -> None:
    _ai_on(conn)
    with conn:
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES ('suggestions_enabled', 'false', 0, ?)",
            (_MONDAY.isoformat(),),
        )


@pytest.mark.parametrize("setup", [_no_key, _picks_off], ids=["no_ai_key", "picks_off"])
def test_no_one_is_asked_to_the_check_in_while_picks_cannot_be_made(conn, setup):
    setup(conn)
    _user(conn, "ana", "ana@example.com")

    html = _send(conn)["ana@example.com"]["html"]

    assert _INVITE not in html
    assert "Heat" in html


def _ana_id(conn) -> int:
    return conn.execute("SELECT id FROM admin_users WHERE username = 'ana'").fetchone()[0]


def _rated(conn) -> None:
    with conn:
        conn.execute(
            "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, updated_at)"
            " VALUES (?, 'movie', 1, 2, ?)",
            (_ana_id(conn), _MONDAY.isoformat()),
        )


def _checked_in(conn) -> None:
    with conn:
        conn.execute(
            "INSERT INTO user_style_choices (user_id, key, name, choice, chosen_at)"
            " VALUES (?, 'slow-burn', 'Slow burn', 1, ?)",
            (_ana_id(conn), _MONDAY.isoformat()),
        )


def _talked(conn) -> None:
    with conn:
        conn.execute(
            "INSERT INTO user_taste_chat (user_id, role, text, at) VALUES (?, 'person', 'hi', ?)",
            (_ana_id(conn), _MONDAY.isoformat()),
        )


def _noted(conn) -> None:
    with conn:
        conn.execute(
            "INSERT INTO taste_portraits (user_id, note) VALUES (?, 'more slow films please')",
            (_ana_id(conn),),
        )


def _old_pick(conn) -> None:
    from tests.helpers.factories import insert_user_pick

    insert_user_pick(conn, "ana", title="Ronin", tmdb_id=8195, batch_id="2025-01-01")


@pytest.mark.parametrize(
    "told",
    [_rated, _checked_in, _talked, _noted, _old_pick],
    ids=["rated", "checked_in", "chat", "note", "pick"],
)
def test_someone_who_told_mediaman_their_taste_is_not_asked_to_the_check_in(conn, told):
    _ai_on(conn)
    _user(conn, "ana", "ana@example.com")
    told(conn)

    html = _send(conn)["ana@example.com"]["html"]

    assert _INVITE not in html
    assert "Heat" in html


def test_an_invitation_an_admin_sent_is_not_sent_again_by_the_weekly_mail(conn):
    _ai_on(conn)
    _user(conn, "ana", "ana@example.com")
    mailgun = MagicMock()
    with (
        patch("mediaman.domain.mail.mailgun.MailgunClient", return_value=mailgun),
        patch("mediaman.domain.mail.newsletter.now_utc", return_value=_MONDAY),
    ):
        send_newsletter(conn, _SECRET_KEY, recipients=["ana@example.com"], mark_notified=False)

    weekly = _send(conn, _MONDAY + timedelta(hours=1))

    assert _INVITE in mailgun.send.call_args.kwargs["html"]
    assert _INVITE not in weekly["ana@example.com"]["html"]


def test_an_address_two_accounts_share_gets_no_one_s_own_sections(conn):
    from tests.helpers.factories import insert_user_pick

    _ai_on(conn)
    _user(conn, "ana", "home@example.com")
    _user(conn, "bea", "bea@example.com")
    with conn:  # accounts made before addresses had to differ
        conn.execute("UPDATE admin_users SET email = 'home@example.com' WHERE username = 'bea'")
    insert_user_pick(
        conn, "ana", title="Ronin", tmdb_id=8195, batch_id=_MONDAY.strftime("%Y-%m-%d")
    )
    with conn:
        conn.execute(
            "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at)"
            " VALUES (?, 'movie', 949, ?)",
            (_ana_id(conn), (_MONDAY - timedelta(days=3)).isoformat()),
        )
        conn.execute("UPDATE media_items SET tmdb_id = 949 WHERE id = 'mi1'")

    with patch("mediaman.domain.mail.newsletter.summary.disliked_titles", return_value=set()):
        html = _send(conn)["home@example.com"]["html"]

    assert "Ronin" not in html and "You asked" not in html
    assert _INVITE not in html and "Notification settings" not in html
    assert "Heat" in html


def test_a_week_with_nothing_new_for_them_sends_nothing(conn):
    _user(conn, "ana", "ana@example.com")
    _plays(conn, "ana")
    first = _send(conn)

    later = _send(conn, _MONDAY + timedelta(days=7))

    assert "profile%2Ftaste" not in first["ana@example.com"]["html"]
    assert later == {}


def test_a_pick_s_download_link_names_the_account_and_not_the_address(conn):
    from mediaman.platform.crypto import validate_download_token
    from tests.helpers.factories import insert_user_pick

    _user(conn, "ana", "ana@example.com")
    insert_user_pick(
        conn, "ana", title="Ronin", tmdb_id=8195, batch_id=_MONDAY.strftime("%Y-%m-%d")
    )
    ana_id = conn.execute("SELECT id FROM admin_users WHERE username = 'ana'").fetchone()[0]
    week = {}
    real = __import__("mediaman.domain.mail.newsletter.recipients", fromlist=["week_for"]).week_for

    def keep(email, person, shared):
        week[email] = real(email, person, shared)
        return week[email]

    with (
        patch("mediaman.domain.mail.newsletter.recipients.week_for", side_effect=keep),
        patch("mediaman.domain.mail.newsletter.summary.disliked_titles", return_value=set()),
    ):
        _send(conn)

    (pick,) = week["ana@example.com"].picks
    token = pick.download_url.rsplit("/", 1)[1]
    payload = validate_download_token(token, _SECRET_KEY)
    assert payload["uid"] == ana_id
    assert "email" not in payload
