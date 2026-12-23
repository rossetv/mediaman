"""A stalled event loop is named in the log while it stalls."""

from __future__ import annotations

import asyncio
import logging
import threading
import time

from mediaman.bootstrap import stall_watch


def _held_for_a_while() -> None:
    time.sleep(0.6)


def _run(work, caplog) -> str:
    stop = threading.Event()

    async def main() -> None:
        args = (asyncio.get_running_loop(), threading.get_ident(), stop, 0.05, 0.2)
        watch = threading.Thread(target=stall_watch._watch, args=args)
        watch.start()
        try:
            await work()
        finally:
            stop.set()
            await asyncio.to_thread(watch.join, 5)

    with caplog.at_level(logging.WARNING):
        asyncio.run(main())
    return caplog.text


def test_a_call_that_holds_the_loop_is_named_in_the_log(caplog):
    async def work() -> None:
        await asyncio.sleep(0.1)
        _held_for_a_while()

    said = _run(work, caplog)

    assert said.count("the event loop is over") == 1
    assert "_held_for_a_while" in said


def test_a_loop_that_keeps_turning_is_not_reported(caplog):
    async def work() -> None:
        await asyncio.sleep(0.5)

    assert "stall" not in _run(work, caplog)
