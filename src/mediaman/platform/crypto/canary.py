"""AES canary preflight.

Owns the second step of startup. After the DB is open, validate the
``MEDIAMAN_SECRET_KEY`` against the persisted canary so a key mismatch
refuses to spawn background jobs that would silently fail. A canary still
under ``MEDIAMAN_SECRET_KEY_PREVIOUS`` passes with a warning to run
``mediaman-rotate-key``, since every setting still reads through it. Tokens
signed with the previous key are accepted for 181 days from the first startup
that saw it, recorded in the ``settings`` table by a hash of that key. The canary
verdict is stashed on ``app.state.canary_ok``; downstream
mediaman.bootstrap.scan_jobs.bootstrap_scheduling reads the flag
and refuses to start the scheduler when it is false.

The web UI remains accessible regardless, so an admin can still log in
and re-enter the secret when a mismatch is detected.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from mediaman.platform.crypto._keyring import KEEP_PREVIOUS_DAYS
from mediaman.shared.time import now_iso, now_utc, parse_iso_strict_utc

if TYPE_CHECKING:
    from fastapi import FastAPI

    from mediaman.config import Config

logger = logging.getLogger(__name__)

PREVIOUS_SEEN_KEY = "secret_key_previous_seen"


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
    from mediaman.platform.crypto import set_previous_secret_key

    # Before anything reads a setting or checks a token: both fall back to it.
    previous = config.secret_key_previous
    if not previous:
        set_previous_secret_key(None)
    else:
        tokens_until = _previous_key_tokens_until(app.state.db, previous)
        set_previous_secret_key(previous, tokens_until=tokens_until.timestamp())
        if now_utc() >= tokens_until:
            logger.warning(
                "MEDIAMAN_SECRET_KEY_PREVIOUS has been set for over %d days, so links made "
                "with the old key are no longer accepted; settings still read through it. "
                "Remove MEDIAMAN_SECRET_KEY_PREVIOUS (or MEDIAMAN_SECRET_KEY_PREVIOUS_FILE) "
                "and restart mediaman; see the install guide.",
                KEEP_PREVIOUS_DAYS,
            )
        else:
            logger.warning(
                "MEDIAMAN_SECRET_KEY_PREVIOUS is set: links and settings made under the old "
                "key are still accepted, links until %s. Remove it once the rotation is "
                "done; see the install guide.",
                tokens_until.date().isoformat(),
            )

    canary_ok = False
    try:
        from mediaman.platform.crypto import is_canary_valid
        from mediaman.shared.audit import security_event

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


def _previous_key_tokens_until(conn: sqlite3.Connection, previous: str) -> datetime:
    """Return when tokens signed with *previous* stop being accepted.

    That is KEEP_PREVIOUS_DAYS after the first startup that saw *previous*. The
    moment is stored under a hash of the key, so a different previous key starts
    a new window.
    """
    fingerprint = hashlib.sha256(b"mediaman-previous-key\0" + previous.encode()).hexdigest()
    window = timedelta(days=KEEP_PREVIOUS_DAYS)
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?", (PREVIOUS_SEEN_KEY,)
        ).fetchone()
        if row is not None:
            try:
                seen = json.loads(row[0])
                if seen["fingerprint"] == fingerprint:
                    first_seen = parse_iso_strict_utc(seen["first_seen"])
                    if first_seen is not None:
                        return first_seen + window
            except (ValueError, TypeError, KeyError):
                pass
        now = now_iso()
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "encrypted = 0, updated_at = excluded.updated_at",
            (PREVIOUS_SEEN_KEY, json.dumps({"fingerprint": fingerprint, "first_seen": now}), now),
        )
        conn.commit()
    except sqlite3.Error:
        logger.exception("could not record when MEDIAMAN_SECRET_KEY_PREVIOUS was first seen")
    return now_utc() + window


__all__ = ["bootstrap_crypto"]
