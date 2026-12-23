"""Fixtures of the scanner tests."""

from __future__ import annotations

import pytest

from mediaman.domain.library.scanner import deletions, engine


@pytest.fixture
def prune_gone_libraries(monkeypatch):
    """Let a scan and a sync remove the items of a library Plex lists no more, which is off."""
    monkeypatch.setattr(engine, "_PRUNE_GONE_LIBRARIES", True)


@pytest.fixture
def removal_on_this_thread(monkeypatch):
    """Remove files on the test's own thread, for one that uses its connection half way through."""
    monkeypatch.setattr(deletions, "remove", lambda work, note, **_: work(note))
