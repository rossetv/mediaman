"""Fixtures of the scanner tests."""

from __future__ import annotations

import pytest

from mediaman.domain.library.scanner import deletions


@pytest.fixture
def removal_on_this_thread(monkeypatch):
    """Remove files on the test's own thread, for one that uses its connection half way through."""
    monkeypatch.setattr(deletions, "remove", lambda work, note, **_: work(note))
