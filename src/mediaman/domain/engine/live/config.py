"""The engine's parts, built from the saved settings, and the indexer status kept in the database.

The builders read the encrypted rows through ``config_store`` and open a secret only for a row
that is turned on, so a key that cannot be read on a row turned off is no matter. A key that
cannot be read on a row in use raises, for the caller to decide what that means.
``SavedClient`` decides it for the download client: there is none until it is entered again.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
import weakref
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from datetime import date, datetime
from typing import Any, NamedTuple

from cryptography.exceptions import InvalidTag

from mediaman.domain.engine import config_store, news_server, nzbget_right
from mediaman.domain.engine.api import EngineUnavailable
from mediaman.domain.engine.clients.base import DownloadClientError
from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig
from mediaman.domain.engine.clients.nzbget_setup import known_names
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.grab.grabber import WaitingFull
from mediaman.domain.engine.indexers.newznab import NewznabClient, NewznabConfig
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatus
from mediaman.domain.engine.library.store import list_root_folders
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.platform.crypto import CryptoInputError
from mediaman.platform.db import get_db
from mediaman.platform.db.engine_schema import DEFAULT_CATEGORIES
from mediaman.shared.settings_reader import get_setting
from mediaman.shared.time import now_utc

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


def _client_for(
    config: NewznabConfig,
    existing: IndexerSlot | None,
    connect: Callable[[], sqlite3.Connection],
) -> NewznabClient:
    """The client of the slot already built when it was built from this same config, whose
    cached caps and connections are worth keeping; else a new one."""
    old = existing.client if existing is not None else None
    if isinstance(old, NewznabClient) and _client_configs.get(old) == config:
        return old

    def note_inside(inside: bool) -> None:
        try:
            config_store.note_inside_address(connect(), config.id, config.base_url, inside)
        except sqlite3.Error:
            logger.warning("could not note where indexer %d leads", config.id, exc_info=True)
            return
        # The saved row now says so too, and the client is still current with it.
        _client_configs[client] = replace(config, inside_address=inside)

    client = NewznabClient(config, note_inside=note_inside)
    _client_configs[client] = config
    return client


def build_slots(
    conn: sqlite3.Connection,
    secret_key: str,
    slots: dict[int, IndexerSlot] | None = None,
    *,
    connect: Callable[[], sqlite3.Connection] = get_db,
) -> dict[int, IndexerSlot]:
    """The indexers that are turned on and can be asked, by id, each with its limits and flags.

    With *slots*, that dict is brought up to date in place and returned, so everything holding
    it sees the change; an indexer no longer set up leaves it, the others stay in it throughout.
    An indexer whose saved address, key, name and path are unchanged keeps its client.
    A reader that walks the dict while it changes should walk a copy. *connect* gives a client
    the connection of the thread it is used on.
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
            inside_address=row["inside_address"],
        )
        built[row["id"]] = IndexerSlot(
            id=row["id"],
            name=row["name"],
            client=_client_for(config, None if slots is None else slots.get(row["id"]), connect),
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
    #: False when the mapper may lack a folder, as a disk did not answer.
    whole: bool = True


def build_download_setup(conn: sqlite3.Connection, secret_key: str) -> DownloadSetup | None:
    """The first download client that is turned on, with its row id and path mapping; None when
    none is."""
    for listed in config_store.list_clients(conn, secret_key):
        if not listed["enabled"]:
            continue
        row = config_store.get_client(conn, secret_key, listed["id"], with_secret=True)
        if row is None:
            continue
        names = known_names(conn, row["id"])
        return DownloadSetup(
            client=NzbgetClient(
                NzbgetConfig(row["url"], row["username"] or "", row["password"] or "")
            ),
            client_id=row["id"],
            mapper=PathMapper(names.pairs),
            categories={
                kind: row[f"category_{kind}"] or name for kind, name in DEFAULT_CATEGORIES.items()
            },
            whole=names.whole,
        )
    return None


KEEPS_NO_HISTORY = (
    "the download client keeps no history (NZBGet KeepHistory is 0), so finished downloads"
    " would vanish before they could be imported. Set KeepHistory above 0 in NZBGet."
)


class SavedClient:
    """The download client as it is saved now: read at each use, and built again only when its
    row, the path mappings or the library folders have changed. Safe to call from any thread."""

    def __init__(
        self,
        connect: Callable[[], sqlite3.Connection],
        secret_key: str,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._connect = connect
        self._clock = clock
        self._secret_key = secret_key
        self._lock = threading.Lock()
        #: The rows the setup was built from, and the setup.
        self._built: tuple[list[tuple[Any, ...]], DownloadSetup | None] | None = None
        #: The setup whose client has said it keeps a history.
        self._checked: DownloadSetup | None = None

    def setup(self) -> DownloadSetup | None:
        """``build_download_setup`` of the saved rows; None too when the saved password
        cannot be opened."""
        conn = self._connect()
        rows = [
            tuple(row)
            for sql in (
                "SELECT * FROM engine_download_clients WHERE enabled ORDER BY id LIMIT 1",
                "SELECT * FROM engine_remote_path_mappings ORDER BY id",
                "SELECT path FROM engine_root_folders ORDER BY id",
            )
            for row in conn.execute(sql)
        ]
        with self._lock:
            if self._built is None or self._built[0] != rows:
                try:
                    built = build_download_setup(conn, self._secret_key)
                except (InvalidTag, CryptoInputError, ValueError):
                    logger.error("the download client cannot be used; enter its password again")
                    built = None
                # One that may lack a folder is made anew at the next use.
                self._built = (rows if built is None or built.whole else [], built)
            return self._built[1]

    def send_to(self) -> DownloadSetup:
        """The setup a grab may be sent with; ``EngineUnavailable`` when there is none, or
        its client keeps no history, and ``WaitingFull`` while its news server gives nothing
        or what it takes could not be filed yet. A client that cannot be read now is let
        through."""
        setup = self.setup()
        if setup is None:
            raise EngineUnavailable("no download client is set up")
        if setup is not self._checked:
            try:
                days = setup.client.keep_history_days()
            except DownloadClientError as exc:
                logger.warning("the download client's KeepHistory could not be read: %s", exc)
            else:
                if days == 0:
                    raise EngineUnavailable(KEEPS_NO_HISTORY)
                self._checked = setup
        if not news_server.may_send(self._connect(), self._clock()):
            raise WaitingFull(news_server.PROBLEM)
        if waits_for := nzbget_right.holds():
            raise WaitingFull(waits_for)
        return setup


class SavedPaths(PathMapper):
    """The path mappings of the client as saved now."""

    def __init__(self, saved: SavedClient) -> None:
        super().__init__([])
        self._saved = saved

    def map(self, remote_path: str) -> str:
        setup = self._saved.setup()
        return super().map(remote_path) if setup is None else setup.mapper.map(remote_path)


class SavedCategories(Mapping[str, str]):
    """The categories of the client as saved now, else the default ones."""

    def __init__(self, saved: SavedClient) -> None:
        self._saved = saved

    def _now(self) -> Mapping[str, str]:
        setup = self._saved.setup()
        return DEFAULT_CATEGORIES if setup is None else setup.categories

    def __getitem__(self, kind: str) -> str:
        return self._now()[kind]

    def __iter__(self) -> Iterator[str]:
        return iter(self._now())

    def __len__(self) -> int:
        return len(self._now())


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
