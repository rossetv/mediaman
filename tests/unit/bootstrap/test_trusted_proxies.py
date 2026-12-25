"""The uvicorn forwarded-allow-ips list must drop catch-all networks."""

from __future__ import annotations

import pytest

from mediaman.bootstrap.validators import sanitise_trusted_proxies

_CATCH_ALL = ["*", "0.0.0.0/0", "::/0", "::ffff:0.0.0.0/96", "0.0.0.0/0.0.0.0", "::0/0"]


@pytest.mark.parametrize("entry", _CATCH_ALL)
def test_catch_all_entry_is_dropped(entry):
    assert sanitise_trusted_proxies(f"10.0.0.0/8,{entry}") == "10.0.0.0/8"


@pytest.mark.parametrize(
    ("entry", "passed_on"),
    [
        ("172.18.0.5/16", "172.18.0.0/16"),
        ("2001:db8::5/32", "2001:db8::/32"),
        ("172.18.0.0/16", "172.18.0.0/16"),
        ("172.18.0.5", "172.18.0.5"),
        ("2001:db8::5", "2001:db8::5"),
    ],
)
def test_network_is_passed_on_in_the_form_uvicorn_reads_as_one(entry, passed_on):
    assert sanitise_trusted_proxies(entry) == passed_on


def test_specific_networks_are_kept():
    assert sanitise_trusted_proxies("10.0.0.0/8, 192.168.1.5") == "10.0.0.0/8,192.168.1.5"
