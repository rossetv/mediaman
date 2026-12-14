"""The eviction settings read with their defaults, bounds and the no-Radarr/Sonarr rule."""

from __future__ import annotations

import pytest

from mediaman.services.eviction.config import read_eviction_config


def _set(conn, **values):
    for key, value in values.items():
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, 'x')",
            (key, value),
        )
    conn.commit()


def test_nothing_saved_reads_the_defaults(conn):
    _set(conn, radarr_url="http://r", radarr_api_key="k")
    cfg = read_eviction_config(conn)
    assert (cfg.mode, cfg.keep_free_gb, cfg.daily_limit_gb) == ("on", 20, 250)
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


def test_an_unknown_mode_reads_as_on(conn):
    _set(conn, eviction_mode="sometimes", radarr_url="http://r", radarr_api_key="k")
    assert read_eviction_config(conn).mode == "on"


def test_with_no_radarr_or_sonarr_the_mode_reads_off_until_one_is_saved(conn):
    assert read_eviction_config(conn).mode == "off"
    _set(conn, eviction_mode="on")
    assert read_eviction_config(conn).mode == "on"


def test_recoverable_reads_false_without_radarr_or_sonarr(conn):
    _set(conn, evict_only_recoverable="true")
    assert read_eviction_config(conn).evict_only_recoverable is False


def test_recoverable_needs_a_url_and_a_key(conn):
    _set(conn, sonarr_url="http://s")
    assert read_eviction_config(conn).evict_only_recoverable is False
    _set(conn, sonarr_api_key="k")
    assert read_eviction_config(conn).evict_only_recoverable is True


def test_recoverable_saved_off_stays_off_with_radarr(conn):
    _set(conn, radarr_url="http://r", radarr_api_key="k", evict_only_recoverable="false")
    assert read_eviction_config(conn).evict_only_recoverable is False


def test_a_mode_saved_as_a_trial_run_reads_as_off(conn):
    _set(conn, eviction_mode="trial", radarr_url="http://r", radarr_api_key="k")

    assert read_eviction_config(conn).mode == "off"
