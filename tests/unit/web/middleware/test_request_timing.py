"""Each request leaves one line saying how long it took, with no credential in it."""

from __future__ import annotations

import itertools
import logging

import pytest
from fastapi import FastAPI, HTTPException, Response
from fastapi.testclient import TestClient

from mediaman.web.middleware import request_timing
from mediaman.web.middleware.request_timing import RequestTimingMiddleware

_LOGGER = "mediaman.web.middleware.request_timing"


@pytest.fixture
def taking(monkeypatch):
    """Make every request take *seconds* by the middleware's clock."""

    def _set(seconds: float) -> None:
        ticks = itertools.count(step=seconds)
        monkeypatch.setattr(request_timing, "perf_counter", lambda: next(ticks))

    return _set


@pytest.fixture
def client(caplog):
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    app = FastAPI()
    app.add_middleware(RequestTimingMiddleware)

    @app.get("/watch")
    def _watch():
        return {}

    @app.get("/keep/{token}")
    def _keep(token: str):
        return {}

    @app.post("/api/tv/device/poll")
    def _poll():
        return {}

    @app.get("/static/{name}")
    def _static(name: str):
        return Response(status_code=304) if name == "cached.css" else {}

    @app.head("/watch")
    def _watch_head():
        return None

    @app.get("/api/tvs/{tv_id}")
    def _tv(tv_id: str):
        if tv_id == "gone":
            raise HTTPException(status_code=404)
        return {}

    @app.get("/api/tv/device/img/{tv_id}/{kind}/{ref}")
    def _tv_picture(tv_id: str, kind: str, ref: str):
        return {}

    @app.get("/boom")
    def _boom():
        raise RuntimeError("boom")

    return TestClient(app, raise_server_exceptions=False)


def _lines(caplog) -> list[tuple[int, str]]:
    return [(r.levelno, r.getMessage()) for r in caplog.records if r.name == _LOGGER]


def test_a_request_logs_its_method_path_status_and_time(client, caplog, taking):
    taking(0.25)

    client.get("/watch")

    assert _lines(caplog) == [(logging.INFO, "GET /watch 200 250ms testclient")]


def test_a_token_in_the_address_never_reaches_the_log(client, caplog, taking):
    taking(0.01)

    client.get("/keep/k3eps3cr3tt0k3n0123?token=q5ecretvalue")

    ((_level, line),) = _lines(caplog)
    assert line.startswith("GET /keep/*** 200 ")
    assert "k3eps3cr3tt0k3n0123" not in line
    assert "q5ecretvalue" not in line


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/tv/device/poll"),
        ("GET", "/static/app.css"),
        ("GET", "/static/cached.css"),
        ("GET", "/api/tvs/7"),
        ("GET", "/api/tv/device/img/7/poster/abc"),
        ("HEAD", "/watch"),
    ],
)
@pytest.mark.parametrize(("seconds", "level"), [(0.05, logging.DEBUG), (1.5, logging.INFO)])
def test_a_routine_request_is_logged_quietly_unless_it_is_slow(
    client, caplog, taking, method, path, seconds, level
):
    taking(seconds)

    client.request(method, path)

    assert [lvl for lvl, _ in _lines(caplog)] == [level]


def test_a_routine_request_that_fails_is_logged_in_full(client, caplog, taking):
    taking(0.01)

    client.get("/api/tvs/gone")

    assert [lvl for lvl, _ in _lines(caplog)] == [logging.INFO]


@pytest.mark.parametrize("break_", ["%0A", "%0D", "%0D%0A"])
def test_a_line_break_in_the_address_cannot_forge_a_log_line(client, caplog, taking, break_):
    taking(0.01)

    client.get(f"/watch{break_}GET /forged 200 1ms")

    ((_level, line),) = _lines(caplog)
    assert "\n" not in line and "\r" not in line
    assert line.startswith("GET /watch")


def test_a_token_under_an_encoded_spelling_of_the_address_is_masked(client, caplog, taking):
    taking(0.01)

    response = client.get("/%6Beep/k3eps3cr3tt0k3n0123")

    assert response.status_code == 200
    ((_level, line),) = _lines(caplog)
    assert "k3eps3cr3tt0k3n0123" not in line


def test_a_request_that_fails_is_logged_as_a_server_error(client, caplog, taking):
    taking(0.1)

    client.get("/boom")

    assert _lines(caplog) == [(logging.INFO, "GET /boom 500 100ms testclient")]


def test_the_app_logs_a_request_turned_away_by_its_other_middleware(guarded_app, caplog):
    app, _reached = guarded_app
    caplog.set_level(logging.DEBUG, logger=_LOGGER)

    TestClient(app).post("/api/settings", headers={"origin": "https://elsewhere.example"})

    ((_level, line),) = _lines(caplog)
    assert line.startswith("POST /api/settings 403 ")


@pytest.mark.parametrize(
    ("cloudflare", "logged"), [("10.0.0.0/8", "198.51.100.5"), ("", "10.0.0.1")]
)
def test_the_line_carries_the_address_the_rate_limiter_sees(
    client, caplog, taking, monkeypatch, cloudflare, logged
):
    from mediaman.services.rate_limit.ip_resolver import clear_cache

    monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", "10.0.0.0/8")
    monkeypatch.setenv("MEDIAMAN_CLOUDFLARE_PROXIES", cloudflare)
    clear_cache()
    taking(0.01)

    behind_proxy = TestClient(client.app, client=("10.0.0.1", 4000))
    behind_proxy.get("/watch", headers={"cf-connecting-ip": "198.51.100.5"})
    clear_cache()

    ((_level, line),) = _lines(caplog)
    assert line.endswith(f"ms {logged}")


def test_logging_a_request_does_not_feed_the_shared_address_watcher(client, taking, monkeypatch):
    from mediaman.services.rate_limit import ip_resolver

    monkeypatch.setattr(ip_resolver, "_read_default_gateway", lambda: "172.17.0.1")
    ip_resolver.clear_cache()
    taking(0.01)

    TestClient(client.app, client=("172.17.0.1", 4000)).get("/watch")

    assert ip_resolver._shared_lookups == 0
    assert ip_resolver._shared_peers == []
    ip_resolver.clear_cache()


def test_logging_a_request_repeats_no_forwarded_header_warning(client, caplog, taking, monkeypatch):
    from mediaman.services.rate_limit.ip_resolver import clear_cache

    monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", "10.0.0.0/8")
    clear_cache()
    taking(0.01)
    caplog.set_level(logging.WARNING)

    behind_proxy = TestClient(client.app, client=("10.0.0.1", 4000))
    behind_proxy.get("/watch", headers={"x-forwarded-for": "not-an-ip, 10.0.0.2"})
    clear_cache()

    assert [r for r in caplog.records if r.name.endswith("ip_resolver")] == []


def test_a_failing_address_lookup_never_replaces_the_apps_answer(client, taking, monkeypatch):
    def _boom(*_a, **_k):
        raise RuntimeError("lookup failed")

    monkeypatch.setattr(request_timing, "get_client_ip", _boom)
    taking(0.01)

    assert TestClient(client.app).get("/watch").status_code == 200
