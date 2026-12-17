"""Taste portraits as long as live ones are, for the check-in's tests: a summary of 85 words whose
first sentence runs 38, six styles, nothing offered and six things that miss. Written over the
stand-in's own after a state is set; and someone mediaman does not know yet, as the people with
no portrait and few plays are."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.states import _style

LONG_FIRST = (
    "You keep coming back to slow, weather-beaten stories about families and the places that "
    "hold them, with long quiet stretches, a little dry humour to cut the gloom, and a heist or "
    "two when you want something lighter on a weekday night."
)
SUMMARY = (
    LONG_FIRST + " You give a series a few episodes before deciding, and finish most of what "
    "you start. Big franchises rarely hold you for long. Lately the coast and the countryside "
    "have won out over the city, and anything gentle with a good ensemble goes straight "
    "to the top of your list."
)
AVOID = [
    "Jump scares",
    "Superhero sequels",
    "Shouty reality contests",
    "Gore for its own sake",
    "Long courtroom procedurals",
    "Laugh tracks",
]


def _lane(key: str, name: str, share: int, loves: str, *anchors: str) -> dict[str, Any]:
    return {**_style(key, name, *anchors), "share": share, "loves": loves}


LANES = [
    _lane("slow-burn-coastal-drama", "Slow-burn coastal drama", 28,
          "Weather-beaten places, long silences and families keeping secrets for years.",
          "The Long Coast", "Salt and Ember", "Coldwater Bay"),
    _lane("gentle-period-comedy", "Gentle period comedy with a warm ensemble cast", 22,
          "Dry wit, warm ensembles and stakes that stay small and human.",
          "Bramble & Finch", "Fourteen Summers", "Parish Council"),
    _lane("clever-heists", "Clever heists", 16,
          "Plans laid out with care, then watching every one of them go wrong.",
          "Brass Sparrow", "The Honest Forger"),
    _lane("quiet-countryside-mysteries", "Quiet countryside mysteries", 14,
          "A body in the village, a detective who listens, and tea before the reveal.",
          "Salt Marsh Detectives", "Harrowgate Bells", "Echoes of Aldermoor"),
    _lane("grounded-space-science-fiction", "Grounded space science fiction", 12,
          "Small crews, real physics and the long way home.",
          "Orbit Seven", "Afterglow Station"),
    _lane("animated-adventures", "Animated adventures", 8,
          "Hand-drawn worlds with heart, for any age.",
          "Cloud Baker", "Starlight Courier"),
]  # fmt: skip


def portrait() -> dict[str, Any]:
    return {
        "lanes": LANES,
        "offers": [],
        "avoid": AVOID,
        "stretch": {"appetite": "low", "note": ""},
        "summary": SUMMARY,
    }


def db(app: WatchApp) -> sqlite3.Connection:
    conn = sqlite3.connect(app.data / "mediaman.db")
    conn.row_factory = sqlite3.Row
    return conn


def give_long_portrait(app: WatchApp, who: str = "amy", *, moved: bool = False) -> None:
    """*who*'s portrait as long as a live one; with *moved*, one a scan made since they looked,
    with two styles' shares moved and one new."""
    raw = portrait()
    with db(app) as conn:
        conn.execute(
            "UPDATE taste_portraits SET portrait = ?, summary = ?, made_by = 'scan',"
            " seen_made_at = CASE WHEN ? THEN 'earlier' ELSE made_at END, prev_shares = ?"
            " WHERE user_id = (SELECT id FROM admin_users WHERE username = ?)",
            (
                json.dumps(raw),
                SUMMARY,
                moved,
                json.dumps({"slow-burn-coastal-drama": 34, "gentle-period-comedy": 15,
                            "clever-heists": 16, "quiet-countryside-mysteries": 14,
                            "grounded-space-science-fiction": 12})
                if moved else None,
                who,
            ),
        )  # fmt: skip


def forget(app: WatchApp, who: str) -> None:
    """*who* as someone mediaman does not know yet: no portrait, no plays, the check-in never
    opened by itself for them."""
    with db(app) as conn:
        uid = conn.execute("SELECT id FROM admin_users WHERE username = ?", (who,)).fetchone()[0]
        conn.execute("DELETE FROM taste_portraits WHERE user_id = ?", (uid,))
        conn.execute("DELETE FROM played_titles WHERE username = ?", (who,))
        conn.execute(
            "UPDATE admin_users SET taste_invite_seen_at = NULL, taste_invite_later_until = NULL"
            " WHERE id = ?",
            (uid,),
        )
