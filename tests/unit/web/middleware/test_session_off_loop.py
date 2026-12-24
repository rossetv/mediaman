"""A session check that waits on the database must not stop the server answering anyone else.

Refreshing a session's ``last_used_at`` is a write, and a write waits for SQLite's
lock (up to its busy timeout) while the scanner or a sync holds it. Done on the event
loop, that wait froze every other request, the health check included.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import timedelta

import httpx2
import pytest
from fastapi import Depends, FastAPI

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import _validate, create_session
from mediaman.platform.db import set_connection
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware.force_password_change import ForcePasswordChangeMiddleware
from mediaman.web.middleware.viewer_guard import ViewerGuardMiddleware

# How long the stalled write waits for the other request before giving up on it.
_PATIENCE_SECONDS = 5


@pytest.mark.parametrize("middleware", [ForcePasswordChangeMiddleware, ViewerGuardMiddleware])
def test_another_request_is_answered_while_a_session_write_waits_on_the_lock(
    conn, monkeypatch, middleware
):
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    create_user(conn, "alice", "correct-password-99", enforce_policy=False)
    token = create_session(conn, "alice")
    # Last used long enough ago that this request refreshes it.
    stale = (now_utc() - timedelta(minutes=5)).isoformat()
    conn.execute("UPDATE admin_sessions SET last_used_at = ?", (stale,))
    conn.commit()
    set_connection(conn)

    reached = threading.Event()
    other_answered = threading.Event()
    answered_while_waiting: list[bool] = []
    real_refresh = _validate._refresh_last_used_with_commit

    def stalled_refresh(c, token_hash, now_iso):
        # Stands in for the wait on a lock someone else holds, until the other request is answered.
        reached.set()
        answered_while_waiting.append(other_answered.wait(_PATIENCE_SECONDS))
        real_refresh(c, token_hash, now_iso)

    monkeypatch.setattr(_validate, "_refresh_last_used_with_commit", stalled_refresh)

    app = FastAPI()
    app.add_middleware(middleware)

    @app.get("/me")
    def _me(user: str = Depends(get_current_user)):
        return {"user": user}

    @app.get("/healthz")
    async def _healthz():
        other_answered.set()
        return {"ok": True}

    async def scenario():
        transport = httpx2.ASGITransport(app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
            signed_in = asyncio.create_task(
                client.get("/me", headers={"cookie": f"{HOST_SESSION_COOKIE}={token}"})
            )
            await asyncio.to_thread(reached.wait, _PATIENCE_SECONDS)
            health = await client.get("/healthz")
            return health, await signed_in

    health, me = asyncio.run(scenario())

    assert health.status_code == 200
    assert answered_while_waiting == [True]
    assert (me.status_code, me.json()) == (200, {"user": "alice"})
    (last_used,) = conn.execute("SELECT last_used_at FROM admin_sessions").fetchone()
    assert last_used > stale
