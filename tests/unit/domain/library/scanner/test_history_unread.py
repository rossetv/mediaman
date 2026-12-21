"""A title whose Plex watch history could not be read stays out of eviction until it is read."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest
import requests

from mediaman.domain.eviction.config import EvictionConfig
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.domain.eviction.line import GB, line_for
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.library.scanner.engine import ScanEngine
from tests.helpers.plex_library import PlexLibrary

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    return tmp_path


@pytest.fixture
def plex(root):
    client = PlexLibrary()
    client.get_movie_items.return_value = [
        {
            "plex_rating_key": key,
            "title": key,
            "added_at": NOW - timedelta(days=200),
            "file_path": f"{root}/{key}",
            "file_size_bytes": 10 * GB,
        }
        for key in ("film", "other")
    ]
    client.get_show_seasons.return_value = []
    client.get_watch_history.return_value = []
    client.get_season_watch_history.return_value = []
    return client


def _engine(conn, plex):
    return ScanEngine(
        conn=conn,
        plex_client=plex,
        library_ids=["1"],
        library_types={"1": "movie"},
        secret_key="k",
    )


def _statuses(conn):
    folder = os.environ["MEDIAMAN_DELETE_ROOTS"]  # the root the titles are stored in
    disk = LibraryDisk(folder, ("1",), (folder,), 1000 * GB, 100 * GB, True)
    line = line_for(
        conn,
        disk,
        playing=PlayingNow(frozenset(), frozenset(), True),
        cfg=EvictionConfig("on", 20, 250, True, False),
        now=NOW,
    )
    return {c.media_item_id: c.status for c in line}


def _history_fails_for(plex, key):
    def history(rating_key):
        if rating_key == key:
            raise requests.ConnectionError("Plex went away")
        return []

    plex.get_watch_history.side_effect = history


# The sync reads a library's watch history in one go, so it has all of it or none.
@pytest.mark.parametrize(
    ("run", "other"), [("run_scan", "reclaimable"), ("sync_library", "unreadable")]
)
def test_a_title_whose_history_could_not_be_read_is_not_evictable(conn, plex, run, other):
    _engine(conn, plex).run_scan()
    _history_fails_for(plex, "film")

    getattr(_engine(conn, plex), run)()

    assert _statuses(conn) == {"film": "unreadable", "other": other}


@pytest.mark.parametrize("run", ["run_scan", "sync_library"])
def test_a_title_is_evictable_again_once_its_history_is_read(conn, plex, run):
    _history_fails_for(plex, "film")
    _engine(conn, plex).run_scan()
    plex.get_watch_history.side_effect = None

    getattr(_engine(conn, plex), run)()

    assert _statuses(conn) == {"film": "reclaimable", "other": "reclaimable"}


@pytest.mark.parametrize("run", ["run_scan", "sync_library"])
def test_every_title_of_a_library_plex_failed_to_answer_for_is_not_evictable(conn, plex, run):
    _engine(conn, plex).run_scan()
    plex.get_movie_items.side_effect = requests.ConnectionError("Plex went away")

    getattr(_engine(conn, plex), run)()

    assert _statuses(conn) == {"film": "unreadable", "other": "unreadable"}


def test_the_record_is_kept_out_of_the_settings(conn, plex):
    _engine(conn, plex).run_scan()
    _history_fails_for(plex, "film")

    _engine(conn, plex).run_scan()

    assert conn.execute("SELECT 1 FROM settings WHERE key = 'history_unread'").fetchone() is None
    assert _statuses(conn)["film"] == "unreadable"
