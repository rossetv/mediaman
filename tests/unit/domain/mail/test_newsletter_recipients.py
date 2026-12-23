"""Who the weekly email goes to, and the footer each copy carries."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests

from mediaman.domain.auth.password_hash import create_user, set_user_email
from mediaman.domain.mail.choices import set_choices
from mediaman.domain.mail.newsletter import send_newsletter
from mediaman.domain.mail.newsletter.sent import MAILED_PICKS_KEY
from mediaman.platform.db import init_db
from mediaman.platform.http import SafeHTTPError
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


class _Killed(BaseException):
    """The process ended here."""


def _sends(conn, send, *, at: datetime = _MONDAY) -> None:
    mailgun = MagicMock()
    mailgun.send.side_effect = send
    with (
        patch("mediaman.domain.mail.mailgun.MailgunClient", return_value=mailgun),
        patch("mediaman.domain.mail.newsletter.now_utc", return_value=at),
    ):
        send_newsletter(conn, _SECRET_KEY)


def test_a_kill_while_a_copy_goes_out_sends_nobody_a_second_one(conn):
    _user(conn, "ana", "ana@example.com")
    _user(conn, "bea", "bea@example.com")
    out: list[str] = []

    def killed(**mail):
        out.append(mail["to"])
        raise _Killed

    with pytest.raises(_Killed):
        _sends(conn, killed)
    _sends(conn, lambda **mail: out.append(mail["to"]))

    assert out == ["ana@example.com", "bea@example.com"]


def test_a_copy_that_cannot_be_written_down_does_not_go_and_the_others_do(conn):
    for name in ("ana", "bea"):
        _user(conn, name, f"{name}@example.com")
    conn.execute(
        "CREATE TRIGGER busy BEFORE INSERT ON settings WHEN NEW.key = 'newsletter_sent'"
        " AND NEW.value LIKE '%ana@%' BEGIN SELECT RAISE(ABORT, 'database is locked'); END"
    )
    out: list[str] = []

    _sends(conn, lambda **mail: out.append(mail["to"]))
    assert out == ["bea@example.com"]

    conn.execute("DROP TRIGGER busy")
    _sends(conn, lambda **mail: out.append(mail["to"]))
    assert out == ["bea@example.com", "ana@example.com"]


@pytest.mark.parametrize("at", ["load_own_picks", "recipients.week_for", "recipients.render_week"])
def test_a_fault_in_one_person_s_mail_stops_nobody_after_them(conn, at):
    import importlib

    for name in ("ana", "bea", "cleo"):
        _user(conn, name, f"{name}@example.com")
    module, _, name = f"mediaman.domain.mail.newsletter.{at}".rpartition(".")
    real = getattr(importlib.import_module(module), name)
    calls = []

    def bad_at_first(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise KeyError("bad")
        return real(*args, **kwargs)

    out: list[str] = []
    with patch(f"{module}.{name}", side_effect=bad_at_first):
        _sends(conn, lambda **mail: out.append(mail["to"]))

    assert out[-2:] == ["bea@example.com", "cleo@example.com"]


def test_a_refused_copy_takes_back_all_that_was_written_of_it(conn):
    """The next one asks to the check-in again and holds the same picks, and a week whose mail
    reached nobody is told of in the next."""
    from tests.helpers.factories import insert_user_pick

    _ai_on(conn)
    _user(conn, "ana", "ana@example.com")
    _user(conn, "bea", "bea@example.com")
    insert_user_pick(
        conn, "bea", title="Ronin", tmdb_id=8195, batch_id=_MONDAY.strftime("%Y-%m-%d")
    )
    before = {r[0]: r[1] for r in conn.execute("SELECT key, value FROM settings")}

    def refused(**_mail):
        raise SafeHTTPError(500, "down", "https://mail.example")

    _sends(conn, refused)
    after = {r[0]: r[1] for r in conn.execute("SELECT key, value FROM settings")}
    assert after == before

    first: list[dict] = []
    _sends(conn, lambda **mail: first.append(mail))
    assert {m["to"] for m in first} == {"ana@example.com", "bea@example.com"}
    assert _INVITE in first[0]["html"] and "Ronin" in first[1]["html"]


def _bea_with_picks(conn, count: int) -> set[str]:
    from tests.helpers.factories import insert_user_pick

    _user(conn, "bea", "bea@example.com")
    titles = [f"Pick {n:02d}" for n in range(count)]
    for n, title in enumerate(titles, start=1):
        insert_user_pick(conn, "bea", title=title, tmdb_id=n, batch_id=_MONDAY.strftime("%Y-%m-%d"))
    return set(titles)


def _picks_drawn(mail: dict) -> set[str]:
    return set(re.findall(r'aria-label="Get (Pick \d\d)"', mail["html"]))


def test_a_pick_no_mail_has_drawn_is_still_to_come(conn):
    picks = _bea_with_picks(conn, 5)

    first = _picks_drawn(_send(conn)["bea@example.com"])
    later = _picks_drawn(_send(conn, _MONDAY + timedelta(days=7))["bea@example.com"])

    assert len(first) == 3
    assert later == picks - first


def test_a_mail_refused_while_picks_are_off_forgets_none_they_have_had(conn):
    _bea_with_picks(conn, 3)
    _send(conn)
    _picks_off(conn)
    had = conn.execute("SELECT value FROM settings WHERE key = ?", (MAILED_PICKS_KEY,)).fetchone()

    def refused(**_mail):
        raise SafeHTTPError(500, "down", "https://mail.example")

    insert_media_item(
        conn,
        id="mi2",
        title="Ronin",
        plex_rating_key="rk2",
        file_path="/media/ronin.mkv",
        file_size_bytes=1,
        added_at=(_MONDAY + timedelta(days=6)).isoformat(),
    )
    _sends(conn, refused, at=_MONDAY + timedelta(days=7))

    held = conn.execute("SELECT value FROM settings WHERE key = ?", (MAILED_PICKS_KEY,)).fetchone()
    assert held is not None and tuple(held) == tuple(had)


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


def test_a_pick_carries_its_running_time_where_it_is_stored(conn):
    from mediaman.domain.mail.newsletter import recipients
    from tests.helpers.factories import insert_user_pick

    _user(conn, "ana", "ana@example.com")
    day = _MONDAY.strftime("%Y-%m-%d")
    insert_user_pick(conn, "ana", title="Ronin", tmdb_id=1, batch_id=day)
    insert_user_pick(conn, "ana", title="Salt", tmdb_id=2, batch_id=day)
    with conn:
        conn.execute("UPDATE user_picks SET runtime = 117 WHERE tmdb_id = 1")

    with patch.object(recipients, "render_week", return_value=("", 0)) as drawn:
        _send(conn)

    week = drawn.call_args.args[1]
    assert {p.title: p.runtime for p in week.picks} == {"Ronin": 117, "Salt": None}
