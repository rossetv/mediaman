"""Each test starts with no setup window open and no setup code."""

from __future__ import annotations

import pytest

from mediaman.services.setup import code, guard


@pytest.fixture(autouse=True)
def _no_setup_window(monkeypatch):
    monkeypatch.setattr(guard, "_opened_at", None)
    monkeypatch.setattr(code, "_code", None)
    monkeypatch.setattr(code, "_wrong", 0)
    monkeypatch.setattr(code, "_spent_at", None)
    monkeypatch.setattr(code, "_last_logged", 0.0)
