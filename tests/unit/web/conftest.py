"""Shared fixtures of the web tests."""

from __future__ import annotations

import pytest

from mediaman.web.routes.dashboard import _held, _poster_fanout


@pytest.fixture(autouse=True)
def _empty_poster_cache():
    """Start each test with no posters remembered by an earlier one."""
    _poster_fanout._poster_cache.clear()
    yield
    _poster_fanout._poster_cache.clear()


@pytest.fixture(autouse=True)
def _storage_read_anew(monkeypatch):
    """No storage figures held from an earlier test, and each read waited for: a slow machine
    must not be answered the figures from before a test's change."""
    monkeypatch.setattr(_held, "held", _held.HeldStorage())
    monkeypatch.setattr(_held, "WAIT_S", 10.0)
