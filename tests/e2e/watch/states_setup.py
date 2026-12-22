"""The states the stand-in app is put in to look at the Plex, TMDB and library parts of setup.

``states.apply`` runs one of ``STATES`` after it has seeded an install in use: each takes away
what the part it is named for would connect, and leaves setup unfinished.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from tests.e2e.watch import library as lib


def _unfinished(conn: sqlite3.Connection) -> None:
    """A new install part way through setup: marked checked, so it is not taken for an older
    one that finished before that was saved."""
    conn.execute(
        "INSERT OR IGNORE INTO eviction_meta (key, value) VALUES ('setup_finished_checked', ?)",
        (lib.NOW,),
    )
    _forget(conn, "setup_finished", "setup_source", "setup_skipped")


def _forget(conn: sqlite3.Connection, *keys: str) -> None:
    conn.executemany("DELETE FROM settings WHERE key = ?", [(key,) for key in keys])


def _no_libraries(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM engine_library_settings")
    conn.execute("DELETE FROM engine_root_folders")
    _forget(conn, "plex_libraries")


def _new(conn: sqlite3.Connection, secret_key: str) -> None:
    """Nothing connected: the Plex part signs in."""
    _unfinished(conn)
    _no_libraries(conn)
    _forget(conn, "plex_url", "plex_token", "tmdb_read_token")


def _libraries(conn: sqlite3.Connection, secret_key: str) -> None:
    """Plex connected and no library chosen. The stand-in's Plex lists no folders, so each
    library asks where its folder is."""
    _unfinished(conn)
    _no_libraries(conn)


def _tmdb(conn: sqlite3.Connection, secret_key: str) -> None:
    _unfinished(conn)
    _forget(conn, "tmdb_read_token")


def _saved_apps(conn: sqlite3.Connection, secret_key: str) -> None:
    """Sonarr's and Radarr's addresses and keys saved by an earlier version, neither brought in."""
    from mediaman.platform.crypto import encrypt_value

    _unfinished(conn)
    for app, port in (("sonarr", 8989), ("radarr", 7878)):
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
            " VALUES (?, ?, 0, ?)",
            (f"{app}_url", f"http://lib-{app}.test:{port}", lib.NOW),
        )
        key = f"{app}_api_key"
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
            " VALUES (?, ?, 1, ?)",
            (key, encrypt_value("e2e", secret_key, conn=conn, aad=key.encode()), lib.NOW),
        )


#: By name: what to take away or add, given the database and the app's secret key.
STATES: dict[str, Callable[[sqlite3.Connection, str], None]] = {
    "setup_new": _new,
    "setup_libraries": _libraries,
    "setup_tmdb": _tmdb,
    # Plex and TMDB connected: the library part asks about Sonarr and Radarr, whose stand-ins
    # answer any key at lib-sonarr.test:8989 and lib-radarr.test:7878.
    "setup_library": lambda conn, secret_key: _unfinished(conn),
    "setup_saved_apps": _saved_apps,
}


def two_servers(first: dict[str, Any]) -> list[dict[str, Any]]:
    """plex.tv's account with *first* and a second server of its own that does not answer."""
    away = {"uri": "https://remote.plex.test:32400", "local": False, "relay": False}
    return [first, {**first, "name": "Shed Server", "connections": [away]}]
