"""The numbers an admin may set for the AI's picks and search, each held to its range."""

from __future__ import annotations

import sqlite3

from mediaman.services.infra import get_int_setting

#: Each setting's default, lowest and highest. Where the lowest is 0, 0 turns it off. Picks stop
#: at the 40 Watch shows a person at once (user_picks.POOL), and the history at what fits in the
#: 8 KB of a person the model is sent.
OPTIONS: dict[str, tuple[int, int, int]] = {
    "ai_picks_per_person": (14, 6, 40),
    "ai_people_per_scan": (10, 1, 50),
    "ai_refresh_every_days": (7, 1, 30),
    "ai_refreshes_per_day": (10, 0, 50),
    "ai_history_titles": (50, 20, 100),
    "ai_answer_titles": (24, 8, 60),
    "ai_phrases": (6, 0, 12),
}

#: How often, in days, a person whose watching changed gets new picks; the only values allowed.
PICKS_EVERY_DAYS = (1, 3, 7)


def picks_every_days(conn: sqlite3.Connection | None) -> int:
    """Days between new picks for a person whose watching changed: 1, 3 or 7, else 1."""
    if conn is None:
        return PICKS_EVERY_DAYS[0]
    days = get_int_setting(conn, "ai_picks_every_days", default=PICKS_EVERY_DAYS[0])
    return days if days in PICKS_EVERY_DAYS else PICKS_EVERY_DAYS[0]


# The model is asked for more picks than are kept, so that checking them leaves a choice.
_ASKED_LEAST = 30
_ASKED_MOST = 60
# One person's picks once their candidates are found: the model's answer, which grows with the
# picks asked for (40 have taken over three minutes at medium effort), and the look-ups and the
# mix call after it, which get what is left.
_PERSON_SECONDS_BASE = 120.0
_SECONDS_PER_PICK_ASKED = 6.0


def option(conn: sqlite3.Connection | None, key: str) -> int:
    """The number in force for *key*: its default without a connection, held to its range."""
    default, low, high = OPTIONS[key]
    if conn is None:
        return default
    return max(low, min(high, get_int_setting(conn, key, default=default)))


def picks_asked(kept: int) -> int:
    """How many picks the model is asked for, to keep *kept* of them."""
    return min(_ASKED_MOST, max(_ASKED_LEAST, 2 * kept))


def picks_seconds(asked: int) -> float:
    """The time one person's picks may take with *asked* picks asked for, once their candidates
    are found; also the longest the first call for them waits for its answer."""
    return _PERSON_SECONDS_BASE + _SECONDS_PER_PICK_ASKED * asked
