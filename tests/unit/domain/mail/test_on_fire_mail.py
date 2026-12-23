"""The mail that calls the admins when the banner has stood for an hour: one for each fire."""

from __future__ import annotations

import json
import smtplib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.problems import Problem
from mediaman.domain.library.scanner import scheduler
from mediaman.domain.mail import on_fire
from mediaman.domain.mail.sending import MailTransportError
from mediaman.platform.db import init_db
from mediaman.shared import time
from tests.helpers.factories import insert_settings

KEY = "test-secret-key-0123456789abcdef0123456789abcdef"
NOW = datetime(2026, 6, 1, 12, tzinfo=UTC)

LOGIN = [Problem("nzbget_login", "stop", "get", "nzbget", "x", what="wrong")]
NEWS = [Problem("nzbget_news_server", "stop", "get", "nzbget", "x")]
AWAY = [Problem("nzbget_down", "stop", "get", "nzbget", "x")]


class _Mailer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.down: set[str] = set()
        self.refuses: set[str] = set()
        self.tried: list[str] = []
        self.during = lambda: None

    def send(self, *, to: str, subject: str, html: str, unsubscribe_url: str | None = None) -> None:
        self.during()
        self.tried.append(to)
        if to in self.down:
            raise MailTransportError("down")
        if to in self.refuses:
            no_such = smtplib.SMTPRecipientsRefused({to: (550, b"5.1.1 no such user")})
            raise MailTransportError("refused") from no_such
        self.sent.append((to, html))


@pytest.fixture
def conn(db_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    connection = init_db(str(db_path))
    connection.executemany(
        "INSERT INTO admin_users (username, password_hash, created_at, role, email)"
        " VALUES (?, 'x', '2026-01-01', ?, ?)",
        [
            ("amy", "admin", "amy@example.test"),
            ("eve", "admin", "eve@example.test"),
            ("dan", "admin", None),
            ("bob", "viewer", "bob@example.test"),
        ],
    )
    insert_settings(connection, base_url="https://media.example.test/")
    return connection


@pytest.fixture
def mailer(monkeypatch):
    fake = _Mailer()
    monkeypatch.setattr(on_fire, "load_mailer", lambda conn, key: fake)
    return fake


def _tick(conn, minutes: int, found=LOGIN) -> None:
    on_fire.mail_on_fire(conn, KEY, found, NOW + timedelta(minutes=minutes))


def _to(mailer) -> list[str]:
    return sorted(to for to, _ in mailer.sent)


ADMINS = ["amy@example.test", "eve@example.test"]


def test_the_admins_are_mailed_once_after_an_hour_and_nobody_else(conn, mailer):
    _tick(conn, 0)
    _tick(conn, 30)
    assert mailer.sent == []

    _tick(conn, 60)
    _tick(conn, 90)
    _tick(conn, 60 * 48)

    assert _to(mailer) == ADMINS
    html = mailer.sent[0][1]
    assert "NZBGet refuses mediaman’s login" in html
    assert (
        "https://media.example.test/login?next=%2F%3Fyou%3Dsettings%2Fdownloading%2Fnzbget" in html
    )


def test_the_end_of_a_fire_is_not_mailed_and_a_break_starts_the_hour_again(conn, mailer):
    _tick(conn, 0)
    _tick(conn, 30, [])
    _tick(conn, 60)
    _tick(conn, 90)
    assert mailer.sent == []

    _tick(conn, 120)
    _tick(conn, 150, [])

    assert len(mailer.sent) == 2


@pytest.mark.parametrize(("gone", "mails"), [(23 * 60, 2), (25 * 60, 4)])
def test_the_same_cause_back_within_a_day_is_the_same_fire(conn, mailer, gone, mails):
    _tick(conn, 0)
    _tick(conn, 60)
    _tick(conn, 90, [])

    _tick(conn, 60 + gone)
    _tick(conn, 120 + gone)

    assert len(mailer.sent) == mails


def test_each_cause_has_its_own_hour_and_mail(conn, mailer):
    _tick(conn, 0)
    _tick(conn, 60)
    _tick(conn, 90, NEWS)
    assert len(mailer.sent) == 2

    _tick(conn, 150, NEWS)
    _tick(conn, 210)

    assert len(mailer.sent) == 4
    assert "news server" in mailer.sent[-1][1]


def test_what_is_out_of_reach_is_mailed_an_hour_after_the_banner_comes(conn, mailer):
    for minutes in range(0, 240, 30):
        _tick(conn, minutes, AWAY)
    assert mailer.sent == []

    _tick(conn, 240, AWAY)

    assert _to(mailer) == ADMINS


def test_health_that_cannot_be_read_neither_ends_the_fire_nor_is_mailed(conn, mailer):
    _tick(conn, 0)
    _tick(conn, 30, None)
    _tick(conn, 60)

    assert _to(mailer) == ADMINS


def test_a_restart_neither_starts_the_hour_again_nor_mails_twice(conn, db_path, mailer):
    _tick(conn, 0)
    _tick(init_db(str(db_path)), 60)
    _tick(init_db(str(db_path)), 90)

    assert _to(mailer) == ADMINS


def test_nothing_is_lost_while_mail_is_not_set_up(conn, mailer, monkeypatch):
    with monkeypatch.context() as unset:
        unset.setattr(on_fire, "load_mailer", lambda conn, key: None)
        _tick(conn, 0)
        _tick(conn, 60)
    assert mailer.sent == []

    _tick(conn, 90)

    assert _to(mailer) == ADMINS


def test_a_mail_that_fails_is_tried_again_for_that_admin_alone(conn, mailer):
    mailer.down = {"eve@example.test"}
    _tick(conn, 0)
    _tick(conn, 60)
    assert _to(mailer) == ["amy@example.test"]

    mailer.down = set()
    _tick(conn, 90)
    _tick(conn, 120)

    assert _to(mailer) == ADMINS


def test_a_sender_that_is_down_for_hours_still_mails_the_fire_once_it_is_up(conn, mailer):
    mailer.down = set(ADMINS)
    for minutes in range(0, 360, 30):
        _tick(conn, minutes)
    assert mailer.sent == []

    mailer.down = set()
    _tick(conn, 360)
    _tick(conn, 390)

    assert _to(mailer) == ADMINS


def test_two_mailers_at_once_send_it_once(conn, db_path, mailer):
    other = init_db(str(db_path))

    def meanwhile() -> None:
        mailer.during = lambda: None
        _tick(other, 60)

    _tick(conn, 0)
    mailer.during = meanwhile
    _tick(conn, 60)

    assert _to(mailer) == ADMINS


def test_the_job_that_looks_for_silence_sends_it(conn, mailer, monkeypatch):
    engine = SimpleNamespace(health=lambda: SimpleNamespace(found=LOGIN))
    monkeypatch.setattr(current, "engine", lambda: engine)
    for minutes in (0, 60):
        monkeypatch.setattr(time, "now_utc", lambda m=minutes: NOW + timedelta(minutes=m))
        scheduler._look_for_silence(conn, KEY)

    assert _to(mailer) == ADMINS


def _plex(conn, since: int | None) -> None:
    """Plex silent since *since* minutes after NOW; None while it answers."""
    silent = {} if since is None else {"plex": (NOW + timedelta(minutes=since)).isoformat()}
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO engine_meta (key, value) VALUES ('silent_since', ?)",
            (json.dumps(silent),),
        )


