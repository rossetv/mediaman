"""Integration: seed DB → send_newsletter → the mail Mailgun is handed.

Only the Mailgun HTTP layer, the disks and Radarr/Sonarr (outside services) are faked; the
database, the loaders, the tokens and the template are real.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from mediaman.core.deleted_media import record_deleted_media
from mediaman.crypto import validate_download_token
from mediaman.db import init_db
from mediaman.services.eviction.line import Storage
from mediaman.services.mail.newsletter import send_newsletter
from tests.helpers.factories import (
    insert_admin_user,
    insert_audit_log,
    insert_media_item,
    insert_suggestion,
    insert_user_pick,
)

_SECRET = "0123456789abcdef" * 4  # matches conftest fixture
_NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
_GB = 1 << 30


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


def _mode(conn, mode: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('eviction_mode', ?, 0, ?)",
        (mode, _NOW.isoformat()),
    )
    conn.commit()


def _seed_week(conn, *, role: str = "admin") -> None:
    """One of each: a new title, a shared pick, a person's pick, an eviction and an admin deletion.

    The person with the pick holds the mailed address with *role*; an admin's copy carries
    the storage line.
    """
    insert_media_item(
        conn,
        id="new1",
        title="Fresh Film",
        plex_rating_key="rk-new",
        file_path="/m/new",
        file_size_bytes=1,
        added_at=(_NOW - timedelta(days=1)).isoformat(),
    )
    conn.execute("UPDATE media_items SET tmdb_id = 11 WHERE id = 'new1'")
    day = _NOW.strftime("%Y-%m-%d")
    insert_suggestion(
        conn, title="Shared Pick", category="trending", tmdb_id=21, batch_id=day, poster_url=None
    )
    insert_admin_user(conn, username="amy", role=role)
    conn.execute("UPDATE admin_users SET email = 'viewer@example.com' WHERE username = 'amy'")
    insert_user_pick(conn, "amy", title="Own Pick", tmdb_id=22, batch_id=day, reason="Because.")
    audit_id = insert_audit_log(
        conn,
        media_item_id="gone1",
        action="evicted",
        detail="for:Brightwater",
        created_at=(_NOW - timedelta(days=1)).isoformat(),
    )
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie",
        tmdb_id=77,
        tvdb_id=None,
        season_number=None,
        title="Evicted Film",
    )
    insert_audit_log(
        conn,
        media_item_id="hand1",
        action="deleted",
        detail="Deleted: Hand Deleted Film [rk:9]",
        created_at=(_NOW - timedelta(days=1)).isoformat(),
    )
    conn.commit()


def _storage(would_be: bool) -> Storage:
    return Storage(
        disks=(),
        total_bytes=1638 * _GB,
        free_bytes=45 * _GB,
        keep_free_bytes=40 * _GB,
        reclaimable_bytes=1189 * _GB,
        available_bytes=1194 * _GB,
        stays_bytes=404 * _GB,
        other_bytes=0,
        would_be=would_be,
        by_kind={},
    )


def _send(conn, *, upcoming=()) -> list[dict]:
    sent: list[dict] = []

    class FakeMailgunClient:
        def __init__(self, *args, **kwargs):
            pass

        def send(self, *, to, subject, html, unsubscribe_url=None):
            sent.append({"to": to, "subject": subject, "html": html})

    mode = conn.execute("SELECT value FROM settings WHERE key='eviction_mode'").fetchone()
    with (
        patch("mediaman.services.mail.mailgun.MailgunClient", FakeMailgunClient),
        patch("mediaman.services.mail.newsletter.now_utc", return_value=_NOW),
        patch(
            "mediaman.services.mail.newsletter.weekly.available",
            return_value=_storage(mode is not None and mode["value"] != "on"),
        ),
        patch(
            "mediaman.services.arr.fetcher.fetch_arr_queue_result",
            return_value=SimpleNamespace(cards=list(upcoming)),
        ),
    ):
        send_newsletter(conn, _SECRET)
    return sent


_UPCOMING = {
    "title": "Seventh Mile",
    "kind": "movie",
    "is_upcoming": True,
    "release_label": "Releases 18 Dec 2026",
    "poster_url": "",
}


def _headings(html: str) -> list[str]:
    wanted = (
        "New this week",
        "Picked for you",
        "Worth a look this week",
        "Coming up",
        "Evicted this week",
        "Storage:",
    )
    return [w for w in sorted(wanted, key=html.find) if w in html]


def test_the_mail_runs_new_picks_coming_evicted_then_the_storage_line(conn):
    _seed_week(conn)

    (mail,) = _send(conn, upcoming=[_UPCOMING])

    assert _headings(mail["html"]) == [
        "New this week",
        "Picked for you",
        "Worth a look this week",
        "Coming up",
        "Evicted this week",
        "Storage:",
    ]
    assert "Leaving soon" not in mail["html"]
    assert mail["subject"] == "New this week: Fresh Film"


def test_a_user_who_is_not_an_admin_gets_no_storage_line(conn):
    _seed_week(conn, role="viewer")

    (mail,) = _send(conn)

    assert "Evicted this week" in mail["html"]
    assert "Storage:" not in mail["html"]
    assert "reclaimable" not in mail["html"]


def test_an_admin_deletion_never_appears_in_the_mail(conn):
    _seed_week(conn)

    (mail,) = _send(conn)

    assert "Evicted Film" in mail["html"]
    assert "Hand Deleted Film" not in mail["html"]


def test_each_evicted_title_has_a_download_again_link_that_needs_no_sign_in(conn):
    _seed_week(conn)

    (mail,) = _send(conn)

    (token,) = re.findall(
        r'href="http://mediaman.local/download/([^"]+)"[^>]*>Download again', mail["html"]
    )
    payload = validate_download_token(token, _SECRET)
    assert payload is not None
    assert (payload["act"], payload["title"], payload["tmdb"], payload["email"]) == (
        "redownload",
        "Evicted Film",
        77,
        "viewer@example.com",
    )


def test_a_mode_saved_as_a_trial_run_mails_as_off_with_no_trial_words(conn):
    _seed_week(conn)
    insert_audit_log(
        conn,
        media_item_id="t1",
        action="evicted_trial",
        created_at=(_NOW - timedelta(days=1)).isoformat(),
    )
    _mode(conn, "trial")

    (mail,) = _send(conn)

    assert "Evicted Film" in mail["html"]
    assert "would be reclaimable" in mail["html"]
    assert "trial run" not in mail["html"].lower()
    assert "trial run" not in mail["subject"].lower()


def test_with_eviction_off_the_week_s_evictions_stay_and_the_storage_line_says_would_be(conn):
    _seed_week(conn)
    _mode(conn, "off")

    (mail,) = _send(conn)

    assert "Evicted Film" in mail["html"]
    assert "A trial run" not in mail["html"]
    assert "would be reclaimable" in mail["html"]


def test_an_ordinary_week_has_no_trial_banner_and_says_reclaimable(conn):
    _seed_week(conn)
    insert_audit_log(
        conn,
        media_item_id="t1",
        action="evicted_trial",
        created_at=(_NOW - timedelta(days=1)).isoformat(),
    )

    (mail,) = _send(conn)

    assert "A trial run" not in mail["html"]
    assert "In this trial run" not in mail["html"]
    assert "reclaimable," in mail["html"]
    assert "would be reclaimable" not in mail["html"]


def test_nothing_to_say_sends_nothing(conn):
    # Only an old eviction and an old title: nothing this week.
    insert_audit_log(
        conn,
        media_item_id="gone1",
        action="evicted",
        detail="for:X",
        created_at=(_NOW - timedelta(days=20)).isoformat(),
    )
    conn.commit()

    assert _send(conn) == []


def test_with_a_saved_trial_run_mode_a_week_with_only_real_evictions_still_sends_them(conn):
    insert_audit_log(
        conn,
        media_item_id="gone1",
        action="evicted",
        detail="for:X",
        created_at=(_NOW - timedelta(days=1)).isoformat(),
    )
    insert_admin_user(conn, username="amy")
    conn.execute("UPDATE admin_users SET email = 'viewer@example.com' WHERE username = 'amy'")
    _mode(conn, "trial")

    (mail,) = _send(conn)

    assert "Evicted this week" in mail["html"]


def test_every_recipient_gets_links_minted_for_their_own_address(conn):
    _seed_week(conn)
    insert_admin_user(conn, username="bob", role="viewer")
    conn.execute("UPDATE admin_users SET email = 'bob@example.com' WHERE username = 'bob'")
    conn.commit()

    mails = _send(conn)

    assert {m["to"] for m in mails} == {"viewer@example.com", "bob@example.com"}
    for mail in mails:
        (token,) = re.findall(r'download/([^"]+)"[^>]*>Download again', mail["html"])
        assert validate_download_token(token, _SECRET)["email"] == mail["to"]
