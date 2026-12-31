"""The eviction settings, read with their defaults and bounds."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from mediaman.shared.settings_reader import get_bool_setting, get_int_setting

MODES = ("on", "off")
#: Eviction deletes files, so it runs only where someone has chosen it.
DEFAULT_MODE = "off"
KEEP_FREE_GB_RANGE = (1, 1000)
DAILY_LIMIT_GB_RANGE = (10, 10000)
DEFAULT_KEEP_FREE_GB = 20
DEFAULT_DAILY_LIMIT_GB = 250
#: What a download may take of the room that is kept free: free space falls a little more than the
#: bytes written, by the disk's own records and a copy's last block.
_SLACK = 256 << 20


@dataclass(frozen=True)
class EvictionConfig:
    mode: str
    keep_free_gb: int
    daily_limit_gb: int
    daily_limit_on: bool
    evict_only_recoverable: bool


def free_enough(keep_free: int) -> int:
    """What a download has to leave free where *keep_free* bytes are to stay so. Making room for it
    and choosing its disk both go by this, or it waits for room that nobody makes."""
    return keep_free - _SLACK


def _clamped(conn: sqlite3.Connection, key: str, default: int, bounds: tuple[int, int]) -> int:
    return min(max(get_int_setting(conn, key, default=default), bounds[0]), bounds[1])


def read_eviction_config(conn: sqlite3.Connection) -> EvictionConfig:
    """Read the eviction settings; unset or unreadable values fall back to their defaults."""
    row = conn.execute("SELECT value FROM settings WHERE key = 'eviction_mode'").fetchone()
    mode = str(row["value"]).strip().strip('"').lower() if row and row["value"] else ""
    if mode not in MODES:
        mode = DEFAULT_MODE
    return EvictionConfig(
        mode=mode,
        keep_free_gb=_clamped(conn, "keep_free_gb", DEFAULT_KEEP_FREE_GB, KEEP_FREE_GB_RANGE),
        daily_limit_gb=_clamped(
            conn, "daily_limit_gb", DEFAULT_DAILY_LIMIT_GB, DAILY_LIMIT_GB_RANGE
        ),
        daily_limit_on=get_bool_setting(conn, "daily_limit_on", default=True),
        evict_only_recoverable=get_bool_setting(conn, "evict_only_recoverable", default=True),
    )
