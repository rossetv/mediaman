"""The mails about a disk: to admins only, each once for one absence or emptying."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mediaman.domain.mail import disks
from mediaman.domain.mail.plaintext import html_to_text
from mediaman.domain.mail.sending import MailTransportError
from mediaman.platform.db import init_db
from tests.helpers.factories import insert_settings

KEY = "test-secret-key-0123456789abcdef0123456789abcdef"
NOW = datetime(2027, 12, 12, 22, 0, tzinfo=UTC)
ONCE = "3:2027-12-12T20:46:00+00:00"


class _Killed(BaseException):
    """The process ended here."""


class _Mailer:
    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []
        self.refuses: set[str] = set()
        self.kills = False

    def send(self, *, to: str, subject: str, html: str, unsubscribe_url: str | None = None) -> None:
        if to in self.refuses:
            raise MailTransportError("down")
        self.sent.append({"to": to, "subject": subject, "html": html})
        if self.kills:
            raise _Killed


@pytest.fixture
def conn(db_path):
    connection = init_db(str(db_path))
    with connection:
        connection.executemany(
            "INSERT INTO admin_users (username, password_hash, created_at, role, email)"
            " VALUES (?, 'x', '2026-01-01', ?, ?)",
            [
                ("amy", "admin", "amy@example.test"),
                ("dan", "admin", "dan@example.test"),
                ("eve", "admin", None),
                ("bob", "viewer", "bob@example.test"),
            ],
        )
    insert_settings(connection, base_url="https://media.example.test/")
    return connection


@pytest.fixture
def mailer(monkeypatch):
    fake = _Mailer()
    monkeypatch.setattr(disks, "load_mailer", lambda conn, key: fake)
    return fake


def _send(conn, what="unplug", once=ONCE, **more):
    disks.send(conn, KEY, what, "Passport", once=once, now=NOW, **more)


def _to(mailer) -> list[str]:
    return [mail["to"] for mail in mailer.sent]


def test_each_admin_gets_one_mail_for_one_absence_also_after_a_restart(conn, db_path, mailer):
    _send(conn)
    restarted = init_db(str(db_path))
    _send(restarted)
    restarted.close()

    assert _to(mailer) == ["amy@example.test", "dan@example.test"]


def test_another_mail_or_a_later_absence_is_mailed(conn, mailer):
    _send(conn)
    _send(conn, "gone")
    _send(conn, once="3:2028-01-05T08:00:00+00:00")

    assert len(mailer.sent) == 6


def test_a_mail_not_taken_goes_at_the_next_call_to_that_admin_alone(conn, mailer):
    mailer.refuses = {"dan@example.test"}
    _send(conn)
    mailer.refuses = set()
    _send(conn)

    assert _to(mailer) == ["amy@example.test", "dan@example.test"]


def test_a_kill_while_a_mail_goes_out_sends_nobody_a_second_one(conn, mailer):
    mailer.kills = True
    with pytest.raises(_Killed):
        _send(conn)
    mailer.kills = False
    _send(conn)

    assert _to(mailer) == ["amy@example.test", "dan@example.test"]


def test_nothing_is_written_down_where_email_is_not_set_up(conn, monkeypatch):
    monkeypatch.setattr(disks, "load_mailer", lambda conn, key: None)

    _send(conn)

    assert conn.execute("SELECT * FROM engine_meta WHERE key LIKE 'disks:%'").fetchall() == []


def _asked(conn):
    _send(conn, "asked", on=datetime(2027, 12, 18, 23, 30, tzinfo=UTC))


def test_the_question_gives_the_times_of_the_daily_jobs_zone_and_links_to_disks(conn, mailer):
    insert_settings(conn, scan_timezone="Europe/Paris")

    _asked(conn)

    mail = mailer.sent[0]
    assert mail["subject"] == "Is Passport coming back?"
    text = html_to_text(mail["html"])
    assert (
        "Passport has been away since 21:46 on 12 December. Without an answer, mediaman counts"
        " it as gone, not before Sunday 19 December. Its titles are back once it is, and nothing"
        " is deleted from it." in text
    )
    assert "Answer (https://media.example.test/login?next=%2F%3Fyou%3Dstorage)" in text


def test_with_no_web_address_the_question_says_where_to_answer(conn, mailer):
    with conn:
        conn.execute("DELETE FROM settings WHERE key = 'base_url'")

    _asked(conn)

    assert "To answer: Settings, Disk space." in html_to_text(mailer.sent[0]["html"])


_GO = "the longest untouched titles on your other disks go. "
MANY = f"If there is no room for them, {_GO}"
ONE = f"If there is no room for it, {_GO}"


@pytest.mark.parametrize(
    ("counts", "said"),
    [
        (
            {"kept": 2, "others": 7},
            f"2 kept titles are downloaded again; 7 others left until somebody asks. {MANY}",
        ),
        (
            {"kept": 1, "others": 1},
            f"1 kept title is downloaded again; 1 other left until somebody asks. {ONE}",
        ),
        (
            {"kept": 2, "partly": 1},
            f"2 kept titles and 1 season that is partly on other disks are downloaded again. {MANY}",
        ),
        (
            {"partly": 2},
            f"2 seasons that are partly on other disks are downloaded again. {MANY}",
        ),
        (
            {"partly": 1},
            f"1 season that is partly on other disks is downloaded again. {ONE}",
        ),
        ({"others": 1}, "1 title left until somebody asks. "),
        ({}, ""),
    ],
)
def test_gone_says_what_happens_and_leaves_out_what_is_zero(conn, mailer, counts, said):
    insert_settings(conn, eviction_mode="on")
    _send(conn, "gone", **counts)

    mail = mailer.sent[0]
    assert mail["subject"] == "Passport counts as gone"
    lines = html_to_text(mail["html"]).splitlines()
    assert f"{said}If it is plugged in again, its titles come back." in lines


@pytest.mark.parametrize(
    ("kept", "said"), [(1, "for it, it waits until there is."), (2, "for them, they wait until")]
)
def test_with_eviction_off_gone_says_that_what_finds_no_room_waits(conn, mailer, kept, said):
    _send(conn, "gone", kept=kept)

    text = " ".join(html_to_text(mailer.sent[0]["html"]).split())
    assert f"If there is no room {said}" in text and "other disks go" not in text


def test_the_unplug_mail(conn, mailer):
    _send(conn)

    mail = mailer.sent[0]
    assert mail["subject"] == "You can unplug Passport now"
    assert "It is empty. Its titles are on your other disks." in html_to_text(mail["html"])
    assert "Answer" not in mail["html"]


def test_the_unplug_mail_names_what_stays_and_does_not_call_the_disk_empty(conn, mailer):
    names = [f"Orbit {n}" for n in range(12)]
    _send(conn, stays=[(["Night Ferry", "Dockside, Season 2"], "don’t fit."), (names, "stay.")])

    text = html_to_text(mailer.sent[0]["html"])
    assert "Night Ferry; Dockside, Season 2 don’t fit." in text
    assert "Orbit 9; 2 more stay." in text
    assert "empty" not in text


def test_what_is_noted_of_a_mail_goes_with_what_it_was_about(conn, mailer):
    since = ONCE.partition(":")[2]
    with conn:
        conn.execute(
            "INSERT INTO engine_disks (id, name, path, shared, state, added_at, away_since)"
            " VALUES (3, 'Passport', '/disks/passport', 1, 'in_use', 'x', ?)",
            (since,),
        )
    _send(conn)
    _send(conn, once="3:2027-01-05T08:00:00+00:00")
    _send(conn, once="7:2027-01-05T08:00:00+00:00")

    disks.forget(conn)
    _send(conn)
    assert len(mailer.sent) == 6

    with conn:
        conn.execute("UPDATE engine_disks SET away_since = NULL")
    disks.forget(conn)
    assert conn.execute("SELECT COUNT(*) FROM engine_meta").fetchone()[0] == 0
