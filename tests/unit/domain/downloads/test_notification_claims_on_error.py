"""What happens to claimed download-ready emails when an error escapes a notification tick."""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from mediaman.domain.downloads import _notification_backoff
from mediaman.domain.engine import current
from mediaman.domain.engine.api import Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from tests.helpers.factories import insert_download_notification, insert_settings


@pytest.fixture
def conn(tmp_path, monkeypatch):
    from mediaman.domain.downloads import _notification_claims
    from mediaman.platform.db import init_db

    monkeypatch.setattr(_notification_claims, "_batch_stamps", set())
    conn = init_db(str(tmp_path / "mm.db"))
    insert_settings(
        conn,
        mailgun_domain="test.example.com",
        mailgun_api_key="dummy-key",
        mailgun_from_address="noreply@test.example.com",
    )
    for tmdb_id, who in ((1, "user"), (2, "usher")):
        insert_download_notification(
            conn, email=f"{who}@example.com", title=f"Film {tmdb_id}", tmdb_id=tmdb_id
        )
    yield conn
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


@pytest.fixture
def mailgun(monkeypatch):
    """The engine holds both films; the fake Mailgun records each email it is given."""
    _publish_two_films(monkeypatch)
    client = MagicMock()
    client.sent = []
    client.send.side_effect = lambda to, subject, html, **_: client.sent.append(subject)
    monkeypatch.setattr("mediaman.domain.mail.mailgun.MailgunClient", lambda *a, **kw: client)
    return client


def _tick(conn: sqlite3.Connection) -> None:
    from mediaman.domain.downloads.notifications import check_download_notifications

    check_download_notifications(conn, secret_key="x" * 64)


def _notified(conn: sqlite3.Connection) -> list[int]:
    return [r[0] for r in conn.execute("SELECT notified FROM download_notifications ORDER BY id")]


def test_a_batch_an_error_cut_short_before_any_send_is_freed_and_sent_on_the_next_tick(
    conn, mailgun, monkeypatch
):
    from mediaman.domain.downloads import notifications

    real = notifications.by_person
    monkeypatch.setattr(notifications, "by_person", MagicMock(side_effect=OSError("gone")))
    with pytest.raises(OSError):
        _tick(conn)
    assert _notified(conn) == [0, 0]

    monkeypatch.setattr(notifications, "by_person", real)
    _tick(conn)
    assert len(mailgun.sent) == 2
    assert _notified(conn) == [1, 1]


def test_a_mail_that_cannot_be_made_waits_and_the_others_go_once(conn, mailgun, monkeypatch):
    from mediaman.domain.downloads import notifications

    real = notifications.build_request_mail

    def build(mail, news, *args, **kwargs):
        if news[0].row.title == "Film 1":
            raise KeyError("poster")
        return real(mail, news, *args, **kwargs)

    monkeypatch.setattr(notifications, "build_request_mail", build)
    _tick(conn)
    assert mailgun.sent == ["Ready: Film 2"]
    assert _notified(conn) == [0, 1]

    monkeypatch.setattr(notifications, "build_request_mail", real)
    _notification_backoff._backoff_state.clear()
    _tick(conn)
    assert mailgun.sent == ["Ready: Film 2", "Ready: Film 1"]
    assert _notified(conn) == [1, 1]


def test_an_email_an_unknown_error_cut_short_mid_send_is_not_sent_again(conn, mailgun):
    """Whether it went out is not known."""
    mailgun.send.side_effect = RuntimeError("cut off")
    _tick(conn)
    _notification_backoff._backoff_state.clear()
    _tick(conn)
    assert mailgun.send.call_count == 2
    assert _notified(conn) == [1, 1]


def test_being_told_to_end_frees_the_emails_a_tick_claimed_and_none_is_sent_twice(
    conn, mailgun, monkeypatch
):
    """The process may be killed before the lifespan's end comes."""
    from mediaman import app as app_factory
    from mediaman.domain.library.metadata import plex_stream
    from mediaman.web.routes import tv

    db_path = conn.execute("PRAGMA database_list").fetchone()["file"]
    gate = threading.Event()
    _publish_two_films(monkeypatch, gate)
    manager = SimpleNamespace(
        reap=lambda: 0, tidy_orphans=lambda: 0, stop_all=lambda: None, save_places=lambda: None
    )
    monkeypatch.setattr(plex_stream, "init_stream_manager", lambda *a, **k: manager)
    monkeypatch.setattr(app_factory, "_tidy_stream_orphans", lambda tidy: None)
    monkeypatch.setattr(app_factory, "_start_stream_reaper", lambda reap, interval: lambda: None)
    monkeypatch.setattr(tv, "save_places", lambda: None)
    acts: list = []
    monkeypatch.setattr(app_factory, "_when_told_to_end", lambda act: acts.append(act))
    app_factory._start_watch_streams("k")

    def tick() -> None:
        other = sqlite3.connect(db_path, check_same_thread=False)
        other.row_factory = sqlite3.Row
        try:
            _tick(other)
        finally:
            other.close()

    ticking = threading.Thread(target=tick)
    ticking.start()
    try:
        for _ in range(500):
            if _notified(conn) == [2, 2]:
                break
            threading.Event().wait(0.01)
        told = threading.Thread(target=acts[0])
        told.start()
        told.join(10)
        assert _notified(conn) == [0, 0]
    finally:
        gate.set()
        ticking.join(10)
    assert mailgun.sent == []

    from mediaman.domain.downloads import _notification_claims

    _notification_claims._ending.clear()  # the next start
    _tick(conn)
    assert len(mailgun.sent) == 2
    assert _notified(conn) == [1, 1]


