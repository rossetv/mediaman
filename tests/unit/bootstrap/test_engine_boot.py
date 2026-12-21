"""Starting the engine with the app: on its own thread, its facade on app.state once it runs,
and nothing at all while the keys cannot be opened."""

from __future__ import annotations

import sys
import threading
import types
from types import SimpleNamespace

import pytest

from mediaman.bootstrap import engine as boot
from mediaman.domain.engine.live import runtime

WAIT = 5.0


class _Runtime:
    made: list[_Runtime] = []

    def __init__(self, secret_key, data_dir):
        self.sources = object()
        self.stops: list[float] = []
        self.stopping = False
        _Runtime.made.append(self)

    def start(self):
        return SimpleNamespace(mode="shadow")

    def stop(self, timeout):
        self.stopping = True
        self.stops.append(timeout)
        return True


class _Engine:
    def __init__(self, parts, **given):
        self.parts = parts
        self.given = given


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    _Runtime.made = []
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


def test_the_facade_is_set_once_the_engine_runs_and_cleared_by_the_stop(app):
    stop = boot.start_engine(app, _config())
    _wait_for_start()

    assert isinstance(app.state.engine, _Engine) and app.state.engine.parts.mode == "shadow"
    # The facade reads metadata through the run's own clients, not a second set.
    assert app.state.engine.given == {"sources": _Runtime.made[0].sources, "secret_key": "k" * 64}
    stop()
    assert app.state.engine is None
    assert _Runtime.made[0].stops == [boot.STOP_SECONDS]


def test_with_keys_that_cannot_be_opened_nothing_is_built(app):
    app.state.canary_ok = False

    boot.start_engine(app, _config())()

    assert _Runtime.made == [] and app.state.engine is None


def test_a_facade_that_fails_to_build_stops_the_engine_it_would_have_served(app, monkeypatch):
    def broken(parts, **given):
        raise RuntimeError("no facade")

    monkeypatch.setattr(sys.modules["mediaman.domain.engine.live.engine"], "LiveEngine", broken)

    boot.start_engine(app, _config())
    _wait_for_start()

    assert app.state.engine is None
    assert _Runtime.made[0].stops == [boot.STOP_SECONDS]


def test_an_engine_that_cannot_be_built_leaves_the_app_starting_without_it(app, monkeypatch):
    def broken(secret_key, data_dir):
        raise RuntimeError("no engine")

    monkeypatch.setattr(runtime, "Runtime", broken)
    before = set(threading.enumerate())

    boot.start_engine(app, _config())()

    assert app.state.engine is None
    assert set(threading.enumerate()) <= before
