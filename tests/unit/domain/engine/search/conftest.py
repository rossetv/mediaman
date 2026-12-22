from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.fake import FakeEngine


@pytest.fixture(autouse=True)
def _running_engine(monkeypatch):
    """The engine whose searches these are: it measures none of its downloads, so each counts
    at its whole size."""
    engine = FakeEngine(now=datetime(2026, 3, 1, 12, 0, tzinfo=UTC))
    monkeypatch.setattr(engine, "still_to_write", dict)
    monkeypatch.setattr(current, "engine", lambda: engine)
