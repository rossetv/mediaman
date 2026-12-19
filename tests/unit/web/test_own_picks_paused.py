"""A person's own picks, once the month's AI spending cap is reached."""

from __future__ import annotations

import pytest

from mediaman.platform.db import init_db
from mediaman.shared.time import now_utc
from mediaman.web.routes.recommended.own import my_refresh
from tests.helpers.factories import insert_settings


@pytest.fixture
def conn(db_path):
    conn = init_db(str(db_path))
    insert_settings(conn, openai_api_key="sk-test")
    return conn


def _spend(conn, dollars):
    conn.execute(
        "INSERT INTO ai_usage (month, provider, calls, cost_usd) VALUES (?, 'openai', 1, ?)",
        (now_utc().strftime("%Y-%m"), dollars),
    )


def test_picks_over_the_cap_are_paused_with_the_day_they_resume_and_no_dollars(conn):
    _spend(conn, 200)
    mine = my_refresh(conn, "amy", "k" * 32)
    assert (mine["available"], mine["reason"]) == (False, "paused")
    assert str(mine["resumes"]).split()[0] == "1"
    assert "$" not in str(mine)


def test_picks_under_the_cap_are_not_paused(conn):
    _spend(conn, 199)
    mine = my_refresh(conn, "amy", "k" * 32)
    assert mine["reason"] != "paused"
    assert mine["resumes"] is None
