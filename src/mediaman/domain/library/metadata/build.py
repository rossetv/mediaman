"""Factory helper for building a Plex client from DB settings."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from mediaman.shared.settings_reader import get_string_setting

if TYPE_CHECKING:
    from mediaman.domain.library.metadata.plex import PlexClient


def build_plex_from_db(conn: sqlite3.Connection, secret_key: str) -> PlexClient | None:
    url = get_string_setting(conn, "plex_url")
    token = get_string_setting(conn, "plex_token", secret_key=secret_key)
    if not url or not token:
        return None
    from mediaman.domain.library.metadata.plex import PlexClient

    return PlexClient(url, token)
