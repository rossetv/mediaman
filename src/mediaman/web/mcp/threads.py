"""The threads that serve ``/mcp``, so that no page or TV ever waits for an assistant's call."""

from __future__ import annotations

from collections.abc import Callable

import anyio
import anyio.to_thread

_THREADS = anyio.CapacityLimiter(4)
_SIGN_IN_THREADS = anyio.CapacityLimiter(2)


async def run_blocking[T](func: Callable[..., T], *args: object) -> T:
    """Run *func* on one of them, waiting for one to be free."""
    return await anyio.to_thread.run_sync(func, *args, limiter=_THREADS)


async def run_sign_in[T](func: Callable[..., T], *args: object) -> T:
    """Run a caller's check apart from the tools, so that slow ones hold up nobody's sign-in."""
    return await anyio.to_thread.run_sync(func, *args, limiter=_SIGN_IN_THREADS)
