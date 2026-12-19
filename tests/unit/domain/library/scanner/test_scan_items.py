"""Tests for the scan's per-item steps: store_items and settle_watches.

Verifies that:
  - a single failing item is counted in summary["errors"] and does not abort
    the loop (remaining items are still processed)
  - the error counter does not increment for items that succeed
  - a title Radarr/Sonarr gave no date for is noted as held
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from mediaman.domain.library.scanner._scan_library import settle_watches, store_items
from mediaman.domain.library.scanner.arr_dates import ArrDateCache
from mediaman.domain.library.scanner.fetch import PlexItemFetch
from mediaman.domain.library.scanner.phases.upsert import upsert_item
from mediaman.platform.db import init_db


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


def _make_fetch(rk: str, days_old: int = 60) -> PlexItemFetch:
    now = datetime.now(UTC)
    item = {
        "plex_rating_key": rk,
        "title": f"Item {rk}",
        "media_type": "movie",
        "plex_library_id": 1,
        "added_at": (now - timedelta(days=days_old)).isoformat(),
        "file_path": f"/media/{rk}.mkv",
        "file_size_bytes": 1_000_000,
        "last_watched_at": None,
        "show_rating_key": None,
        "season_number": None,
        "episode_count": None,
        "poster_path": None,
        "show_title": None,
    }
    return PlexItemFetch(item=item, library_id="1", media_type="movie", watch_history=[])


class _StubEngine:
    """Minimal engine-like stub satisfying the attributes the scan reads."""

    def __init__(self, conn):
        self._conn = conn
        self._arr_cache = ArrDateCache()
        self._listed_keys = set()
        self._held = {"Radarr": {}, "Sonarr": {}}


def _summary():
    return {"scanned": 0, "errors": 0}


class TestStoreItemsErrorIsolation:
    def test_a_failing_item_is_counted_and_the_others_are_still_stored(self, conn):
        engine, summary = _StubEngine(conn), _summary()
        calls = []

        def fail_first(*args, **kwargs):
            calls.append(args[1].item["plex_rating_key"])
            if len(calls) == 1:
                raise ValueError("first item dies")
            return upsert_item(*args, **kwargs)

        with patch("mediaman.domain.library.scanner._scan_library._phase_upsert_item", fail_first):
            stored = store_items(
                engine,
                [_make_fetch("item-1"), _make_fetch("item-2")],
                lambda f: "movie",
                "Movie",
                summary,
            )

        assert summary == {"scanned": 2, "errors": 1}
        assert [f.item["plex_rating_key"] for f in stored] == ["item-2"]
        assert [r[0] for r in conn.execute("SELECT id FROM media_items")] == ["item-2"]

    def test_no_failure_leaves_the_error_count_at_zero(self, conn):
        summary = _summary()

        store_items(_StubEngine(conn), [_make_fetch("ok-1")], lambda f: "movie", "Movie", summary)

        assert summary == {"scanned": 1, "errors": 0}


class TestSettleWatches:
    def test_a_failing_item_is_counted_and_the_others_are_still_settled(self, conn):
        engine, summary = _StubEngine(conn), _summary()
        fetched = [_make_fetch("item-1"), _make_fetch("item-2")]
        store_items(engine, fetched, lambda f: "movie", "Movie", summary)
        settled = []

        def carry(_conn, media_id):
            settled.append(media_id)
            if media_id == "item-1":
                raise RuntimeError("first item dies")

        with patch(
            "mediaman.domain.library.scanner._scan_library.repository.carry_last_watched", carry
        ):
            settle_watches(engine, fetched, summary)

        assert settled == ["item-1", "item-2"]
        assert summary["errors"] == 1

    def test_a_title_without_its_own_arr_date_is_noted_as_held(self, conn):
        engine, summary = _StubEngine(conn), _summary()
        fetched = [_make_fetch("film-1")]
        store_items(engine, fetched, lambda f: "movie", "Movie", summary)

        with patch.object(ArrDateCache, "held", return_value=True):
            settle_watches(engine, fetched, summary)

        assert engine._held == {"Radarr": {"film-1": "Item film-1"}, "Sonarr": {}}

    def test_a_title_with_its_arr_date_is_not_noted(self, conn):
        engine, summary = _StubEngine(conn), _summary()
        fetched = [_make_fetch("film-1")]
        store_items(engine, fetched, lambda f: "movie", "Movie", summary)

        with patch.object(ArrDateCache, "held", return_value=False):
            settle_watches(engine, fetched, summary)

        assert engine._held == {"Radarr": {}, "Sonarr": {}}