def _refuse_giving_up(conn: sqlite3.Connection, row_id: int) -> None:
    """A database that will not mark *row_id* sent, as a full disk or a lock would."""
    conn.execute(
        "CREATE TRIGGER no_give_up BEFORE UPDATE OF notified ON download_notifications "
        f"WHEN NEW.id = {row_id} AND NEW.notified = 1 BEGIN SELECT RAISE(ABORT, 'disk full'); END"
    )
    conn.commit()


def test_a_row_that_cannot_be_given_up_leaves_the_rest_of_the_batch_to_send(conn, mailgun):
    def send(to, subject, html, **_):
        if "Film 1" in subject:
            raise ValueError("bad address")
        mailgun.sent.append(subject)

    mailgun.send.side_effect = send
    _refuse_giving_up(conn, 1)

    _tick(conn)

    assert len(mailgun.sent) == 1
    assert _notified(conn) == [0, 1]


def test_an_address_less_row_that_cannot_be_given_up_leaves_the_rest_to_send(conn, mailgun):
    conn.execute("UPDATE download_notifications SET email = 'someone' WHERE id = 1")
    conn.commit()
    _refuse_giving_up(conn, 1)

    _tick(conn)

    assert len(mailgun.sent) == 1
    assert _notified(conn) == [0, 1]


_BAD_TO = '{"message": "\'to\' parameter is not a valid address. please check documentation"}'
_BAD_FROM = '{"message": "\'from\' parameter is not a valid address. please check documentation"}'


@pytest.mark.parametrize(
    ("status", "answer", "notified"),
    [
        (400, _BAD_TO, [1, 1]),
        (400, _BAD_FROM, [0, 1]),
        (400, '{"message": "Domain not found"}', [0, 1]),
        (429, _BAD_TO, [0, 1]),
        (503, _BAD_TO, [0, 1]),
        (401, _BAD_TO, [0, 1]),
    ],
    ids=["bad-recipient", "bad-sender", "other-400", "rate-limited", "mailgun-down", "wrong-key"],
)
def test_only_an_address_mailgun_refuses_for_good_is_given_up(
    conn, mailgun, caplog, status, answer, notified
):
    from mediaman.platform.http import SafeHTTPError

    def send(to, subject, html, **_):
        if "Film 1" in subject:
            raise SafeHTTPError(status, answer, "https://x/v3")
        mailgun.sent.append(subject)

    mailgun.send.side_effect = send

    _tick(conn)

    assert len(mailgun.sent) == 1
    assert _notified(conn) == notified
    if notified[0] == 1:
        assert not any(r.exc_info for r in caplog.records)


def test_a_given_up_address_logs_the_status_and_mailguns_reply_on_one_line(conn, mailgun, caplog):
    from mediaman.platform.http import SafeHTTPError

    reply = _BAD_TO[:-2] + " for user@example.com " + "x" * 400 + '"}'

    def send(to, subject, html, **_):
        if "Film 1" in subject:
            raise SafeHTTPError(400, reply, "https://x/v3")
        mailgun.sent.append(subject)

    mailgun.send.side_effect = send

    _tick(conn)

    (record,) = [r for r in caplog.records if "giving it up" in r.getMessage()]
    text = record.getMessage()
    assert "HTTP 400" in text
    assert "is not a valid address" in text
    assert "user@example.com" not in text
    assert "\n" not in text
    assert len(text) < 450
    assert record.exc_info is None


@pytest.mark.parametrize(
    "reply",
    [
        "x" * 112 + " user@example.com is refused",
        "bad recipient USER@EXAMPLE.COM refused",
        "bad recipient user%40example.com refused",
        "bad recipient User%40Example.com refused",
    ],
    ids=["cut-through-the-address", "upper-case", "url-encoded", "url-encoded-mixed-case"],
)
def test_a_given_up_address_is_masked_however_mailgun_echoes_it(conn, mailgun, caplog, reply):
    from mediaman.platform.http import SafeHTTPError

    def send(to, subject, html, **_):
        if "Film 1" in subject:
            raise SafeHTTPError(400, _BAD_TO[:-2] + reply + '"}', "https://x/v3")
        mailgun.sent.append(subject)

    mailgun.send.side_effect = send

    _tick(conn)

    (record,) = [r for r in caplog.records if "giving it up" in r.getMessage()]
    text = record.getMessage().lower()
    assert "ser@" not in text
    assert "ser%40" not in text
    assert "user@" not in text


