"""The ports that tests start their servers on (tests/helpers/ports.py)."""

from __future__ import annotations

import socket

import pytest

from tests.helpers.ports import free_port


def test_no_two_workers_choose_the_same_port(monkeypatch: pytest.MonkeyPatch) -> None:
    chosen = []
    for worker in ("gw0", "gw1", "gw48"):
        monkeypatch.setenv("PYTEST_XDIST_WORKER", worker)
        chosen.append({free_port() for _ in range(300)})
    assert len(set().union(*chosen)) == sum(map(len, chosen))
    # Linux gives these out by itself.
    assert max(chosen[2]) < 32768


def test_a_port_in_use_is_not_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw47")
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", free_port()))
        assert taken.getsockname()[1] not in {free_port() for _ in range(300)}
