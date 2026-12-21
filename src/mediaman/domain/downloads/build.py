"""Factory helper for building an NZBGet client from DB settings."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from mediaman.shared.settings_reader import get_string_setting

if TYPE_CHECKING:
    import requests

    from mediaman.domain.downloads.nzbget import NzbgetClient


def build_nzbget_from_db(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    timeout: tuple[float, float] | None = None,
    session: requests.Session | None = None,
) -> NzbgetClient | None:
    """Return an ``NzbgetClient`` or ``None`` if NZBGet isn't configured.

    Reads ``nzbget_url``, ``nzbget_username``, and ``nzbget_password`` (which
    may be encrypted) from DB settings via
    ``get_string_setting``.

    ``secret_key`` is required to decrypt ``nzbget_password``.
    """
    from mediaman.domain.downloads.nzbget import NzbgetClient

    url = get_string_setting(conn, "nzbget_url")
    user = get_string_setting(conn, "nzbget_username")
    password = get_string_setting(conn, "nzbget_password", secret_key=secret_key)
    if not url or not user:
        return None
    return NzbgetClient(url, user, password, timeout=timeout, session=session)
