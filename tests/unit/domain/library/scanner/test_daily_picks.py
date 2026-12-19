"""The daily job that makes new picks between the weekly scans."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from mediaman.domain.ai.picks import personal
from mediaman.domain.library.scanner import scheduler
from mediaman.platform.db import start_scan_run
from mediaman.shared import time as core_time
from tests.helpers.factories import insert_settings

NOW = datetime(2026, 12, 15, 4, 30, tzinfo=UTC)


@pytest.fixture
def made(monkeypatch):
    """Who refresh_people was asked for: the Plex client it was given, each time."""
    asked: list[object] = []
    monkeypatch.setattr(
        personal, "refresh_people", lambda conn, plex, *, secret_key: asked.append(plex) or 2
    )
    return asked


def test_the_people_due_get_their_picks(conn, made):
    assert scheduler.make_daily_picks(conn, "key") == 2
    assert made == [None]


def test_no_picks_are_made_while_a_scan_runs(conn, made):
    start_scan_run(conn)
    assert scheduler.make_daily_picks(conn, "key") == 0
    assert made == []


def test_no_picks_are_made_with_ai_recommendations_off(conn, made):
    insert_settings(conn, suggestions_enabled="false")
    assert scheduler.make_daily_picks(conn, "key") == 0
    assert made == []


def test_no_picks_are_made_once_the_months_ai_spending_reaches_its_cap(conn, made, monkeypatch):
    monkeypatch.setattr(core_time, "now_utc", lambda: NOW)
    insert_settings(conn, ai_monthly_budget="10")
    conn.execute(
        "INSERT INTO ai_usage (month, provider, calls, cost_usd) VALUES ('2026-12', 'openai', 1, 10)"
    )
    assert scheduler.make_daily_picks(conn, "key") == 0
    assert made == []


@patch("apscheduler.schedulers.background.BackgroundScheduler")
def test_the_job_runs_once_a_day_at_a_quiet_hour_of_the_scans_time_zone(mock_cls, monkeypatch):
    mock_instance = MagicMock()
    mock_cls.return_value = mock_instance
    job_conn = MagicMock()
    runs = []
    monkeypatch.setattr(scheduler, "_open_db_for_job", lambda: job_conn)
    monkeypatch.setattr(scheduler, "make_daily_picks", lambda c, key: runs.append((c, key)))
    scheduler._scheduler = None
    try:
        scheduler.start_scheduler(scan_fn=lambda: None, secret_key="k", timezone="Europe/London")
    finally:
        scheduler._scheduler = None

    (job,) = [
        c for c in mock_instance.add_job.call_args_list if c.kwargs.get("id") == "daily_picks"
    ]
    trigger = job.args[1]
    assert str(trigger.timezone) == "Europe/London"
    fields = {f.name: str(f) for f in trigger.fields}
    assert (fields["day"], fields["hour"], fields["minute"]) == ("*", "4", "30")
    assert job.kwargs["max_instances"] == 1
    job.args[0]()
    assert runs == [(job_conn, "k")]