def test_a_mail_server_that_fails_frees_the_email_to_be_sent_later_not_given_up(
    conn, mailgun, monkeypatch, caplog
):
    """An SMTP refusal that is policy, not the address, may be the setup's: it is tried again."""
    import smtplib

    from mediaman.domain.mail.sending import MailTransportError

    insert_settings(
        conn,
        mail_provider="smtp",
        smtp_host="smtp.example.com",
        smtp_from_address="noreply@test.example.com",
    )

    def refuse(**_kwargs):
        refused = smtplib.SMTPRecipientsRefused(
            {"user@example.com": (550, b"5.7.1 <user@example.com> relay denied")}
        )
        raise MailTransportError("SMTPRecipientsRefused") from refused

    smtp = MagicMock()
    smtp.send.side_effect = refuse
    monkeypatch.setattr("mediaman.domain.mail.smtp.SmtpClient", lambda *a, **kw: smtp)

    _tick(conn)

    assert smtp.send.call_count == 2
    assert mailgun.sent == []
    assert _notified(conn) == [0, 0]
    # The server's status and reply, one line each, the address masked and no traceback.
    records = [r for r in caplog.records if "to be tried again" in r.getMessage()]
    assert len(records) == 2
    for record in records:
        assert record.getMessage().endswith(": 550 5.7.1 <u***@example.com> relay denied")
        assert record.exc_info is None
    assert "user@example.com" not in caplog.text


def test_an_amazon_ses_refusal_tried_again_logs_one_masked_line(conn, mailgun, monkeypatch, caplog):
    from mediaman.platform.http import SafeHTTPError

    insert_settings(
        conn,
        mail_provider="ses",
        ses_region="eu-west-1",
        ses_access_key_id="AKIAIOSFODNN7EXAMPLE",
        ses_secret_access_key="ses-secret-test",
        ses_from_address="noreply@test.example.com",
    )
    ses = MagicMock()
    ses.send.side_effect = SafeHTTPError(
        400,
        '{"message":"Email address is not verified. The following identities failed the '
        'check in region EU-WEST-1: bob@example.com"}',
        "https://email.eu-west-1.amazonaws.com/v2/email/outbound-emails",
    )
    monkeypatch.setattr("mediaman.domain.mail.ses.SesClient", lambda *a, **kw: ses)

    _tick(conn)

    assert _notified(conn) == [0, 0]
    records = [r for r in caplog.records if "to be tried again" in r.getMessage()]
    assert len(records) == 2
    for record in records:
        assert "HTTP 400" in record.getMessage()
        assert "EU-WEST-1: b***@example.com" in record.getMessage()
        assert record.exc_info is None
    assert "bob@example.com" not in caplog.text


def test_a_given_up_email_says_amazon_ses_s_reply_masked_too(conn, mailgun, monkeypatch, caplog):
    """The give-up line carries any provider's HTTP answer, not Mailgun's alone."""
    from mediaman.domain.downloads import _notification_send
    from mediaman.platform.http import SafeHTTPError

    insert_settings(
        conn,
        mail_provider="ses",
        ses_region="eu-west-1",
        ses_access_key_id="AKIAIOSFODNN7EXAMPLE",
        ses_secret_access_key="ses-secret-test",
        ses_from_address="noreply@test.example.com",
    )
    ses = MagicMock()
    ses.send.side_effect = SafeHTTPError(
        400, '{"message":"Illegal address: user@example.com"}', "https://email/v2"
    )
    monkeypatch.setattr("mediaman.domain.mail.ses.SesClient", lambda *a, **kw: ses)
    monkeypatch.setattr(_notification_send, "refused_for_good", lambda exc: True)

    _tick(conn)

    assert _notified(conn) == [1, 1]
    lines = [r.getMessage() for r in caplog.records if "giving it up" in r.getMessage()]
    assert len(lines) == 2
    assert all(
        line.endswith(': HTTP 400 {"message":"Illegal address: u***@example.com"}')
        for line in lines
    )
    assert "user@example.com" not in caplog.text


def test_an_smtp_login_smtplib_cannot_send_frees_the_emails_and_gives_none_up(
    conn, mailgun, monkeypatch
):
    """A user name outside ASCII, saved before it was refused, leaves mail not set up."""
    from mediaman.domain.mail import smtp

    def features(self):
        self.esmtp_features = {"auth": "PLAIN"}

    # A server that answers, so a login that is tried reaches smtplib's ASCII encoding.
    for name, fake in (
        ("connect", lambda self, *a, **k: (220, b"ok")),
        ("starttls", lambda self, *a, **k: (220, b"ok")),
        ("ehlo", lambda self, *a, **k: (250, b"ok")),
        ("ehlo_or_helo_if_needed", features),
        ("quit", lambda self: (221, b"bye")),
    ):
        monkeypatch.setattr(smtp._PinnedSMTP, name, fake)
    insert_settings(
        conn,
        mail_provider="smtp",
        smtp_host="smtp.example.com",
        smtp_from_address="noreply@test.example.com",
        smtp_username="jürgen",
        smtp_password="secret",
    )

    _tick(conn)

    assert mailgun.sent == []
    assert _notified(conn) == [0, 0]
