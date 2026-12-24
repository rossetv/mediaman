"""The lifespan stops the Watch stream reaper, then the engine, before it closes the database."""

from __future__ import annotations

import asyncio
import os
import signal
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from mediaman import app as app_factory
from mediaman.web.routes import tv


def test_the_engine_stops_after_the_stream_reaper_and_before_the_database_is_closed(monkeypatch):
    order: list[str] = []
    config = SimpleNamespace(port=8282, secret_key="k")
    monkeypatch.setattr(app_factory, "load_config", lambda: config)
    # The real bootstrap leaves an open connection on app.state.db; the setup guard reads it.
    monkeypatch.setattr(
        app_factory, "bootstrap_db", lambda app, cfg: setattr(app.state, "db", object())
    )
    monkeypatch.setattr(app_factory.setup_guard, "has_users", lambda conn: True)
    monkeypatch.setattr(app_factory, "bootstrap_crypto", lambda app, cfg: None)
    monkeypatch.setattr(app_factory, "bootstrap_scheduling", lambda app, cfg: False)
    monkeypatch.setattr(app_factory, "_run_startup_reconciliation", lambda app: None)
    monkeypatch.setattr(
        app_factory, "_start_watch_streams", lambda key: lambda: order.append("reaper stopped")
    )
    monkeypatch.setattr(app_factory, "_shutdown", lambda app, started: order.append("db closed"))
    monkeypatch.setattr(
        app_factory,
        "start_engine",
        lambda app, cfg: order.append("engine started") or (lambda: order.append("engine stopped")),
    )

    async def run() -> None:
        async with app_factory.lifespan(FastAPI()):
            order.append("serving")

    asyncio.run(run())

    assert order == ["engine started", "serving", "reaper stopped", "engine stopped", "db closed"]


def test_startup_caps_the_threads_sync_routes_may_use_at_once(monkeypatch):
    import anyio.to_thread

    config = SimpleNamespace(port=8282, secret_key="k")
    monkeypatch.setattr(app_factory, "load_config", lambda: config)
    monkeypatch.setattr(
        app_factory, "bootstrap_db", lambda app, cfg: setattr(app.state, "db", object())
    )
    monkeypatch.setattr(app_factory.setup_guard, "has_users", lambda conn: True)
    monkeypatch.setattr(app_factory, "bootstrap_crypto", lambda app, cfg: None)
    monkeypatch.setattr(app_factory, "bootstrap_scheduling", lambda app, cfg: False)
    monkeypatch.setattr(app_factory, "_run_startup_reconciliation", lambda app: None)
    monkeypatch.setattr(app_factory, "_start_watch_streams", lambda key: lambda: None)
    monkeypatch.setattr(app_factory, "_shutdown", lambda app, started: None)
    seen: list[float] = []

    async def run() -> None:
        async with app_factory.lifespan(FastAPI()):
            seen.append(anyio.to_thread.current_default_thread_limiter().total_tokens)

    asyncio.run(run())

    assert seen == [40]


def test_shutdown_saves_the_places_then_stops_each_reaper_before_ending_its_streams(monkeypatch):
    from mediaman.domain.library.metadata import plex_hover, plex_stream

    order: list[str] = []
    manager = SimpleNamespace(
        reap=lambda: 0,
        tidy_orphans=lambda: 0,
        stop_all=lambda: order.append("streams stopped"),
    )
    hovers = SimpleNamespace(
        reap=lambda: 0,
        close=lambda: order.append("hovers ended"),
        wait=lambda budget: order.append("hover stops waited for"),
    )
    monkeypatch.setattr(plex_stream, "init_stream_manager", lambda *a, **k: manager)
    monkeypatch.setattr(plex_hover, "init_hover_streams", lambda manager: hovers)
    monkeypatch.setattr(app_factory, "_tidy_stream_orphans", lambda tidy: None)

    def start_reaper(reap, interval):
        name = "hover reaper" if reap is hovers.reap else "stream reaper"
        return lambda: order.append(name)

    monkeypatch.setattr(app_factory, "_start_stream_reaper", start_reaper)
    monkeypatch.setattr(tv, "save_places", lambda: order.append("places"))

    app_factory._start_watch_streams("k")()

    # The waiting comes last, so that a slow Plex does not put off ending the streams.
    assert order == [
        "places",
        "stream reaper",
        "hover reaper",
        "hovers ended",
        "streams stopped",
        "hover stops waited for",
    ]


