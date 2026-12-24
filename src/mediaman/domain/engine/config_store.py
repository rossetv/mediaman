"""The engine's configuration: quality profiles, library settings, indexers, download
clients, remote path mappings and indexer status.

An indexer's api key and a download client's password are stored encrypted, each bound
to its table, column and row, so a ciphertext copied to another row will not decrypt.
Rows handed back never hold the secret unless the caller asks for it by name. The schema
has no CHECK on value lists, so this module validates them.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, date, datetime
from typing import Any

from mediaman.platform.crypto import decrypt_value, encrypt_value
from mediaman.platform.db import write_transaction
from mediaman.shared.time import now_iso, parse_iso_utc

logger = logging.getLogger(__name__)

PROFILE_KINDS = frozenset({"movie", "tv"})
LIBRARY_KINDS = frozenset({"movie", "tv", "anime"})
SERIES_TYPES = frozenset({"standard", "anime"})
MONITOR_NEW = frozenset({"all", "future", "none"})
CLIENT_KINDS = frozenset({"nzbget"})
#: The days before an indexer expires on which admins are mailed.
EXPIRY_MARKS = (30, 14, 7)
#: ``engine_meta`` keys of the expiry notices sent: prefix, indexer id, date, address.
EXPIRY_SENT_PREFIX = "expiry_sent:"
# What an indexer (``indexer``) or a download client (``client``) has shown, as ``engine_meta``
# keys: ``<which>_changed:<id>``, when its address last changed, ``<which>_login_changed:<id>``,
# when its key, user name or password last did (with the address too), and
# ``<which>_seen:<id>``, what the last passed check found.

# rank(quality_name) -> its place on the quality ladder, or None for a name not on it.
Rank = Callable[[str], int | None]

_PROFILE_FIELDS = frozenset(
    {
        "name", "kind", "min_quality", "cutoff_quality", "max_quality", "upgrades_allowed",
        "upgrade_revisions", "dolby_vision_allowed", "preferred_language",
        "prefer_original_language", "refuse_without_preferred", "refused_terms",
        "min_mb_per_min", "max_mb_per_min", "for_titles", "page_made",
    }
)  # fmt: skip
_PROFILE_FLAGS = (
    "upgrades_allowed", "upgrade_revisions", "dolby_vision_allowed",
    "prefer_original_language", "refuse_without_preferred", "for_titles", "page_made",
)  # fmt: skip
_INDEXER_FIELDS = frozenset(
    {
        "name", "base_url", "api_path", "categories", "priority", "rss_enabled",
        "search_enabled", "daily_query_limit", "daily_grab_limit", "enabled",
    }
)  # fmt: skip
_CLIENT_FIELDS = frozenset(
    {
        "kind", "name", "url", "username", "category_movie", "category_tv", "category_anime",
        "priority_user", "priority_auto", "enabled",
    }
)  # fmt: skip
_BOOL_FIELDS = frozenset(
    {"rss_enabled", "search_enabled", "enabled", *_PROFILE_FLAGS}
)  # fmt: skip
STATUS_FIELDS = {
    "escalation_level": 0, "failure_count": 0, "initial_failure": None,
    "most_recent_failure": None, "disabled_until": None, "last_failure_reason": None,
    "last_rss_at": None, "last_search_at": None, "count_day": None, "query_count": 0,
    "grab_count": 0,
}  # fmt: skip


def _check(value: str, allowed: Iterable[str], what: str) -> str:
    if value not in allowed:
        raise ValueError(f"unknown {what}: {value!r}")
    return value


def _unknown(fields: Iterable[str], allowed: frozenset[str]) -> None:
    extra = sorted(set(fields) - allowed)
    if extra:
        raise ValueError(f"unknown field: {extra[0]}")


def _row(conn: sqlite3.Connection, sql: str, *params: Any) -> dict[str, Any] | None:
    row = conn.execute(sql, params).fetchone()
    return None if row is None else dict(row)


def _prepare(fields: Mapping[str, Any]) -> dict[str, Any]:
    """Turn booleans into 0/1 and a list of terms or categories into JSON."""
    out = dict(fields)
    for key in _BOOL_FIELDS & out.keys():
        out[key] = 1 if out[key] else 0
    for key in ("refused_terms", "categories"):
        if key in out:
            out[key] = json.dumps(list(out[key]))
    return out


def _update(conn: sqlite3.Connection, table: str, row_id: int, fields: Mapping[str, Any]) -> None:
    if not fields:
        return
    # rationale: table is a module constant and the column names are checked against a
    # fixed set before they get here; no caller value enters the SQL text.
    sets = ", ".join(f"{col} = ?" for col in fields)
    cur = conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*fields.values(), row_id))
    if cur.rowcount == 0:
        raise KeyError(row_id)


# === Quality profiles ===


def _check_bounds(fields: Mapping[str, Any], rank: Rank) -> None:
    ranks = []
    for column in ("min_quality", "cutoff_quality", "max_quality"):
        value = rank(fields[column])
        if value is None:
            raise ValueError(f"unknown quality in {column}: {fields[column]!r}")
        ranks.append(value)
    if not ranks[0] <= ranks[1] <= ranks[2]:
        raise ValueError("quality bounds must satisfy min <= cutoff <= max")
    low, high = fields.get("min_mb_per_min"), fields.get("max_mb_per_min")
    if low is not None and high is not None and low > high:
        raise ValueError("min_mb_per_min is above max_mb_per_min")


def _profile(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is not None:
        row["refused_terms"] = json.loads(row["refused_terms"])
    return row


def add_profile(
    conn: sqlite3.Connection,
    *,
    name: str,
    kind: str,
    min_quality: str,
    cutoff_quality: str,
    max_quality: str,
    rank: Rank,
    **options: Any,
) -> int:
    """Add a profile whose bounds are on the ladder *rank* reads; return its id."""
    _unknown(options, _PROFILE_FIELDS)
    fields = {
        "name": name, "kind": _check(kind, PROFILE_KINDS, "profile kind"),
        "min_quality": min_quality, "cutoff_quality": cutoff_quality,
        "max_quality": max_quality, **options,
    }  # fmt: skip
    _check_bounds(fields, rank)
    fields = _prepare(fields)
    cols = ", ".join(fields)
    marks = ", ".join("?" * len(fields))
    with write_transaction(conn):
        cur = conn.execute(
            f"INSERT INTO engine_quality_profiles ({cols}) VALUES ({marks})",
            tuple(fields.values()),
        )
    assert cur.lastrowid is not None
    return cur.lastrowid


class ProfileInUse(ValueError):
    """A profile is still used by a library setting or a title."""


def profile_used(conn: sqlite3.Connection, profile_id: int) -> bool:
    for table in ("engine_library_settings", "engine_series", "engine_movies"):
        # rationale: the table name is one of the literals above, never a caller value.
        used = conn.execute(f"SELECT 1 FROM {table} WHERE profile_id = ?", (profile_id,))
        if used.fetchone() is not None:
            return True
    return False


def update_profile(conn: sqlite3.Connection, profile_id: int, rank: Rank, **changes: Any) -> None:
    """Change fields of a profile; the bounds are checked as they will stand. Rules changed
    or renamed are no longer the page's own.

    Raises ProfileInUse when the kind changes while a library setting or a title uses it.
    """
    _unknown(changes, _PROFILE_FIELDS)
    with write_transaction(conn):
        current = get_profile(conn, profile_id)
        if current is None:
            raise KeyError(profile_id)
        if changes.get("kind", current["kind"]) != current["kind"] and profile_used(
            conn, profile_id
        ):
            raise ProfileInUse(
                "A library or a title uses these rules, so what they are for cannot change."
            )
        merged = {**current, **changes}
        _check(merged["kind"], PROFILE_KINDS, "profile kind")
        _check_bounds(merged, rank)
        if changes:
            changes["page_made"] = False
        _update(conn, "engine_quality_profiles", profile_id, _prepare(changes))


def get_profile(conn: sqlite3.Connection, profile_id: int) -> dict[str, Any] | None:
    return _profile(_row(conn, "SELECT * FROM engine_quality_profiles WHERE id = ?", profile_id))


def list_profiles(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM engine_quality_profiles ORDER BY id").fetchall()
    return [p for r in rows if (p := _profile(dict(r))) is not None]


def delete_profile(conn: sqlite3.Connection, profile_id: int) -> None:
    """Delete a profile no library setting and no title uses; KeyError if there is none."""
    with write_transaction(conn):
        if get_profile(conn, profile_id) is None:
            raise KeyError(profile_id)
        if profile_used(conn, profile_id):
            raise ProfileInUse("A library or a title still uses these rules.")
        conn.execute("DELETE FROM engine_quality_profiles WHERE id = ?", (profile_id,))


# === Library settings ===


#: The setting that lists the Plex libraries the last reading held; absent where none was read.
READ_LIBRARIES_KEY = "setup_read_libraries"
#: What a library set up to be read follows, by its kind: only what is new, so that nothing old
#: is fetched and no better copy of what is there.
FOLLOWS_NEW = {"movie": "none", "tv": "future", "anime": "future"}


def set_library_settings(
    conn: sqlite3.Connection,
    plex_library_id: str,
    *,
    kind: str,
    profile_id: int | None = None,
    root_folder_id: int | None = None,
    series_type_default: str = "standard",
    monitor_new: str = "all",
) -> None:
    """Create or replace what a library gives the titles added to it."""
    _check(kind, LIBRARY_KINDS, "library kind")
    _check(series_type_default, SERIES_TYPES, "series type")
    _check(monitor_new, MONITOR_NEW, "monitor_new")
    with write_transaction(conn):
        conn.execute(
            "INSERT OR REPLACE INTO engine_library_settings (plex_library_id, kind, profile_id,"
            " root_folder_id, series_type_default, monitor_new) VALUES (?, ?, ?, ?, ?, ?)",
            (plex_library_id, kind, profile_id, root_folder_id, series_type_default, monitor_new),
        )


def get_library_settings(conn: sqlite3.Connection, plex_library_id: str) -> dict[str, Any] | None:
    return _row(
        conn, "SELECT * FROM engine_library_settings WHERE plex_library_id = ?", plex_library_id
    )


def list_library_settings(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM engine_library_settings ORDER BY plex_library_id")
    return [dict(r) for r in rows]


def has_anime_library(conn: sqlite3.Connection) -> bool:
    """Whether an anime library is set up: one with a folder."""
    return any(
        lib["kind"] == "anime" and lib["root_folder_id"] is not None
        for lib in list_library_settings(conn)
    )


def download_kind(conn: sqlite3.Connection, kind: str) -> str:
    """The kind of library whose download category, and so folder, a title of *kind* uses.

    An anime with no anime library goes with TV, however it is searched for.
    """
    return "tv" if kind == "anime" and not has_anime_library(conn) else kind


# === Indexers ===


def _aad(table: str, column: str, row_id: int) -> bytes:
    return f"{table}:{column}:{row_id}".encode()


def _seal(
    conn: sqlite3.Connection, secret_key: str, table: str, column: str, row_id: int, value: str
) -> None:
    token = encrypt_value(value, secret_key, conn=conn, aad=_aad(table, column, row_id))
    cur = conn.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?", (token, row_id))
    if cur.rowcount == 0:
        raise KeyError(row_id)


def _open(
    conn: sqlite3.Connection,
    secret_key: str,
    table: str,
    column: str,
    row: dict[str, Any],
    with_secret: bool,
) -> dict[str, Any]:
    token = row.pop(column)
    if with_secret and token:
        row[column] = decrypt_value(
            token, secret_key, conn=conn, aad=_aad(table, column, row["id"])
        )
    elif with_secret:
        row[column] = None
    return row


def add_indexer(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    name: str,
    base_url: str,
    api_key: str,
    now: str,
    **options: Any,
) -> int:
    """Add an indexer, storing its api key encrypted; return its id."""
    _unknown(options, _INDEXER_FIELDS)
    fields = _prepare({"name": name, "base_url": base_url, **options})
    # The ciphertext is bound to the row id, which exists only after the insert.
    with write_transaction(conn):
        if "priority" not in fields:
            low, high = conn.execute(
                "SELECT MIN(priority), MAX(priority) FROM engine_indexers"
            ).fetchone()
            if low is not None and low == high:
                fields["priority"] = low
        cols = ", ".join([*fields, "api_key", "added_at"])
        marks = ", ".join("?" * (len(fields) + 2))
        cur = conn.execute(
            f"INSERT INTO engine_indexers ({cols}) VALUES ({marks})",
            (*fields.values(), "", now),
        )
        assert cur.lastrowid is not None
        _seal(conn, secret_key, "engine_indexers", "api_key", cur.lastrowid, api_key)
    return cur.lastrowid


def update_indexer(
    conn: sqlite3.Connection,
    secret_key: str,
    indexer_id: int,
    *,
    api_key: str | None = None,
    **changes: Any,
) -> None:
    """Change an indexer; without a new *api_key* the stored one is kept. With a new address or
    path, nothing it did before counts for it any more; with a new key, only the address it
    was at does. Either way its failures and rest are forgotten. Whether an edited address is
    an inside one is not known until a request is sent to it."""
    _unknown(changes, _INDEXER_FIELDS)
    fields = _prepare(changes)
    if "base_url" in fields:
        old = _row(conn, "SELECT base_url FROM engine_indexers WHERE id = ?", indexer_id)
        if old is not None and old["base_url"] != fields["base_url"]:
            fields["inside_address"] = None
    with write_transaction(conn):
        before = _row(
            conn, "SELECT base_url, api_path FROM engine_indexers WHERE id = ?", indexer_id
        )
        _update(conn, "engine_indexers", indexer_id, fields)
        if api_key is not None:
            _seal(conn, secret_key, "engine_indexers", "api_key", indexer_id, api_key)
        moved = before is not None and any(changes.get(k, v) != v for k, v in before.items())
        if moved:
            _note_change(conn, "indexer", indexer_id, "changed")
            conn.execute(
                "UPDATE engine_indexer_status SET last_search_at = NULL WHERE indexer_id = ?",
                (indexer_id,),
            )
        if moved or api_key is not None:
            _note_change(conn, "indexer", indexer_id, "login_changed")
            conn.execute(
                "UPDATE engine_indexer_status SET escalation_level = 0, failure_count = 0,"
                " initial_failure = NULL, most_recent_failure = NULL, disabled_until = NULL,"
                " last_failure_reason = NULL WHERE indexer_id = ?",
                (indexer_id,),
            )


def note_inside_address(
    conn: sqlite3.Connection, indexer_id: int, base_url: str, inside: bool
) -> None:
    """Note whether *base_url* is an inside address, for an indexer that still has that address
    and nothing noted."""
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_indexers SET inside_address = ?"
            " WHERE id = ? AND base_url = ? AND inside_address IS NULL",
            (inside, indexer_id, base_url),
        )


def get_indexer(
    conn: sqlite3.Connection, secret_key: str, indexer_id: int, *, with_secret: bool = False
) -> dict[str, Any] | None:
    """The indexer as a dict; its ``api_key`` is present, decrypted, only with *with_secret*."""
    row = _row(conn, "SELECT * FROM engine_indexers WHERE id = ?", indexer_id)
    return None if row is None else _shape_indexer(conn, secret_key, row, with_secret)


def list_indexers(
    conn: sqlite3.Connection, secret_key: str, *, with_secret: bool = False
) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM engine_indexers ORDER BY id").fetchall()
    return [_shape_indexer(conn, secret_key, dict(r), with_secret) for r in rows]


def _shape_indexer(
    conn: sqlite3.Connection, secret_key: str, row: dict[str, Any], with_secret: bool
) -> dict[str, Any]:
    row["categories"] = json.loads(row["categories"])
    return _open(conn, secret_key, "engine_indexers", "api_key", row, with_secret)


def set_indexer_order(conn: sqlite3.Connection, levels: list[list[int]]) -> bool:
    """Give the indexers the priorities of *levels*, best first; False, writing nothing, when
    those are not exactly the saved indexers."""
    ids = [i for level in levels for i in level]
    with write_transaction(conn):
        saved = {row[0] for row in conn.execute("SELECT id FROM engine_indexers")}
        if set(ids) != saved:
            return False
        for place, level in enumerate(levels, 1):
            # A sole level takes the column's default, so one added later stands level with it.
            priority = place if len(levels) > 1 else 25
            for indexer_id in level:
                _update(conn, "engine_indexers", indexer_id, {"priority": priority})
    return True


def delete_indexer(conn: sqlite3.Connection, indexer_id: int) -> None:
    with write_transaction(conn):
        conn.execute("DELETE FROM engine_indexers WHERE id = ?", (indexer_id,))
        conn.execute(
            "DELETE FROM engine_meta WHERE key LIKE ?", (f"{EXPIRY_SENT_PREFIX}{indexer_id}:%",)
        )
        _forget(conn, "indexer", indexer_id)


def set_indexer_expiry(
    conn: sqlite3.Connection, indexer_id: int, expires_on: date | None, today: date
) -> None:
    """Keep the indexer's expiry date, or drop it. A new date starts its notices afresh, less
    the marks already passed when it is typed; the date it already has changes nothing. A date
    that was mailed before skips none: who got which notice is on record."""
    text, passed = None, None
    if expires_on is not None:
        text = expires_on.isoformat()
        days = (expires_on - today).days
        passed = min((m for m in EXPIRY_MARKS if days < m), default=None)
    with write_transaction(conn):
        # Someone's mail may still be waiting for its retry.
        if conn.execute(
            "SELECT 1 FROM engine_meta WHERE key LIKE ?",
            (f"{EXPIRY_SENT_PREFIX}{indexer_id}:{text}:%",),
        ).fetchone():
            passed = None
        conn.execute(
            "UPDATE engine_indexers SET expires_on = ?, expiry_notice = ?"
            " WHERE id = ? AND expires_on IS NOT ?",
            (text, passed, indexer_id, text),
        )


# === Indexer status ===


_STATUS_DATES = frozenset({"count_day"})
_STATUS_TIMES = frozenset(STATUS_FIELDS) & {
    "initial_failure", "most_recent_failure", "disabled_until", "last_rss_at", "last_search_at",
}  # fmt: skip


def _status_text(value: Any) -> Any:
    """A datetime as UTC ISO text, a date as ISO text; anything else as it is."""
    if isinstance(value, datetime):
        return (
            value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        ).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _note_change(conn: sqlite3.Connection, which: str, row_id: int, what: str) -> None:
    """Note that the address (*what* ``changed``) or login (``login_changed``) changed now:
    what came before proves nothing of it."""
    conn.execute(
        "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)",
        (f"{which}_{what}:{row_id}", now_iso()),
    )


def _forget(conn: sqlite3.Connection, which: str, row_id: int) -> None:
    conn.execute(
        "DELETE FROM engine_meta WHERE key IN (?, ?, ?)",
        tuple(f"{which}_{what}:{row_id}" for what in ("changed", "login_changed", "seen")),
    )


def changed_at(conn: sqlite3.Connection, which: str, row_id: int, what: str = "changed") -> str:
    """When the address last changed, or with *what* ``login_changed`` the address or login,
    as ISO 8601; "" when it never has."""
    key = f"{which}_{what}:{row_id}"
    row = _row(conn, "SELECT value FROM engine_meta WHERE key = ?", key)
    return "" if row is None else row["value"]


def indexer_has_answered(conn: sqlite3.Connection, indexer_id: int, since: str) -> bool:
    """Whether the indexer has worked since *since*: a check of it passed, or a release was
    grabbed from it or is still kept from a search."""
    return (
        _row(
            conn,
            "SELECT 1 FROM engine_meta WHERE key = ? AND value > ? UNION ALL"
            " SELECT 1 FROM engine_grabs WHERE indexer_id = ? AND created_at > ? UNION ALL"
            " SELECT 1 FROM engine_release_candidates c"
            " JOIN engine_search_jobs j ON j.id = c.search_job_id"
            " WHERE c.indexer_id = ? AND j.created_at > ? LIMIT 1",
            f"indexer_seen:{indexer_id}",
            since,
            indexer_id,
            since,
            indexer_id,
            since,
        )
        is not None
    )


def get_indexer_status(conn: sqlite3.Connection, indexer_id: int) -> dict[str, Any]:
    """The indexer's status record, times as UTC datetimes and count_day as a date.

    A clean record if none was stored.
    """
    row = _row(conn, "SELECT * FROM engine_indexer_status WHERE indexer_id = ?", indexer_id)
    if row is None:
        return {"indexer_id": indexer_id, **STATUS_FIELDS}
    for name in _STATUS_TIMES:
        if row[name] is not None:
            row[name] = parse_iso_utc(row[name]) or row[name]
    if row["count_day"] is not None:
        with contextlib.suppress(ValueError):
            row["count_day"] = date.fromisoformat(row["count_day"])
    return row


def put_indexer_status(conn: sqlite3.Connection, indexer_id: int, **status: Any) -> None:
    """Store the whole status record; a field not given goes back to its default."""
    _unknown(status, frozenset(STATUS_FIELDS))
    values = {name: _status_text(v) for name, v in {**STATUS_FIELDS, **status}.items()}
    cols = ", ".join(values)
    marks = ", ".join("?" * len(values))
    with write_transaction(conn):
        conn.execute(
            f"INSERT OR REPLACE INTO engine_indexer_status (indexer_id, {cols})"
            f" VALUES (?, {marks})",
            (indexer_id, *values.values()),
        )


# === Download clients ===


def add_client(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    kind: str,
    name: str,
    url: str,
    password: str | None = None,
    **options: Any,
) -> int:
    """Add a download client, storing its password encrypted; return its id."""
    _check(kind, CLIENT_KINDS, "client kind")
    _unknown(options, _CLIENT_FIELDS)
    fields = _prepare({"kind": kind, "name": name, "url": url, **options})
    cols = ", ".join(fields)
    marks = ", ".join("?" * len(fields))
    with write_transaction(conn):
        cur = conn.execute(
            f"INSERT INTO engine_download_clients ({cols}) VALUES ({marks})",
            tuple(fields.values()),
        )
        assert cur.lastrowid is not None
        if password is not None:
            _seal(conn, secret_key, "engine_download_clients", "password", cur.lastrowid, password)
    return cur.lastrowid


def update_client(
    conn: sqlite3.Connection,
    secret_key: str,
    client_id: int,
    *,
    password: str | None = None,
    **changes: Any,
) -> None:
    """Change a client; without a new *password* the stored one is kept. With a new address,
    nothing it did before counts for it any more; with a new login, only the address it was
    at does."""
    _unknown(changes, _CLIENT_FIELDS)
    if "kind" in changes:
        _check(changes["kind"], CLIENT_KINDS, "client kind")
    with write_transaction(conn):
        before = _row(
            conn, "SELECT url, username FROM engine_download_clients WHERE id = ?", client_id
        )
        _update(conn, "engine_download_clients", client_id, _prepare(changes))
        if password is not None:
            _seal(conn, secret_key, "engine_download_clients", "password", client_id, password)
        changed = {k for k, v in (before or {}).items() if (changes.get(k, v) or "") != (v or "")}
        if "url" in changed:
            _note_change(conn, "client", client_id, "changed")
            conn.execute("DELETE FROM engine_meta WHERE key = ?", (f"client_seen:{client_id}",))
        if changed or password is not None:
            _note_change(conn, "client", client_id, "login_changed")


def get_client(
    conn: sqlite3.Connection, secret_key: str, client_id: int, *, with_secret: bool = False
) -> dict[str, Any] | None:
    """The client as a dict; its ``password`` is present, decrypted, only with *with_secret*."""
    row = _row(conn, "SELECT * FROM engine_download_clients WHERE id = ?", client_id)
    if row is None:
        return None
    return _open(conn, secret_key, "engine_download_clients", "password", row, with_secret)


def list_clients(
    conn: sqlite3.Connection, secret_key: str, *, with_secret: bool = False
) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM engine_download_clients ORDER BY id").fetchall()
    return [
        _open(conn, secret_key, "engine_download_clients", "password", dict(r), with_secret)
        for r in rows
    ]


def delete_client(conn: sqlite3.Connection, client_id: int) -> None:
    with write_transaction(conn):
        conn.execute("DELETE FROM engine_download_clients WHERE id = ?", (client_id,))
        _forget(conn, "client", client_id)


def drop_unused_clients(conn: sqlite3.Connection) -> None:
    """Delete each client but the one used (the first switched on, else the first), though not
    one a download is still under way on."""
    unused = conn.execute(
        "SELECT id FROM engine_download_clients ORDER BY enabled DESC, id LIMIT -1 OFFSET 1"
    ).fetchall()
    for (client_id,) in unused:
        busy = _row(
            conn,
            "SELECT 1 FROM engine_grabs WHERE client_id = ?"
            " AND state NOT IN ('imported', 'failed', 'cancelled')",
            client_id,
        )
        if busy is None:
            delete_client(conn, client_id)
            logger.info("engine.unused_client_removed id=%d", client_id)


# === Remote path mappings ===


def add_path_mapping(
    conn: sqlite3.Connection, client_id: int, remote_prefix: str, local_prefix: str
) -> int:
    """Save what the client calls a folder, in the place of any earlier word on the same path of
    its own."""
    with write_transaction(conn):
        conn.execute(
            "DELETE FROM engine_remote_path_mappings"
            " WHERE client_id = ? AND rtrim(remote_prefix, '/') = rtrim(?, '/')",
            (client_id, remote_prefix),
        )
        cur = conn.execute(
            "INSERT INTO engine_remote_path_mappings (client_id, remote_prefix, local_prefix)"
            " VALUES (?, ?, ?)",
            (client_id, remote_prefix, local_prefix),
        )
    assert cur.lastrowid is not None
    return cur.lastrowid


def list_path_mappings(
    conn: sqlite3.Connection, client_id: int | None = None
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM engine_remote_path_mappings"
    if client_id is None:
        rows = conn.execute(sql + " ORDER BY id")
    else:
        rows = conn.execute(sql + " WHERE client_id = ? ORDER BY id", (client_id,))
    return [dict(r) for r in rows]


def remove_path_mapping(conn: sqlite3.Connection, mapping_id: int) -> None:
    with write_transaction(conn):
        conn.execute("DELETE FROM engine_remote_path_mappings WHERE id = ?", (mapping_id,))
