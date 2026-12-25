"""Which caller's address is known to be its own, and that the socket peer is kept."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import JSONResponse

from mediaman.main import behind_proxies
from mediaman.platform.rate_limit import ip_resolver
from mediaman.platform.rate_limit.ip_resolver import SOCKET_PEER, seen_address

PROXY = "10.0.0.7"
EDGE = "8.8.8.8"


@pytest.fixture(autouse=True)
def proxies(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", PROXY)
    monkeypatch.setenv("MEDIAMAN_CLOUDFLARE_PROXIES", EDGE)
    monkeypatch.setattr(ip_resolver, "_read_default_gateway", lambda: "172.17.0.1")
    monkeypatch.setattr(ip_resolver, "_read_local_network_addresses", lambda: {"172.18.0.0"})
    ip_resolver.clear_cache()


def _seen(peer: str | None, headers=None, **scope) -> tuple[str, bool] | None:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    client = None if peer is None else (peer, 50000)
    seen = seen_address(Request({"type": "http", "client": client, "headers": raw, **scope}))
    return None if seen is None else (str(seen.address), seen.direct)


@pytest.mark.parametrize(
    ("peer", "known"),
    [
        ("1.1.1.1", ("1.1.1.1", True)),
        ("::ffff:1.1.1.1", ("1.1.1.1", True)),
        ("192.168.1.20", ("192.168.1.20", True)),
        ("10.1.2.3", ("10.1.2.3", True)),
        ("172.16.4.5", ("172.16.4.5", True)),
        ("fd00::5", ("fd00::5", True)),
        ("172.17.0.1", None),
        ("172.18.0.0", None),
        ("127.0.0.1", None),
        ("::1", None),
        ("fe80::1", None),
        ("100.64.1.1", None),
        ("192.0.2.1", None),
        ("testclient", None),
        (None, None),
    ],
)
def test_a_caller_with_no_proxy(peer, known):
    assert _seen(peer) == known


@pytest.mark.parametrize(
    "header", ["X-Forwarded-For", "Forwarded", "X-Real-IP", "CF-Connecting-IP"]
)
def test_an_unlisted_peer_that_sends_a_forwarding_header_is_not_known(header):
    assert _seen("192.168.1.20", {header: "1.1.1.1"}) is None


@pytest.mark.parametrize(
    ("headers", "known"),
    [
        ({"X-Forwarded-For": "1.1.1.1"}, ("1.1.1.1", False)),
        ({"X-Real-IP": "9.9.9.9"}, ("9.9.9.9", False)),
        ({"X-Forwarded-For": "1.1.1.1", "CF-Connecting-IP": "1.1.1.1"}, ("1.1.1.1", False)),
        ({"X-Forwarded-For": "1.1.1.1", "CF-Connecting-IP": "9.9.9.9"}, None),
        ({"X-Forwarded-For": "192.168.1.20"}, None),
        ({"X-Forwarded-For": EDGE}, None),
        ({"X-Forwarded-For": "nonsense"}, None),
        ({}, None),
    ],
)
def test_a_caller_behind_a_trusted_proxy(headers, known):
    assert _seen(PROXY, headers) == known


def test_a_cloudflare_header_on_several_lines_leaves_the_caller_unknown():
    headers = [
        (b"x-forwarded-for", b"1.1.1.1"),
        (b"cf-connecting-ip", b"1.1.1.1"),
        (b"cf-connecting-ip", b"9.9.9.9"),
    ]
    scope = {"type": "http", "client": (PROXY, 1), "headers": headers}
    assert seen_address(Request(scope)) is None


@pytest.mark.parametrize(
    ("trusted", "peer"),
    [("::ffff:10.0.0.0/104", PROXY), (PROXY, f"::ffff:{PROXY}")],
)
def test_behind_proxies_trusts_a_peer_in_either_ipv4_spelling(trusted, peer):
    async def app(scope, receive, send):
        answer = {"client": scope["client"][0], "scheme": scope["scheme"]}
        await JSONResponse(answer)(scope, receive, send)

    headers = {"X-Forwarded-For": "1.1.1.1", "X-Forwarded-Proto": "https"}
    got = TestClient(behind_proxies(app, trusted), client=(peer, 1)).get("/", headers=headers)
    assert got.json() == {"client": "1.1.1.1", "scheme": "https"}


def test_a_proxy_on_a_public_address_is_never_taken_for_the_caller(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", "1.1.1.1")
    ip_resolver.clear_cache()
    assert _seen("1.1.1.1") is None


def test_the_socket_peer_is_judged_not_the_address_the_proxy_headers_put_in_its_place():
    headers = {"X-Forwarded-For": "1.1.1.1"}
    assert _seen("1.1.1.1", headers, **{SOCKET_PEER: (PROXY, 1)}) == ("1.1.1.1", False)
    assert _seen("1.1.1.1", headers, **{SOCKET_PEER: ("192.168.1.20", 1)}) is None


@pytest.mark.parametrize(("peer", "client"), [(PROXY, "1.1.1.1"), ("192.168.1.20", "192.168.1.20")])
def test_behind_proxies_keeps_who_connected_and_names_the_caller_as_uvicorn_does(peer, client):
    async def app(scope, receive, send):
        answer = {"client": scope["client"][0], "peer": scope[SOCKET_PEER][0]}
        await JSONResponse({**answer, "scheme": scope["scheme"]})(scope, receive, send)

    headers = {"X-Forwarded-For": "1.1.1.1", "X-Forwarded-Proto": "https"}
    got = TestClient(behind_proxies(app, PROXY), client=(peer, 1)).get("/", headers=headers)
    assert got.json() == {
        "client": client,
        "peer": peer,
        "scheme": "https" if peer == PROXY else "http",
    }
