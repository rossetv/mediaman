"""A Radarr slower than a page's limit: its state is built behind the pages and stays on them."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from mediaman.domain.acquisition._transport import answer_within
from mediaman.domain.acquisition.base import ArrClient
from mediaman.domain.acquisition.spec import RADARR_SPEC
from mediaman.domain.library import catalog as catalog
from mediaman.domain.library.catalog import _arr
from mediaman.platform.http import SafeHTTPError

PAGE_S = 0.3
# Longer than a page waits, as a big library is.
MOVIES_S = 0.6
QUEUED = ("queued", 0)


class _Hold:
    """Radarr's films held back until let go; a page that waited on them ends only as the hold
    runs out."""

    def __init__(self) -> None:
        self.let_go = threading.Event()
        self.let_go.set()
        self.ran_out = threading.Event()

    def wait(self) -> None:
        if not self.let_go.wait(10):
            self.ran_out.set()


_HOLD = _Hold()
# How long each page said it would wait for the view, None for as long as it takes.
_WAITS: list[float | None] = []


class _TimedFuture(Future):
    def result(self, timeout=None):
        if threading.current_thread() is threading.main_thread():
            _WAITS.append(timeout)
        return super().result(timeout)


class _SlowRadarr(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.startswith("/api/v3/movie"):
            _HOLD.wait()
            time.sleep(MOVIES_S)
            body: object = [{"tmdbId": 7, "hasFile": False, "monitored": True}]
        else:
            body = {"records": [], "totalRecords": 0}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args) -> None:
        pass


@pytest.fixture
def slow_radarr(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SlowRadarr)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(
        _arr.arr_build, "build_radarr_from_db", lambda *_: ArrClient(RADARR_SPEC, url, "k")
    )
    monkeypatch.setattr(_arr.arr_build, "build_sonarr_from_db", lambda *_: None)
    monkeypatch.setattr(_arr, "Future", _TimedFuture)
    yield
    _HOLD.let_go.set()
    _end_builds()
    server.shutdown()
    server.server_close()


def _end_builds():
    for thread in threading.enumerate():
        if thread.name == "watch-arr":
            thread.join(5)


def _page(now, seconds=PAGE_S):
    with answer_within(seconds):
        return catalog.arr_view(None, "k", clock=lambda: now[0])


def _held_pages(now, count):
    """*count* pages made while Radarr holds its films back; whether any waited on them, held or
    set to wait longer than its own limit."""
    _HOLD.ran_out.clear()
    _HOLD.let_go.clear()
    _WAITS.clear()
    try:
        views = [_page(now) for _ in range(count)]
        assert _WAITS, "no page waited for the view at all"
        longer = any(wait is None or wait > PAGE_S for wait in _WAITS)
        return views, _HOLD.ran_out.is_set() or longer
    finally:
        _HOLD.let_go.set()
        _end_builds()


def test_a_radarr_slower_than_a_page_keeps_its_state_on_every_page_after_the_first(slow_radarr):
    now = [1000.0]
    _views, waited = _held_pages(now, 1)
    assert not waited

    for _ in range(2):
        now[0] += _arr.TTL_S + 1
        views, waited = _held_pages(now, 3)
        assert not waited
        for view in views:
            assert view.state("movie", 7) == QUEUED
            assert view.answers_for("movie")


def test_a_longer_caller_joining_a_page_s_build_is_not_cut_short_by_it(slow_radarr):
    now = [1000.0]
    joined: list[object] = []
    owner = threading.Thread(target=lambda: _page(now), daemon=True)
    owner.start()
    time.sleep(0.05)
    joiner = threading.Thread(target=lambda: joined.append(_page(now, 5.0)), daemon=True)
    joiner.start()
    owner.join(5)
    joiner.join(5)

    assert joined[0].state("movie", 7) == QUEUED


def test_a_failed_build_does_not_replace_a_good_view_and_is_tried_again_soon(monkeypatch):
    up, asked = [True], [0]

    def get_movies():
        asked[0] += 1
        if not up[0]:
            raise SafeHTTPError(status_code=503, body_snippet="", url="http://radarr.invalid")
        return [{"tmdbId": 7, "hasFile": False, "monitored": True}]

    radarr = SimpleNamespace(get_movies=get_movies, get_queue=lambda: [])
    monkeypatch.setattr(_arr.arr_build, "build_radarr_from_db", lambda *_: radarr)
    monkeypatch.setattr(_arr.arr_build, "build_sonarr_from_db", lambda *_: None)
    now = [1000.0]

    def view():
        return catalog.arr_view(None, "k", clock=lambda: now[0])

    view()
    up[0] = False
    now[0] += _arr.TTL_S + 1
    for _ in range(2):
        assert view().state("movie", 7) == QUEUED
        _end_builds()
        assert catalog.held_arr_view().state("movie", 7) == QUEUED

    up[0] = True
    tried = asked[0]
    now[0] += _arr.RETRY_S + 1
    view()
    _end_builds()
    assert asked[0] == tried + 1
    assert catalog.held_arr_view().is_current()


class _Services:
    """A Radarr and a Sonarr that can be taken down or out of the settings."""

    def __init__(self, monkeypatch):
        self.radarr_up = True
        self.radarr_set_up = True
        self.shows: list[dict] = []
        down = SafeHTTPError(status_code=503, body_snippet="", url="http://radarr.invalid")

        def get_movies():
            if not self.radarr_up:
                raise down
            return [{"tmdbId": 7, "hasFile": False, "monitored": True}]

        radarr = SimpleNamespace(get_movies=get_movies, get_queue=lambda: [])
        sonarr = SimpleNamespace(get_series=lambda: list(self.shows), get_queue=lambda: [])
        monkeypatch.setattr(
            _arr.arr_build,
            "build_radarr_from_db",
            lambda *_: radarr if self.radarr_set_up else None,
        )
        monkeypatch.setattr(_arr.arr_build, "build_sonarr_from_db", lambda *_: sonarr)
        self.now = [1000.0]

    def view(self):
        view = catalog.arr_view(None, "k", clock=lambda: self.now[0])
        _end_builds()
        return view


def test_a_radarr_that_gives_no_answer_keeps_its_state_but_not_sonarr_s_old_state(monkeypatch):
    services = _Services(monkeypatch)
    services.view()
    services.radarr_up = False
    services.shows.append({"tmdbId": 55, "tvdbId": 550, "seasons": []})
    catalog.invalidate()

    for _ in range(3):
        services.view()
        services.now[0] += _arr.RETRY_S + 1

    held = catalog.held_arr_view()
    assert held.sonarr_tracked(55)
    assert held.state("movie", 7) == QUEUED


def test_a_radarr_taken_out_of_the_settings_leaves_no_state_and_is_not_asked_again_and_again(
    monkeypatch,
):
    services = _Services(monkeypatch)
    services.view()
    services.radarr_set_up = False
    catalog.invalidate()
    built = services.view()
    services.now[0] += _arr.RETRY_S + 1

    assert built.state("movie", 7) == (None, None)
    assert not built.answers_for("movie")
    assert services.view() is built


def test_a_radarr_down_for_long_has_its_state_dropped_and_said_to_be_unanswered(monkeypatch):
    services = _Services(monkeypatch)
    services.view()
    services.radarr_up = False

    while services.now[0] < 1000.0 + _arr.OLD_S + _arr.TTL_S:
        services.now[0] += _arr.RETRY_S + 1
        services.view()

    held = catalog.held_arr_view()
    assert held.state("movie", 7) == (None, None)
    assert not held.answers_for("movie")


def test_pages_during_a_long_radarr_outage_wait_no_longer_than_for_any_retry(monkeypatch):
    monkeypatch.setattr(_arr, "OLD_WAIT_S", 5.0)
    waited: list[float | None] = []

    class _Timed(Future):
        def result(self, timeout=None):
            waited.append(timeout)
            return super().result(timeout)

    monkeypatch.setattr(_arr, "Future", _Timed)
    services = _Services(monkeypatch)
    services.view()
    services.radarr_up = False

    while services.now[0] < 1000.0 + 2 * _arr.OLD_S:
        services.now[0] += _arr.RETRY_S + 1
        services.view()

    assert max(waited[1:]) == _arr.RETRY_WAIT_S


def test_a_build_that_breaks_after_reading_both_ends_the_wait_and_the_next_builds_again(
    monkeypatch,
):
    services = _Services(monkeypatch)
    ticks = [0]

    def clock():
        ticks[0] += 1
        if ticks[0] == 2:
            raise RuntimeError("the build breaks once both are read")
        return services.now[0]

    ended: list[BaseException] = []

    def first():
        try:
            catalog.arr_view(None, "k", clock=clock)
        except RuntimeError as exc:
            ended.append(exc)

    caller = threading.Thread(target=first, daemon=True)
    caller.start()
    caller.join(2)

    assert len(ended) == 1
    assert services.view().state("movie", 7) == QUEUED
