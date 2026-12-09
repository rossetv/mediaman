"""The previous ``MEDIAMAN_SECRET_KEY``, accepted alongside the current one while a key is rotated.

Every encrypt and sign uses the current key, which callers pass in as they always have.
Decrypting a setting and checking a signed token fall back to the previous key held here,
so stored secrets and links mailed before the rotation keep working until the operator
removes ``MEDIAMAN_SECRET_KEY_PREVIOUS``.

rationale: the current key reaches several hundred call sites as a plain ``secret_key``
argument. Threading a second key through every one of them would touch most of the
codebase for a value that is fixed for the life of the process, so the previous key is
set once at startup (by the lifespan, from mediaman.config.Config) and read here by
mediaman.crypto.aes and mediaman.crypto.tokens only.
"""

from __future__ import annotations

# Set once at startup and only read afterwards; rebinding one module global is
# atomic, so no lock is needed.
_previous_secret_key: str | None = None


def set_previous_secret_key(previous: str | None) -> None:
    """Accept *previous* as well as the current key from now on; ``None`` stops accepting one.

    Called once at startup. Passing ``None`` (or an empty string) clears it, so a
    restart without ``MEDIAMAN_SECRET_KEY_PREVIOUS`` stops honouring the old key.
    """
    global _previous_secret_key
    _previous_secret_key = previous or None


def previous_secret_key() -> str | None:
    """Return the previous key set at startup, or ``None`` when no rotation is under way."""
    return _previous_secret_key
