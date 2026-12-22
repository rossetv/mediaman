"""Factory helper for building an NZBGet client from DB settings."""

from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidTag

from mediaman.platform.crypto import CryptoInputError
from mediaman.shared.settings_reader import get_string_setting

if TYPE_CHECKING:
    import requests

    from mediaman.domain.downloads.nzbget import NzbgetClient

logger = logging.getLogger(__name__)


def build_nzbget_from_db(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    timeout: tuple[float, float] | None = None,
    session: requests.Session | None = None,
) -> NzbgetClient | None:
    """Return an ``NzbgetClient`` or ``None`` if NZBGet isn't configured.

    The first download client turned on is the one. The ``nzbget_url``, ``nzbget_username``
    and ``nzbget_password`` settings, which no page can change, serve only an install that has
    never had a download client.

    ``secret_key`` is required to decrypt the password.
    """
    from mediaman.domain.downloads.nzbget import NzbgetClient
    from mediaman.domain.engine import config_store

    for listed in config_store.list_clients(conn, secret_key):
        if not listed["enabled"]:
            continue
        try:
            row = config_store.get_client(conn, secret_key, listed["id"], with_secret=True)
        except (InvalidTag, CryptoInputError, ValueError):
            logger.warning("the saved password of download client %d cannot be read", listed["id"])
            row = {**listed, "password": ""}
        if row is None:  # removed meanwhile
            continue
        return NzbgetClient(
            row["url"],
            row["username"] or "",
            row["password"] or "",
            timeout=timeout,
            session=session,
        )
    # SQLite keeps the last id given out, so a deleted client still counts.
    if conn.execute(
        "SELECT 1 FROM sqlite_sequence WHERE name = 'engine_download_clients'"
    ).fetchone():
        return None
    url = get_string_setting(conn, "nzbget_url")
    user = get_string_setting(conn, "nzbget_username")
    password = get_string_setting(conn, "nzbget_password", secret_key=secret_key)
    if not url or not user:
        return None
    return NzbgetClient(url, user, password, timeout=timeout, session=session)
