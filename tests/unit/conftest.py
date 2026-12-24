"""Fixtures of more than one folder of unit tests."""

from __future__ import annotations

import time

import pytest


@pytest.fixture
def utc_process(monkeypatch):
    """A process whose own zone is UTC, as in a slim container with no system zone data."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()
