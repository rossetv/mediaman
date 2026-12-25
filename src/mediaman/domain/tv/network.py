"""Whether a TV and a phone are on the same network, from the addresses mediaman saw."""

from __future__ import annotations

import ipaddress

from mediaman.platform.rate_limit.ip_resolver import Seen


def same_network(tv: Seen | None, phone: Seen | None) -> bool:
    """True only where both addresses are known and show one home; not knowing is another network.

    A public IPv4 address must be the same one: its neighbours belong to other people.
    """
    if tv is None or phone is None or tv.address.version != phone.address.version:
        return False
    a, b = tv.address, phone.address
    if a.is_global or b.is_global:
        if not (a.is_global and b.is_global):
            return False
        return a == b if a.version == 4 else _share(a, b, 64)
    # Two private addresses: one and the same may be something that stands for many.
    if not (tv.direct and phone.direct) or a == b:
        return False
    return _share(a, b, 24 if a.version == 4 else 64)


def _share(
    a: ipaddress.IPv4Address | ipaddress.IPv6Address,
    b: ipaddress.IPv4Address | ipaddress.IPv6Address,
    prefix: int,
) -> bool:
    return b in ipaddress.ip_network(f"{a}/{prefix}", strict=False)
