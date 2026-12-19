"""The monthly spending cap: what the gate in ``ask`` refuses, and when admins are warned."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest

from mediaman.domain.ai import budget, call
from mediaman.domain.ai import client as openai_client
from mediaman.platform.db import init_db
from tests.helpers.factories import insert_settings

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


@pytest.fixture
def adapters(monkeypatch):
    """The providers' adapters, faked: what each was asked."""
    asked: list[str] = []
    monkeypatch.setattr(call, "now_utc", lambda: NOW)
    monkeypatch.setattr(call, "ask_openai", lambda *a, **k: asked.append("openai") or [{"a": 1}])
    monkeypatch.setattr(call, "ask_claude", lambda *a, **k: asked.append("claude") or [{"a": 1}])
    return asked


def _spend(conn, dollars, *, month="2026-12", provider="openai"):
    conn.execute(
        "INSERT INTO ai_usage (month, provider, calls, cost_usd) VALUES (?, ?, 1, ?)",
        (month, provider, dollars),
    )


def test_a_call_under_the_cap_is_asked(conn, adapters):
    _spend(conn, 199.99)
    assert call.ask("picks", "rules", "prompt", conn) == [{"a": 1}]
    assert adapters == ["openai"]


@pytest.mark.parametrize("dollars", [200, 250.5])
def test_a_call_at_or_over_the_cap_is_refused_before_it_is_sent(conn, adapters, dollars):
    _spend(conn, dollars)
    with pytest.raises(budget.AIPaused) as paused:
        call.ask("answer", "rules", "prompt", conn)
    assert paused.value.until == date(2027, 1, 1)
    assert adapters == []


def test_the_cap_counts_every_provider_together_and_only_this_month(conn, adapters):
    _spend(conn, 120, provider="openai")
    _spend(conn, 79, provider="anthropic")
    _spend(conn, 5000, month="2026-11")
    assert call.ask("phrases", "rules", "prompt", conn) == [{"a": 1}]
    _spend(conn, 1, provider="other")
    with pytest.raises(budget.AIPaused):
        call.ask("phrases", "rules", "prompt", conn)


def test_an_admin_set_cap_is_held_to_and_0_takes_it_away(conn, adapters):
    _spend(conn, 60)
    insert_settings(conn, ai_monthly_budget="50")
    with pytest.raises(budget.AIPaused):
        call.ask("picks", "rules", "prompt", conn)
    conn.execute("UPDATE settings SET value = '0' WHERE key = 'ai_monthly_budget'")
    assert call.ask("picks", "rules", "prompt", conn) == [{"a": 1}]


def test_a_garbled_cap_reads_as_the_default(conn):
    insert_settings(conn, ai_monthly_budget="lots")
    assert budget.monthly_budget(conn) == 200


def test_the_pause_names_the_first_of_next_month(conn):
    _spend(conn, 300)
    assert budget.resumes(conn, NOW) == "1 January"
    assert budget.resumes(conn, datetime(2026, 3, 31, 23, 59, tzinfo=UTC)) is None
    assert (
        budget.until_text(budget.next_month(datetime(2026, 3, 31, 23, 59, tzinfo=UTC))) == "1 April"
    )


@pytest.mark.parametrize(("dollars", "warns"), [(159.99, False), (160, True), (199, True)])
def test_admins_are_warned_from_80_percent(conn, dollars, warns):
    _spend(conn, dollars)
    assert budget.warns(conn, NOW) is warns


def test_a_real_openai_call_is_recorded_in_the_months_usage(conn, fake_http, fake_response):
    insert_settings(conn, openai_api_key="sk-test")
    text = json.dumps({"items": [{"x": 1}]})
    answer = {
        "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
        "usage": {"input_tokens": 1_000_000, "output_tokens": 0},
    }
    fake_http.queue("POST", fake_response(json_data=answer))
    openai_client._refused_key = None

    assert call.ask("picks", "rules", "prompt", conn) == [{"x": 1}]

    row = conn.execute("SELECT provider, calls, cost_usd FROM ai_usage").fetchone()
    assert (row[0], row[1]) == ("openai", 1)
    assert row[2] > 0
    assert budget.spent(conn, datetime.now(UTC)) == pytest.approx(row[2])


def _people(conn):
    conn.executemany(
        "INSERT INTO admin_users (username, password_hash, created_at, role) VALUES (?, 'x', '', ?)",
        [("amy", "admin"), ("cat", "admin")],
    )


def test_a_dismissed_pop_up_stays_dismissed_for_that_admin_alone(conn):
    _people(conn)
    _spend(conn, 170)
    assert budget.notice_for(conn, "amy", NOW)["level"] == "warn"
    budget.dismiss_notice(conn, "amy", "warn", NOW)
    assert budget.notice_for(conn, "amy", NOW) is None
    assert budget.notice_for(conn, "cat", NOW) is not None


def test_a_dismissed_warning_still_lets_the_cap_s_pop_up_and_next_month_s_through(conn):
    _people(conn)
    _spend(conn, 170)
    budget.dismiss_notice(conn, "amy", "warn", NOW)
    conn.execute("UPDATE ai_usage SET cost_usd = 200")
    assert budget.notice_for(conn, "amy", NOW)["level"] == "cap"
    _spend(conn, 170, month="2027-01")
    assert budget.notice_for(conn, "amy", datetime(2027, 1, 2, tzinfo=UTC))["level"] == "warn"


def test_no_pop_up_under_the_warning_or_with_no_cap(conn):
    _people(conn)
    _spend(conn, 159)
    assert budget.notice_for(conn, "amy", NOW) is None
    insert_settings(conn, ai_monthly_budget="0")
    _spend(conn, 900, provider="anthropic")
    assert budget.notice_for(conn, "amy", NOW) is None
