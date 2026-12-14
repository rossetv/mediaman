"""The setup code: printed in the log at a start with no users, typed on the welcome step.

It proves the person at the browser can read the server's log. It lives only in this process's
memory, and dies when the first account is made, when the setup window closes, or after
`MAX_WRONG` wrong tries in total (counted for everyone, since behind a proxy all share one
address). A restart makes a new one.
"""

from __future__ import annotations

import hmac
import logging
import secrets
import threading
import time
from typing import Literal

logger = logging.getLogger(__name__)

#: Crockford's base32: no I, L, O or U, so what is read aloud or retyped is not mistaken.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 8
MAX_WRONG = 10
_REMIND_SECONDS = 60

_lock = threading.Lock()
_code: str | None = None
_wrong = 0
_port = 8282
_last_logged = 0.0

Checked = Literal["ok", "wrong", "spent"]


def _new_code() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(CODE_LENGTH))


def formatted(code: str) -> str:
    """*code* as it is shown: two groups of four, joined by a dash."""
    return f"{code[:4]}-{code[4:]}"


def normalise(typed: str) -> str:
    """*typed* as the code it means: capitals, no dashes or spaces, O read as 0 and I or L as 1."""
    kept = "".join(ch for ch in typed.upper() if ch not in "- \t")
    return kept.translate(str.maketrans("OIL", "011"))


def _log_banner(code: str) -> None:
    global _last_logged
    _last_logged = time.monotonic()
    rule = "=" * 72
    logger.warning(
        "\n%s\nmediaman is ready to set up. Open http://<this machine's address>:<the port you "
        "published> and type this setup code: %s\n"
        "(mediaman itself listens on port %s.) It works for 30 minutes; restart mediaman for a new "
        "one.\n%s",
        rule,
        formatted(code),
        _port,
        rule,
    )


def issue(port: int) -> str:
    """Make a new code, forget any wrong tries, and print it in the log; return it."""
    global _code, _wrong, _port
    with _lock:
        _code = _new_code()
        _wrong = 0
        _port = port
        _log_banner(_code)
        return _code


def remind() -> None:
    """Print the live code again, at most once a minute, in case the log has scrolled past it."""
    with _lock:
        if _code is not None and time.monotonic() - _last_logged >= _REMIND_SECONDS:
            _log_banner(_code)


def is_live() -> bool:
    return _code is not None


def kill() -> None:
    global _code
    with _lock:
        _code = None


def check(typed: str) -> Checked:
    """Whether *typed* is the live code; a wrong try counts, and the last allowed one spends it."""
    global _code, _wrong
    with _lock:
        if _code is None:
            return "spent"
        if hmac.compare_digest(normalise(typed).encode(), _code.encode()):
            return "ok"
        _wrong += 1
        if _wrong >= MAX_WRONG:
            _code = None
            logger.warning("setup.code_spent after %d wrong tries; restart for a new code", _wrong)
            return "spent"
        return "wrong"


def tries_left() -> int:
    with _lock:
        return MAX_WRONG - _wrong if _code is not None else 0
