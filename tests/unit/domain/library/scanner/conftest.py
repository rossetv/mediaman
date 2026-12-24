"""Fixtures of the scanner tests."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mediaman.domain.engine import current
from mediaman.domain.library.scanner import deletions, engine
from tests.helpers.fake_engine import FakeEngine
from tests.helpers.plex_library import PlexLibrary


@pytest.fixture
def prune_gone_libraries(monkeypatch):
    """Let a scan and a sync remove the items of a library Plex lists no more, which is off."""
    monkeypatch.setattr(engine, "_PRUNE_GONE_LIBRARIES", True)


@pytest.fixture
def removal_on_this_thread(monkeypatch):
    """Remove files on the test's own thread, for one that uses its connection half way through."""
    monkeypatch.setattr(deletions, "remove", lambda work, note, **_: work(note))


@pytest.fixture
def engine_on(monkeypatch):
    """A delete needs the running engine; this one holds no title, so only Plex's files go."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(
        current, "_published", [FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))]
    )


@pytest.fixture
def mock_plex():
    client = PlexLibrary()
    client.get_movie_items.return_value = []
    client.get_show_seasons.return_value = []
    client.get_watch_history.return_value = []
    client.get_season_watch_history.return_value = []
    return client
