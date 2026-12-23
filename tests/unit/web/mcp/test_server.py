"""The /mcp endpoint end to end: bearer in, per-user tool list and calls out."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import anyio.to_thread
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mediaman.domain.auth.oauth import store
from mediaman.platform.rate_limit.limiters import RateLimiter
from mediaman.web.mcp import auth as auth_module
from mediaman.web.mcp import build, registry, server
from mediaman.web.mcp.caller import _caller, current_caller
from tests.unit.web.mcp.conftest import BASE, connect

HOST = "media.example.test"


@pytest.fixture
def stubs():
    @registry.tool(role="any", twin="GET /x", read_only=True)
    async def whoami() -> registry.CallToolResult:
        """Say who is calling."""
        caller = current_caller()
        return registry.ok(f"you are {caller.username}", {"user": caller.username})

    @registry.tool(role="admin", twin="GET /x", destructive=True)
    async def wipe() -> registry.CallToolResult:
        """Admin only."""
        return registry.ok("wiped", {})


def _app() -> FastAPI:
    @contextlib.asynccontextmanager
    async def life(app):
        stack = await server.start(app)
        yield
        await stack.aclose()

    app = FastAPI(lifespan=life)
    server.mount(app)
    return app


def _rpc(client, token, method, params=None, *, host=HOST):
    return client.post(
        "/mcp",
        headers={
            "Authorization": f"Bearer {token}",
            "Host": host,
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": "2025-06-18",
        },
        content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}),
    )


def test_post_to_mcp_is_answered_not_redirected(conn, stubs):
    with TestClient(_app(), base_url=BASE, follow_redirects=False) as client:
        response = _rpc(client, connect(conn, "alice"), "tools/list")
    assert response.status_code == 200, response.text


def test_each_role_lists_only_its_tools(conn, stubs):
    with TestClient(_app(), base_url=BASE) as client:
        admin = _rpc(client, connect(conn, "alice"), "tools/list").json()["result"]["tools"]
        viewer = _rpc(client, connect(conn, "bob"), "tools/list").json()["result"]["tools"]
    assert {t["name"] for t in admin} == {"whoami", "wipe"}
    assert {t["name"] for t in viewer} == {"whoami"}


def test_hints_tell_claude_which_tools_read_and_which_destroy(conn, stubs):
    with TestClient(_app(), base_url=BASE) as client:
        tools = _rpc(client, connect(conn, "alice"), "tools/list").json()["result"]["tools"]
    by_name = {t["name"]: t["annotations"] for t in tools}
    assert by_name["whoami"]["readOnlyHint"] is True
    assert by_name["wipe"]["destructiveHint"] is True


def test_a_call_runs_as_the_connections_user_with_structured_content(conn, stubs):
    with TestClient(_app(), base_url=BASE) as client:
        result = _rpc(
            client, connect(conn, "bob"), "tools/call", {"name": "whoami", "arguments": {}}
        ).json()["result"]
    assert result["structuredContent"] == {"user": "bob"}
    assert result["content"][0]["text"] == 'you are bob\n{"user":"bob"}'


def test_a_viewer_calling_an_admin_tool_gets_a_tool_error_not_a_401(conn, stubs):
    with TestClient(_app(), base_url=BASE) as client:
        response = _rpc(
            client, connect(conn, "bob"), "tools/call", {"name": "wipe", "arguments": {}}
        )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"] == "not allowed for your account"


def test_a_role_change_applies_on_the_next_call(conn, stubs):
    with TestClient(_app(), base_url=BASE) as client:
        token = connect(conn, "alice")
        conn.execute("UPDATE admin_users SET role = 'viewer' WHERE username = 'alice'")
        conn.commit()
        tools = _rpc(client, token, "tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == {"whoami"}


def test_without_a_token_the_answer_is_401_with_the_discovery_link(conn, stubs):
    with TestClient(_app(), base_url=BASE) as client:
        response = client.post("/mcp", headers={"Host": HOST}, json={})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == (
        f'Bearer resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp"'
    )


@pytest.mark.parametrize("token", ["not-a-real-token", "x" * 600])
def test_a_bad_token_is_told_it_is_invalid_beside_the_discovery_link(conn, stubs, token):
    with TestClient(_app(), base_url=BASE) as client:
        response = client.post(
            "/mcp", headers={"Host": HOST, "Authorization": f"Bearer {token}"}, json={}
        )
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == (
        f'Bearer resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp",'
        ' error="invalid_token"'
    )


def test_a_user_who_must_change_their_password_is_refused(conn, stubs):
    with TestClient(_app(), base_url=BASE) as client:
        token = connect(conn, "alice")
        conn.execute("UPDATE admin_users SET must_change_password = 1 WHERE username = 'alice'")
        conn.commit()
        assert _rpc(client, token, "tools/list").status_code == 401


def test_a_revoked_connection_stops_on_its_next_call(conn, stubs):
    with TestClient(_app(), base_url=BASE) as client:
        token = connect(conn, "alice")
        assert _rpc(client, token, "tools/list").status_code == 200
        store.revoke_all_for_user(conn, 1)
        conn.commit()
        assert _rpc(client, token, "tools/list").status_code == 401


@pytest.mark.parametrize(
    "base",
    [
        "",
        "http://media.example.test",
        "https://media.example.test/?x=1",
        "https://bob@media.example.test",
    ],
)
def test_the_feature_is_off_when_the_base_url_is_empty_or_not_https(conn, stubs, base):
    conn.execute("UPDATE settings SET value = ? WHERE key = 'base_url'", (json.dumps(base),))
    conn.commit()
    with TestClient(_app(), base_url=BASE) as client:
        response = _rpc(client, connect(conn, "alice"), "tools/list")
    assert response.status_code == 404


def test_a_request_for_another_host_is_refused(conn, stubs):
    with TestClient(_app(), base_url=BASE) as client:
        response = _rpc(client, connect(conn, "alice"), "tools/list", host="evil.example.test")
    assert response.status_code == 421


def test_a_session_manager_that_will_not_start_turns_off_only_mcp(conn, stubs, monkeypatch, caplog):
    real = build.build_app

    def broken():
        sub = real()

        @contextlib.asynccontextmanager
        async def lifespan(_):
            raise RuntimeError("no")
            yield

        monkeypatch.setattr(sub.router, "lifespan_context", lifespan)
        return sub

    monkeypatch.setattr(build, "build_app", broken)
    with TestClient(_app(), base_url=BASE) as client:
        token = connect(conn, "alice")
        assert _rpc(client, token, "tools/list").status_code == 503
        assert _rpc(client, token, "tools/list").status_code == 503
    assert "MCP server could not run" in caplog.text


def test_the_server_is_built_off_the_event_loop_and_runs_without_the_first_callers_context(
    conn, stubs, monkeypatch
):
    real = build.build_app
    on_loop: list[bool] = []
    session_caller: list[object] = []

    def watched():
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        sub = real()
        lifespan = sub.router.lifespan_context

        @contextlib.asynccontextmanager
        async def seen(app):
            session_caller.append(_caller.get())
            async with lifespan(app):
                yield

        monkeypatch.setattr(sub.router, "lifespan_context", seen)
        return sub

    monkeypatch.setattr(build, "build_app", watched)
    with TestClient(_app(), base_url=BASE) as client:
        assert _rpc(client, connect(conn, "alice"), "tools/list").status_code == 200
    assert on_loop == [False]
    assert session_caller == [None]


def test_the_server_is_not_built_until_a_request_holds_a_token(conn, stubs, monkeypatch):
    built = []
    monkeypatch.setattr(build, "build_app", lambda: built.append(1))
    with TestClient(_app(), base_url=BASE) as client:
        client.post("/mcp", headers={"Host": HOST}, json={})
        client.post("/mcp", headers={"Host": HOST, "Authorization": "Bearer nope"}, json={})
    assert built == []


def test_a_connection_over_its_limit_gets_a_readable_429_with_retry_after(conn, stubs, monkeypatch):
    monkeypatch.setattr(
        auth_module,
        "_CONNECTION_LIMITER",
        RateLimiter(max_attempts=2, window_seconds=60, key="actor"),
    )
    with TestClient(_app(), base_url=BASE) as client:
        token = connect(conn, "alice")
        statuses = [_rpc(client, token, "tools/list").status_code for _ in range(2)]
        limited = _rpc(client, token, "tools/list")
    assert statuses == [200, 200]
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1
    error = limited.json()["error"]
    assert limited.json()["jsonrpc"] == "2.0"
    assert "try again" in error["message"].lower()


def test_a_connection_is_not_limited_at_a_busy_minutes_worth_of_tool_calls(conn, stubs):
    # A tool call is about three requests, so 130 requests is only ~40 calls.
    auth_module._CONNECTION_LIMITER.reset()
    auth_module._IP_LIMITER.reset()
    with TestClient(_app(), base_url=BASE) as client:
        token = connect(conn, "alice")
        codes = {_rpc(client, token, "tools/list").status_code for _ in range(130)}
    auth_module._CONNECTION_LIMITER.reset()
    auth_module._IP_LIMITER.reset()
    assert codes == {200}


def test_a_call_that_waits_for_the_database_holds_up_no_other_request(conn, stubs, db_path):
    app = _app()

    @app.get("/ping")
    async def ping() -> str:
        return "pong"

    writer = sqlite3.connect(db_path, check_same_thread=False)
    with TestClient(app, base_url=BASE) as client, ThreadPoolExecutor(2) as pool:
        token = connect(conn, "alice")
        assert _rpc(client, token, "tools/list").status_code == 200
        conn.execute("UPDATE mcp_connections SET last_used_at = NULL")
        conn.commit()
        writer.execute("BEGIN IMMEDIATE")
        try:
            call = pool.submit(_rpc, client, token, "tools/list")
            with pytest.raises(TimeoutError):
                call.result(0.3)
            assert pool.submit(client.get, "/ping").result(3).json() == "pong"
        finally:
            writer.rollback()
            writer.close()
        assert call.result(10).status_code == 200


def test_slow_tools_leave_the_pages_their_threads(conn):
    release = threading.Event()

    @registry.tool(role="any", twin="GET /x", read_only=True)
    def slow() -> registry.CallToolResult:
        """Take long."""
        release.wait(20)
        return registry.ok("done", {})

    app = _app()

    @app.get("/few-threads")
    async def few_threads() -> None:
        anyio.to_thread.current_default_thread_limiter().total_tokens = 2

    @app.get("/page")
    def page() -> str:
        return "page"

    with TestClient(app, base_url=BASE) as client, ThreadPoolExecutor(4) as pool:
        token = connect(conn, "alice")
        client.get("/few-threads")
        try:
            calls = [
                pool.submit(_rpc, client, token, "tools/call", {"name": "slow", "arguments": {}})
                for _ in range(3)
            ]
            with pytest.raises(TimeoutError):
                calls[0].result(0.5)
            assert pool.submit(client.get, "/page").result(3).json() == "page"
        finally:
            release.set()
        assert {call.result(10).status_code for call in calls} == {200}


def test_a_client_is_offered_no_stream_that_would_stay_open_with_nothing_to_say(conn, stubs):
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "Claude", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    with TestClient(_app(), base_url=BASE) as client:
        response = client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {connect(conn, 'alice')}",
                "Host": HOST,
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2026-07-28",
                "Mcp-Method": "server/discover",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "server/discover",
                "params": {"_meta": meta},
            },
        )
    assert response.json()["result"]["capabilities"]["tools"]["listChanged"] is False


def test_tools_that_hang_do_not_hold_up_anyone_signing_in(conn, stubs):
    running, done = threading.Semaphore(0), threading.Event()

    @registry.tool(role="any", twin="GET /x", read_only=True)
    def stuck() -> registry.CallToolResult:
        """Waits."""
        running.release()
        done.wait(10)
        return registry.ok("done", {})

    token = connect(conn, "alice")
    with TestClient(_app(), base_url=BASE) as client, ThreadPoolExecutor(5) as pool:
        for _ in range(4):
            pool.submit(_rpc, client, token, "tools/call", {"name": "stuck", "arguments": {}})
        try:
            assert all(running.acquire(timeout=5) for _ in range(4))
            listed = pool.submit(_rpc, client, token, "tools/list").result(timeout=3)
        finally:
            done.set()
    assert listed.status_code == 200
