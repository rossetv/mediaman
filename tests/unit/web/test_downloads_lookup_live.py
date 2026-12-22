"""What the abandon route acts on is looked up live, never from a reused answer."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import HTTPException

from mediaman.domain.downloads.queue import _reset_previous_queue, build_downloads_response
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.web.routes.downloads import _lookup_dl_item

KEY = "k" * 64


@pytest.fixture
def engine(monkeypatch):
    _reset_previous_queue()
    fake = FakeEngine(now=datetime.now(UTC))
    title = TitleKey("movie", 1)
    fake.know_movie(1, "Dune", year=2021)
    fake.add_title(title)
    fake.offer(Release(title, "g", 1, "Indexer A", "Dune.1080p", "1080p", 1000, 1))
    fake.run_searches()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    yield fake
    _reset_previous_queue()


def test_a_lookup_that_leads_to_an_action_refuses_when_the_engine_just_failed(
    conn, engine, monkeypatch
):
    shown = build_downloads_response(conn, KEY)["hero"]["id"]

    def fail(*_a, **_k):
        raise EngineError("down")

    monkeypatch.setattr(engine, "queue", fail)

    with pytest.raises(HTTPException) as caught:
        _lookup_dl_item(conn, KEY, shown)

    assert caught.value.status_code == 503
