"""A save refused for its addresses names every refused field, so the page can save the rest."""

from __future__ import annotations

import _socket
import json
import socket
import threading
import time

import pytest

from mediaman.web.routes.settings import router
from mediaman.web.routes.settings.core import validate_url_fields


@pytest.fixture
def client(app_factory, authed_client, conn, templates_stub):
    app = app_factory(router, conn=conn, state_extras={"templates": templates_stub})
    return authed_client(app, conn, with_reauth=True)


@pytest.fixture
def nothing_resolves(monkeypatch):
    def unknown(*_args, **_kwargs):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", unknown)


def _refused(body: dict) -> list[str]:
    return [d["loc"][1] for d in body["detail"]]


def test_every_refused_address_is_listed_and_the_first_message_is_kept(
    client, nothing_resolves
) -> None:
    body = client.put(
        "/api/settings",
        json={
            "docker_proxy_url": "http://127.0.0.1:2375/?x=1",
            "plex_public_url": "http://169.254.169.254/",
            "plex_url": "http://no.such.host.invalid/",
            "base_url": "https://media.example.org",
        },
    ).json()
    assert body["error"] == "ssrf_blocked"
    assert body["message"].startswith("Plex URL ")
    assert _refused(body) == ["plex_url", "plex_public_url", "docker_proxy_url"]
    texts = [d["text"] for d in body["detail"]]
    assert texts[0] == body["message"]
    assert texts[1].startswith("Plex Public URL ")
    assert texts[2].startswith("Docker proxy URL ") and "query" in texts[2]


def test_a_refused_address_saves_nothing(client, conn, nothing_resolves) -> None:
    resp = client.put(
        "/api/settings",
        json={
            "plex_url": "http://no.such.host.invalid/",
            "docker_proxy_url": "http://127.0.0.1:2375",
        },
    )
    assert resp.status_code == 400
    assert conn.execute("SELECT 1 FROM settings WHERE key = 'docker_proxy_url'").fetchone() is None


def test_the_base_url_is_checked_for_its_form_only(client, conn, nothing_resolves) -> None:
    # It only builds links others open; mediaman never connects to it.
    resp = client.put("/api/settings", json={"base_url": "https://media.lan.invalid"})
    assert resp.status_code == 200, resp.json()
    row = conn.execute("SELECT value FROM settings WHERE key = 'base_url'").fetchone()
    assert row is not None


@pytest.mark.parametrize(
    "url", ["media.example.org", "ftp://media.example.org", "https://u:p@media.example.org"]
)
def test_a_base_url_of_the_wrong_form_is_still_refused(url) -> None:
    resp = validate_url_fields({"base_url": url})
    assert resp is not None and resp.status_code == 400


def test_a_name_that_does_not_resolve_is_told_apart_from_one_mediaman_may_not_use(
    client, nothing_resolves
) -> None:
    body = client.put(
        "/api/settings",
        json={
            "plex_url": "http://plexx.lan.invalid:32400",
            "plex_public_url": "http://169.254.169.254/",
        },
    ).json()
    why = {d["loc"][1]: d.get("why") for d in body["detail"]}
    assert why == {"plex_url": "not_found", "plex_public_url": None}


@pytest.mark.parametrize("host", ["a..b", "a" * 64 + ".lan"])
def test_a_malformed_host_name_is_refused_not_a_server_error(client, monkeypatch, host) -> None:
    # The real resolver: such a name fails its IDNA encoding before any lookup is sent.
    monkeypatch.setattr(socket, "getaddrinfo", _socket.getaddrinfo)
    resp = client.put("/api/settings", json={"plex_url": f"http://{host}:32400"})
    assert resp.status_code == 400
    assert resp.json()["detail"][0]["loc"][1] == "plex_url"


def test_a_lookup_that_hangs_does_not_hold_up_the_refusal(monkeypatch) -> None:
    from mediaman.web.routes.settings import core

    release = threading.Event()

    def hangs(*_args, **_kwargs):
        release.wait(5)
        raise socket.gaierror("no such host")

    monkeypatch.setattr(core, "is_safe_outbound_url", lambda _url: False)
    monkeypatch.setattr(socket, "getaddrinfo", hangs)
    monkeypatch.setattr(core, "_LOOKUP_TIMEOUT_SECONDS", 0.05)
    started = time.monotonic()
    try:
        resp = validate_url_fields({"plex_url": "http://slow.example.org:32400"})
    finally:
        release.set()
    assert time.monotonic() - started < 1
    assert resp is not None and resp.status_code == 400


@pytest.mark.parametrize("url", ["http://plex.example.org:99999/", "http://plex.example.org:abc/"])
def test_a_url_with_an_unusable_port_is_refused_cleanly(url) -> None:
    resp = validate_url_fields({"plex_url": url})
    assert resp is not None and resp.status_code == 400
    assert json.loads(resp.body)["error"] == "invalid_url"


@pytest.mark.parametrize("port", ["99999", "abc"])
def test_scrubbing_a_url_with_an_unusable_port_does_not_raise(port) -> None:
    from mediaman.web.routes.settings.core import _scrub_url_for_log

    result = _scrub_url_for_log(f"http://user:pw@plex.example.org:{port}/path")

    assert result.startswith("<unparseable len=")
    assert "user" not in result and "pw" not in result


def test_a_refused_name_does_not_start_a_lookup_thread_per_attempt(monkeypatch) -> None:
    from mediaman.web.routes.settings import core

    def unknown(*_args, **_kwargs):
        raise socket.gaierror("no such host")

    def no_new_pool(*_args, **_kwargs):
        raise AssertionError("a lookup started a new thread pool")

    monkeypatch.setattr(socket, "getaddrinfo", unknown)
    monkeypatch.setattr(core, "IdlePool", no_new_pool)
    monkeypatch.setattr(core, "is_safe_outbound_url", lambda _url: False)
    assert core._not_found("no.such.host.invalid") is True
    assert core._not_found("other.host.invalid") is True
