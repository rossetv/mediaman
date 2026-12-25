"""Client-IP resolution respecting trusted-proxy forwarded headers.

Contains ``get_client_ip``, the XFF / X-Real-IP / CF-Connecting-IP parsing, and
the trusted-proxy allowlist logic, and the once-only warning given when every
client arrives from one address: the network gateway, a local network's own
address or an unlisted proxy.

Cloudflare-specific note
------------------------
``cf-connecting-ip`` is honoured ONLY when the direct peer is in the
*Cloudflare* allowlist (``MEDIAMAN_CLOUDFLARE_PROXIES``), which is
deliberately separate from the general trusted-proxy allowlist
(``MEDIAMAN_TRUSTED_PROXIES``). A non-Cloudflare proxy can trivially
forge ``cf-connecting-ip``; trusting it without verifying the peer is
actually Cloudflare would let any trusted proxy spoof arbitrary client
IPs and bypass per-IP rate limits. Operators who terminate behind
Cloudflare must populate ``MEDIAMAN_CLOUDFLARE_PROXIES`` with the
published Cloudflare IP ranges.
"""

from __future__ import annotations

import functools
import ipaddress
import logging
import os
import threading
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from typing import NamedTuple, Protocol

from starlette.requests import Request


class _AddressLike(Protocol):
    @property
    def host(self) -> str: ...


class _HeaderLines(Protocol):
    def __contains__(self, name: object, /) -> bool: ...

    def getlist(self, key: str) -> list[str]: ...


class _HasClientAndHeaders(Protocol):
    """Minimal structural interface for an HTTP request object.

    ``get_client_ip`` only ever reads ``request.client.host``, asks whether a
    header is there and calls ``request.headers.getlist(...)``; this Protocol
    captures exactly that surface so the function stays decoupled from any
    specific web framework at static-analysis time.  FastAPI's ``Request``,
    Starlette's ``Request``, and any test double with the same shape all
    satisfy it structurally.
    """

    @property
    def client(self) -> _AddressLike | None: ...

    @property
    def headers(self) -> _HeaderLines: ...


logger = logging.getLogger(__name__)

# Sentinel returned when no peer address could be determined. Centralised
# so callers comparing against it don't sprinkle a magic string.
_UNKNOWN_PEER = "unknown"

