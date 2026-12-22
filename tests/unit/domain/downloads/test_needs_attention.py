"""A download that came in but cannot be imported without a person: what the strip makes of it,
and what a viewer is told."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.downloads.queue import build_downloads_response
from mediaman.domain.downloads.strip import Answer, Strip, collect, payload
from mediaman.domain.engine import current
from mediaman.domain.engine.api import Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.platform.db import init_db

_NOW = datetime(2026, 5, 4, 12, 0, tzinfo=UTC)


class TestStrip:
    @pytest.fixture
    def held(self, monkeypatch, db_path):
        """The queue's answer with one download held for a person."""
        engine = FakeEngine(now=_NOW - timedelta(hours=1))
        key = TitleKey("movie", 4242)
        engine.know_movie(4242, "Ember Coast", year=2024)
        engine.add_title(key)
        engine.offer(Release(key, "g", 1, "Indexer A", "Ember.Coast.1080p", "1080p", 1000, 1))
        engine.run_searches()
        engine.hold(engine.queue()[0].ref, "Not an upgrade")
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        monkeypatch.setattr(current, "_published", [engine])
        return build_downloads_response(init_db(str(db_path)))

    def _shown(self, data, *, admin: bool) -> dict[str, object]:
        strip = Strip(tuple(collect(data, (), _NOW)))
        (shown,) = payload(Answer(strip, 0.0), admin=admin)["items"]
        return shown

    def test_an_admin_is_told_what_is_wrong(self, held):
        shown = self._shown(held, admin=True)
        assert shown["state"] == "needs_attention"
        assert shown["percent"] == 0
        assert shown["attention"] == "Not an upgrade"

    def test_a_viewer_is_told_only_that_it_needs_attention(self, held):
        shown = self._shown(held, admin=False)
        assert shown["state"] == "needs_attention"
        assert (shown["attention"], shown["attention_hint"]) == ("", "")
