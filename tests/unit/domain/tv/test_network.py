"""Which addresses of a TV and a phone count as one network."""

from __future__ import annotations

from ipaddress import ip_address

import pytest

from mediaman.domain.tv.network import same_network
from mediaman.platform.rate_limit.ip_resolver import Seen


def _public(address: str) -> Seen:
    return Seen(ip_address(address), direct=False)


def _private(address: str) -> Seen:
    return Seen(ip_address(address), direct=True)


@pytest.mark.parametrize(
    ("tv", "phone", "same"),
    [
        (_public("1.1.1.1"), _public("1.1.1.1"), True),
        (_public("1.1.1.1"), _public("1.1.1.2"), False),
        (_public("2606:4700:4700::1111"), _public("2606:4700:4700:0:1::2"), True),
        (_public("2606:4700:4700::1111"), _public("2606:4700:4700:1::1111"), False),
        (_private("192.168.1.30"), _private("192.168.1.20"), True),
        (_private("192.168.1.30"), _private("192.168.2.20"), False),
        (_private("192.168.1.30"), _private("192.168.1.30"), False),
        (_private("fd00::1"), _private("fd00::2"), True),
        (_private("fd00::1"), _private("fd00:0:0:1::2"), False),
        (_public("1.1.1.1"), _private("192.168.1.20"), False),
        (_public("1.1.1.1"), _public("2606:4700:4700::1111"), False),
        (None, _public("1.1.1.1"), False),
        (_public("1.1.1.1"), None, False),
        (None, None, False),
    ],
)
def test_one_network(tv, phone, same):
    assert same_network(tv, phone) is same
    assert same_network(phone, tv) is same
