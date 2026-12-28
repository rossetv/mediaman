"""The AI budget mails: which admins get them, and that each level goes once a month."""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.ai import budget
from mediaman.domain.mail import ai_budget, provider
from mediaman.domain.mail.sending import MailTransportError
from mediaman.platform.db import init_db
from tests.helpers.factories import insert_settings

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


class _Mailer:
    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []

    def send(self, *, to: str, subject: str, html: str, unsubscribe_url: str | None = None) -> None:
        self.sent.append({"to": to, "subject": subject, "html": html})

    def check_reachable(self) -> None:
        pass


@pytest.fixture
def conn(db_path):
    connection = init_db(str(db_path))
    people = [
        ("amy", "admin", "amy@example.test"),
        ("cat", "admin", "cat@example.test"),
        ("dan", "admin", None),
        ("eve", "admin", "  "),
        ("bob", "viewer", "bob@example.test"),
    ]
    connection.executemany(
        "INSERT INTO admin_users (username, password_hash, created_at, role, email)"
        " VALUES (?, 'x', '2026-01-01', ?, ?)",
        people,
    )
    insert_settings(connection, base_url="https://media.example.test/")
    return connection


@pytest.fixture
def mailer(monkeypatch):
    fake = _Mailer()
    monkeypatch.setattr(ai_budget, "load_mailer", lambda conn, key, **kw: fake)
    return fake


def _spend(conn: sqlite3.Connection, dollars: float, month: str = "2026-12") -> None:
    conn.execute(
        "INSERT INTO ai_usage (month, provider, calls, cost_usd) VALUES (?, 'openai', 1, ?)"
        " ON CONFLICT (month, provider) DO UPDATE SET cost_usd = excluded.cost_usd",
        (month, dollars),
    )


def _send(conn: sqlite3.Connection, now: datetime = NOW) -> int:
    return ai_budget.mail_budget_levels(conn, "secret", now)


def test_each_admin_with_an_address_is_mailed_at_80_percent_and_nobody_else(conn, mailer):
    _spend(conn, 170)
    assert _send(conn) == 2
    assert sorted(m["to"] for m in mailer.sent) == ["amy@example.test", "cat@example.test"]


def test_under_80_percent_nobody_is_mailed(conn, mailer):
    _spend(conn, 159.99)
    assert _send(conn) == 0
    assert mailer.sent == []


def test_the_warning_goes_once_a_month_however_often_it_is_checked(conn, mailer):
    _spend(conn, 170)
    _send(conn)
    _spend(conn, 190)
    assert _send(conn) == 0
    assert len(mailer.sent) == 2


def test_the_cap_is_mailed_once_more_after_the_warning(conn, mailer):
    _spend(conn, 170)
    _send(conn)
    _spend(conn, 200)
    assert _send(conn) == 2
    assert _send(conn) == 0
    near, full = "AI is close to its monthly limit", "AI is paused until 1 January"
    assert [m["subject"] for m in mailer.sent] == [near, near, full, full]


def test_a_month_that_jumps_to_the_cap_gets_no_warning_after_it(conn, mailer):
    _spend(conn, 250)
    _send(conn)
    # The cap raised, the month is back at the warning.
    insert_settings(conn, ai_monthly_budget="300")
    assert _send(conn) == 0
    assert len(mailer.sent) == 2


def test_a_new_month_is_mailed_again(conn, mailer):
    _spend(conn, 170)
    _send(conn)
    _spend(conn, 170, month="2027-01")
    assert _send(conn, datetime(2027, 1, 3, 9, 0, tzinfo=UTC)) == 2


def test_no_cap_means_no_mail(conn, mailer):
    insert_settings(conn, ai_monthly_budget="0")
    _spend(conn, 5000)
    assert _send(conn) == 0
    assert mailer.sent == []


def test_a_month_with_no_mail_set_up_is_mailed_once_it_is(conn, mailer, monkeypatch):
    _spend(conn, 170)
    monkeypatch.setattr(ai_budget, "load_mailer", lambda conn, key, **kw: None)
    assert _send(conn) == 0
    monkeypatch.setattr(ai_budget, "load_mailer", lambda conn, key, **kw: mailer)
    assert _send(conn) == 2


def test_only_one_of_several_workers_at_once_claims_the_month_s_mail(db_path, conn):
    conn.commit()
    gate = threading.Barrier(6)
    won: list[bool] = []

    def worker() -> None:
        own = sqlite3.connect(str(db_path), timeout=10, isolation_level=None)
        gate.wait()
        won.append(budget.claim_mail(own, "warn", NOW))
        own.close()

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(won) == [False] * 5 + [True]


def test_the_mail_says_the_spend_the_cap_the_day_and_links_to_ai_settings(conn, mailer):
    insert_settings(conn, openai_api_key="sk-live-should-never-show")
    _spend(conn, 170)
    _send(conn)
    html = mailer.sent[0]["html"]
    assert "$170" in html and "$200" in html and "1 January" in html
    assert 'width="85%"' in html
    assert 'href="https://media.example.test/login?next=%2F%3Fyou%3Dsettings%2Fai"' in html
    assert "sk-live" not in html and "secret" not in html