#: Where the server keeps who really connected, before proxy headers replace ``request.client``.
SOCKET_PEER = "mediaman.socket_peer"
_FORWARDING_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip", "cf-connecting-ip")
# Not ``is_private``, which is also true for loopback, link-local and documentation ranges.
_HOME_NETWORKS = tuple(
    ipaddress.ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


def _unmap_network(net: IPv4Network | IPv6Network) -> IPv4Network | IPv6Network:
    """Rewrite an IPv4-mapped IPv6 network (prefix >= 96) as its IPv4 equivalent.

    Peers are unmapped before the trust check, so a mapped-form entry would
    otherwise never match.
    """
    if isinstance(net, IPv6Network) and net.prefixlen >= 96:
        mapped = net.network_address.ipv4_mapped
        if mapped is not None:
            return IPv4Network((mapped, net.prefixlen - 96))
    return net


def both_spellings(trusted: str) -> list[str]:
    """The comma-separated *trusted* networks, each IPv4 one also in its IPv4-mapped form.

    For uvicorn, which compares a peer with the list as it arrives.
    """
    spellings: list[str] = []
    for token in trusted.split(","):
        net = _unmap_network(ipaddress.ip_network(token))
        spellings.append(str(net))
        if isinstance(net, IPv4Network):
            spellings.append(f"::ffff:{net.network_address}/{96 + net.prefixlen}")
    return spellings


def trusts_every_address(net: IPv4Network | IPv6Network) -> bool:
    """Return True when *net* matches every address, in any spelling.

    Covers ``0.0.0.0/0``, ``::/0``, ``0.0.0.0/0.0.0.0`` and the mapped
    ``::ffff:0.0.0.0/96``.
    """
    return _unmap_network(net).prefixlen == 0


# Widest trusted range accepted: a network shorter than this covers too much
# of the address space to be a plausible set of proxies.
MIN_TRUSTED_PREFIX_V4 = 8
MIN_TRUSTED_PREFIX_V6 = 7


def trusts_too_much(net: IPv4Network | IPv6Network) -> bool:
    """Return True when *net*, once unmapped, is wider than IPv4 /8 or IPv6 /7."""
    net = _unmap_network(net)
    limit = MIN_TRUSTED_PREFIX_V4 if isinstance(net, IPv4Network) else MIN_TRUSTED_PREFIX_V6
    return net.prefixlen < limit


def _parse_proxy_env(env_var: str) -> list[IPv4Network | IPv6Network]:
    """Parse a comma-separated CIDR/IP list from *env_var*.

    Returns an empty list and logs CRITICAL when the literal ``*`` or a
    network matching every address (prefix length 0) is present — a wildcard would let any peer spoof forwarded headers and
    completely bypass per-IP rate limiting. Invalid CIDR entries are
    skipped with a WARNING so misconfiguration is loud.
    """
    raw = os.environ.get(env_var, "").strip()
    if not raw:
        return []

    networks: list[IPv4Network | IPv6Network] = []
    for token in raw.split(","):
        token = token.strip()
        if not token:
            continue
        if token == "*":
            logger.critical(
                "%s contains the literal wildcard '*'; refusing to trust "
                "any proxy. Set explicit CIDR ranges instead — a wildcard "
                "would allow spoofed forwarded headers from any peer and "
                "bypass per-IP rate limiting.",
                env_var,
            )
            return []
        try:
            net = ipaddress.ip_network(token, strict=False)
        except ValueError:
            logger.warning(
                "%s contains invalid CIDR/IP entry %r; skipping. Fix the "
                "configuration to silence this warning.",
                env_var,
                token,
            )
            continue
        if trusts_every_address(net):
            logger.critical(
                "%s contains %r, which matches every address; discarding "
                "the whole list for client-IP resolution. A catch-all is "
                "never accepted: list explicit proxy IPs or CIDR ranges "
                "instead.",
                env_var,
                token,
            )
            return []
        if trusts_too_much(net):
            logger.critical(
                "%s contains %r, which is wider than IPv4 /%d or IPv6 /%d; skipping it.",
                env_var,
                token,
                MIN_TRUSTED_PREFIX_V4,
                MIN_TRUSTED_PREFIX_V6,
            )
            continue
        networks.append(_unmap_network(net))
    return networks


@functools.lru_cache(maxsize=1)
def _trusted_proxies_cached() -> tuple[IPv4Network | IPv6Network, ...]:
    return tuple(_parse_proxy_env("MEDIAMAN_TRUSTED_PROXIES"))


@functools.lru_cache(maxsize=1)
def _cloudflare_proxies_cached() -> tuple[IPv4Network | IPv6Network, ...]:
    return tuple(_parse_proxy_env("MEDIAMAN_CLOUDFLARE_PROXIES"))


def trusted_proxies() -> list[IPv4Network | IPv6Network]:
    """Return the list of trusted proxy networks from MEDIAMAN_TRUSTED_PROXIES.

    Result is cached; call ``clear_cache`` after changing the env var
    (tests do this via ``monkeypatch``).
    """
    return list(_trusted_proxies_cached())


def cloudflare_proxies() -> list[IPv4Network | IPv6Network]:
    """Return the list of Cloudflare proxy networks from MEDIAMAN_CLOUDFLARE_PROXIES.

    Defaults to empty — without an explicit Cloudflare allowlist, the
    ``cf-connecting-ip`` header is *never* honoured, even if the peer is
    in the generic trusted-proxy list. This prevents non-Cloudflare
    proxies from spoofing arbitrary client IPs via a Cloudflare-only
    header.
    """
    return list(_cloudflare_proxies_cached())


def clear_cache() -> None:
    """Drop cached env-var parses and start watching for a shared address again.

    Tests call this after monkeypatch.
    """
    global _shared_lookups, _shared_forwarded, _shared_watched
    _trusted_proxies_cached.cache_clear()
    _cloudflare_proxies_cached.cache_clear()
    _default_gateway.cache_clear()
    _local_network_addresses.cache_clear()
    with _shared_lock:
        _shared_peers.clear()
        _shared_lookups = 0
        _shared_forwarded = False
        _shared_watched = False


def _read_default_gateway(route_table: str = "/proc/net/route") -> str | None:
    """The IPv4 default gateway in a Linux route table, or None without one."""
    try:
        with open(route_table, encoding="ascii") as table:
            for line in table:
                fields = line.split()
                if len(fields) > 2 and fields[1] == "00000000":
                    # The kernel writes the address as little-endian hex.
                    return str(IPv4Address(bytes.fromhex(fields[2])[::-1]))
    except (OSError, ValueError):
        return None
    return None


@functools.lru_cache(maxsize=1)
def _default_gateway() -> str | None:
    return _read_default_gateway()


def _read_local_network_addresses(route_table: str = "/proc/net/route") -> frozenset[str]:
    """The own addresses of the IPv4 networks a Linux route table reaches directly."""
    addresses: set[str] = set()
    try:
        with open(route_table, encoding="ascii") as table:
            for line in table:
                fields = line.split()
                if len(fields) < 8 or fields[2] != "00000000" or fields[7] == "00000000":
                    continue
                try:
                    network = IPv4Network(
                        (
                            IPv4Address(bytes.fromhex(fields[1])[::-1]),
                            str(IPv4Address(bytes.fromhex(fields[7])[::-1])),
                        ),
                        strict=False,
                    )
                except ValueError:
                    continue
                # A /31 or /32 holds devices' own addresses and no network's.
                if network.prefixlen < 31:
                    addresses.add(str(network.network_address))
    except (OSError, ValueError):
        return frozenset()
    return frozenset(addresses)


@functools.lru_cache(maxsize=1)
def _local_network_addresses() -> frozenset[str]:
    return _read_local_network_addresses()


# How many client lookups in a row from one address it takes to warn.
_SHARED_LOOKUPS = 20
_shared_lock = threading.Lock()
_shared_peers: list[str] = []
_shared_lookups = 0
_shared_forwarded = False
_shared_watched = False

_SHARED_WARNING = (
    "Every client so far has reached mediaman from %s, not from their own addresses, so "
    "they share rate limits: one person’s failed sign-ins lock everyone out. If a reverse "
    "proxy sits there, list it in MEDIAMAN_TRUSTED_PROXIES. If mediaman runs in a "
    "container, run it with host networking so each client’s own address reaches it."
)


def _joined(addresses: list[str]) -> str:
    return " and ".join(filter(None, (", ".join(addresses[:-1]), addresses[-1])))


def _watch_for_shared_address(peer: str | None, trusted: bool, forwarded: bool) -> None:
    """Warn once when the first private-address clients all reach us from one address.

    That address is the network gateway, or a network's own address, behind a
    container network that rewrites source addresses (a Docker bridge, for
    one), or a reverse proxy missing from the trusted list. Either way every
    client shares one address and one set of rate limits. A container on more
    than one network can hand clients over as each network's own address, so
    several of those still count as one shared address. Clients from public
    or trusted addresses say nothing of it either way, so they are passed over.
    """
    global _shared_lookups, _shared_forwarded, _shared_watched
    if _shared_watched or not peer or trusted:
        return
    try:
        addr = unmap_ipv4(ipaddress.ip_address(peer))
    except ValueError:
        return
    if addr.is_loopback or not addr.is_private:
        return
    gateway = _default_gateway()
    networks = _local_network_addresses()
    with _shared_lock:
        if _shared_watched:
            return
        address = str(addr)
        if address not in _shared_peers:
            if _shared_peers and not all(seen in networks for seen in (*_shared_peers, address)):
                _shared_watched = True
                return
            _shared_peers.append(address)
        _shared_lookups += 1
        _shared_forwarded = _shared_forwarded or forwarded
        if _shared_lookups < _SHARED_LOOKUPS:
            return
        _shared_watched = True
        gateway_only = all(seen == gateway for seen in _shared_peers)
        if not (_shared_forwarded or gateway_only or all(s in networks for s in _shared_peers)):
            # One device on the network so far, which is no cause for alarm.
            return
        addresses = _joined(_shared_peers)
    logger.warning(_SHARED_WARNING, addresses)


def unmap_ipv4(addr: IPv4Address | IPv6Address) -> IPv4Address | IPv6Address:
    """Return the IPv4 address inside an IPv4-mapped IPv6 one, else *addr* itself.

    A dual-stack bind hands IPv4 clients over as ``::ffff:a.b.c.d``; without
    this they would all fall in one IPv6 bucket and never match IPv4 proxies.
    """
    if isinstance(addr, IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def _ip_in_networks(ip: str, networks: list[IPv4Network | IPv6Network]) -> bool:
    if not ip or not networks:
        return False
    try:
        addr = unmap_ipv4(ipaddress.ip_address(ip))
    except ValueError:
        return False
    return any(addr in net for net in networks)


def peer_is_trusted(peer: str | None, trusted: list[IPv4Network | IPv6Network]) -> bool:
    if not peer:
        return False
    return _ip_in_networks(peer, trusted)


def _only_line(headers: _HeaderLines, name: str) -> str:
    """The header *name*, or "" where it came on several lines: which to believe is unknown."""
    lines = headers.getlist(name)
    return lines[0] if len(lines) == 1 else ""


# rationale: the function
# is a single security decision tree: peer trust check → CF header → XFF
# chain → X-Real-IP → peer fallback. Splitting individual header checks
# into private helpers would distribute the trust-hierarchy logic across
# multiple call sites, making it harder to audit that every path applies
# the correct trust checks in the correct order.
def get_client_ip(
    request: _HasClientAndHeaders,
    *,
    quiet: bool = False,
) -> str:
    """Extract the real client IP, respecting forwarded headers only from trusted proxies.

    *quiet* is for a caller that only reads the address, as a log line does: it is not counted
    towards the shared-address warning and says nothing of a bad header.
    """
    peer = request.client.host if request.client else None
    trusted = trusted_proxies()
    peer_trusted = peer_is_trusted(peer, trusted)
    if not quiet:
        _watch_for_shared_address(peer, peer_trusted, "x-forwarded-for" in request.headers)
    if not peer_trusted:
        return peer or _UNKNOWN_PEER

    # cf-connecting-ip is honoured ONLY when the peer is in the
    # *Cloudflare* allowlist — see module docstring for the security
    # rationale. An empty MEDIAMAN_CLOUDFLARE_PROXIES means the header is
    # never trusted, regardless of MEDIAMAN_TRUSTED_PROXIES.
    cf_ip = _only_line(request.headers, "cf-connecting-ip")
    if cf_ip:
        cf_networks = cloudflare_proxies()
        if peer_is_trusted(peer, cf_networks):
            cf_ip = cf_ip.strip()
            try:
                ipaddress.ip_address(cf_ip)
                return cf_ip
            except ValueError:
                logger.debug(
                    "rate_limit.ip_resolver: invalid cf-connecting-ip %r from peer %s; ignoring",
                    cf_ip,
                    peer,
                )

    # A proxy may add its own line rather than append to one already there.
    forwarded = ",".join(request.headers.getlist("x-forwarded-for"))
    if forwarded:
        raw_entries = [part.strip() for part in forwarded.split(",") if part.strip()]
        valid_entries: list[str] = []
        for entry in raw_entries:
            try:
                ipaddress.ip_address(entry)
            except ValueError:
                if not quiet:
                    logger.warning(
                        "x-forwarded-for contains non-IP entry %r from peer %s; skipping.",
                        entry,
                        peer,
                    )
                continue
            valid_entries.append(entry)

        for ip in reversed(valid_entries):
            if not _ip_in_networks(ip, trusted):
                return ip

        # Every entry parsed and was inside the trusted allowlist. This
        # is suspicious: it usually means the proxy chain is misconfigured
        # (e.g. operator listed every internal hop including the client's
        # own subnet) or a proxy is double-counting itself. Either way the
        # client identity is unknown and we'd be silently rate-limiting
        # the wrong actor — surface it loudly.
        if valid_entries and not quiet:
            logger.warning(
                "x-forwarded-for chain %r from peer %s has no untrusted "
                "entries; falling back to peer. This usually indicates a "
                "misconfigured trusted-proxy list.",
                valid_entries,
                peer,
            )
        return peer or _UNKNOWN_PEER

    x_real = _only_line(request.headers, "x-real-ip")
    if x_real:
        x_real = x_real.strip()
        try:
            ipaddress.ip_address(x_real)
            return x_real
        except ValueError:
            logger.debug(
                "rate_limit.ip_resolver: invalid x-real-ip %r from peer %s; ignoring",
                x_real,
                peer,
            )

    return peer or _UNKNOWN_PEER


class Seen(NamedTuple):
    """An address that is a device's own, as far as this server can know."""

    address: IPv4Address | IPv6Address
    #: It connected to mediaman itself, through no proxy.
    direct: bool


def _address(value: str | None) -> IPv4Address | IPv6Address | None:
    try:
        return unmap_ipv4(ipaddress.ip_address((value or "").strip()))
    except ValueError:
        return None


def seen_address(request: Request) -> Seen | None:
    """The caller's address, or None where it may be a proxy's or a gateway's, or anyone's say-so.

    Stricter than ``get_client_ip``, which answers with the best address it has.
    """
    client = request.scope.get(SOCKET_PEER, request.scope.get("client"))
    peer = client[0] if client else None
    trusted = trusted_proxies()
    if peer_is_trusted(peer, trusted):
        used = _address(get_client_ip(request, quiet=True))
        if used is None or not used.is_global:
            return None
        # A proxy's own address: no header named one past it.
        if _ip_in_networks(str(used), [*trusted, *cloudflare_proxies()]):
            return None
        # Disagreement means there is a hop that the address used does not see past.
        cloudflare = request.headers.getlist("cf-connecting-ip")
        if cloudflare and [_address(line) for line in cloudflare] != [used]:
            return None
        return Seen(used, direct=False)
    if any(header in request.headers for header in _FORWARDING_HEADERS):
        return None
    address = _address(peer)
    if address is None:
        return None
    if address.is_global:
        return Seen(address, direct=True)
    if not any(address in net for net in _HOME_NETWORKS):
        return None
    if str(address) == _default_gateway() or str(address) in _local_network_addresses():
        return None
    return Seen(address, direct=True)
