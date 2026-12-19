"""A stored cleanup day setting is held to the range the Settings page allows."""

from __future__ import annotations

import pytest

from mediaman.domain.library.scanner.runner import get_day_setting
from mediaman.platform.db import init_db
from tests.unit.domain.library.scanner.test_runner import _set_setting


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


@pytest.mark.parametrize(
    ("key", "stored", "expected"),
    [
        ("grace_days", 10**12, 90),
        ("grace_days", -365, 1),
        ("min_age_days", 10**12, 365),
        ("inactivity_days", 0, 1),
        ("grace_days", 45, 45),
    ],
)
def test_a_stored_day_setting_is_clamped_to_its_range(conn, key, stored, expected):
    _set_setting(conn, key, stored)

    assert get_day_setting(conn, key, default=30) == expected


def test_clamping_leaves_the_stored_row_alone(conn):
    _set_setting(conn, "grace_days", 10**12)

    get_day_setting(conn, "grace_days", default=14)

    row = conn.execute("SELECT value FROM settings WHERE key = 'grace_days'").fetchone()
    assert row["value"] == str(10**12)


def test_the_default_is_used_when_nothing_is_stored(conn):
    assert get_day_setting(conn, "grace_days", default=14) == 14