def test_the_stream_manager_saves_a_tv_s_place_as_a_page_s_save_does(monkeypatch):
    from mediaman.domain.library.metadata import plex_stream
    from mediaman.web.routes.watch import stream_api

    given: dict = {}

    def init(*args, **kwargs):
        given.update(kwargs)
        return SimpleNamespace(reap=lambda: 0, tidy_orphans=lambda: 0, stop_all=lambda: None)

    monkeypatch.setattr(plex_stream, "init_stream_manager", init)
    monkeypatch.setattr(app_factory, "_tidy_stream_orphans", lambda tidy: None)
    monkeypatch.setattr(app_factory, "_start_stream_reaper", lambda reap, interval: lambda: None)
    monkeypatch.setattr(app_factory, "_when_told_to_end", lambda act: lambda: None)

    app_factory._start_watch_streams("k")

    assert given["place_saver"] is stream_api.save_tv_place


def _told_to_end(monkeypatch, order: list[str], save_places=None):
    """What is done at the signal, with each step noted in *order*."""
    from mediaman.domain.library.metadata import plex_stream
    from mediaman.platform import db

    manager = SimpleNamespace(
        reap=lambda: 0,
        tidy_orphans=lambda: 0,
        stop_all=lambda: None,
        save_places=save_places or (lambda: order.append("streams")),
    )
    monkeypatch.setattr(plex_stream, "init_stream_manager", lambda *a, **k: manager)
    monkeypatch.setattr(app_factory, "_tidy_stream_orphans", lambda tidy: None)
    monkeypatch.setattr(app_factory, "_start_stream_reaper", lambda reap, interval: lambda: None)
    acts: list = []
    monkeypatch.setattr(app_factory, "_when_told_to_end", lambda act: acts.append(act))
    monkeypatch.setattr(db, "get_db", lambda: None)
    monkeypatch.setattr(db, "close_db", lambda: order.append("closed"))
    app_factory._start_watch_streams("k")
    return acts[0]


def test_at_the_signal_the_claims_are_given_back_after_the_places_even_where_saving_fails(
    monkeypatch,
):
    from mediaman.domain.downloads import _notification_claims

    order: list[str] = []

    def save() -> None:
        order.append("places")
        raise RuntimeError("no database")

    monkeypatch.setattr(tv, "save_places", save)
    monkeypatch.setattr(
        _notification_claims, "release_claims_on_shutdown", lambda db: order.append("claims")
    )
    act = _told_to_end(monkeypatch, order)
    with pytest.raises(RuntimeError):
        act()
    # What TVs read to is saved too, on a thread of its own, before the database closes.
    assert order == ["places", "streams", "closed", "claims", "closed"]


def test_a_start_after_a_release_lets_a_tick_claim_again(monkeypatch):
    from mediaman.domain.downloads import _notification_claims
    from mediaman.domain.library.metadata import plex_stream

    manager = SimpleNamespace(reap=lambda: 0, tidy_orphans=lambda: 0, stop_all=lambda: None)
    monkeypatch.setattr(plex_stream, "init_stream_manager", lambda *a, **k: manager)
    monkeypatch.setattr(app_factory, "_tidy_stream_orphans", lambda tidy: None)
    monkeypatch.setattr(app_factory, "_start_stream_reaper", lambda reap, interval: lambda: None)
    monkeypatch.setattr(app_factory, "_when_told_to_end", lambda act: None)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE download_notifications (notified INT, claimed_at TEXT)")
    _notification_claims.release_claims_on_shutdown(conn)
    assert _notification_claims._ending.is_set()

    app_factory._start_watch_streams("k")

    assert not _notification_claims._ending.is_set()


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
def test_what_is_done_at_the_signal_waits_for_no_open_response(number):
    """The lifespan's end comes after the last of them, and one may never end."""
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("only the main thread takes signals")
    heard: list[int] = []
    done = threading.Event()
    before = signal.signal(number, lambda received, frame: heard.append(received))
    try:
        mine = signal.getsignal(number)
        undo = app_factory._when_told_to_end(done.set)
        os.kill(os.getpid(), number)
        assert done.wait(5)
        assert heard == [number], "what was to hear it hears it"
        undo()
        assert signal.getsignal(number) is mine
    finally:
        signal.signal(number, before)


