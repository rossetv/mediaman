"""How far setup got: each step done, skipped or still to do, worked out from what is saved.

Saved values are read raw, without decrypting, so a secret that cannot be read still counts as set.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Literal, TypedDict

from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.mail.provider import REQUIRED_SETTINGS, chosen_provider
from mediaman.domain.setup import guard

#: The setting that says how setup's library step was answered: ``arr``, ``plex`` or ``empty``;
#: ``plex_pending`` while reading Plex is asked for and has not ended whole.
SOURCE_KEY = "setup_source"
PENDING = "plex_pending"

#: The steps after the welcome, in order, that the "Finish setting up" list counts.
STEPS = ("account", "plex", "libraries", "apps", "email", "address")
#: The steps that may be skipped.
SKIPPABLE = ("apps", "email", "address")

StepState = Literal["done", "skipped", "todo"]
#: What downloading cannot do without.
Gap = Literal["indexer", "indexer_off", "client", "client_off", "tmdb"]

#: What each gap is, and the section of Settings that puts it right.
_LACKS: dict[Gap, tuple[str, str]] = {
    "indexer": ("no indexer is set up", "Indexers"),
    "indexer_off": ("no indexer is switched on", "Indexers"),
    "client": ("no download client is set up", "Download clients"),
    "client_off": ("the download client is switched off", "Download clients"),
    "tmdb": ("no TMDB key is saved", "Integrations"),
}


class StepProgress(TypedDict):
    name: str
    state: StepState


class Progress(TypedDict):
    steps: list[StepProgress]
    next: str | None
    finished: bool
    missing: list[Gap]


def _saved(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM settings WHERE value IS NOT NULL").fetchall()
    return {row["key"]: str(row["value"]).strip() for row in rows if str(row["value"]).strip()}


def _json(value: str | None) -> object:
    try:
        return json.loads(value) if value else None
    except ValueError:
        return None


def _download_client(conn: sqlite3.Connection) -> bool:
    """Whether a download client is switched on."""
    return (
        conn.execute("SELECT 1 FROM engine_download_clients WHERE enabled = 1").fetchone()
        is not None
    )


def setup_under_way(conn: sqlite3.Connection) -> bool:
    """Whether setting up has begun and not finished: until it has, nothing is searched for or
    deleted unasked. An install with no account yet has begun nothing."""
    finished = conn.execute("SELECT value FROM settings WHERE key = 'setup_finished'").fetchone()
    return guard.has_users(conn) and (finished is None or _json(finished[0]) is not True)


def download_gaps(conn: sqlite3.Connection) -> list[Gap]:
    """What is not set up that downloading needs; nothing while downloads are switched off."""
    if engine_mode() == "off":
        return []
    gaps: list[Gap] = []
    # An indexer with search and RSS both off is never asked, so it counts as switched off.
    asked = "SELECT 1 FROM engine_indexers WHERE enabled = 1 AND (search_enabled OR rss_enabled)"
    if conn.execute(asked).fetchone() is None:
        saved = conn.execute("SELECT 1 FROM engine_indexers").fetchone()
        gaps.append("indexer_off" if saved else "indexer")
    if not _download_client(conn):
        saved = conn.execute("SELECT 1 FROM engine_download_clients").fetchone()
        gaps.append("client_off" if saved else "client")
    if "tmdb_read_token" not in _saved(conn):
        gaps.append("tmdb")
    return gaps


def setup_note(conn: sqlite3.Connection, role: str | None, *, refused: bool = False) -> str | None:
    """The sentence for whoever asks for something while setup keeps it from being searched
    for, else None. *refused* is for an ask that could not be taken at all, which only a
    missing TMDB key causes; one taken is held back by the indexer or the download client."""
    gaps = download_gaps(conn)
    if refused and "tmdb" not in gaps:
        return None
    if not refused:
        gaps = [gap for gap in gaps if gap != "tmdb"]
    if not gaps:
        return None
    if role != "admin":
        why = "an admin has to finish setting up downloads"
    else:
        why = " and ".join(f"{_LACKS[g][0]} (Settings > {_LACKS[g][1]})" for g in gaps)
    return f"It can’t be searched for yet: {why}."


def _done(conn: sqlite3.Connection, step: str, saved: dict[str, str], has_users: bool) -> bool:
    def has(*keys: str) -> bool:
        return all(key in saved for key in keys)

    if step == "account":
        return has_users
    if step == "plex":
        return has("plex_url", "plex_token")
    if step == "libraries":
        libraries = _json(saved.get("plex_libraries"))
        return isinstance(libraries, list) and bool(libraries)
    if step == "apps":
        return _download_client(conn)
    if step == "email":
        return has(*REQUIRED_SETTINGS[chosen_provider(saved.get("mail_provider"))])
    return has("base_url")


def read_progress(conn: sqlite3.Connection) -> Progress:
    """Each step's state, the first step neither done nor skipped, and whether setup was finished."""
    saved = _saved(conn)
    has_users = guard.has_users(conn)
    skipped_value = _json(saved.get("setup_skipped"))
    skipped = (
        [s for s in skipped_value if s in SKIPPABLE] if isinstance(skipped_value, list) else []
    )
    steps: list[StepProgress] = []
    for step in STEPS:
        if _done(conn, step, saved, has_users):
            state: StepState = "done"
        elif step in skipped:
            state = "skipped"
        else:
            state = "todo"
        steps.append({"name": step, "state": state})
    return {
        "steps": steps,
        "next": next((s["name"] for s in steps if s["state"] == "todo"), None),
        "finished": _json(saved.get("setup_finished")) is True,
        "missing": download_gaps(conn),
    }
