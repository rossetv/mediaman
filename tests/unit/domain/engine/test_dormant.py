"""With the engine off it does nothing: no thread, no network, no job, no route."""

import importlib
import json
import pkgutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import mediaman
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


# Start the app with its jobs, then print what of the engine it loaded or wired.
_START_THE_APP = """
import json, sys
from types import SimpleNamespace

from mediaman.bootstrap.scan_jobs import bootstrap_scheduling
from mediaman.domain.library.scanner import scheduler as sched
from mediaman.main import create_app
from mediaman.platform.db import init_db

stub = SimpleNamespace(state=SimpleNamespace(db=init_db(sys.argv[1]), canary_ok=True))
app = create_app()
assert bootstrap_scheduling(stub, SimpleNamespace(secret_key="0123456789abcdef" * 4)) is True
try:
    jobs = sched._scheduler.get_jobs()
finally:
    sched.stop_scheduler()

wired = [getattr(route, "endpoint", None) for route in app.routes] + [job.func for job in jobs]
under_engine = []
for fn in wired:
    while hasattr(fn, "func"):  # functools.partial
        fn = fn.func
    if getattr(fn, "__module__", "").startswith(sys.argv[2]):
        under_engine.append(repr(fn))
loaded = sorted(n for n in sys.modules if n.startswith(sys.argv[2] + ".") and n not in sys.argv[3:])
print(json.dumps({"jobs": len(jobs), "loaded": loaded, "wired": under_engine}))
"""


def test_a_started_app_with_the_engine_off_loads_and_wires_no_engine_code(db_path):
    # A fresh interpreter: here, a module an earlier test imported does not run its imports again.
    child = subprocess.run(
        [sys.executable, "-c", _START_THE_APP, str(db_path), _ENGINE, *_ALLOWED],
        cwd=Path(mediaman.__file__).parent.parent,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert child.returncode == 0, child.stderr
    started = json.loads(child.stdout.splitlines()[-1])

    assert started["jobs"]
    assert started["loaded"] == []
    assert started["wired"] == []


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
