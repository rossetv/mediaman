"""The mails a person is sent about a Claude or a passkey added to their account."""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime

import pytest

from mediaman.domain.mail import claude_connected
from mediaman.domain.mail.passkey_added import mail_passkey_added
from mediaman.domain.mail.sending import MailTransportError
from mediaman.platform.db import init_db, set_connection
from tests.helpers.factories import insert_settings

MAILS = {
    "claude_connected": claude_connected.mail_claude_connected,
    "passkey_added": mail_passkey_added,
}


class _Mailer:
    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []
        self.hold = threading.Event()
        self.hold.set()
        self.fails = False

    def send(self, *, to: str, subject: str, html: str, unsubscribe_url: str | None = None) -> None:
        assert self.hold.wait(5)
        if self.fails:
            raise MailTransportError("refused")
        self.sent.append({"to": to, "subject": subject, "html": html})


@pytest.fixture
def conn(db_path):
    connection = init_db(str(db_path))
    connection.executemany(
        "INSERT INTO admin_users (username, password_hash, created_at, role, email)"
        " VALUES (?, 'x', '2026-01-01', ?, ?)",
        [
            ("amy", "admin", "amy@example.test"),
            ("bob", "viewer", "bob@example.test"),
            ("cat", "viewer", None),
        ],
    )
    insert_settings(
        connection, base_url="https://media.example.test/", scan_timezone="Europe/London"
    )
    set_connection(connection)
    return connection


@pytest.fixture
def mailer(monkeypatch, conn):
    fake = _Mailer()
    monkeypatch.setattr(claude_connected, "load_mailer", lambda conn, key, **kw: fake)
    monkeypatch.setattr(
        claude_connected, "now_utc", lambda: datetime(2026, 7, 1, 13, 5, tzinfo=UTC)
    )
    return fake


def _mail(what: str, username: str = "bob") -> threading.Thread:
    # Noted as it starts: a mail that is not sent can be over before a list of threads is read.
    begun: list[threading.Thread] = []
    start = threading.Thread.start

    def noted(thread: threading.Thread) -> None:
        begun.append(thread)
        start(thread)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(threading.Thread, "start", noted)
        MAILS[what](username, name="Lantern", secret_key="secret")
    (thread,) = [t for t in begun if t.name == f"{what}-mail"]
    return thread


@pytest.mark.parametrize(
    ("what", "subject", "said", "undo", "page"),
    [
        (
            "claude_connected",
            "Claude was connected to your account",
            "Lantern was connected to your account on 1 July 2026 at 14:05 BST.",
            "revoke it in mediaman, under Profile, Connected apps.",
            "%2F%3Fyou%3Dprofile",
        ),
        (
            "passkey_added",
            "A passkey was added to your account",
            "A passkey, Lantern, was added to your account on 1 July 2026 at 14:05 BST.",
            "remove it in mediaman, under Profile, Security.",
            "%2F%3Fyou%3Dprofile%2Fsecurity",
        ),
    ],
)
def test_the_owner_is_told_what_happened_when_and_where_to_undo_it(
    mailer, what, subject, said, undo, page
):
    _mail(what).join(5)
    (mail,) = mailer.sent
    assert (mail["to"], mail["subject"]) == ("bob@example.test", subject)
    assert said in mail["html"]
    assert f"If that was not you, {undo}" in mail["html"]
    assert f'href="https://media.example.test/login?next={page}"' in mail["html"]


@pytest.mark.parametrize("what", MAILS)
def test_what_caused_the_mail_does_not_wait_for_it(mailer, what):
    mailer.hold.clear()
    thread = _mail(what)
    assert thread.daemon
    assert mailer.sent == []
    mailer.hold.set()
    thread.join(5)
    assert len(mailer.sent) == 1


@pytest.mark.parametrize("what", MAILS)
@pytest.mark.parametrize("why", ["no address", "no mail is set up", "refused"])
def test_a_mail_that_cannot_be_sent_is_one_log_line(mailer, monkeypatch, caplog, what, why):
    if why == "no mail is set up":
        monkeypatch.setattr(claude_connected, "load_mailer", lambda conn, key, **kw: None)
    mailer.fails = why == "refused"
    with caplog.at_level(logging.INFO, logger="mediaman.domain.mail"):
        _mail(what, "cat" if why == "no address" else "bob").join(5)
    assert mailer.sent == []
    (line,) = [r.getMessage() for r in caplog.records if what in r.getMessage()]
    assert why in line
