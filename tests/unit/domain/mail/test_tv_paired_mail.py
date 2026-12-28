"""The mail a person is sent about a TV paired with their account."""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from ipaddress import ip_address

import pytest

from mediaman.domain.mail import tv_paired
from mediaman.domain.mail.sending import MailTransportError
from mediaman.platform.db import init_db, set_connection
from mediaman.platform.rate_limit.ip_resolver import Seen
from tests.helpers.factories import insert_settings

FROM = Seen(ip_address("9.9.9.9"))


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
    monkeypatch.setattr(tv_paired, "load_mailer", lambda conn, key, **kw: fake)
    monkeypatch.setattr(tv_paired, "now_utc", lambda: datetime(2026, 7, 1, 13, 5, tzinfo=UTC))
    return fake


@pytest.fixture(autouse=True)
def pauses(monkeypatch) -> list[float]:
    """The waits for a TV's name, taken in no time."""
    taken: list[float] = []
    monkeypatch.setattr(tv_paired, "_sleep", taken.append)
    return taken


def _mail(username="bob", name="Lounge", came_from=FROM) -> threading.Thread:
    # Noted as it starts: it may be over by the time the call returns.
    started: list[threading.Thread] = []
    start = threading.Thread.start

    def noted(thread: threading.Thread) -> None:
        started.append(thread)
        start(thread)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(threading.Thread, "start", noted)
        tv_paired.mail_tv_paired(
            username,
            name=name if callable(name) else lambda: name,
            came_from=came_from,
            secret_key="secret",
        )
    (thread,) = started
    return thread


def test_the_person_who_paired_is_told_which_tv_when_and_from_where_and_nobody_else(mailer):
    _mail().join(5)
    (mail,) = mailer.sent
    assert (mail["to"], mail["subject"]) == (
        "bob@example.test",
        "A TV was paired with your account",
    )
    assert "You paired a TV, Lounge, on 1 July 2026 at 14:05 BST, from 9.9.9.9." in mail["html"]
    assert "If that was not you, unpair it in mediaman." in mail["html"]
    assert "https://media.example.test/login?next=%2F%3Fyou%3Dprofile%2Fdevices" in mail["html"]


def test_a_tv_with_no_name_and_no_known_address_is_said_to_be_so(mailer):
    _mail(name=None, came_from=None).join(5)
    html = mailer.sent[0]["html"]
    assert "a TV, not named yet, on" in html
    assert "from an unknown network." in html


def test_a_tv_named_soon_after_pairing_is_named_in_the_mail(mailer, pauses):
    _mail(name=lambda: "Kitchen" if len(pauses) >= 2 else None).join(5)
    assert "You paired a TV, Kitchen, on" in mailer.sent[0]["html"]
    assert len(pauses) == 2


def test_a_tv_given_no_name_is_mailed_about_after_about_a_minute(mailer, pauses):
    _mail(name=None).join(5)
    assert "a TV, not named yet, on" in mailer.sent[0]["html"]
    assert 50 <= sum(pauses) <= 70


def test_pairing_does_not_wait_for_the_name_or_the_mail(mailer, monkeypatch):
    named = threading.Event()
    monkeypatch.setattr(tv_paired, "_sleep", lambda seconds: named.wait(5))
    thread = _mail(name=lambda: "Kitchen" if named.is_set() else None)
    assert thread.daemon
    assert mailer.sent == []
    named.set()
    thread.join(5)
    assert len(mailer.sent) == 1


@pytest.mark.parametrize("why", ["no address", "no mail is set up", "refused"])
def test_a_mail_that_cannot_be_sent_is_one_log_line(mailer, monkeypatch, caplog, why):
    if why == "no mail is set up":
        monkeypatch.setattr(tv_paired, "load_mailer", lambda conn, key, **kw: None)
    mailer.fails = why == "refused"
    with caplog.at_level(logging.INFO, logger="mediaman.domain.mail"):
        _mail("cat" if why == "no address" else "bob").join(5)
    assert mailer.sent == []
    (line,) = [r.getMessage() for r in caplog.records if "tv_paired" in r.getMessage()]
    assert why in line
