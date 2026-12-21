from __future__ import annotations

import asyncio

import pytest

from mediaman.web.mcp.caller import McpCaller, current_caller, reset_caller, set_caller


def _caller(name: str) -> McpCaller:
    return McpCaller(user_id=1, username=name, role="viewer", connection_id=1, client_name="Claude")


def test_a_call_with_no_caller_set_fails_closed():
    with pytest.raises(RuntimeError):
        current_caller()


def test_the_caller_is_gone_once_the_request_resets_it():
    marker = set_caller(_caller("alice"))
    reset_caller(marker)
    with pytest.raises(RuntimeError):
        current_caller()


def test_two_users_calling_at_once_each_see_only_themselves():
    seen: dict[str, str] = {}

    async def call(name: str, pause: float) -> None:
        marker = set_caller(_caller(name))
        try:
            await asyncio.sleep(pause)
            seen[name] = current_caller().username
        finally:
            reset_caller(marker)

    async def run() -> None:
        await asyncio.gather(call("alice", 0.02), call("bob", 0.01), call("carol", 0))

    asyncio.run(run())

    assert seen == {"alice": "alice", "bob": "bob", "carol": "carol"}
