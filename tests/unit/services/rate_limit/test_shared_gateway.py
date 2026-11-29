"""The warning given when every client arrives from the container's network gateway."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from mediaman.services.rate_limit import ip_resolver
from mediaman.services.rate_limit.ip_resolver import clear_cache, get_client_ip

GATEWAY = "172.17.0.1"
read_route_table = ip_resolver._read_default_gateway


def _request(host: str) -> SimpleNamespace:
    return SimpleNamespace(client=SimpleNamespace(host=host), headers={})


@pytest.fixture(autouse=True)
def _gateway(monkeypatch):
    monkeypatch.setattr(ip_resolver, "_read_default_gateway", lambda: GATEWAY)
    monkeypatch.delenv("MEDIAMAN_TRUSTED_PROXIES", raising=False)
    clear_cache()
    yield
    clear_cache()


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def test_clients_that_all_arrive_from_the_gateway_are_warned_of_once(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger=ip_resolver.__name__):
        for _ in range(3 * ip_resolver._GATEWAY_LOOKUPS):
            get_client_ip(_request(GATEWAY))

    (said,) = _warnings(caplog)
    assert GATEWAY in said
    assert "MEDIAMAN_TRUSTED_PROXIES" in said


def test_a_client_from_another_address_means_no_warning(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger=ip_resolver.__name__):
        get_client_ip(_request("192.168.1.20"))
        for _ in range(3 * ip_resolver._GATEWAY_LOOKUPS):
            get_client_ip(_request(GATEWAY))

    assert _warnings(caplog) == []


def test_lookups_from_inside_the_container_are_not_counted(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger=ip_resolver.__name__):
        for _ in range(ip_resolver._GATEWAY_LOOKUPS):
            get_client_ip(_request("127.0.0.1"))
            get_client_ip(_request(GATEWAY))

    assert len(_warnings(caplog)) == 1


def test_a_gateway_listed_as_a_trusted_proxy_is_not_warned_of(monkeypatch, caplog) -> None:
    monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", GATEWAY)
    clear_cache()
    with caplog.at_level(logging.WARNING, logger=ip_resolver.__name__):
        for _ in range(3 * ip_resolver._GATEWAY_LOOKUPS):
            get_client_ip(_request(GATEWAY))

    assert _warnings(caplog) == []


def test_the_default_gateway_is_read_from_the_route_table(tmp_path) -> None:
    table = tmp_path / "route"
    table.write_text(
        "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n"
        "eth0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\n"
        "eth0\t00000000\t010011AC\t0003\t0\t0\t0\t00000000\n"
    )
    assert read_route_table(str(table)) == GATEWAY
    assert read_route_table(str(tmp_path / "missing")) is None
