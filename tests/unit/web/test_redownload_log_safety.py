"""A re-download title with line breaks cannot start a forged log line."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.fake import FakeEngine
from mediaman.web.routes.library_api import router as library_api_router
from mediaman.web.routes.library_api.redownload import _REDOWNLOAD_LIMITER

EVIL = "Dune\r\nFORGED line"


@pytest.fixture(autouse=True)
def _reset_limiter():
    _REDOWNLOAD_LIMITER.reset()


@pytest.fixture(autouse=True)
def engine(monkeypatch) -> FakeEngine:
    fake = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    fake.know_movie(42, "Dune", year=2021)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return fake


@pytest.mark.parametrize("tmdb_id", [42, 999999], ids=["asked", "unknown"])
def test_no_log_line_is_broken_by_the_title(app_factory, authed_client, conn, caplog, tmdb_id):
    client = authed_client(app_factory(library_api_router, conn=conn), conn)

    with caplog.at_level(logging.INFO, logger="mediaman"):
        client.post("/api/media/redownload", json={"title": EVIL, "tmdb_id": tmdb_id})

    lines = [r.getMessage() for r in caplog.records if "FORGED" in r.getMessage()]
    assert not any("\r" in line or "\n" in line for line in lines)
