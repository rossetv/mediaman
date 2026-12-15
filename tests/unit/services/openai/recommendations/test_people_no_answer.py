"""A scan's own picks when OpenAI gives no answer: one call, one line, and nobody held back
for a key that was refused."""

from __future__ import annotations

import logging

import pytest
import requests

from mediaman.db import init_db
from mediaman.services.infra import SafeHTTPError
from mediaman.services.openai import client as openai_client
from mediaman.services.openai.recommendations import personal
from tests.helpers.factories import insert_settings
from tests.unit.services.openai.recommendations.test_personal import _KEY, NOW, _person, _plays


@pytest.fixture
def conn(db_path, freezer, monkeypatch):
    freezer.move_to(NOW)
    conn = init_db(str(db_path))
    for name in ("amy", "bob"):
        _person(conn, name)
        _plays(conn, name, "A", "B", "C", "D", "E")
    insert_settings(conn, openai_api_key="sk-test")
    monkeypatch.setattr(openai_client, "_refused_key", None)
    yield conn
    conn.close()


@pytest.fixture
def openai(monkeypatch):
    """OpenAI failing with ``error``; ``calls`` counts what was sent."""

    class Failing:
        error: Exception = SafeHTTPError(401, "", "https://api.openai.com")
        calls = 0

    def post(*_a, **_k):
        Failing.calls += 1
        raise Failing.error

    monkeypatch.setattr(openai_client._OPENAI_CLIENT, "post", post)
    return Failing


def _statuses(conn):
    return [r[0] for r in conn.execute("SELECT status FROM user_pick_runs")]


def test_a_refused_key_is_asked_once_and_said_in_one_line(conn, openai, caplog):
    with caplog.at_level(logging.INFO, logger="mediaman"):
        assert personal.refresh_people(conn, None, secret_key=_KEY) == 0
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert openai.calls == 1
    assert len(warnings) == 1 and "401" in warnings[0]


def test_nobody_waits_a_day_for_a_key_that_was_refused(conn, openai):
    personal.refresh_people(conn, None, secret_key=_KEY)
    assert "failed" not in _statuses(conn)
    assert sorted(personal.eligible_people(conn, NOW)) == ["amy", "bob"]


def test_a_key_known_refused_is_not_sent_again(conn, openai):
    personal.refresh_people(conn, None, secret_key=_KEY)
    personal.refresh_people(conn, None, secret_key=_KEY)
    assert openai.calls == 1


def _failing_for(monkeypatch, *who):
    """Each person's picks made as three, but *who*'s fail as OpenAI not answering; returns who
    was tried."""
    from mediaman.services.openai.client import OpenAIUnavailable

    tried: list[str] = []

    def make(_conn, username, *_a):
        tried.append(username)
        if username in who:
            raise OpenAIUnavailable
        return 3

    monkeypatch.setattr(personal, "_make", make)
    return tried


def test_a_refused_key_leaves_the_rest_of_the_people_untried(conn, monkeypatch):
    from mediaman.services.openai.client import OpenAIUnavailable

    tried: list[str] = []

    def make(_conn, username, *_a):
        tried.append(username)
        raise OpenAIUnavailable(refused=True)

    monkeypatch.setattr(personal, "_make", make)
    assert personal.refresh_people(conn, None, secret_key=_KEY) == 0
    assert len(tried) == 1


def test_one_persons_timeout_leaves_the_next_their_picks(conn, monkeypatch):
    _failing_for(monkeypatch, "amy")
    assert personal.refresh_people(conn, None, secret_key=_KEY) == 1
    assert sorted(_statuses(conn)) == ["done", "failed"]


def test_a_timed_out_call_goes_on_to_the_next_person(conn, openai):
    openai.error = requests.Timeout("slow")
    assert personal.refresh_people(conn, None, secret_key=_KEY) == 0
    assert openai.calls == 2


def test_an_outage_stops_the_scan_after_a_few_people_in_a_row(conn, monkeypatch):
    for name in ("cat", "dan", "eve"):
        _person(conn, name)
        _plays(conn, name, "A", "B", "C", "D", "E")
    tried = _failing_for(monkeypatch, "amy", "bob", "cat", "dan", "eve")
    assert personal.refresh_people(conn, None, secret_key=_KEY) == 0
    assert tried == ["amy", "bob", "cat"]


def test_a_failure_between_answers_does_not_count_toward_an_outage(conn, monkeypatch):
    for name in ("cat", "dan", "eve"):
        _person(conn, name)
        _plays(conn, name, "A", "B", "C", "D", "E")
    tried = _failing_for(monkeypatch, "amy", "bob", "dan", "eve")
    assert personal.refresh_people(conn, None, secret_key=_KEY) == 1
    assert tried == ["amy", "bob", "cat", "dan", "eve"]


def test_a_paused_month_is_said_once_and_holds_nobody_back(conn, monkeypatch, caplog):
    from datetime import date

    from mediaman.services.ai.budget import AIPaused

    def paused(*_a, **_k):
        raise AIPaused(date(2027, 1, 1))

    monkeypatch.setattr(personal, "_make", paused)
    with caplog.at_level(logging.INFO, logger="mediaman"):
        assert personal.refresh_people(conn, None, secret_key=_KEY) == 0
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "1 January" in warnings[0]
    assert "failed" not in _statuses(conn)
    assert sorted(personal.eligible_people(conn, NOW)) == ["amy", "bob"]
