"""The eviction settings, read with their defaults and bounds."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from mediaman.domain import arr_or_engine
from mediaman.shared.settings_reader import get_bool_setting, get_int_setting

MODES = ("on", "off")
DEFAULT_MODE = "on"
KEEP_FREE_GB_RANGE = (1, 1000)
DAILY_LIMIT_GB_RANGE = (10, 10000)
DEFAULT_KEEP_FREE_GB = 20
DEFAULT_DAILY_LIMIT_GB = 250


@dataclass(frozen=True)
class EvictionConfig:
    mode: str
    keep_free_gb: int
    daily_limit_gb: int
    daily_limit_on: bool
    evict_only_recoverable: bool


def arr_is_configured(conn: sqlite3.Connection) -> bool:
    """Whether Radarr or Sonarr has both a URL and an API key saved.

    Reads the raw rows without decrypting, so a key that cannot be read still counts as set.
    """
    rows = conn.execute(
        "SELECT key FROM settings WHERE value IS NOT NULL AND value != ''"
        " AND key IN ('radarr_url', 'radarr_api_key', 'sonarr_url', 'sonarr_api_key')"
    ).fetchall()
    keys = {r["key"] for r in rows}
    return {"radarr_url", "radarr_api_key"} <= keys or {"sonarr_url", "sonarr_api_key"} <= keys


def can_fetch_again(conn: sqlite3.Connection) -> bool:
    """Whether an evicted title could be downloaded again: the download engine is on, or
    Radarr or Sonarr is set up."""
    return arr_or_engine.engine_on() or arr_is_configured(conn)


def _clamped(conn: sqlite3.Connection, key: str, default: int, bounds: tuple[int, int]) -> int:
    return min(max(get_int_setting(conn, key, default=default), bounds[0]), bounds[1])


def read_eviction_config(conn: sqlite3.Connection) -> EvictionConfig:
    """Read the eviction settings; unset or unreadable values fall back to their defaults.

    ``evict_only_recoverable`` reads as false whatever is saved when nothing could download
    a title again (``can_fetch_again``). Then, with no mode saved, the mode reads off, as the
    upgrade sets it for such a setup.
    """
    arr = can_fetch_again(conn)
    row = conn.execute("SELECT value FROM settings WHERE key = 'eviction_mode'").fetchone()
    mode = str(row["value"]).strip().strip('"').lower() if row and row["value"] else ""
    if mode == "trial":
        mode = "off"  # a trial run saved by an earlier version: nothing is evicted, as before
    if mode not in MODES:
        mode = DEFAULT_MODE if arr else "off"
    return EvictionConfig(
        mode=mode,
        keep_free_gb=_clamped(conn, "keep_free_gb", DEFAULT_KEEP_FREE_GB, KEEP_FREE_GB_RANGE),
        daily_limit_gb=_clamped(
            conn, "daily_limit_gb", DEFAULT_DAILY_LIMIT_GB, DAILY_LIMIT_GB_RANGE
        ),
        daily_limit_on=get_bool_setting(conn, "daily_limit_on", default=True),
        evict_only_recoverable=get_bool_setting(conn, "evict_only_recoverable", default=True)
        and arr,
    )
