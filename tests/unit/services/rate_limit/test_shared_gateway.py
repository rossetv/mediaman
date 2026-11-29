"""The warning given when every client arrives from one private address."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from mediaman.services.rate_limit import ip_resolver
from mediaman.services.rate_limit.ip_resolver import clear_cache, get_client_ip

GATEWAY = "172.17.0.1"
PROXY = "172.18.0.5"
read_route_table = ip_resolver._read_default_gateway
ENOUGH = ip_resolver._SHARED_LOOKUPS


def _request(host: str, forwarded: str | None = None) -> SimpleNamespace:
    headers = {"x-forwarded-for": forwarded} if forwarded else {}
    return SimpleNamespace(client=SimpleNamespace(host=host), headers=headers)


@pytest.fixture(autouse=True)
def _gateway(monkeypatch):
    monkeypatch.setattr(ip_resolver, "_read_default_gateway", lambda: GATEWAY)
    monkeypatch.delenv("MEDIAMAN_TRUSTED_PROXIES", raising=False)
    clear_cache()
    yield
    clear_cache()


@pytest.fixture
def warnings(caplog):
    caplog.set_level(logging.WARNING, logger=ip_resolver.__name__)

    def said() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]

    return said


def _look_up(times: int, host: str, forwarded: str | None = None) -> None:
    for _ in range(times):
        get_client_ip(_request(host, forwarded))


def test_clients_that_all_arrive_from_the_gateway_are_warned_of_once(warnings) -> None:
    _look_up(3 * ENOUGH, GATEWAY)

    (said,) = warnings()
    assert GATEWAY in said
    assert "MEDIAMAN_TRUSTED_PROXIES" in said
    assert "bridge network" in said


def test_one_lookup_short_of_the_threshold_gives_no_warning(warnings) -> None:
    _look_up(ENOUGH - 1, GATEWAY)

    assert warnings() == []


def test_a_client_from_another_private_address_means_no_warning(warnings) -> None:
    get_client_ip(_request("192.168.1.20"))
    _look_up(3 * ENOUGH, GATEWAY)

    assert warnings() == []


def test_clients_from_a_public_address_give_no_warning(warnings) -> None:
    _look_up(3 * ENOUGH, "93.184.216.34", forwarded="198.51.100.7")

    assert warnings() == []


def test_one_device_that_is_not_the_gateway_gives_no_warning(warnings) -> None:
    _look_up(3 * ENOUGH, "192.168.1.20")

    assert warnings() == []


def test_lookups_from_inside_the_container_are_not_counted(warnings) -> None:
    for _ in range(ENOUGH):
        get_client_ip(_request("127.0.0.1"))
        get_client_ip(_request(GATEWAY))

    assert len(warnings()) == 1


def test_a_gateway_listed_as_a_trusted_proxy_is_not_warned_of(monkeypatch, warnings) -> None:
    monkeypatch.setenv("MEDIAMAN_TRUSTED_PROXIES", GATEWAY)
    clear_cache()
    _look_up(3 * ENOUGH, GATEWAY)

    assert warnings() == []


def test_an_unlisted_proxy_that_forwards_every_client_is_warned_of_once(warnings) -> None:
    _look_up(3 * ENOUGH, PROXY, forwarded="198.51.100.7")

    (said,) = warnings()
    assert PROXY in said
    assert "MEDIAMAN_TRUSTED_PROXIES" in said
    assert "bridge network" not in said


def test_the_default_gateway_is_read_from_the_route_table(tmp_path) -> None:
    table = tmp_path / "route"
    table.write_text(
        "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n"
        "eth0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\n"
        "eth0\t00000000\t010011AC\t0003\t0\t0\t0\t00000000\n"
    )
    assert read_route_table(str(table)) == GATEWAY
    assert read_route_table(str(tmp_path / "missing")) is None