def test_elsewhere_than_the_main_thread_no_signal_is_taken():
    undone: list[bool] = []

    def start() -> None:
        app_factory._when_told_to_end(lambda: None)()
        undone.append(True)

    thread = threading.Thread(target=start)
    thread.start()
    thread.join(5)
    assert undone == [True]


def test_at_the_signal_the_database_is_closed_even_where_the_claims_cannot_be_given_back(
    monkeypatch,
):
    from mediaman.domain.downloads import _notification_claims

    order: list[str] = []
    monkeypatch.setattr(tv, "save_places", lambda: None)

    def release(db) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(_notification_claims, "release_claims_on_shutdown", release)
    act = _told_to_end(monkeypatch, order)
    with pytest.raises(RuntimeError):
        act()
    assert order == ["streams", "closed", "closed"]


def test_at_the_signal_a_cast_place_save_that_hangs_does_not_hold_up_the_rest(monkeypatch):
    """A busy database must not use up the grace a stop gives the process."""
    from mediaman.domain.downloads import _notification_claims

    order: list[str] = []
    stuck = threading.Event()

    def save() -> None:
        order.append("streams")
        stuck.wait(10)

    monkeypatch.setattr(tv, "save_places", lambda: order.append("places"))
    monkeypatch.setattr(
        _notification_claims, "release_claims_on_shutdown", lambda db: order.append("claims")
    )
    monkeypatch.setattr(app_factory, "_CAST_SAVE_BUDGET_SECONDS", 0.05)
    act = _told_to_end(monkeypatch, order, save_places=save)
    acting = threading.Thread(target=act)
    try:
        acting.start()
        acting.join(5)
        assert not acting.is_alive()
        assert order == ["places", "streams", "claims", "closed"]
    finally:
        stuck.set()
        acting.join(10)


def _boot(monkeypatch, order, stack):
    config = SimpleNamespace(port=8282, secret_key="k")
    monkeypatch.setattr(app_factory, "load_config", lambda: config)
    monkeypatch.setattr(
        app_factory, "bootstrap_db", lambda app, cfg: setattr(app.state, "db", object())
    )
    monkeypatch.setattr(app_factory.setup_guard, "has_users", lambda conn: True)
    monkeypatch.setattr(app_factory, "bootstrap_crypto", lambda app, cfg: None)
    monkeypatch.setattr(app_factory, "bootstrap_scheduling", lambda app, cfg: False)
    monkeypatch.setattr(app_factory, "_run_startup_reconciliation", lambda app: None)
    monkeypatch.setattr(
        app_factory, "_start_watch_streams", lambda key: lambda: order.append("reaper stopped")
    )
    monkeypatch.setattr(app_factory, "_shutdown", lambda app, started: order.append("db closed"))

    async def start(app):
        return stack

    monkeypatch.setattr(app_factory, "start_mcp", start)


def test_mcp_is_closed_after_the_reaper_has_saved_the_tv_places(monkeypatch):
    order: list[str] = []

    class Stack:
        async def aclose(self):
            order.append("mcp closed")

    _boot(monkeypatch, order, Stack())

    async def run() -> None:
        async with app_factory.lifespan(FastAPI()):
            pass

    asyncio.run(run())

    assert order == ["reaper stopped", "mcp closed", "db closed"]


def test_an_mcp_stop_that_hangs_does_not_hold_the_shutdown(monkeypatch):
    order: list[str] = []

    class Stack:
        async def aclose(self):
            await asyncio.sleep(3600)

    _boot(monkeypatch, order, Stack())
    monkeypatch.setattr(app_factory, "_PARTS_STOP_SECONDS", 0.05)

    async def run() -> None:
        async with app_factory.lifespan(FastAPI()):
            pass

    asyncio.run(run())

    assert order == ["reaper stopped", "db closed"]


