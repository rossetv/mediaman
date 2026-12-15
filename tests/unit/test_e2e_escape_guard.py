"""What the browser tests' stand-in server writes when something tries to leave the machine
(tests/e2e/server.py): enough to name the caller without running the test again."""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path

import pytest
from playwright.sync_api import Error as PlaywrightError

from tests.e2e import server as stand_in
from tests.e2e.watch import capture


def _serve_one(app, path: str) -> None:
    sent: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": path, "headers": []}
    asyncio.run(app(scope, receive, send))


def test_a_lookup_that_escapes_names_the_request_the_test_and_the_code_behind_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for owner, name in (
        (socket, "getaddrinfo"),
        (socket.socket, "connect"),
        (socket.socket, "connect_ex"),
    ):
        # Put back as they were once the test ends: the guard replaces them for the process.
        monkeypatch.setattr(owner, name, getattr(owner, name))
    log = tmp_path / "escaped.log"
    log.touch()
    (tmp_path / "test").write_text("tests/e2e/watch/test_x.py::test_y")
    stand_in._guard_sockets(log)

    def ask_the_provider() -> None:
        with pytest.raises(socket.gaierror):
            socket.getaddrinfo("api.example.com", 443)

    async def app(scope, receive, send) -> None:
        ask_the_provider()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    _serve_one(stand_in.ServingMarker(app), "/api/settings/test/anthropic")

    [line] = log.read_text().splitlines()
    assert line.startswith("lookup api.example.com")
    assert "POST /api/settings/test/anthropic" in line
    assert "tests/e2e/watch/test_x.py::test_y" in line
    assert "ask_the_provider" in line


def test_a_lookup_with_no_request_in_flight_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for owner, name in (
        (socket, "getaddrinfo"),
        (socket.socket, "connect"),
        (socket.socket, "connect_ex"),
    ):
        monkeypatch.setattr(owner, name, getattr(owner, name))
    log = tmp_path / "escaped.log"
    log.touch()
    stand_in._guard_sockets(log)

    with pytest.raises(socket.gaierror):
        socket.getaddrinfo("api.example.com", 443)

    [line] = log.read_text().splitlines()
    assert "no request" in line


class _ClosedContext:
    """A context the browser has already closed: every call on it raises, as Playwright's do."""

    def __init__(self) -> None:
        self.closed = False

    def set_offline(self, offline: bool) -> None:
        raise PlaywrightError("Target page, context or browser has been closed")

    def unroute_all(self, behavior: str) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _Page:
    def __init__(self, context: _ClosedContext) -> None:
        self.context = context

    def unroute_all(self, behavior: str) -> None:
        pass


def test_closing_the_capture_of_a_context_already_closed_still_closes_it() -> None:
    context = _ClosedContext()

    capture.close(_Page(context))

    assert context.closed
