"""Factory helper for building a Plex client from DB settings."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from mediaman.shared.settings_reader import get_string_setting

if TYPE_CHECKING:
    from mediaman.domain.library.metadata.plex import PlexClient


def plex_connector(conn: sqlite3.Connection, secret_key: str) -> Callable[[], PlexClient] | None:
    """What connects to the saved Plex server, or None with none saved. Only calling it asks
    Plex, and it reads no database, so a thread of its own may."""
    url = get_string_setting(conn, "plex_url")
    token = get_string_setting(conn, "plex_token", secret_key=secret_key)
    if not url or not token:
        return None
    from mediaman.domain.library.metadata.plex import PlexClient

    return partial(PlexClient, url, token)


def build_plex_from_db(conn: sqlite3.Connection, secret_key: str) -> PlexClient | None:
    connect = plex_connector(conn, secret_key)
    return None if connect is None else connect()
