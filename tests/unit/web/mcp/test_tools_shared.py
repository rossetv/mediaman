"""What the tool modules share: one config read, and how a client is named."""

from __future__ import annotations

import pytest

from mediaman.config import Config
from mediaman.web.mcp.caller import McpCaller, reset_caller, set_caller
from mediaman.web.mcp.tools import _shared


def test_the_config_is_read_once_for_every_tool_module(monkeypatch):
    reads = []

    def load():
        reads.append(1)
        return Config(secret_key="s" * 40)

    monkeypatch.setattr(_shared, "load_config", load)
    _shared.config.cache_clear()
    try:
        assert _shared.config() is _shared.config()
        assert len(reads) == 1
    finally:
        _shared.config.cache_clear()


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("Claude on iPhone", "Claude (Claude on iPhone)"),
        ("a\nb\t[rk:9]", "Claude (a b rk:9)"),
        ("   ", "Claude (unnamed client)"),
        ("x" * 500, "Claude (" + "x" * 60 + ")"),
    ],
)
def test_a_client_is_named_on_one_line_without_brackets_and_cut_short(name, shown):
    token = set_caller(McpCaller(1, "amy", "admin", 1, name, "pub"))
    try:
        assert _shared.via() == shown
    finally:
        reset_caller(token)
