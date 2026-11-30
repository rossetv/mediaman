"""The shared-address warning on an install whose clients do not all come one way."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from mediaman.services.rate_limit import ip_resolver
from mediaman.services.rate_limit.ip_resolver import clear_cache, get_client_ip

GATEWAY = "172.18.0.1"
NETWORKS = ("172.19.0.0", "172.20.0.0", "172.21.0.0")
ENOUGH = ip_resolver._SHARED_LOOKUPS


def _request(host: str) -> SimpleNamespace:
    return SimpleNamespace(client=SimpleNamespace(host=host), headers={})


@pytest.fixture(autouse=True)
def _routes(monkeypatch):
    monkeypatch.setattr(ip_resolver, "_read_default_gateway", lambda: GATEWAY)
    monkeypatch.setattr(
        ip_resolver, "_read_local_network_addresses", lambda: frozenset({GATEWAY, *NETWORKS})
    )
    monkeypatch.delenv("MEDIAMAN_TRUSTED_PROXIES", raising=False)
    clear_cache()
    yield
    clear_cache()


@pytest.fixture
def warnings(caplog):
    caplog.set_level(logging.WARNING, logger=ip_resolver.__name__)
    return lambda: [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def test_a_public_client_first_does_not_stop_the_watch_on_private_ones(warnings) -> None:
    get_client_ip(_request("93.184.216.34"))
    for _ in range(ENOUGH):
        get_client_ip(_request(GATEWAY))

    assert len(warnings()) == 1


def test_several_network_addresses_are_named_as_a_list(warnings) -> None:
    for _ in range(ENOUGH):
        for network in NETWORKS:
            get_client_ip(_request(network))

    (said,) = warnings()
    assert "172.19.0.0, 172.20.0.0 and 172.21.0.0," in said


def test_the_gateway_among_network_addresses_keeps_its_proxy_hint(warnings) -> None:
    for _ in range(ENOUGH):
        get_client_ip(_request(GATEWAY))
        get_client_ip(_request(NETWORKS[0]))

    (said,) = warnings()
    assert f"{GATEWAY}, the default gateway" in said
    assert f"base address of a network it is on ({NETWORKS[0]})" in said
    assert "MEDIAMAN_TRUSTED_PROXIES" in said


def test_several_unlisted_proxies_are_named_in_the_plural(warnings) -> None:
    for _ in range(ENOUGH):
        for network in NETWORKS[:2]:
            get_client_ip(
                SimpleNamespace(
                    client=SimpleNamespace(host=network),
                    headers={"x-forwarded-for": "198.51.100.7"},
                )
            )

    (said,) = warnings()
    assert "172.19.0.0 and 172.20.0.0, which send X-Forwarded-For" in said
    assert "List those proxies in MEDIAMAN_TRUSTED_PROXIES" in said
