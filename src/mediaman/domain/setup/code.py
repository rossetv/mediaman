"""The setup code: printed in the log at a start with no users, typed on the welcome step.

It proves the person at the browser can read the server's log. It lives only in this process's
memory, and dies when the first account is made or when the setup window closes. One address
(an IPv6 /64) may try `MAX_WRONG_PER_ADDRESS` wrong codes a minute; `MAX_WRONG` wrong tries from
everyone together spend the code, and a new one is printed `RENEW_SECONDS` later, so a
stranger's guesses cannot keep the owner out until a restart. With 40-bit codes, a 30-minute
window and that cap, a guess lands about once in 3e-8.
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import secrets
import threading
import time
from typing import Literal

from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.rate_limit.ip_resolver import unmap_ipv4

logger = logging.getLogger(__name__)

#: Crockford's base32: no I, L, O or U, so what is read aloud or retyped is not mistaken.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 8
MAX_WRONG = 1000
MAX_WRONG_PER_ADDRESS = 5
RENEW_SECONDS = 60
_REMIND_SECONDS = 60

#: Keyed by `_client`: the whole home network shares one /24, so IPv4 is not folded into it.
_per_address = RateLimiter(MAX_WRONG_PER_ADDRESS, 60, key="actor")

_lock = threading.Lock()
_code: str | None = None
_wrong = 0
_port = 8282
_last_logged = 0.0
#: When the code was spent by wrong tries; None when it is live or was killed.
_spent_at: float | None = None

Checked = Literal["ok", "wrong", "spent", "slow"]


def _new_code() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(CODE_LENGTH))


def formatted(code: str) -> str:
    """*code* as it is shown: two groups of four, joined by a dash."""
    return f"{code[:4]}-{code[4:]}"


def normalise(typed: str) -> str:
    """*typed* as the code it means: capitals, no dashes or spaces, O read as 0 and I or L as 1."""
    kept = "".join(ch for ch in typed.upper() if ch not in "- \t")
    return kept.translate(str.maketrans("OIL", "011"))


def _client(address: str) -> str:
    """*address* as the client it counts as: an IPv4 address as it is, an IPv6 one as its /64."""
    try:
        ip = unmap_ipv4(ipaddress.ip_address(address))
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def _log_banner(code: str) -> None:
    global _last_logged
    _last_logged = time.monotonic()
    rule = "=" * 72
    logger.warning(
        "\n%s\nmediaman is ready to set up. Open http://<this machine's address>:<the port you "
        "published> and type this setup code: %s\n"
        "(mediaman itself listens on port %s.) It works until 30 minutes after mediaman started; "
        "restart mediaman for a new one.\n%s",
        rule,
        formatted(code),
        _port,
        rule,
    )


def _replace() -> str:
    global _code, _wrong, _spent_at
    _code = _new_code()
    _wrong = 0
    _spent_at = None
    _log_banner(_code)
    return _code


def _renew_if_due() -> None:
    """Replace a code spent by wrong tries once the pause after it is over. Called under the lock."""
    if _code is None and _spent_at is not None and time.monotonic() - _spent_at >= RENEW_SECONDS:
        _replace()


def issue(port: int) -> str:
    """Make a new code, forget any wrong tries, and print it in the log; return it."""
    global _port
    with _lock:
        _port = port
        return _replace()


def remind() -> None:
    """Print the live code again, at most once a minute, in case the log has scrolled past it."""
    with _lock:
        _renew_if_due()
        if _code is not None and time.monotonic() - _last_logged >= _REMIND_SECONDS:
            _log_banner(_code)


def is_live() -> bool:
    with _lock:
        _renew_if_due()
        return _code is not None


def kill() -> None:
    global _code, _spent_at
    with _lock:
        _code = None
        _spent_at = None


def check(typed: str, address: str) -> Checked:
    """Whether *typed*, sent from *address*, is the live code.

    A wrong try counts against *address* and against everyone; ``slow`` says *address* has
    used its tries for the minute, and the try that reaches `MAX_WRONG` spends the code.
    """
    global _code, _wrong, _spent_at
    with _lock:
        _renew_if_due()
        if _code is None:
            return "spent"
        client = _client(address)
        counted_at = _per_address.reserve(client)
        if counted_at is None:
            return "slow"
        if hmac.compare_digest(normalise(typed).encode(), _code.encode()):
            _per_address.release(client, counted_at)
            return "ok"
        _wrong += 1
        if _wrong >= MAX_WRONG:
            _code = None
            _spent_at = time.monotonic()
            logger.warning(
                "setup.code_spent after %d wrong tries; a new code follows in %d seconds",
                _wrong,
                RENEW_SECONDS,
            )
            return "spent"
        return "wrong"


def tries_left(address: str | None = None) -> int:
    """How many wrong codes may still be typed before the code is spent, and for *address* no
    more than it has left this minute."""
    with _lock:
        _renew_if_due()
        left = MAX_WRONG - _wrong if _code is not None else 0
    return left if address is None else min(left, _per_address.remaining(_client(address)))


def retry_after(address: str) -> int:
    """Whole seconds until a ``slow`` *address* may try again."""
    return _per_address.retry_after(_client(address))
