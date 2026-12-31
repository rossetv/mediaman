"""With the engine off it does nothing: no thread, no network, no job, no route."""

import importlib
import os
import pkgutil
import socket
import subprocess
import sys
import threading

import pytest

import mediaman.domain.engine as engine_pkg

_ENGINE = "mediaman.domain.engine"
_GATE = _ENGINE + ".gate"
#: What code outside the engine may import at module level: the gate, the accessor of the
#: running engine, and the facade's values, errors and protocol.
_ALLOWED = {_GATE, _ENGINE + ".api", _ENGINE + ".current"}


@pytest.fixture(autouse=True)
def _engine_switched_off(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")


@pytest.fixture(autouse=True)
def _own_engine_modules():
    """Start with no engine submodule loaded, so earlier tests cannot hide or fake an import."""
    held = {
        name: sys.modules.pop(name)
        for name in list(sys.modules)
        if name.startswith(_ENGINE + ".") and name != _GATE
    }
    yield
    for name in [n for n in sys.modules if n.startswith(_ENGINE + ".") and n != _GATE]:
        del sys.modules[name]
    sys.modules.update(held)
    # A package keeps each submodule it loaded as an attribute; point those back at the held ones.
    for name, module in held.items():
        parent, _, leaf = name.rpartition(".")
        if parent in sys.modules:
            setattr(sys.modules[parent], leaf, module)


def test_importing_every_engine_module_starts_no_thread_and_no_connection(monkeypatch):
    def _no_network(*_a, **_k):
        raise AssertionError("the engine touched the network on import")

    monkeypatch.setattr(socket, "create_connection", _no_network)
    monkeypatch.setattr(socket.socket, "connect", _no_network)
    before = set(threading.enumerate())
    for info in pkgutil.walk_packages(engine_pkg.__path__, "mediaman.domain.engine."):
        importlib.import_module(info.name)
    assert set(threading.enumerate()) <= before


def _engine_extras():
    return sorted(
        name for name in sys.modules if name.startswith(_ENGINE + ".") and name not in _ALLOWED
    )


def _functions_under_engine(functions):
    found = []
    for fn in functions:
        while hasattr(fn, "func"):  # functools.partial
            fn = fn.func
        if getattr(fn, "__module__", "").startswith(_ENGINE):
            found.append(fn)
    return found


def test_a_started_app_with_the_engine_off_loads_and_wires_no_engine_code(db_path):
    # A fresh interpreter: in this one, earlier tests have loaded the modules that import the
    # engine, so what they pull in while the app starts would not show.
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            f"from {__name__} import _start_an_app; _start_an_app({str(db_path)!r})",
        ],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert child.returncode == 0, child.stderr


def _start_an_app(db_path):
    from mediaman.bootstrap.scan_jobs import (
        _run_disks_job,
        bootstrap_scheduling,
        shutdown_scheduling,
    )
    from mediaman.domain.library.scanner import scheduler as sched
    from mediaman.main import create_app
    from mediaman.platform.db import init_db

    class _State:
        pass

    class _App:
        state = _State()

    class _Config:
        secret_key = "0123456789abcdef" * 4

    stub = _App()
    stub.state.db = init_db(db_path)
    stub.state.canary_ok = True

    app = create_app()
    try:
        assert bootstrap_scheduling(stub, _Config()) is True
        jobs = sched._scheduler.get_jobs()
        _run_disks_job(_Config.secret_key)
    finally:
        shutdown_scheduling()

    assert jobs
    assert _engine_extras() == [], _engine_extras()
    endpoints = [getattr(route, "endpoint", None) for route in app.routes]
    wired = _functions_under_engine(e for e in endpoints if e is not None)
    wired += _functions_under_engine(job.func for job in jobs)
    assert wired == [], wired


def test_starting_the_app_s_engine_while_it_is_off_loads_and_starts_nothing():
    from types import SimpleNamespace

    from mediaman.bootstrap.engine import start_engine

    app = SimpleNamespace(state=SimpleNamespace(canary_ok=True))
    before = set(threading.enumerate())

    stop = start_engine(app, SimpleNamespace(secret_key="0123456789abcdef" * 4, data_dir="/data"))
    stop()

    assert app.state.engine is None
    assert set(threading.enumerate()) <= before
    assert _engine_extras() == []
