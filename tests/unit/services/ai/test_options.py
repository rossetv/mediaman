"""How often new picks are made: only the allowed choices are ever in force."""

from __future__ import annotations

import pytest

from mediaman.services.ai.options import picks_every_days
from tests.helpers.factories import insert_settings


@pytest.mark.parametrize(("stored", "expected"), [("3", 3), ("7", 7), ("5", 1), ("x", 1)])
def test_picks_every_days_keeps_only_an_allowed_choice(conn, stored, expected):
    insert_settings(conn, ai_picks_every_days=stored)
    assert picks_every_days(conn) == expected


def test_picks_every_days_is_daily_when_unset(conn):
    assert picks_every_days(conn) == 1
