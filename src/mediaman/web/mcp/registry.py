"""The tools Claude can call, with each one's role, hints and web twin.

A tool module decorates a function with ``@tool(...)``; the function reads the user from
``current_caller()`` and returns ``ok(summary, data)``. ``twin`` names the web route that does
the same thing, which a test holds the tool's role to.
"""

from __future__ import annotations

import functools
import inspect
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent, ToolAnnotations

from mediaman.web.mcp import outside_text
from mediaman.web.mcp.caller import current_caller
from mediaman.web.mcp.threads import run_blocking

Role = Literal["any", "admin"]

NOT_ALLOWED = "not allowed for your account"
DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100


@dataclass(frozen=True)
class ToolSpec:
    name: str
    handler: Callable[..., Any]
    role: Role
    twin: str
    description: str
    annotations: ToolAnnotations


#: Every registered tool, by name.
TOOLS: dict[str, ToolSpec] = {}


def ok(summary: str, data: dict[str, Any]) -> CallToolResult:
    """A result: structured *data*, and as text the one-line *summary* then the data as compact
    JSON, for a client that hands the model only the text. Both are cleaned first, as
    ``outside_text`` says."""
    summary, data = outside_text.sentence(summary), outside_text.answer(data)
    text = f"{summary}\n{json.dumps(data, separators=(',', ':'), default=str)}"
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=data)


def plural(count: int, one: str, many: str | None = None) -> str:
    """*count* with its noun in the right number: ``1 entry``, ``2 entries``."""
    return f"{count} {one if count == 1 else many or one + 's'}"


def refusal(text: str = NOT_ALLOWED, *, names: bool = False) -> CallToolResult:
    """A tool error the model can read; never an HTTP refusal. *names* says that it quotes a
    name from outside."""
    text = outside_text.sentence(text)
    if names:
        text += f"\n{outside_text.NOTICE}"
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


def page_of[T](
    items: Sequence[T], page: int = 1, per_page: int = DEFAULT_PAGE_SIZE
) -> tuple[list[T], int | None]:
    """One page of *items* and the number of the next page, or None on the last."""
    per_page = max(1, min(per_page, MAX_PAGE_SIZE))
    page = max(1, page)
    start = (page - 1) * per_page
    chunk = list(items[start : start + per_page])
    return chunk, (page + 1 if start + per_page < len(items) else None)


def _guarded(fn: Callable[..., Any], role: Role) -> Callable[..., Any]:
    """*fn* as the server calls it: refused unless the caller's role allows it."""

    @functools.wraps(fn)
    async def handler(*args: Any, **kwargs: Any) -> CallToolResult:
        if role == "admin" and current_caller().role != "admin":
            return refusal()
        if inspect.iscoroutinefunction(fn):
            result = await fn(*args, **kwargs)
        else:
            result = await run_blocking(functools.partial(fn, *args, **kwargs))
        if not isinstance(result, CallToolResult):
            raise ToolError("the tool gave no result")
        return result

    handler.__annotations__ = {**fn.__annotations__, "return": CallToolResult}
    return handler


def tool(
    *,
    role: Role,
    twin: str,
    destructive: bool = False,
    read_only: bool = False,
    name: str | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Register a function as a tool. ``twin`` is ``"<METHOD> <web path template>"``."""
    method, _, path = twin.partition(" ")
    if not method.isupper() or not path.startswith("/"):
        raise ValueError(f"twin must read 'METHOD /path', not {twin!r}")
    if destructive and read_only:
        raise ValueError("a tool cannot be both destructive and read-only")

    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        tool_name = name or fn.__name__
        if tool_name in TOOLS:
            raise ValueError(f"tool {tool_name!r} is registered twice")
        # An unset destructive hint reads as true, so a write that is not one says so.
        annotations = (
            ToolAnnotations(read_only_hint=True)
            if read_only
            else ToolAnnotations(read_only_hint=False, destructive_hint=destructive)
        )
        TOOLS[tool_name] = ToolSpec(
            name=tool_name,
            handler=_guarded(fn, role),
            role=role,
            twin=twin,
            description=inspect.cleandoc(fn.__doc__ or ""),
            annotations=annotations,
        )
        return fn

    return decorate
