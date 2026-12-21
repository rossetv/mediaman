"""Factory helpers for building Radarr / Sonarr / NZBGet clients from DB settings.

The single place that does "read URL + decrypt API key + construct
client", so no caller can forget to decrypt or accept an empty URL.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING

from mediaman.domain.downloads.build import build_nzbget_from_db as build_nzbget_from_db
from mediaman.domain.library.metadata.build import build_plex_from_db as build_plex_from_db
from mediaman.platform.crypto import decrypt_value
from mediaman.shared.settings_reader import DECRYPT_ERRORS, get_string_setting

if TYPE_CHECKING:
    from mediaman.domain.acquisition.base import ArrClient

logger = logging.getLogger(__name__)


def _read_arr_credentials(
    conn: sqlite3.Connection, service: str, secret_key: str
) -> tuple[str, str] | None:
    """Read ``{service}_url`` / ``{service}_api_key`` from settings.

    Returns the ``(url, api_key)`` pair or ``None`` if either is missing.
    The API key column may be encrypted; ``secret_key`` is used to
    decrypt it. Centralised here so the per-service wrappers stay one
    line each — and so a future setting-name rename touches one place.
    """
    url = get_string_setting(conn, f"{service}_url")
    key = get_string_setting(conn, f"{service}_api_key", secret_key=secret_key)
    if not url or not key:
        return None
    return url, key


def arr_key_unreadable(conn: sqlite3.Connection, service: str, secret_key: str) -> bool:
    """Whether *service* has its URL and an API key saved, but the key cannot be decrypted.

    A secret key changed since the API key was saved, or a backup restored under
    another, does this. ``build_*_from_db`` then returns None, as for a service
    that is not set up, yet the service is set up and may act on its own.
    """
    if not get_string_setting(conn, f"{service}_url"):
        return False
    key = f"{service}_api_key"
    saved = conn.execute("SELECT value, encrypted FROM settings WHERE key = ?", (key,)).fetchone()
    if not (saved and saved[0] and saved[1]):
        return False
    # Asked on each poll of the storage panel: a key that cannot be read is said by the scan
    # that finds it, never logged here.
    try:
        return not decrypt_value(saved[0], secret_key, conn=conn, aad=key.encode())
    except DECRYPT_ERRORS:
        return True


def build_radarr_from_db(conn: sqlite3.Connection, secret_key: str) -> ArrClient | None:
    creds = _read_arr_credentials(conn, "radarr", secret_key)
    if creds is None:
        return None
    from mediaman.domain.acquisition.base import ArrClient
    from mediaman.domain.acquisition.spec import RADARR_SPEC

    return ArrClient(RADARR_SPEC, *creds)


def build_sonarr_from_db(conn: sqlite3.Connection, secret_key: str) -> ArrClient | None:
    creds = _read_arr_credentials(conn, "sonarr", secret_key)
    if creds is None:
        return None
    from mediaman.domain.acquisition.base import ArrClient
    from mediaman.domain.acquisition.spec import SONARR_SPEC

    return ArrClient(SONARR_SPEC, *creds)


__all__ = [
    "arr_key_unreadable",
    "build_nzbget_from_db",
    "build_plex_from_db",
    "build_radarr_from_db",
    "build_sonarr_from_db",
]