def test_with_no_web_address_the_mail_says_where_the_limit_is_set(conn, mailer):
    conn.execute("DELETE FROM settings WHERE key = 'base_url'")
    conn.commit()
    _spend(conn, 170)
    _send(conn)
    assert "To change the limit: Settings, AI." in mailer.sent[0]["html"]


HOUR = timedelta(hours=1)


def test_a_mail_that_fails_to_render_is_tried_again_an_hour_later(conn, mailer, monkeypatch):
    _spend(conn, 170)
    real = ai_budget.mail_template

    def broken(name):
        raise RuntimeError("template missing")

    monkeypatch.setattr(ai_budget, "mail_template", broken)
    with pytest.raises(RuntimeError):
        _send(conn)
    monkeypatch.setattr(ai_budget, "mail_template", real)
    assert _send(conn, NOW + HOUR) == 2


def test_a_month_whose_every_send_failed_is_tried_again_an_hour_later_and_then_sent_once(
    conn, mailer
):
    _spend(conn, 170)
    working = mailer.send

    def refuse(**kwargs):
        raise MailTransportError("provider down")

    mailer.send = refuse
    assert _send(conn) == 0
    mailer.send = working
    assert _send(conn, NOW + HOUR) == 2
    assert _send(conn, NOW + 2 * HOUR) == 0
    assert len(mailer.sent) == 2


def test_a_refused_mail_is_not_retried_within_the_hour_and_gives_up_after_three_tries(conn, mailer):
    _spend(conn, 170)
    attempts = []

    def refuse(**kwargs):
        attempts.append(kwargs["to"])
        raise MailTransportError("provider down")

    mailer.send = refuse
    for minutes in (0, 10, 59, 60, 70, 120, 180, 600):
        _send(conn, NOW + timedelta(minutes=minutes))
    assert len(attempts) == 3 * 2


def test_the_cap_mail_failing_leaves_no_warning_row_so_a_raised_cap_still_mails(conn, mailer):
    _spend(conn, 210)
    working = mailer.send

    def refuse(**kwargs):
        raise MailTransportError("provider down")

    mailer.send = refuse
    assert _send(conn) == 0
    mailer.send = working
    insert_settings(conn, ai_monthly_budget="250")
    assert _send(conn, NOW + HOUR) == 2


class _Killed(BaseException):
    """The process ended here."""


@pytest.mark.parametrize("spent", [170, 210], ids=["warn", "cap"])
def test_a_kill_while_a_mail_goes_out_sends_no_second_one(conn, mailer, spent):
    _spend(conn, spent)
    out = []

    def killed(**mail):
        out.append(mail["to"])
        raise _Killed

    mailer.send = killed
    with pytest.raises(_Killed):
        _send(conn)
    mailer.send = lambda **mail: out.append(mail["to"])
    for hours in (0, 1, 2, 24):
        _send(conn, NOW + hours * HOUR)

    assert len(out) == 1


def test_a_mail_that_cannot_be_written_down_does_not_go_and_is_tried_an_hour_later(conn, mailer):
    _spend(conn, 170)
    conn.execute(
        "CREATE TRIGGER busy BEFORE UPDATE OF tries ON ai_budget_mails WHEN NEW.tries = 0"
        " BEGIN SELECT RAISE(ABORT, 'database is locked'); END"
    )
    with pytest.raises(sqlite3.Error):
        _send(conn)
    assert mailer.sent == []

    conn.execute("DROP TRIGGER busy")
    assert _send(conn, NOW + HOUR) == 2


def test_a_month_where_one_send_went_through_is_not_sent_again(conn, mailer):
    _spend(conn, 170)
    working = mailer.send

    def refuse_amy(**kwargs):
        if kwargs["to"].startswith("amy"):
            raise MailTransportError("mailbox full")
        working(**kwargs)

    mailer.send = refuse_amy
    _send(conn)
    mailer.send = working
    assert _send(conn) == 0
    assert [m["to"] for m in mailer.sent] == ["cat@example.test"]


def test_unusable_mail_settings_are_warned_of_once_a_month_and_level(conn, monkeypatch, caplog):
    monkeypatch.setattr(ai_budget, "_unusable_told", set(), raising=False)
    insert_settings(
        conn,
        mail_provider="smtp",
        smtp_host="mail.example.test",
        smtp_port="not-a-port",
        smtp_from_address="media@example.test",
    )
    _spend(conn, 170)
    with caplog.at_level(logging.DEBUG, logger=provider.logger.name):
        for _ in range(3):
            assert _send(conn) == 0
        _spend(conn, 200)
        _send(conn)
    warnings = [
        r
        for r in caplog.records
        if "settings_unusable" in r.getMessage() and r.levelno >= logging.WARNING
    ]
    assert len(warnings) == 2
