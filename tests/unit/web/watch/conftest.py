"""Fixtures of the watch page tests."""

from __future__ import annotations

import pytest

from mediaman.platform.storage import disk_cache


@pytest.fixture
def fresh_disk_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_cache, "_root", None)
    monkeypatch.setattr(disk_cache, "_failed", {})
    monkeypatch.setattr(disk_cache, "_inflight", {})
    monkeypatch.setattr(disk_cache, "sync", True)
    disk_cache.init(tmp_path)
