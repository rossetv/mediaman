"""AES canary preflight.

Owns the second step of startup. After the DB is open, validate the
``MEDIAMAN_SECRET_KEY`` against the persisted canary so a key mismatch
refuses to spawn background jobs that would silently fail. A canary still
under ``MEDIAMAN_SECRET_KEY_PREVIOUS`` passes with a warning to run
``mediaman-rotate-key``, since every setting still reads through it. The canary
verdict is stashed on ``app.state.canary_ok``; downstream
mediaman.bootstrap.scan_jobs.bootstrap_scheduling reads the flag
and refuses to start the scheduler when it is false.

The web UI remains accessible regardless, so an admin can still log in
and re-enter the secret when a mismatch is detected.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI

    from mediaman.config import Config

logger = logging.getLogger(__name__)


def bootstrap_crypto(app: FastAPI, config: Config) -> None:
    """Accept the previous key, if set, then run the AES canary check and stash its verdict.

    The verdict goes on ``app.state.canary_ok``.

    Does NOT refuse to start on a mismatch — the admin must still be
    able to log in to re-enter secrets. The downstream
    bootstrap_scheduling reads the flag and refuses to start the
    scheduler when the canary failed.

    The canary state is initialised to ``False`` and only flipped to
    ``True`` after is_canary_valid returns a positive result. A
    crypto or DB failure leaves the flag at its fail-closed default.
    ``ImportError`` / ``ModuleNotFoundError`` are intentionally NOT caught
    here — a missing module is a deployment bug that must crash bootstrap
    immediately rather than masquerade as a silent key-mismatch outage
    (see incident c089474: 13-day scheduler outage caused by a stale import
    that was swallowed as a false canary failure).
    """
    from mediaman.crypto import set_previous_secret_key

    # Before anything reads a setting or checks a token: both fall back to it.
    set_previous_secret_key(config.secret_key_previous)
    if config.secret_key_previous:
        logger.warning(
            "MEDIAMAN_SECRET_KEY_PREVIOUS is set: links and settings made under the old "
            "key are still accepted. Remove it once the rotation is done; see the install "
            "guide."
        )

    canary_ok = False
    try:
        from mediaman.core.audit import security_event
        from mediaman.crypto import is_canary_valid

        db = app.state.db

        def _on_canary_failure(reason: str) -> None:
            """Best-effort audit-log a canary failure.

            The canary fires before the audit table is guaranteed to exist on
            fresh-DB bootstrap, so any failure in the audit path is logged and
            swallowed — the security verdict (False) is what matters; the audit
            row is the cherry on top.
            """
            try:
                security_event(
                    db,
                    event="aes.canary_failed",
                    actor="",
                    ip="",
                    detail={"reason": reason},
                )
            except sqlite3.DatabaseError:  # pragma: no cover — best-effort audit write; DB errors must not override the security verdict
                logger.exception("aes.canary_failed audit write failed reason=%s", reason)

        canary_ok = bool(
            is_canary_valid(
                db,
                config.secret_key,
                previous_secret_key=config.secret_key_previous,
                on_failure=_on_canary_failure,
            )
        )
    # cold-start: surface crypto/DB failures as canary_ok=False
    # so the operator UI can signal the mismatch without crashing the web server.
    # ImportError / ModuleNotFoundError are deliberately re-raised — a missing
    # module is a deployment bug that must surface immediately (c089474).
    except Exception as exc:
        if isinstance(exc, ImportError):
            raise
        logger.exception("AES canary check failed unexpectedly")
        canary_ok = False
    app.state.canary_ok = canary_ok


__all__ = ["bootstrap_crypto"]
