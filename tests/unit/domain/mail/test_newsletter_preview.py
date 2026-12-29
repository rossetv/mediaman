"""The next weekly mail, to look at: one person's own, with nothing sent or written."""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from mediaman.domain.mail.newsletter.personal import Person
from mediaman.domain.mail.newsletter.preview import next_letter
from mediaman.domain.mail.newsletter.sent import Sent, write_sent
from tests.helpers.factories import insert_media_item, insert_user_pick

_SECRET_KEY = "0123456789abcdef" * 4


def _person(conn, username: str, *, email: bool = True) -> Person:
    address = f"{username}@example.com" if email else None
    with conn:
        cur = conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at, email)"
            " VALUES (?, 'h', '2026-01-01T00:00:00+00:00', ?)",
            (username, address),
        )
        conn.execute(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES (?, 'movie', 'Earlier', '2026-01-01T00:00:00+00:00')",
            (username,),
        )
    return Person(int(cur.lastrowid), username, address or "")


def _arrived(conn, title: str, at: datetime) -> None:
    insert_media_item(
        conn, id=title, title=title, plex_rating_key=f"rk-{title}", added_at=at.isoformat()
    )


def _pick(conn, username: str, title: str, tmdb_id: int) -> None:
    insert_user_pick(
        conn,
        username,
        title=title,
        tmdb_id=tmdb_id,
        poster_url=f"https://image.tmdb.org/t/p/w500/{username}.jpg",
        batch_id=datetime.now(UTC).strftime("%Y-%m-%d"),
    )


@contextlib.contextmanager
def _nothing_may_happen(conn):
    """A write, a mail or a request to a model fails the test."""
    fails = AssertionError("looking at the next mail did this")
    conn.execute("PRAGMA query_only = ON")
    try:
        with (
            patch("mediaman.domain.mail.mailgun.MailgunClient", side_effect=fails) as mail,
            patch("mediaman.domain.ai.call.ask", side_effect=fails) as ai,
        ):
            yield
        mail.assert_not_called()
        ai.assert_not_called()
    finally:
        conn.execute("PRAGMA query_only = OFF")


def test_it_holds_the_person_s_own_picks_and_what_is_new_and_changes_nothing(conn):
    amy = _person(conn, "amy")
    _person(conn, "bob")
    _arrived(conn, "Monsoon Hotel", datetime.now(UTC))
    _pick(conn, "amy", "Paper Lanterns", 11)
    _pick(conn, "bob", "Salt Road", 12)
    before = list(conn.iterdump())

    with _nothing_may_happen(conn):
        letter = next_letter(conn, amy, _SECRET_KEY)

    assert letter.subject == "New: Monsoon Hotel"
    assert "Paper Lanterns" in letter.html
    assert "Salt Road" not in letter.html
    assert list(conn.iterdump()) == before


def test_its_pictures_are_this_site_s_and_its_links_lead_nowhere(conn):
    amy = _person(conn, "amy")
    _arrived(conn, "Monsoon Hotel", datetime.now(UTC))
    _pick(conn, "amy", "Paper Lanterns", 11)

    html = next_letter(conn, amy, _SECRET_KEY).html

    assert "<a " in html and "href=" not in html
    sources = [part.split('"')[0] for part in html.split('src="')[1:]]
    assert sources and all(s.startswith(("/api/", "/static/")) for s in sources), sources
    assert "preview.invalid" not in html


def test_an_account_with_no_email_has_one_too(conn):
    amy = _person(conn, "amy", email=False)
    _person(conn, "bob", email=False)
    _pick(conn, "amy", "Paper Lanterns", 11)
    _pick(conn, "bob", "Salt Road", 12)

    with _nothing_may_happen(conn):
        letter = next_letter(conn, amy, _SECRET_KEY)

    assert "Paper Lanterns" in letter.html
    assert "Salt Road" not in letter.html


def test_with_nothing_new_for_them_there_is_none(conn):
    amy = _person(conn, "amy")
    _arrived(conn, "Monsoon Hotel", datetime.now(UTC) - timedelta(days=30))

    assert next_letter(conn, amy, _SECRET_KEY) is None


def test_after_this_week_s_mail_went_it_is_the_one_after(conn):
    amy, bob = _person(conn, "amy"), _person(conn, "bob")
    now = datetime.now(UTC)
    _arrived(conn, "Monsoon Hotel", now - timedelta(days=1))
    with conn:
        # Sent an hour ago, to amy alone: bob still gets this week's.
        write_sent(conn, Sent(now - timedelta(days=7), now, frozenset({amy.email})))

    assert next_letter(conn, amy, _SECRET_KEY) is None
    assert "Monsoon Hotel" in next_letter(conn, bob, _SECRET_KEY).html
