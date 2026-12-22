"""Deleting an account ends its hold on what it asked for: nobody is mailed for it."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from mediaman.domain.auth.password_hash import create_user, delete_user
from mediaman.domain.downloads import request_updates
from mediaman.domain.downloads.notifications import check_download_notifications
from mediaman.domain.engine import current
from mediaman.domain.engine.api import QueueStatus, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from tests.helpers.factories import insert_download_notification, insert_settings

_GONE = "gone@example.com"
_FILM = {"kind": "movie", "tmdb_id": 42}


@pytest.fixture
def mailer(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr("mediaman.domain.mail.provider.load_mailer", lambda conn, key: client)
    return client


@pytest.fixture
def people(conn):
    """The ids of an admin, and of the viewer who is to be deleted."""
    for name, email in (("boss", "boss@example.com"), ("sam", _GONE)):
        create_user(conn, name, "pw", enforce_policy=False)
        conn.execute("UPDATE admin_users SET email = ? WHERE username = ?", (email, name))
        conn.commit()
    return {row["username"]: row["id"] for row in conn.execute("SELECT * FROM admin_users")}


def _delete_sam(conn, people) -> None:
    assert delete_user(conn, people["sam"], current_username="boss")


def _ask(conn, **fields) -> int:
    row = {"email": _GONE, "title": "Dune", "tmdb_id": 42}
    return insert_download_notification(conn, **{**row, **fields})


def _mailed(mailer) -> list[str]:
    return sorted(c.kwargs["to"] for c in mailer.send.call_args_list)


def test_a_title_that_arrives_is_not_mailed_for_the_deleted_account(
    conn, people, mailer, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    engine = FakeEngine(now=datetime.now(UTC))
    monkeypatch.setattr(current, "_published", [engine])
    insert_settings(conn, base_url="http://mm.local")
    key = TitleKey("movie", 42)
    engine.know_movie(42, "Dune", year=2025)
    engine.add_title(key)
    engine.offer(
        Release(
            key=key,
            guid="dune",
            indexer_id=1,
            indexer="Indexer A",
            name="Release.Dune.1080p",
            quality="1080p",
            size_bytes=1000,
            age_days=1,
        )
    )
    engine.run_searches()
    for item in engine.queue():
        if item.status is not QueueStatus.SEARCHING:
            engine.finish(item.ref)

    _ask(conn, username="sam")
    _ask(conn, email="GONE@example.com")  # from an emailed link, which names no account
    # Sent to the address before the account was made, and another person's: both stay.
    _ask(conn, created_at=datetime.now(UTC) - timedelta(days=1))
    _ask(conn, email="boss@example.com", username="boss")

    _delete_sam(conn, people)
    check_download_notifications(conn, "key")

    assert _mailed(mailer) == ["boss@example.com", _GONE]


def test_neither_update_mail_goes_for_the_deleted_account(conn, people, mailer):
    now = time.time()
    hours_ago = datetime.fromtimestamp(now, UTC) - timedelta(hours=2)
    conn.execute("UPDATE admin_users SET created_at = '2020-01-01T00:00:00+00:00'")
    for asked_by in ("sam", None):
        _ask(conn, username=asked_by, created_at=hours_ago)
        _ask(conn, username=asked_by, tmdb_id=43, created_at=hours_ago)
    request_updates.close_given_up(conn, {"kind": "movie", "tmdb_id": 43}, None)

    _delete_sam(conn, people)
    searching = {**_FILM, "searching_since": now - 7200}
    request_updates.send_request_updates(conn, "key", [searching], now=now)

    assert _mailed(mailer) == []


def test_an_account_deleted_while_update_mails_go_out_gets_none_of_the_rest(conn, people, mailer):
    conn.execute("UPDATE admin_users SET created_at = '2020-01-01T00:00:00+00:00'")
    hours_ago = datetime.now(UTC) - timedelta(hours=2)
    for fields in ({"email": "boss@example.com", "username": "boss"}, {"username": "sam"}, {}):
        _ask(conn, created_at=hours_ago, **fields)
    request_updates.close_given_up(conn, _FILM, None)
    mailer.send.side_effect = lambda **_: delete_user(conn, people["sam"], current_username="boss")

    request_updates.send_request_updates(conn, "key", [], now=time.time())

    assert _mailed(mailer) == ["boss@example.com"]
