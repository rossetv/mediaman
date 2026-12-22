"""The eviction settings read with their defaults and bounds."""

from __future__ import annotations

import pytest

from mediaman.domain.eviction.config import read_eviction_config


def _set(conn, **values):
    for key, value in values.items():
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, 'x')",
            (key, value),
        )
    conn.commit()


def test_nothing_saved_reads_the_defaults(conn):
    cfg = read_eviction_config(conn)
    assert (cfg.mode, cfg.keep_free_gb, cfg.daily_limit_gb) == ("off", 20, 250)
    assert cfg.daily_limit_on is True
    assert cfg.evict_only_recoverable is True


def test_saved_values_are_read(conn):
    _set(
        conn,
        eviction_mode="off",
        keep_free_gb="50",
        daily_limit_gb="400",
        daily_limit_on="false",
    )
    cfg = read_eviction_config(conn)
    assert (cfg.mode, cfg.keep_free_gb, cfg.daily_limit_gb, cfg.daily_limit_on) == (
        "off",
        50,
        400,
        False,
    )


@pytest.mark.parametrize(
    ("key", "stored", "expected"),
    [
        ("keep_free_gb", "0", 1),
        ("keep_free_gb", "99999", 1000),
        ("daily_limit_gb", "1", 10),
        ("daily_limit_gb", "999999", 10000),
        ("keep_free_gb", "junk", 20),
    ],
)
def test_numbers_are_clamped_or_defaulted(conn, key, stored, expected):
    _set(conn, **{key: stored})
    assert getattr(read_eviction_config(conn), key) == expected


@pytest.mark.parametrize(
    "stored",
    [
        {},
        {"eviction_mode": ""},
        {"eviction_mode": "sometimes"},
        {"radarr_url": "http://r", "radarr_api_key": "k"},
    ],
    ids=["nothing", "empty", "unknown", "old_radarr_settings"],
)
def test_eviction_is_off_until_a_mode_is_chosen(conn, stored):
    _set(conn, **stored)
    assert read_eviction_config(conn).mode == "off"


def test_recoverable_saved_off_stays_off(conn):
    _set(conn, evict_only_recoverable="false")
    assert read_eviction_config(conn).evict_only_recoverable is False


def test_a_mode_saved_as_a_trial_run_reads_as_off(conn):
    _set(conn, eviction_mode="trial")

    assert read_eviction_config(conn).mode == "off"