@pytest.mark.parametrize(("answers_at", "mails_before"), [(90, 2), (30, 0)])
def test_a_plex_fire_ends_when_plex_answers_though_health_is_never_read(
    conn, mailer, answers_at, mails_before
):
    _plex(conn, -180)
    for minutes in range(0, answers_at, 30):
        _tick(conn, minutes, None)
    _plex(conn, None)
    _tick(conn, answers_at, None)
    later = 20 * 24 * 60
    _plex(conn, later - 180)

    _tick(conn, later, None)
    assert len(mailer.sent) == mails_before
    _tick(conn, later + 60, None)

    assert len(mailer.sent) == mails_before + 2


@pytest.mark.parametrize("refused", [["eve@example.test"], ADMINS])
def test_an_address_the_server_refuses_is_tried_once_for_one_fire(conn, mailer, refused):
    mailer.refuses = set(refused)
    for minutes in range(0, 600, 30):
        _tick(conn, minutes)
    _tick(conn, 600, [])
    _tick(conn, 660)
    _tick(conn, 720)

    assert sorted(mailer.tried) == ADMINS


@pytest.mark.parametrize(("then", "mails"), [("on", 2), ("off", 0)])
def test_nzbget_silent_is_mailed_through_a_slow_start_but_not_once_downloads_are_off(
    conn, mailer, monkeypatch, then, mails
):
    engine = SimpleNamespace(health=lambda: SimpleNamespace(found=AWAY))
    monkeypatch.setattr(current, "_published", [engine])
    for minutes in range(0, 480, 30):
        if minutes == 120:
            monkeypatch.setattr(current, "_published", [None])
            monkeypatch.setenv("MEDIAMAN_ENGINE", then)
        monkeypatch.setattr(time, "now_utc", lambda m=minutes: NOW + timedelta(minutes=m))
        scheduler._look_for_silence(conn, KEY)

    assert len(mailer.sent) == mails


def test_a_fire_ends_when_downloads_are_switched_off(conn, mailer, monkeypatch):
    _tick(conn, 0)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    _tick(conn, 30, None)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")

    _tick(conn, 60)

    assert mailer.sent == []
