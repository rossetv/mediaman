"""Whether setup was finished and what downloading still lacks, worked out from what is saved.

Saved values are read raw, without decrypting, so a secret that cannot be read still counts as set.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Literal, TypedDict

from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.setup import guard

#: The setting that says how setup's library step was answered: ``arr``, ``plex`` or ``empty``;
#: ``plex_pending`` while reading Plex is asked for and has not ended whole.
SOURCE_KEY = "setup_source"
PENDING = "plex_pending"


#: What downloading cannot do without.
Gap = Literal["indexer", "indexer_off", "client", "client_off", "tmdb"]

#: What each gap is, and the section of Settings that puts it right.
_LACKS: dict[Gap, tuple[str, str]] = {
    "indexer": ("no indexer is set up", "Downloading"),
    "indexer_off": ("no indexer is switched on", "Downloading"),
    "client": ("no download client is set up", "Downloading"),
    "client_off": ("the download client is switched off", "Downloading"),
    "tmdb": ("no TMDB key is saved", "Integrations"),
}


class Progress(TypedDict):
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
        where = [_LACKS[g][1] for g in gaps]
        why = " and ".join(  # a page two of them share is named once, after the last
            _LACKS[g][0] + ("" if where[i] in where[i + 1 :] else f" (Settings > {where[i]})")
            for i, g in enumerate(gaps)
        )
    return f"It can’t be searched for yet: {why}."


def read_progress(conn: sqlite3.Connection) -> Progress:
    """Whether setup was finished, and what downloading still lacks."""
    return {
        "finished": _json(_saved(conn).get("setup_finished")) is True,
        "missing": download_gaps(conn),
    }
