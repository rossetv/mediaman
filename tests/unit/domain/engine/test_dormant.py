"""With the gate unset the engine does nothing: no thread, no network, no job, no route."""

import importlib
import pkgutil
import socket
import threading

import pytest

import mediaman.domain.engine as engine_pkg


@pytest.fixture(autouse=True)
def _gate_unset(monkeypatch):
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)


def test_importing_every_engine_module_starts_no_thread_and_no_connection(monkeypatch):
    def _no_network(*_a, **_k):
        raise AssertionError("the engine touched the network on import")

    monkeypatch.setattr(socket, "create_connection", _no_network)
    monkeypatch.setattr(socket.socket, "connect", _no_network)
    before = set(threading.enumerate())
    for info in pkgutil.walk_packages(engine_pkg.__path__, "mediaman.domain.engine."):
        importlib.import_module(info.name)
    assert set(threading.enumerate()) <= before


def test_the_app_registers_no_engine_route():
    from mediaman.main import create_app

    paths = [getattr(r, "path", "") for r in create_app().routes]
    assert not [p for p in paths if p.startswith(("/api/engine", "/engine"))]


def test_the_scheduler_registers_no_engine_job():
    from mediaman.domain.library.scanner import scheduler as sched

    started = sched.start_scheduler(scan_fn=lambda: None, secret_key="x" * 64)
    try:
        ids = [job.id for job in started.get_jobs()]
    finally:
        sched.stop_scheduler()
    assert ids
    assert not [i for i in ids if i.startswith("engine")]
