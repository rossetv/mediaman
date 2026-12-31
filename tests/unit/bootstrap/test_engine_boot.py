"""Starting the engine with the app: on its own thread, its facade on app.state once it runs,
and nothing at all while the keys cannot be opened."""

from __future__ import annotations

import sys
import threading
import types
from types import SimpleNamespace

import pytest

from mediaman.bootstrap import engine as boot
from mediaman.domain.engine.library import places
from mediaman.domain.engine.live import runtime
from mediaman.platform import db as database

WAIT = 5.0


class _Runtime:
    made: list[_Runtime] = []
    #: Run once, as the start's thread asks whether a stop has come; the start waits for *go*.
    when_asked: object = None
    go = threading.Event()

    def __init__(self, secret_key, data_dir):
        self.sources = object()
        self.stops: list[float] = []
        self._stopping = False
        self.failed = False
        _Runtime.made.append(self)

    @property
    def stopping(self):
        answer = self._stopping
        hook, _Runtime.when_asked = _Runtime.when_asked, None
        if callable(hook):
            hook()
        return answer

    def start(self):
        assert _Runtime.go.wait(WAIT)
        return SimpleNamespace()

    def stop(self, timeout):
        self._stopping = True
        self.stops.append(timeout)
        return True


class _Engine:
    def __init__(self, parts, **given):
        self.parts = parts
        self.given = given


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    _Runtime.made = []
    _Runtime.when_asked = None
    _Runtime.go.set()
    monkeypatch.setattr(runtime, "Runtime", _Runtime)
    facade = types.ModuleType("mediaman.domain.engine.live.engine")
    facade.LiveEngine = _Engine  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mediaman.domain.engine.live.engine", facade)
    return SimpleNamespace(state=SimpleNamespace(canary_ok=True))


def _config():
    return SimpleNamespace(secret_key="k" * 64, data_dir="/tmp/example-data")


def _wait_for_start():
    for thread in threading.enumerate():
        if thread.name == "engine-start":
            thread.join(WAIT)


@pytest.mark.parametrize("fails", [False, True])
def test_a_start_finds_the_disks_once_and_goes_on_where_that_fails(app, monkeypatch, fails):
    calls = []

    def ensure(conn):
        calls.append(conn)
        if fails:
            raise OSError("no answer")

    monkeypatch.setattr(places, "ensure_disks", ensure)
    monkeypatch.setattr(database, "get_db", object)

    stop = boot.start_engine(app, _config())
    _wait_for_start()

    assert len(calls) == 1
    assert isinstance(app.state.engine, _Engine)
    stop()


def test_the_facade_is_set_once_the_engine_runs_and_cleared_by_the_stop(app):
    stop = boot.start_engine(app, _config())
    _wait_for_start()

    assert isinstance(app.state.engine, _Engine)
    # The facade reads metadata through the run's own clients, not a second set.
    assert app.state.engine.given == {"sources": _Runtime.made[0].sources, "secret_key": "k" * 64}
    stop()
    assert app.state.engine is None
    assert _Runtime.made[0].stops == [boot.STOP_SECONDS]


def test_with_keys_that_cannot_be_opened_nothing_is_built(app):
    app.state.canary_ok = False

    boot.start_engine(app, _config())()

    assert _Runtime.made == [] and app.state.engine is None


def test_a_facade_that_fails_to_build_stops_the_engine_it_would_have_served_and_starts_another(
    app, monkeypatch
):
    monkeypatch.setattr(boot, "RETRY_SECONDS", 0.01)

    def broken_once(parts, **given):
        if len(_Runtime.made) == 1:
            raise RuntimeError("no facade")
        return _Engine(parts, **given)

    facade = sys.modules["mediaman.domain.engine.live.engine"]
    monkeypatch.setattr(facade, "LiveEngine", broken_once)

    boot.start_engine(app, _config())
    _wait_for_start()

    assert [run.stops for run in _Runtime.made] == [[boot.STOP_SECONDS], []]
    assert app.state.engine.given["sources"] is _Runtime.made[1].sources


def test_an_engine_that_cannot_be_built_leaves_the_app_starting_without_it(app, monkeypatch):
    def broken(secret_key, data_dir):
        raise RuntimeError("no engine")

    monkeypatch.setattr(runtime, "Runtime", broken)
    before = set(threading.enumerate())

    boot.start_engine(app, _config())()

    assert app.state.engine is None
    assert set(threading.enumerate()) <= before


def test_a_stop_that_comes_as_the_facade_is_published_leaves_no_facade_on_a_stopped_engine(app):
    stoppers: list[threading.Thread] = []
    stop_it: list = []

    def stop_as_it_is_asked() -> None:
        stopper = threading.Thread(target=stop_it[0])
        stopper.start()
        stopper.join(0.3)  # a stop that must wait for the publishing is still waiting
        stoppers.append(stopper)

    _Runtime.go.clear()
    _Runtime.when_asked = stop_as_it_is_asked
    stop_it.append(boot.start_engine(app, _config()))
    _Runtime.go.set()
    _wait_for_start()
    for stopper in stoppers:
        stopper.join(WAIT)

    assert _Runtime.made[0].stopping is True
    assert app.state.engine is None


def test_a_stop_that_has_withdrawn_the_facade_but_not_yet_stopped_the_engine_is_not_undone(
    app, monkeypatch
):
    stop_it: list = []

    class StoppedWhileBuilt(_Engine):
        def __init__(self, parts, **given):
            super().__init__(parts, **given)
            # The stop has withdrawn the facade; the runtime has not yet marked itself stopping.
            monkeypatch.setattr(_Runtime, "stop", lambda self, timeout: True)
            stop_it[0]()

    monkeypatch.setattr(
        sys.modules["mediaman.domain.engine.live.engine"], "LiveEngine", StoppedWhileBuilt
    )
    _Runtime.go.clear()
    stop_it.append(boot.start_engine(app, _config()))
    _Runtime.go.set()
    _wait_for_start()

    assert app.state.engine is None


def test_a_start_that_fails_is_tried_again_until_the_engine_runs(app, monkeypatch):
    monkeypatch.setattr(boot, "RETRY_SECONDS", 0.01)
    starts = _Runtime.start

    def fails_twice(self):
        if len(_Runtime.made) < 3:
            self.failed = True
            return None
        return starts(self)

    monkeypatch.setattr(_Runtime, "start", fails_twice)

    stop = boot.start_engine(app, _config())
    _wait_for_start()

    assert len(_Runtime.made) == 3 and isinstance(app.state.engine, _Engine)
    stop()
    assert _Runtime.made[2].stops == [boot.STOP_SECONDS]


def test_a_stop_ends_the_wait_for_the_next_try(app, monkeypatch):
    def fails(self):
        self.failed = True

    monkeypatch.setattr(_Runtime, "start", fails)

    boot.start_engine(app, _config())()
    _wait_for_start()

    assert not any(t.name == "engine-start" for t in threading.enumerate())
    assert len(_Runtime.made) == 1
