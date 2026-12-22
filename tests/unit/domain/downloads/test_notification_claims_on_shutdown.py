"""What happens to claimed download-ready emails when mediaman shuts down mid-tick."""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from tests.helpers.factories import insert_download_notification, insert_settings


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    from mediaman.domain.downloads import _notification_claims
    from mediaman.domain.downloads._notification_backoff import _backoff_state
    from mediaman.platform.db import init_db

    monkeypatch.setattr(_notification_claims, "_batch_stamps", set(), raising=False)
    monkeypatch.setattr(_notification_claims, "_sent_unrecorded", {})
    _backoff_state.clear()
    path = str(tmp_path / "mm.db")
    conn = init_db(path)
    insert_settings(
        conn,
        mailgun_domain="test.example.com",
        mailgun_api_key="dummy-key",
        mailgun_from_address="noreply@test.example.com",
    )
    for tmdb_id in (1, 2):
        insert_download_notification(
            conn, email="user@example.com", title=f"Film {tmdb_id}", tmdb_id=tmdb_id
        )
    conn.close()
    return path


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _notified(path: str) -> list[int]:
    conn = _connect(path)
    try:
        return [r[0] for r in conn.execute("SELECT notified FROM download_notifications")]
    finally:
        conn.close()


def _publish_two_films(monkeypatch, gate=None):
    """The engine on, holding both films; with *gate*, a lookup waits for it."""
    engine = FakeEngine(now=datetime.now(UTC))
    for tmdb_id in (1, 2):
        key = TitleKey("movie", tmdb_id)
        engine.know_movie(tmdb_id, f"Film {tmdb_id}", year=2025)
        engine.add_title(key)
        engine.offer(
            Release(key, f"film-{tmdb_id}", 1, "Indexer A", f"Film.{tmdb_id}", "1080p", 1000, 1)
        )
    engine.run_searches()
    for item in engine.queue():
        engine.finish(item.ref)
    if gate is not None:
        real = engine.title_for

        def title_for(*args, **kwargs):
            gate.wait(10)
            return real(*args, **kwargs)

        monkeypatch.setattr(engine, "title_for", title_for)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])


def _wire(monkeypatch, *, movies_gate=None, send_gate=None):
    """The engine holds both films; return the list each sent email lands in."""
    sent: list[str] = []
    _publish_two_films(monkeypatch, movies_gate)
    mailgun = MagicMock()

    def send(to, subject, html):
        if send_gate is not None:
            send_gate.wait(10)
        sent.append(subject)

    mailgun.send.side_effect = send
    monkeypatch.setattr("mediaman.domain.mail.mailgun.MailgunClient", lambda *a, **kw: mailgun)
    return sent


def _tick(path: str) -> None:
    from mediaman.domain.downloads.notifications import check_download_notifications

    conn = _connect(path)
    try:
        check_download_notifications(conn, secret_key="x" * 64)
    finally:
        conn.close()


def _shut_down(path: str) -> None:
    from mediaman.app import _shutdown

    _shutdown(SimpleNamespace(state=SimpleNamespace(db=_connect(path))), False)


def _until(check) -> None:
    for _ in range(500):
        if check():
            return
        threading.Event().wait(0.01)
    raise AssertionError("condition never came true")


def test_emails_claimed_but_not_yet_sent_are_freed_at_shutdown_and_sent_once(db_path, monkeypatch):
    gate = threading.Event()
    sent = _wire(monkeypatch, movies_gate=gate)
    tick = threading.Thread(target=_tick, args=(db_path,))
    tick.start()
    _until(lambda: _notified(db_path) == [2, 2])

    _shut_down(db_path)
    assert _notified(db_path) == [0, 0]

    gate.set()
    tick.join(10)
    assert sent == []

    from mediaman.domain.downloads import _notification_claims

    _notification_claims._ending.clear()  # the next start
    _tick(db_path)
    assert len(sent) == 2
    assert _notified(db_path) == [1, 1]


def test_an_email_on_its_way_out_at_shutdown_is_not_sent_again(db_path, monkeypatch):
    gate = threading.Event()
    sent = _wire(monkeypatch, send_gate=gate)
    tick = threading.Thread(target=_tick, args=(db_path,))
    tick.start()
    from mediaman.domain.mail.mailgun import MailgunClient

    _until(lambda: MailgunClient().send.call_count == 1)

    _shut_down(db_path)
    gate.set()
    tick.join(10)
    from mediaman.domain.downloads import _notification_claims

    _notification_claims._ending.clear()  # the next start
    _tick(db_path)

    assert sorted(sent) == sorted(set(sent))
    assert len(sent) == 2
    assert _notified(db_path) == [1, 1]


def test_an_email_sent_but_not_written_down_is_written_at_shutdown(db_path, monkeypatch):
    sent = _wire(monkeypatch)
    conn = _connect(db_path)
    conn.execute(
        "CREATE TRIGGER no_write BEFORE UPDATE OF notified ON download_notifications "
        "WHEN NEW.notified = 1 BEGIN SELECT RAISE(ABORT, 'disk I/O error'); END"
    )
    conn.commit()
    _tick(db_path)
    conn.execute("DROP TRIGGER no_write")
    conn.commit()
    conn.close()

    _shut_down(db_path)

    assert _notified(db_path) == [1, 1]
    assert len(sent) == 2


def test_a_tick_after_the_end_signal_claims_nothing(db_path):
    from mediaman.domain.downloads._notification_claims import (
        _claim_pending_notifications,
        release_claims_on_shutdown,
    )

    conn = _connect(db_path)
    try:
        release_claims_on_shutdown(conn)
        assert _claim_pending_notifications(conn) == []
    finally:
        conn.close()
    assert _notified(db_path) == [0, 0]
