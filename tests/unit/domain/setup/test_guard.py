"""Who may create the first account: once, within the window, from home, with a live code."""

from __future__ import annotations

import pytest
from starlette.requests import Request

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.setup import code, guard
from mediaman.platform.rate_limit.ip_resolver import clear_cache


def _request(peer: str, headers: dict[str, str] | None = None) -> Request:
    headers = {"host": "10.0.0.2:8282", **(headers or {})}
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "query_string": b"",
            "client": (peer, 50000),
            "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        }
    )


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(guard.time, "monotonic", lambda: now[0])
    return now


@pytest.fixture
def trusted_proxy(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", "10.9.0.2/32")
    clear_cache()
    yield "10.9.0.2"
    clear_cache()


@pytest.mark.parametrize(
    "peer",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.20.0.4",
        "169.254.1.1",
        "100.80.1.2",
        "::1",
        "fd12::5",
        "::ffff:10.0.0.7",
    ],
)
def test_home_networks_may_set_up(peer):
    assert guard.from_home(_request(peer))


@pytest.mark.parametrize("peer", ["203.0.113.9", "8.8.8.8", "2001:db8::1", "testclient"])
def test_anywhere_else_may_not(peer):
    assert not guard.from_home(_request(peer))


@pytest.mark.parametrize(
    "header", ["x-forwarded-for", "forwarded", "cf-connecting-ip", "x-real-ip"]
)
def test_a_forwarded_request_from_an_untrusted_proxy_is_refused(header):
    assert not guard.from_home(_request("10.1.2.3", {header: "10.1.2.4"}))


def test_through_a_trusted_proxy_the_reported_client_must_be_at_home(trusted_proxy):
    assert guard.from_home(_request(trusted_proxy, {"x-forwarded-for": "10.1.2.3"}))
    assert not guard.from_home(_request(trusted_proxy, {"x-forwarded-for": "203.0.113.9"}))


def test_the_window_lasts_thirty_minutes_from_the_start(clock):
    guard.open_window(8282)
    clock[0] += guard.WINDOW_SECONDS - 1
    assert guard.window_open()
    clock[0] += 2
    assert not guard.window_open()


def test_the_window_is_shut_when_the_start_found_users():
    assert not guard.window_open()


def test_the_code_dies_with_the_window(clock):
    guard.open_window(8282)
    clock[0] += guard.WINDOW_SECONDS + 1
    guard.window_open()
    assert not code.is_live()


def test_a_home_request_in_the_window_may_set_up(conn):
    guard.open_window(8282)
    assert guard.refusal(conn, _request("10.1.2.3")) is None


def test_once_anyone_has_an_account_it_is_taken(conn):
    guard.open_window(8282)
    create_user(conn, "someone", "x", enforce_policy=False, role="viewer")
    assert guard.refusal(conn, _request("10.1.2.3")) == "taken"


def test_from_away_it_is_refused(conn):
    guard.open_window(8282)
    assert guard.refusal(conn, _request("203.0.113.9")) == "away"


def test_after_the_window_it_is_closed(conn, clock):
    guard.open_window(8282)
    clock[0] += guard.WINDOW_SECONDS + 1
    assert guard.refusal(conn, _request("10.1.2.3")) == "closed"


def test_with_the_code_spent_it_is_refused(conn):
    guard.open_window(8282)
    code.kill()
    assert guard.refusal(conn, _request("10.1.2.3")) == "spent"


@pytest.mark.parametrize(
    "host", ["10.0.0.2:8282", "192.168.1.20", "[::1]:8282", "[fd12::5]", "localhost:8282"]
)
def test_an_address_or_localhost_may_set_up(conn, host):
    guard.open_window(8282)
    assert guard.refusal(conn, _request("10.1.2.3", {"host": host})) is None


@pytest.mark.parametrize("host", ["media.example.com", "media.example.com:8282", "localhost.evil"])
def test_a_name_that_is_not_allowed_is_refused(conn, monkeypatch, host):
    monkeypatch.delenv("MEDIAMAN_ALLOWED_HOSTS", raising=False)
    guard.open_window(8282)
    assert guard.refusal(conn, _request("10.1.2.3", {"host": host})) == "host"


@pytest.mark.parametrize(
    ("allowed", "host"),
    [
        ("media.example.com", "Media.example.com:8282"),
        ("other.test, *.example.com", "tv.example.com"),
    ],
)
def test_an_allowed_name_may_set_up(conn, monkeypatch, allowed, host):
    monkeypatch.setenv("MEDIAMAN_ALLOWED_HOSTS", allowed)
    guard.open_window(8282)
    assert guard.refusal(conn, _request("10.1.2.3", {"host": host})) is None


def test_a_bare_wildcard_allows_no_name(conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ALLOWED_HOSTS", "*")
    guard.open_window(8282)
    assert guard.refusal(conn, _request("10.1.2.3", {"host": "evil.test"})) == "host"


def test_once_anyone_has_an_account_the_host_is_not_checked(conn):
    create_user(conn, "someone", "x", enforce_policy=False, role="viewer")
    assert guard.refusal(conn, _request("10.1.2.3", {"host": "evil.test"})) == "taken"
