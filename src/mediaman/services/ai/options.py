"""The numbers an admin may set for the AI's picks and search, each held to its range."""

from __future__ import annotations

import sqlite3

from mediaman.services.infra import get_int_setting

#: Each setting's default, lowest and highest. Where the lowest is 0, 0 turns it off.
OPTIONS: dict[str, tuple[int, int, int]] = {
    "ai_picks_per_person": (14, 6, 20),
    "ai_people_per_scan": (10, 1, 25),
    "ai_refresh_every_days": (7, 1, 30),
    "ai_refreshes_per_day": (10, 0, 30),
    "ai_history_titles": (50, 20, 100),
    "ai_answer_titles": (24, 8, 30),
    "ai_phrases": (6, 0, 10),
}

# The model is asked for more picks than are kept, so that checking them leaves a choice.
_ASKED_LEAST = 30
_ASKED_MOST = 40


def option(conn: sqlite3.Connection | None, key: str) -> int:
    """The number in force for *key*: its default without a connection, held to its range."""
    default, low, high = OPTIONS[key]
    if conn is None:
        return default
    return max(low, min(high, get_int_setting(conn, key, default=default)))


def picks_asked(kept: int) -> int:
    """How many picks the model is asked for, to keep *kept* of them."""
    return min(_ASKED_MOST, max(_ASKED_LEAST, 2 * kept))
