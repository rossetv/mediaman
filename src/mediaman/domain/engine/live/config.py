"""The engine's parts, built from the saved settings, and the indexer status kept in the database.

The builders read the encrypted rows through ``config_store`` and open a secret only for a row
that is turned on, so a key that cannot be read on a row turned off is no matter. A key that
cannot be read on a row in use raises, for the caller to decide what that means.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import weakref
from collections.abc import Callable, Mapping
from datetime import date, datetime
from typing import Any, NamedTuple

from mediaman.domain.engine import config_store
from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.indexers.newznab import NewznabClient, NewznabConfig
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatus
from mediaman.domain.engine.library.store import list_root_folders
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.platform.db import get_db
from mediaman.platform.db.engine_schema import DEFAULT_CATEGORIES
from mediaman.shared.settings_reader import get_setting

logger = logging.getLogger(__name__)


_TIMES = (
    "initial_failure",
    "most_recent_failure",
    "disabled_until",
    "last_rss_at",
    "last_search_at",
)


class DbStatusStore:
    """Indexer status in ``engine_indexer_status``, so a restart forgets neither a backoff, an
    escalation nor today's query and grab counts.

    Each call uses *connect*'s connection for the calling thread, as the rest of the engine does.
    """

    def __init__(self, connect: Callable[[], sqlite3.Connection] = get_db) -> None:
        self._connect = connect

    def get(self, indexer_id: int) -> IndexerStatus | None:
        record = config_store.get_indexer_status(self._connect(), indexer_id)
        record.pop("indexer_id", None)
        # A time or day the database holds as text that cannot be read counts as not set,
        # so a damaged row never breaks a comparison with the clock.
        for name in _TIMES:
            if not isinstance(record[name], datetime):
                record[name] = None
        if not isinstance(record["count_day"], date):
            record["count_day"] = None
        return IndexerStatus(**record)

    def put(self, indexer_id: int, status: IndexerStatus) -> None:
        fields = {name: getattr(status, name) for name in config_store.STATUS_FIELDS}
        # An indexer deleted while it was being searched has no row to hold the status.
        with contextlib.suppress(sqlite3.IntegrityError):
            config_store.put_indexer_status(self._connect(), indexer_id, **fields)


#: What each client was built from, so a reload can tell a client still current from a stale one.
_client_configs: weakref.WeakKeyDictionary[NewznabClient, NewznabConfig] = (
    weakref.WeakKeyDictionary()
)


def _client_for(config: NewznabConfig, existing: IndexerSlot | None) -> NewznabClient:
    """The client of the slot already built when it was built from this same config, whose
    cached caps and connections are worth keeping; else a new one."""
    old = existing.client if existing is not None else None
    if isinstance(old, NewznabClient) and _client_configs.get(old) == config:
        return old
    client = NewznabClient(config)
    _client_configs[client] = config
    return client


def build_slots(
    conn: sqlite3.Connection, secret_key: str, slots: dict[int, IndexerSlot] | None = None
) -> dict[int, IndexerSlot]:
    """The indexers that are turned on and can be asked, by id, each with its limits and flags.

    With *slots*, that dict is brought up to date in place and returned, so everything holding
    it sees the change; an indexer no longer set up leaves it, the others stay in it throughout.
    An indexer whose saved address, key, name and path are unchanged keeps its client.
    A reader that walks the dict while it changes should walk a copy.
    """
    built: dict[int, IndexerSlot] = {}
    for listed in config_store.list_indexers(conn, secret_key):
        if not listed["enabled"] or not (listed["search_enabled"] or listed["rss_enabled"]):
            continue
        row = config_store.get_indexer(conn, secret_key, listed["id"], with_secret=True)
        if row is None or not row.get("api_key"):
            continue
        config = NewznabConfig(
            base_url=row["base_url"],
            api_key=row["api_key"],
            name=row["name"],
            id=row["id"],
            api_path=row["api_path"],
        )
        built[row["id"]] = IndexerSlot(
            id=row["id"],
            name=row["name"],
            client=_client_for(config, None if slots is None else slots.get(row["id"])),
            priority=row["priority"],
            search_enabled=bool(row["search_enabled"]),
            rss_enabled=bool(row["rss_enabled"]),
            daily_query_limit=row["daily_query_limit"],
            daily_grab_limit=row["daily_grab_limit"],
        )
    if slots is None:
        return built
    for gone in slots.keys() - built.keys():
        del slots[gone]
    slots.update(built)
    return slots


class DownloadSetup(NamedTuple):
    client: NzbgetClient
    #: The client's row in ``engine_download_clients``.
    client_id: int
    mapper: PathMapper
    #: The client's category for each kind of library.
    categories: Mapping[str, str]


def build_download_setup(conn: sqlite3.Connection, secret_key: str) -> DownloadSetup | None:
    """The first download client that is turned on, with its row id and path mapping; None when
    none is."""
    for listed in config_store.list_clients(conn, secret_key):
        if not listed["enabled"]:
            continue
        row = config_store.get_client(conn, secret_key, listed["id"], with_secret=True)
        if row is None:
            continue
        return DownloadSetup(
            client=NzbgetClient(
                NzbgetConfig(row["url"], row["username"] or "", row["password"] or "")
            ),
            client_id=row["id"],
            mapper=PathMapper(
                (m["remote_prefix"], m["local_prefix"])
                for m in config_store.list_path_mappings(conn, row["id"])
            ),
            categories={
                kind: row[f"category_{kind}"] or name for kind, name in DEFAULT_CATEGORIES.items()
            },
        )
    return None


def media_roots(conn: sqlite3.Connection) -> list[str]:
    """The folders that hold the owner's media: the engine's root folders, the folders scheduled
    deletion may delete from, and the folder of each library under Libraries & Paths."""
    roots: list[Any] = [r["path"] for r in list_root_folders(conn)]
    roots += read_delete_allowed_roots_setting(conn, quiet=True)
    thresholds = get_setting(conn, "disk_thresholds", default={})
    if isinstance(thresholds, dict):
        for cfg in thresholds.values():
            path = cfg.get("path") if isinstance(cfg, dict) else None
            if isinstance(path, str) and path.strip().startswith("/"):
                roots.append(path.strip())
    return roots
