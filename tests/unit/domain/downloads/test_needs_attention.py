"""A download that came in but cannot be imported without a person: how its reason reads, what
the strip makes of it, and what a viewer is told."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.downloads.format import attention_reason
from mediaman.domain.downloads.queue import build_downloads_response
from mediaman.domain.downloads.strip import Answer, Strip, collect, payload
from mediaman.domain.engine import current
from mediaman.domain.engine.api import Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine

_NOW = datetime(2026, 5, 4, 12, 0, tzinfo=UTC)
_WHY = "No files found are eligible for import in /downloads/Alone.S12"
# As it is shown: with no path on the server in it.
_SHOWN = "No files found are eligible for import"


def _record(**over: object) -> dict[str, object]:
    """A queue record of a download that cannot be imported."""
    return {
        "title": "Alone.S12.1080p.WEB-DL",
        "statusMessages": [{"title": "Alone.S12.1080p.WEB-DL", "messages": [_WHY]}],
        "errorMessage": "Unpack: SUCCESS, Move: SUCCESS",
    } | over


class TestReason:
    def test_the_first_status_message_is_the_reason(self):
        assert attention_reason(_record()) == _SHOWN

    def test_the_error_message_stands_in_only_where_there_is_no_status_message(self):
        assert attention_reason(_record(statusMessages=[])) == ("Unpack: SUCCESS, Move: SUCCESS")

    def test_a_status_message_title_that_is_the_release_name_is_no_reason(self):
        record = _record(statusMessages=[{"title": "Alone.S12.1080p.WEB-DL"}])
        assert attention_reason({**record, "errorMessage": ""}) == ""

    def test_a_long_reason_is_cut_to_one_short_line(self):
        long = "word " * 200
        reason = attention_reason(_record(statusMessages=[{"messages": [long]}]))
        assert len(reason) <= 160
        assert reason.endswith("…")
        assert "  " not in reason


class TestStrip:
    @pytest.fixture
    def held(self, monkeypatch):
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
        return build_downloads_response(None, "k")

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
