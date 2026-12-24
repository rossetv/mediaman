"""Tests for /healthz (liveness) and /readyz (readiness).

A green ``/healthz`` should not hide a dead scheduler. The
two probes are now decoupled — ``/healthz`` reports liveness only,
``/readyz`` returns 503 until the scheduler and crypto canary have
both come up.
"""

from __future__ import annotations

import threading

import anyio
import anyio.to_thread
import httpx2
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _make_test_app(scheduler_healthy: bool, canary_ok: bool) -> FastAPI:
    """Build a minimal app that exposes only the health endpoints.

    Reaches into `mediaman.main.create_app` would also load every
    router, so we replicate the two endpoints here. This keeps the test
    fast and isolates the readiness logic from the rest of the app.
    """
    from fastapi.responses import JSONResponse

    app = FastAPI()

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        sched = bool(getattr(app.state, "scheduler_healthy", False))
        canary = bool(getattr(app.state, "canary_ok", True))
        ready = sched and canary
        # Mirror app_factory: bare status only. /readyz is unauthenticated on the
        # public vhost, so scheduler/crypto-canary state and the raw bootstrap
        # error are logged for operators, never returned in the body.
        return JSONResponse(
            {"status": "ready" if ready else "not_ready"},
            status_code=200 if ready else 503,
        )

    app.state.scheduler_healthy = scheduler_healthy
    app.state.canary_ok = canary_ok
    return app


class TestHealthzAlwaysOk:
    def test_healthz_returns_200_when_scheduler_is_down(self):
        """Liveness must stay green even when the scheduler is dead.

        Otherwise the orchestrator would tear the container down on a
        failure that is recoverable from inside the running process.
        """
        app = _make_test_app(scheduler_healthy=False, canary_ok=True)
        client = TestClient(app)
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"


class TestReadyzReflectsBackgroundServices:
    def test_returns_200_when_everything_is_up(self):
        app = _make_test_app(scheduler_healthy=True, canary_ok=True)
        client = TestClient(app)
        resp = client.get("/readyz")
        assert resp.status_code == 200
        # Bare status only — no internal-state fields disclosed.
        assert resp.json() == {"status": "ready"}

    def test_returns_503_when_scheduler_failed(self):
        """A dead scheduler must surface as a 503 readiness probe."""
        app = _make_test_app(scheduler_healthy=False, canary_ok=True)
        client = TestClient(app)
        resp = client.get("/readyz")
        assert resp.status_code == 503
        body = resp.json()
        assert body == {"status": "not_ready"}
        # Security: the failing probe must NOT leak scheduler/crypto state or the
        # raw bootstrap error to an unauthenticated caller.
        assert "scheduler" not in body
        assert "crypto" not in body
        assert "scheduler_error" not in body

    def test_returns_503_when_canary_failed(self):
        app = _make_test_app(scheduler_healthy=True, canary_ok=False)
        client = TestClient(app)
        resp = client.get("/readyz")
        assert resp.status_code == 503
        body = resp.json()
        assert body == {"status": "not_ready"}
        assert "crypto" not in body


class TestReadyzInRealApp:
    """Proves the route is wired into create_app, not just the test stub."""

    def test_create_app_exposes_readyz(self, monkeypatch):
        # Stub the scheduler/canary so we don't actually start anything.
        from mediaman.main import create_app

        app = create_app()
        # Without any bootstrap, scheduler_healthy is unset → 503.
        client = TestClient(app)
        resp = client.get("/readyz")
        assert resp.status_code == 503

    def test_create_app_exposes_healthz(self):
        from mediaman.main import create_app

        app = create_app()
        client = TestClient(app)
        resp = client.get("/healthz")
        assert resp.status_code == 200

    def test_healthz_answers_while_every_worker_thread_is_taken(self):
        from mediaman.main import create_app

        async def ask() -> int:
            transport = httpx2.ASGITransport(create_app())
            async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
                # FastAPI builds every route's state on the first request, synchronously
                # on the loop; under coverage on a busy runner that alone can pass the
                # deadline, so it is paid before the clock starts.
                await client.get("/healthz")
                threads = anyio.to_thread.current_default_thread_limiter()
                threads.total_tokens = 1
                await threads.acquire()
                with anyio.fail_after(1):
                    return (await client.get("/healthz")).status_code

        assert anyio.run(ask) == 200

    def test_healthz_lets_worker_threads_left_idle_end(self, monkeypatch):
        """AnyIO ends idle workers only when another one is asked for."""
        from anyio._backends._asyncio import WorkerThread

        from mediaman.main import create_app

        monkeypatch.setattr(WorkerThread, "MAX_IDLE_TIME", 0)
        together = threading.Barrier(5, timeout=5)

        async def burst_then_ask() -> int:
            transport = httpx2.ASGITransport(create_app())
            async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
                before = set(threading.enumerate())
                async with anyio.create_task_group() as group:
                    for _ in range(together.parties):
                        group.start_soon(anyio.to_thread.run_sync, together.wait)
                burst = set(threading.enumerate()) - before
                assert len(burst) == together.parties
                await client.get("/healthz")
                with anyio.move_on_after(5):
                    while sum(thread.is_alive() for thread in burst) > 1:
                        await anyio.sleep(0.001)
                return sum(thread.is_alive() for thread in burst)

        assert anyio.run(burst_then_ask) == 1
