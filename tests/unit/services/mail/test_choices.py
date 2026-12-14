"""Which emails each person gets, and who gets the weekly email."""

from __future__ import annotations

from mediaman.services.mail.choices import (
    Recipient,
    email_prompt_done,
    mark_email_prompt_done,
    set_choices,
    user_choices,
    weekly_recipients,
)


def _user(conn, username, email=None, role="viewer"):
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at, email, role)"
        " VALUES (?, 'h', '2026', ?, ?)",
        (username, email, role),
    )
    conn.commit()


def _subscriber(conn, email, active=1):
    conn.execute(
        "INSERT INTO subscribers (email, active, created_at) VALUES (?, ?, '2026')",
        (email, active),
    )
    conn.commit()


class TestUserChoices:
    def test_a_new_user_gets_every_email(self, conn):
        _user(conn, "amy", "amy@example.com")
        assert user_choices(conn, "amy") == {"weekly": True, "ready": True, "updates": True}

    def test_an_address_that_unsubscribed_before_has_the_weekly_email_off(self, conn):
        _user(conn, "amy", "Amy@Example.com")
        _subscriber(conn, "amy@example.com", active=0)
        assert user_choices(conn, "amy")["weekly"] is False

    def test_a_choice_made_wins_over_an_old_unsubscribe(self, conn):
        _user(conn, "amy", "amy@example.com")
        _subscriber(conn, "amy@example.com", active=0)
        set_choices(conn, "amy", weekly=True)
        assert user_choices(conn, "amy")["weekly"] is True

    def test_setting_one_choice_leaves_the_others(self, conn):
        _user(conn, "amy", "amy@example.com")
        assert set_choices(conn, "amy", ready=False) is True
        assert user_choices(conn, "amy") == {"weekly": True, "ready": False, "updates": True}

    def test_an_unknown_user_has_no_choices_and_none_are_stored(self, conn):
        assert user_choices(conn, "ghost") is None
        assert set_choices(conn, "ghost", weekly=False) is False
        assert set_choices(conn, "ghost") is False


class TestWeeklyRecipients:
    def test_users_with_it_on_then_guests_whose_address_is_no_users(self, conn):
        _user(conn, "amy", "amy@example.com", role="admin")
        _user(conn, "bob", "bob@example.com")
        _user(conn, "cat")
        _subscriber(conn, "guest@example.com")
        _subscriber(conn, "BOB@example.com")
        _subscriber(conn, "gone@example.com", active=0)

        assert weekly_recipients(conn) == [
            Recipient("amy@example.com", "amy", True),
            Recipient("bob@example.com", "bob", False),
            Recipient("guest@example.com", None, False),
        ]

    def test_a_user_who_turned_it_off_is_not_sent_it_through_a_guest_row(self, conn):
        _user(conn, "bob", "bob@example.com")
        set_choices(conn, "bob", weekly=False)
        _subscriber(conn, "Bob@example.com")

        assert weekly_recipients(conn) == []

    def test_a_user_whose_address_unsubscribed_before_is_not_sent_it(self, conn):
        _user(conn, "bob", "bob@example.com")
        _subscriber(conn, "BOB@example.com", active=0)

        assert weekly_recipients(conn) == []

    def test_one_address_held_twice_is_sent_once(self, conn):
        _user(conn, "amy", "amy@example.com")
        _user(conn, "amy2", "AMY@example.com")
        _subscriber(conn, "Amy@Example.com")

        assert weekly_recipients(conn) == [Recipient("amy@example.com", "amy", False)]

    def test_turning_it_off_leaves_another_user_with_the_same_address_their_own(self, conn):
        _user(conn, "amy", "amy@example.com")
        _user(conn, "amy2", "AMY@example.com")
        _subscriber(conn, "Amy@Example.com")

        set_choices(conn, "amy", weekly=False)

        assert weekly_recipients(conn) == [Recipient("AMY@example.com", "amy2", False)]

    def test_a_guest_at_an_address_a_user_turned_it_off_for_gets_it_once_no_user_has_it(self, conn):
        _user(conn, "bob", "bob@example.com")
        _subscriber(conn, "Bob@example.com")
        set_choices(conn, "bob", weekly=False)
        assert weekly_recipients(conn) == []

        conn.execute("DELETE FROM admin_users WHERE username = 'bob'")

        assert weekly_recipients(conn) == [Recipient("Bob@example.com", None, False)]

    def test_an_address_held_by_a_user_and_a_guest_is_sent_once_to_the_user(self, conn):
        _subscriber(conn, "Dee@example.com")
        _user(conn, "dee", "dee@example.com")

        assert weekly_recipients(conn) == [Recipient("dee@example.com", "dee", False)]


def test_the_email_prompt_is_marked_done_for_its_session_alone(conn):
    _user(conn, "amy")
    for token in ("one", "two"):
        conn.execute(
            "INSERT INTO admin_sessions (token, token_hash, username, created_at, expires_at)"
            " VALUES (?, ?, 'amy', '2026', '2099')",
            (token, token),
        )
    conn.commit()

    assert mark_email_prompt_done(conn, "one") is True
    assert (email_prompt_done(conn, "one"), email_prompt_done(conn, "two")) == (True, False)
    assert mark_email_prompt_done(conn, "missing") is False
