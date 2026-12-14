"""Who may create the first account: nobody has yet, at an address and not a name (unless the
name is in ``MEDIAMAN_ALLOWED_HOSTS``), within 30 minutes of the start that found no users, from
the home network and not through a proxy mediaman was not told to trust, and with the setup code
still live.
"""

from __future__ import annotations

import ipaddress
import os
import sqlite3
import time
from typing import TYPE_CHECKING, Literal

from mediaman.services.rate_limit import get_client_ip, peer_is_trusted, trusted_proxies
from mediaman.services.rate_limit.ip_resolver import unmap_ipv4
from mediaman.services.setup import code

if TYPE_CHECKING:
    from starlette.requests import Request

WINDOW_SECONDS = 30 * 60

_HOME_NETWORKS = tuple(
    ipaddress.ip_network(net)
    for net in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        # Carrier-grade NAT, which Tailscale uses.
        "100.64.0.0/10",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)

#: Headers that say the request came through a proxy.
_FORWARD_HEADERS = ("x-forwarded-for", "forwarded", "cf-connecting-ip", "x-real-ip")

#: Why an account cannot be made from here now: someone already has one, the page was opened by
#: a name mediaman was not told of, the request is not from the home network, the window has
#: closed, or the code is spent.
Refusal = Literal["taken", "host", "away", "closed", "spent"]

_opened_at: float | None = None


def open_window(port: int) -> None:
    """Open the setup window from now and print a new setup code; called at a start with no users."""
    global _opened_at
    _opened_at = time.monotonic()
    code.issue(port)


def window_open() -> bool:
    if _opened_at is not None and time.monotonic() - _opened_at < WINDOW_SECONDS:
        return True
    # The code dies with the window, so a reminder never prints one that no longer works.
    code.kill()
    return False


def has_users(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM admin_users LIMIT 1").fetchone() is not None


def _at_home(address: str | None) -> bool:
    if not address:
        return False
    try:
        addr = unmap_ipv4(ipaddress.ip_address(address))
    except ValueError:
        return False
    return any(addr in net for net in _HOME_NETWORKS)


def _allowed_names() -> list[str]:
    raw = os.environ.get("MEDIAMAN_ALLOWED_HOSTS", "")
    # A bare "*" allows any Host, which is what this check is for refusing.
    return [h for h in (part.strip().lower() for part in raw.split(",")) if h and h != "*"]


def host_allowed(request: Request) -> bool:
    """Whether *request* was sent to an IP address, ``localhost`` or an allowed name.

    A page opened by any other name may be a site that rebound its own name to this machine, and
    the CSRF check, which compares Origin with Host, cannot tell it from mediaman.
    """
    host = (request.url.hostname or "").lower()
    if host == "localhost":
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    return any(
        host == name or (name.startswith("*.") and host.endswith(name[1:]))
        for name in _allowed_names()
    )


def from_home(request: Request) -> bool:
    """Whether *request* comes from the home network.

    The direct peer decides, never a header; through a trusted proxy, the client address it
    reports must be at home too. A forwarded header from any other peer is refused, since every
    visitor through that proxy would otherwise look like the proxy's own private address.
    """
    peer = request.client.host if request.client else None
    if peer_is_trusted(peer, trusted_proxies()):
        return _at_home(get_client_ip(request, quiet=True))
    headers = request.headers
    if any(name in headers for name in _FORWARD_HEADERS):
        return False
    return _at_home(peer)


def refusal(conn: sqlite3.Connection, request: Request) -> Refusal | None:
    """Why the first account cannot be made from *request* now, or None when it can."""
    if has_users(conn):
        return "taken"
    if not host_allowed(request):
        return "host"
    if not from_home(request):
        return "away"
    if not window_open():
        return "closed"
    if not code.is_live():
        return "spent"
    return None
