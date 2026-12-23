"""Taking back one person's request of a title, whoever presses it from.

Their request goes, with the mail it was to send. What it alone switched on stops; where somebody
else's request holds the title it goes on. ``jobs.cancel_request`` does both; this names the title
by its row and says which of the two happened.
"""

from __future__ import annotations

import sqlite3
from typing import Literal

from mediaman.domain.downloads import requested, titles
from mediaman.domain.media_actions import jobs


def offered(conn: sqlite3.Connection, secret_key: str, username: str, key: str) -> bool:
    """Whether *username* has a request of the row *key* that ``withdraw`` would take back."""
    # Imported here: what that module reads imports this one.
    from mediaman.web.repository.asked import list_keys

    row = titles.find(conn, secret_key, key)
    # A title that is here or nearly offers no Stop, though jobs.cancel_request takes the request.
    if row is None or row.media is None or row.item["group"] == "back" or "arriving" in row.item:
        return False
    if row.item["state"] in ("ready", "almost_ready"):
        return False
    askers = requested.askers(conn).get((row.media.kind, row.media.tmdb_id), [])
    return username in askers or key in list_keys(conn, username, {key})


def withdraw(
    conn: sqlite3.Connection, secret_key: str, username: str, key: str
) -> Literal["stopped", "shared"]:
    """Take back *username*'s request of the row *key*: "shared" where somebody else still wants
    the title, else "stopped". Raises ``jobs.JobError`` where there is nothing of theirs to take."""
    from mediaman.web.repository.asked import owed_seasons

    row = jobs.find_row(conn, secret_key, key)
    jobs.cancel_request(conn, row, username)
    media = row.media
    assert media is not None  # cancel_request refuses a row with no title
    held = requested.askers(conn).get((media.kind, media.tmdb_id)) or owed_seasons(
        conn, media.kind, media.tmdb_id, None
    )
    return "shared" if held else "stopped"