def test_a_startup_step_that_fails_after_the_engine_started_still_stops_the_engine(monkeypatch):
    order: list[str] = []
    _boot(monkeypatch, order, None)
    monkeypatch.setattr(
        app_factory,
        "start_engine",
        lambda app, cfg: lambda: order.append("engine stopped"),
    )

    async def no_mcp(app):
        raise RuntimeError("mcp cannot start")

    monkeypatch.setattr(app_factory, "start_mcp", no_mcp)

    async def run() -> None:
        async with app_factory.lifespan(FastAPI()):
            pass

    with pytest.raises(RuntimeError, match="mcp cannot start"):
        asyncio.run(run())

    assert order == ["reaper stopped", "engine stopped", "db closed"]


def _slow_shutdown(monkeypatch, *, engine_s: float, mcp_s: float, deadline: float):
    """A lifespan whose engine stop and MCP close each take as long as given (a hang is
    longer than the deadline); returns how long its shutdown took and what ran in what order."""
    order: list[str] = []
    _boot(monkeypatch, order, None)
    release = threading.Event()

    def stop_engine() -> None:
        order.append("engine stopping")
        release.wait(engine_s)
        order.append("engine stopped")

    class Stack:
        async def aclose(self):
            order.append("mcp closing")
            await asyncio.sleep(mcp_s)
            order.append("mcp closed")

    async def start(app):
        return Stack()

    monkeypatch.setattr(app_factory, "start_engine", lambda app, cfg: stop_engine)
    monkeypatch.setattr(app_factory, "start_mcp", start)
    monkeypatch.setattr(app_factory, "_PARTS_STOP_SECONDS", deadline)
    took: list[float] = []

    async def run() -> None:
        async with app_factory.lifespan(FastAPI()):
            began = time.monotonic()
        took.append(time.monotonic() - began)

    try:
        asyncio.run(run())
    finally:
        release.set()
    return took[0], order


def test_the_engine_and_mcp_stop_together_so_two_slow_stops_cost_the_time_of_one(monkeypatch):
    took, order = _slow_shutdown(monkeypatch, engine_s=0.3, mcp_s=0.3, deadline=2.0)

    assert took < 0.55  # one after the other would take 0.6
    assert order[0] == "reaper stopped" and order[-1] == "db closed"
    assert {"engine stopped", "mcp closed"} <= set(order)


def test_stops_that_hang_are_given_up_at_one_shared_deadline_and_the_database_is_still_closed(
    monkeypatch,
):
    took, order = _slow_shutdown(monkeypatch, engine_s=30, mcp_s=3600, deadline=0.3)

    assert took < 0.55  # not the deadline once for each
    assert order[0] == "reaper stopped" and order[-1] == "db closed"
    assert "engine stopped" not in order and "mcp closed" not in order


def test_an_engine_stop_that_fails_does_not_skip_the_mcp_close_or_the_database(monkeypatch):
    order: list[str] = []
    _boot(monkeypatch, order, None)

    def stop_engine() -> None:
        raise RuntimeError("engine failed to stop")

    class Stack:
        async def aclose(self):
            order.append("mcp closed")

    async def start(app):
        return Stack()

    monkeypatch.setattr(app_factory, "start_engine", lambda app, cfg: stop_engine)
    monkeypatch.setattr(app_factory, "start_mcp", start)

    async def run() -> None:
        async with app_factory.lifespan(FastAPI()):
            pass

    asyncio.run(run())

    assert order == ["reaper stopped", "mcp closed", "db closed"]


def test_the_waits_of_a_shutdown_add_up_to_well_inside_the_ten_seconds_docker_allows():
    from mediaman import main

    waits = (
        main._GRACEFUL_SHUTDOWN_SECONDS  # uvicorn lets open responses finish
        + app_factory._REAPER_STOP_SECONDS
        + app_factory._PARTS_STOP_SECONDS  # the engine and MCP stops share this
    )

    assert waits <= 8
