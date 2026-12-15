"""The AI options in force: each held to its range, and how often new picks are made only an allowed choice."""

from __future__ import annotations

import pytest

from mediaman.services.ai.options import option, picks_every_days
from tests.helpers.factories import insert_settings


@pytest.mark.parametrize(("stored", "expected"), [("3", 3), ("7", 7), ("5", 1), ("x", 1)])
def test_picks_every_days_keeps_only_an_allowed_choice(conn, stored, expected):
    insert_settings(conn, ai_picks_every_days=stored)
    assert picks_every_days(conn) == expected


def test_picks_every_days_is_daily_when_unset(conn):
    assert picks_every_days(conn) == 1


@pytest.mark.parametrize(
    ("key", "high"),
    [
        ("ai_picks_per_person", 40),
        ("ai_people_per_scan", 50),
        ("ai_refreshes_per_day", 50),
        ("ai_answer_titles", 60),
        ("ai_phrases", 12),
    ],
)
def test_an_option_stored_at_its_most_is_in_force_and_one_past_it_is_held_there(conn, key, high):
    insert_settings(conn, **{key: str(high)})
    assert option(conn, key) == high
    conn.execute("UPDATE settings SET value = ? WHERE key = ?", (str(high + 1), key))
    assert option(conn, key) == high
