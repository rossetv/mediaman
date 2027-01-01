"""Ports of this machine for the servers that tests start as processes of their own."""

from __future__ import annotations

import itertools
import os
import socket

# Below the ports a system gives out by itself (from 32768 on Linux, from 49152 on macOS), so that
# nothing is given this one before the server has started on it, about a second later.
_FIRST = 20_000
_EACH = 256
_SHARES = 49
# Two runs at once, whose workers have the same names, mostly start at different ones.
_next = itertools.count(os.getpid())


def free_port() -> int:
    """A port nothing uses. Each of pytest's workers chooses from a share of its own: with one that
    two chose, a test's page is answered by the server of another test."""
    worker = int(os.environ.get("PYTEST_XDIST_WORKER", "gw0").removeprefix("gw"))
    share = _FIRST + worker % _SHARES * _EACH
    for _ in range(_EACH):
        port = share + next(_next) % _EACH
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise RuntimeError(f"no free port from {share} on")
