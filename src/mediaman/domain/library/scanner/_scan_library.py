"""Per-library scan helpers, kept out of engine so the
orchestrator stays small.

These helpers are *module-level functions* that take the
mediaman.domain.library.scanner.engine.ScanEngine as their first argument and
read/write its state through attributes. They are not free functions
in the API sense — they are the engine's per-library body, kept out
of the class so the orchestration shell remains scannable.

The per-library transaction discipline is unchanged: the orchestrator
in ScanEngine.run_scan issues a ``self._conn.commit()`` after
each library is stored, so a SIGKILL mid-scan can still only
roll back the in-flight library. The helpers themselves do not commit.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

from mediaman.domain.library.scanner import repository
from mediaman.domain.library.scanner.fetch import FetchedLibrary, PlexItemFetch
from mediaman.domain.library.scanner.phases.upsert import upsert_item as _phase_upsert_item
from mediaman.shared.time import now_iso

if TYPE_CHECKING:
    from mediaman.domain.library.scanner.engine import ScanEngine

logger = logging.getLogger(__name__)

__all__ = [
    "begin_write",
    "item_savepoint",
    "note_unread",
    "scan_movie_library",
    "scan_tv_library",
    "settle_watches",
    "store_items",
    "with_mediaman_play",
]


def with_mediaman_play(f: PlexItemFetch, credited: Mapping[str, datetime]) -> PlexItemFetch:
    """Return *f* with its latest mediaman play added to its Plex watch history.

    Shared by the cleanup scan and the library sync so both advance
    ``last_watched_at`` from the same plays.
    """
    credited_at = credited.get(f.item["plex_rating_key"])
    if credited_at is None:
        return f
    return replace(f, watch_history=[*f.watch_history, {"viewed_at": credited_at}])


def begin_write(conn: sqlite3.Connection) -> None:
    """Take the write lock before the first read, unless a transaction is open.

    A transaction that reads first fails at once when anyone writes before it does.
    """
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")


@contextmanager
def item_savepoint(conn: sqlite3.Connection) -> Iterator[None]:
    """Roll back only this item's writes when the body raises, so none is left half-written.

    Shared by the cleanup scan and the library sync. A fatal SQLite error (disk
    full, I/O) ends the transaction and the savepoint with it; the job's own
    rollback still runs.
    """
    begin_write(conn)
    conn.execute("SAVEPOINT scan_item")
    try:
        yield
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK TO scan_item")
            conn.execute("RELEASE scan_item")
        raise
    if conn.in_transaction:
        conn.execute("RELEASE scan_item")


def store_items(
    engine: ScanEngine,
    fetched: list[PlexItemFetch],
    media_type_fn: Callable[[PlexItemFetch], str],
    item_label: str,
    summary: dict[str, int],
    seen_keys: set[str] | None = None,
) -> list[PlexItemFetch]:
    """Upsert each of *fetched* and return those that were, for settle_watches.

    A mediaman play credited to an item joins its Plex watch history, so
    ``last_watched_at`` counts it.

    *media_type_fn* selects the media type string. *seen_keys*, when provided,
    accumulates Plex rating keys so orphan detection can exclude them later.
    """
    media_ids = [f.item["plex_rating_key"] for f in fetched]
    if seen_keys is not None:
        seen_keys.update(media_ids)
    engine._listed_keys.update(media_ids, seen_keys or ())
    credited = repository.last_credited_by_media_item(engine._conn, media_ids)
    stored = []
    for f in fetched:
        summary["scanned"] += 1
        with _counting_item_errors(engine, f, item_label, summary):
            _phase_upsert_item(
                engine._conn,
                with_mediaman_play(f, credited),
                engine._arr_cache,
                media_type_fn(f),
                engine._listed_keys,
            )
            stored.append(f)
    return stored


def settle_watches(
    engine: ScanEngine, stored: list[PlexItemFetch], summary: dict[str, int]
) -> None:
    """Give each of *stored* the last watch of its title under any other key, and note what is held.

    Run it once every library is stored: a title may be listed under another key
    in another library, and Plex lists either first.
    """
    for f in stored:
        with _counting_item_errors(engine, f, "Scan", summary):
            _note_held(engine, f)
            repository.carry_last_watched(engine._conn, f.item["plex_rating_key"])


@contextmanager
def _counting_item_errors(
    engine: ScanEngine, f: PlexItemFetch, item_label: str, summary: dict[str, int]
) -> Iterator[None]:
    """Run the body in the item's savepoint; count and log its errors instead of raising them."""
    try:
        with item_savepoint(engine._conn):
            yield
    except (KeyError, TypeError, ValueError, RuntimeError, sqlite3.Error):
        # rationale: per-item isolation boundary, narrowed to the
        # exception types a corrupt/malformed Plex item or a transient
        # DB error can raise — a missing key, a wrong-typed field, an
        # unparseable value, a Plex-client RuntimeError, or a SQLite
        # error. A genuine programming bug (AttributeError, NameError,
        # ...) is deliberately NOT caught here so it propagates and is
        # not silently masked as an "item error". Caught errors are
        # recorded in summary["errors"] and logged with full traceback
        # so operators can diagnose the root cause; the scheduler-level
        # wrapper in runner.py handles job-level failures.
        summary["errors"] += 1
        logger.exception(
            "%s scan item failed (plex_rating_key=%s)",
            item_label,
            f.item.get("plex_rating_key", "?"),
        )


