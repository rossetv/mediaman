"""Shared fixtures of the web tests."""

from __future__ import annotations

import pytest

from mediaman.web.routes.dashboard import _poster_fanout


@pytest.fixture(autouse=True)
def _empty_poster_cache():
    """Start each test with no posters remembered by an earlier one."""
    _poster_fanout._poster_cache.clear()
    yield
    _poster_fanout._poster_cache.clear()
