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

#: The steps after the welcome, in order, that the "Finish setting up" list counts.
STEPS = ("account", "plex", "libraries", "apps", "email", "address")
#: The steps that may be skipped.
SKIPPABLE = ("apps", "email", "address")

StepState = Literal["done", "skipped", "todo"]
#: What downloading cannot do without.
Gap = Literal["indexer", "client", "tmdb"]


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


def download_gaps(conn: sqlite3.Connection) -> list[Gap]:
    """What is not set up that downloading needs; nothing while downloads are switched off."""
    if engine_mode() == "off":
        return []
    gaps: list[Gap] = []
    if conn.execute("SELECT 1 FROM engine_indexers WHERE enabled = 1").fetchone() is None:
        gaps.append("indexer")
    if not _download_client(conn):
        gaps.append("client")
    if "tmdb_read_token" not in _saved(conn):
        gaps.append("tmdb")
    return gaps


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