def _note_held(engine: ScanEngine, f: PlexItemFetch) -> None:
    """Note *f* when its own Radarr/Sonarr date is missing: it is held until a scan reads it."""
    path = f.item.get("file_path") or ""
    movie = f.media_type == "movie"
    if engine._arr_cache.held(path, movie=movie):
        service = "Radarr" if movie else "Sonarr"
        engine._held[service][f.item["plex_rating_key"]] = str(f.item.get("title") or "untitled")


def note_unread(engine: ScanEngine, fetched: FetchedLibrary) -> None:
    """Note where the items of *fetched* are whose watch history Plex did not give this run.

    Both the place Plex gives now and the one stored, should the title have moved.
    """
    for item in fetched.skipped_items:
        engine._unread_places.add((item.get("file_path"), item.get("season_number")))
    engine._unread_places.update(repository.fetch_places(engine._conn, fetched.skipped_keys))


def scan_movie_library(
    engine: ScanEngine,
    library_id: str,
    summary: dict[str, int],
    seen_keys: set[str] | None = None,
) -> list[PlexItemFetch]:
    """Fetch and store a movie library; return the items stored."""
    # Phase 1: pull items + watch histories from Plex (no DB writes,
    # no lock). See ScanEngine.sync_library for rationale.
    fetched = engine._fetcher.fetch_library_items(library_id)
    # An item whose watch history could not be fetched is still present in
    # Plex — record its key as seen so orphan removal never prunes it on a
    # scan that merely failed to fetch its history.
    if seen_keys is not None:
        seen_keys.update(fetched.skipped_keys)
    note_unread(engine, fetched)
    return store_items(
        engine,
        fetched.items,
        media_type_fn=lambda f: "movie",
        item_label="Movie",
        summary=summary,
        seen_keys=seen_keys,
    )


def scan_tv_library(
    engine: ScanEngine,
    library_id: str,
    summary: dict[str, int],
    seen_keys: set[str] | None = None,
) -> list[PlexItemFetch]:
    """Fetch and store a TV library; return the seasons stored."""
    # Phase 1: network fetch (see ScanEngine.sync_library).
    fetched = engine._fetcher.fetch_library_items(library_id)
    conn = engine._conn
    # A season whose watch history could not be fetched is still present in
    # Plex — record its key as seen so orphan removal never prunes it on a
    # scan that merely failed to fetch its history.
    if seen_keys is not None:
        seen_keys.update(fetched.skipped_keys)
    note_unread(engine, fetched)

    # Before any season is stored: one that shows its show to be a kept one
    # under a new key may come after the others.
    engine._listed_keys.update(fetched.listed_keys)
    begin_write(conn)
    repository.carry_show_keeps(conn, fetched.seasons, engine._listed_keys)
    repository.cleanup_expired_show_snoozes(conn, now_iso())

    return store_items(
        engine,
        fetched.items,
        media_type_fn=lambda f: f.media_type,
        item_label="TV",
        summary=summary,
        seen_keys=seen_keys,
    )
