"""Integration: seed DB → send_newsletter → the mail each person is handed.

Only the mail provider's HTTP layer, Sonarr's calendar and TMDB's trending list (outside
services) are faked; the database, the loaders, the tokens and the template are real.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.mail.newsletter import send_newsletter
from mediaman.platform.crypto import validate_download_token
from mediaman.platform.db import init_db
from tests.helpers.factories import (
    insert_admin_user,
    insert_audit_log,
    insert_media_item,
    insert_suggestion,
    insert_user_pick,
)

_SECRET = "0123456789abcdef" * 4  # matches conftest fixture
_NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
_DAY = _NOW.strftime("%Y-%m-%d")


@pytest.fixture
def conn(db_path):
    connection = init_db(str(db_path))
    for key, value in (
        ("mailgun_domain", "mg.example.com"),
        ("mailgun_api_key", "key-test"),
        ("mailgun_from_address", "media@example.com"),
        ("base_url", "http://mediaman.local"),
    ):
        connection.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
            (key, value, _NOW.isoformat()),
        )
    connection.commit()
    return connection


def _ago(days: float) -> str:
    return (_NOW - timedelta(days=days)).isoformat()


def _person(conn, username: str, email: str) -> int:
    user_id = insert_admin_user(conn, username=username, role="viewer")
    conn.execute("UPDATE admin_users SET email = ? WHERE id = ?", (email, user_id))
    conn.commit()
    return user_id


def _seed_week(conn) -> None:
    """amy's week: a show she is watching, her own pick, a film she asked for that came, a
    film new in the library, an eviction and an admin's deletion."""
    amy = _person(conn, "amy", "amy@example.com")
    insert_media_item(
        conn,
        id="701",
        title="Clay Show - Season 1",
        show_title="Clay Show",
        media_type="tv_season",
        season_number=1,
        plex_rating_key="701",
        show_rating_key="700",
        file_path="/m/clay",
        file_size_bytes=1,
        added_at=_ago(60),
    )
    conn.execute(
        "UPDATE media_items SET tvdb_id = 55, episode_keys = ? WHERE id = '701'",
        (json.dumps([{"key": "711", "number": 1}, {"key": "712", "number": 2}]),),
    )
    conn.execute(
        "INSERT INTO watch_progress (username, rating_key, show_rating_key, position_s,"
        " duration_s, watched, updated_at) VALUES ('amy', '711', '700', 0, 1000, 1, ?)",
        (_ago(3),),
    )
    insert_user_pick(conn, "amy", title="Own Pick", tmdb_id=22, batch_id=_DAY, reason="Because.")
    insert_suggestion(conn, title="Shared Pick", tmdb_id=21, batch_id=_DAY, poster_url=None)
    for key, title, tmdb_id in (("801", "Asked Film", 31), ("802", "Fresh Film", 32)):
        insert_media_item(
            conn,
            id=key,
            title=title,
            plex_rating_key=key,
            file_path=f"/m/{key}",
            file_size_bytes=1,
            added_at=_ago(1),
        )
        conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (tmdb_id, key))
    conn.execute(
        "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at)"
        " VALUES (?, 'movie', 31, ?)",
        (amy, _ago(2)),
    )
    insert_audit_log(
        conn, media_item_id="gone1", action="evicted", detail="for:X", created_at=_ago(1)
    )
    insert_audit_log(
        conn,
        media_item_id="hand1",
        action="deleted",
        detail="Deleted: Hand Deleted Film [rk:9]",
        created_at=_ago(1),
    )
    conn.commit()


class _Tmdb:
    def trending(self):
        return [
            {"media_type": "movie", "id": 32, "title": "Fresh Film"},
            {"media_type": "tv", "id": 90, "name": "Hot Show", "first_air_date": "2026-01-05"},
        ]


def _send(conn, *, at=_NOW) -> list[dict]:
    sent: list[dict] = []

    class FakeMailgunClient:
        def __init__(self, *args, **kwargs):
            pass

        def send(self, *, to, subject, html, unsubscribe_url=None):
            sent.append({"to": to, "subject": subject, "html": html})

    with (
        patch("mediaman.domain.mail.mailgun.MailgunClient", FakeMailgunClient),
        patch("mediaman.domain.mail.newsletter.now_utc", return_value=at),
        patch("mediaman.domain.library.metadata.tmdb.TmdbClient.from_db", return_value=_Tmdb()),
    ):
        send_newsletter(conn, _SECRET)
    return sent


def _in_order(html: str, *words: str) -> list[str]:
    return [w for w in sorted(words, key=html.find) if w in html]


def test_the_mail_runs_up_next_what_is_new_the_asked_first_picks_then_trending(conn):
    _seed_week(conn)

    (mail,) = _send(conn)

    html = mail["html"]
    order = ["Clay Show", "Asked Film", "You asked", "Fresh Film", "Own Pick", "Hot Show"]
    html = html[html.index("<h1") :]  # past the line a mail app shows beside the subject
    assert _in_order(html, *order) == order
    assert "/watch/play/712" in html
    assert "Shared Pick" not in html


def test_no_eviction_no_deletion_and_no_storage_line_reach_the_mail(conn):
    _seed_week(conn)

    (mail,) = _send(conn)

    assert "Evicted" not in mail["html"]
    assert "Hand Deleted Film" not in mail["html"]
    assert "reclaimable" not in mail["html"]


def test_a_new_episode_of_their_show_leads_the_mail(conn, monkeypatch):
    _seed_week(conn)
    engine = FakeEngine(now=_NOW)
    aired = [(_NOW - timedelta(days=30)).date(), (_NOW - timedelta(days=1)).date()]
    named = {EpisodeRef(1, 2): "Raku Night"}
    engine.know_show(9055, "Clay Show", tvdb_id=55, seasons={1: aired}, titles=named)
    engine.add_title(TitleKey("tv", 9055))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])

    (mail,) = _send(conn)

    assert mail["subject"] == "Clay Show has a new episode"
    assert "Raku Night" in mail["html"]


def test_every_recipient_s_download_links_name_their_own_account_and_no_address(conn):
    _seed_week(conn)
    bob = _person(conn, "bob", "bob@example.com")
    insert_user_pick(conn, "bob", title="Bob Pick", tmdb_id=23, batch_id=_DAY)
    amy = conn.execute("SELECT id FROM admin_users WHERE username = 'amy'").fetchone()[0]

    mails = {m["to"]: m for m in _send(conn)}

    assert set(mails) == {"amy@example.com", "bob@example.com"}
    for to, user_id in (("amy@example.com", amy), ("bob@example.com", bob)):
        tokens = re.findall(r'href="http://mediaman.local/download/([^"]+)"', mails[to]["html"])
        assert tokens
        for token in tokens:
            payload = validate_download_token(token, _SECRET)
            assert payload["uid"] == user_id
            assert "email" not in payload


def test_a_week_with_nothing_new_for_them_sends_nothing(conn):
    _seed_week(conn)
    _send(conn)

    # A week on: no new pick, nothing arrived, no new episode.
    assert _send(conn, at=_NOW + timedelta(days=7)) == []
