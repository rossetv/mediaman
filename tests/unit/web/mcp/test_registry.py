from __future__ import annotations

import asyncio

import pytest

from mediaman.web.mcp import registry
from mediaman.web.mcp.caller import McpCaller, reset_caller, set_caller


def _as(role: str):
    return set_caller(
        McpCaller(user_id=1, username="u", role=role, connection_id=1, client_name="Claude")
    )


def _run(coro):
    return asyncio.run(coro)


def test_an_admin_tool_refuses_a_viewer_with_a_tool_error_even_when_called_directly():
    ran = []

    @registry.tool(role="admin", twin="DELETE /x", destructive=True)
    async def wipe() -> registry.CallToolResult:
        ran.append(1)
        return registry.ok("done", {})

    marker = _as("viewer")
    try:
        result = _run(registry.TOOLS["wipe"].handler())
    finally:
        reset_caller(marker)

    assert result.is_error is True
    assert result.content[0].text == "not allowed for your account"
    assert ran == []


def test_an_admin_tool_runs_for_an_admin_and_a_sync_tool_runs_too():
    @registry.tool(role="admin", twin="GET /x", read_only=True)
    def count() -> registry.CallToolResult:
        return registry.ok("two", {"n": 2})

    marker = _as("admin")
    try:
        result = _run(registry.TOOLS["count"].handler())
    finally:
        reset_caller(marker)

    assert result.structured_content == {"n": 2}


def test_hints_follow_the_flags_and_a_plain_write_is_marked_not_destructive():
    @registry.tool(role="any", twin="GET /x", read_only=True)
    def look(): ...

    @registry.tool(role="any", twin="POST /x")
    def ask(): ...

    @registry.tool(role="admin", twin="DELETE /x", destructive=True)
    def wipe(): ...

    hints = {n: s.annotations for n, s in registry.TOOLS.items()}
    assert hints["look"].read_only_hint is True
    assert hints["ask"].destructive_hint is False
    assert hints["wipe"].destructive_hint is True


@pytest.mark.parametrize("twin", ["/x", "get /x", "GET x"])
def test_a_twin_must_name_a_method_and_a_path(twin):
    with pytest.raises(ValueError):
        registry.tool(role="any", twin=twin)


def test_two_tools_cannot_share_a_name():
    @registry.tool(role="any", twin="GET /x")
    def same(): ...

    with pytest.raises(ValueError):
        registry.tool(role="any", twin="GET /x", name="same")(lambda: None)


def test_paging_defaults_to_25_caps_at_100_and_names_the_next_page():
    items = list(range(130))
    first, nxt = registry.page_of(items)
    assert (len(first), nxt) == (25, 2)
    big, nxt = registry.page_of(items, 1, 500)
    assert (len(big), nxt) == (100, 2)
    last, nxt = registry.page_of(items, 2, 100)
    assert (len(last), nxt) == (30, None)


def test_a_result_carries_its_data_as_compact_json_in_the_text_too():
    result = registry.ok("Two found.", {"items": [{"code": "ab12"}], "next_page": None})

    summary, body = result.content[0].text.split("\n")
    assert summary == "Two found."
    assert body == '{"items":[{"code":"ab12"}],"next_page":null}'
    assert result.structured_content == {"items": [{"code": "ab12"}], "next_page": None}


def test_a_count_takes_its_noun_in_the_right_number():
    assert registry.plural(1, "entry", "entries") == "1 entry"
    assert registry.plural(0, "entry", "entries") == "0 entries"
    assert registry.plural(1, "title") == "1 title"
    assert registry.plural(2, "title") == "2 titles"
