"""What the Watch page remembers of an unreachable Plex, and when it asks again."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests
from starlette.requests import Request

from mediaman.domain.library.metadata.plex_watch import PlexItem, PlexUnavailable
from mediaman.platform.http import SafeHTTPError
from mediaman.web.routes.watch import pages


class HangingPlex:
    """Every read takes *delay* seconds, then fails as *failure* says."""

    def __init__(self, failure: Exception | None, delay: float = 0.0) -> None:
        self.failure = failure
        self.delay = delay
        self.calls = 0

    def get_item(self, key: str) -> PlexItem:
        self.calls += 1
        time.sleep(self.delay)
        try:
            raise self.failure  # type: ignore[misc]
        except Exception:
            raise PlexUnavailable("Plex could not be reached") from None


def _status_error() -> Exception:
    return SafeHTTPError(500, "", "http://plex.invalid/library/metadata/1")


@pytest.fixture(autouse=True)
def _memory(monkeypatch):
    monkeypatch.setattr(pages, "_reachable_until", [0.0])
    monkeypatch.setattr(pages, "_EPISODE_READS", ThreadPoolExecutor(max_workers=1))


def _load(monkeypatch, plex, *, fresh: bool = False) -> pages._OptionalPlex:
    monkeypatch.setattr(pages, "open_plex", lambda *_a: plex)
    return pages._OptionalPlex(None, None, None, fresh=fresh)  # type: ignore[arg-type]


def test_reads_queued_behind_a_hung_plex_do_not_call_it_again(monkeypatch):
    plex = HangingPlex(requests.ConnectTimeout(), delay=0.2)
    first = _load(monkeypatch, plex)
    second = _load(monkeypatch, plex)

    first.read_items(["1", "2"])
    second.read_items(["3"])
    started = time.monotonic()
    answers = [first.item("1"), first.item("2"), second.item("3")]

    assert answers == [None, None, None]
    assert plex.calls == 1
    assert time.monotonic() - started < 0.4
    assert first.error == second.error == "unreachable"


def test_an_error_status_on_one_item_is_not_remembered_against_plex(monkeypatch):
    plex = HangingPlex(_status_error())
    _load(monkeypatch, plex).call(pages._get_item, "1")

    assert pages._reachable_until[0] == 0.0
    assert _load(monkeypatch, plex).call(pages._get_item, "2") is None
    assert plex.calls == 2


def test_a_failed_connection_is_remembered(monkeypatch):
    plex = HangingPlex(requests.ConnectionError())
    _load(monkeypatch, plex).call(pages._get_item, "1")

    assert _load(monkeypatch, plex).call(pages._get_item, "2") is None
    assert plex.calls == 1


def test_trying_again_asks_plex_though_it_was_remembered_down(monkeypatch):
    plex = HangingPlex(requests.ConnectionError())
    _load(monkeypatch, plex).call(pages._get_item, "1")

    _load(monkeypatch, plex, fresh=True).call(pages._get_item, "2")

    assert plex.calls == 2


def test_a_read_refused_by_the_memory_does_not_renew_it(monkeypatch):
    plex = HangingPlex(requests.ConnectionError())
    waiting = _load(monkeypatch, plex)
    pages._reachable_until[0] = -(time.monotonic() + 60)
    waiting._reads["1"] = pages._EPISODE_READS.submit(pages._read_item, plex, "1")
    waiting._reads["1"].exception()
    pages._reachable_until[0] = -(time.monotonic() - 1)

    waiting._plex = plex  # type: ignore[assignment]
    assert waiting.item("1") is None

    assert -pages._reachable_until[0] < time.monotonic()
    assert plex.calls == 0


@pytest.mark.parametrize(
    ("cache_control", "reloading"),
    [("max-age=0", True), ("no-cache", True), ("", False), ("max-age=60", False)],
)
def test_a_reload_is_told_by_its_cache_control(cache_control, reloading):
    headers = [(b"cache-control", cache_control.encode())] if cache_control else []
    request = Request({"type": "http", "headers": headers})

    assert pages._reloading(request) is reloading
