"""Write-transaction helpers for the session store.

Every function here opens (or wraps) a short ``BEGIN IMMEDIATE`` write
transaction against ``admin_sessions``. The validate-session fast path
in `._validate` stays read-only and only reaches for these helpers
on the rare state-changing branches (idle-expiry delete, fingerprint
mismatch delete, ``last_used_at`` refresh, periodic expired-row sweep).
The public surface (``create_session`` / ``destroy_session`` / …) lives
in the package `__init__`.

The ``logger`` is bound to ``__package__`` so every record this module
emits carries the canonical ``mediaman.web.auth.session_store`` name —
the package reads as one logging unit regardless of how its private
modules are split.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta

from mediaman.web.auth.session_store._keep import keep_signed_in

# rationale: bind to the package logger, not ``__name__`` — the session
# store is one logging unit; a record from this private module must
# still surface under ``mediaman.web.auth.session_store``.
logger = logging.getLogger(__package__)

_HARD_EXPIRY_DAYS = 1
#: How long a session may lie unused before it ends; a remembered one, longer.
_IDLE_TIMEOUT = timedelta(hours=24)
_REMEMBERED_IDLE_TIMEOUT = timedelta(days=30)

#: A row idle longer than its kind allows, as `validate_session` would find it. The
#: parameters are `_idle_params`.
_IDLE_SQL = "(last_used_at IS NOT NULL AND last_used_at < CASE WHEN remembered THEN ? ELSE ? END)"
#: A row past its end, by its hard expiry, by a remembered one's sign-in being a day old while
#: Keep me signed in is off, or by lying idle. The parameters are `_ended_params`.
_ENDED_SQL = f"(expires_at < ? OR (remembered AND created_at < ?) OR {_IDLE_SQL})"


def _idle_params(now: datetime, keep: str) -> tuple[str, str]:
    """*keep* is `keep_signed_in`: when off, a remembered row lies idle no longer than any other."""
    kept_idle = _IDLE_TIMEOUT if keep == "off" else _REMEMBERED_IDLE_TIMEOUT
    return ((now - kept_idle).isoformat(), (now - _IDLE_TIMEOUT).isoformat())


def _ended_params(now: datetime, keep: str) -> tuple[str, str, str, str]:
    # No stored time sorts before "", so a remembered row ends by its sign-in only when off.
    signed_in_by = (now - timedelta(days=_HARD_EXPIRY_DAYS)).isoformat() if keep == "off" else ""
    return (now.isoformat(), signed_in_by, *_idle_params(now, keep))


def _exec_with_commit(conn: sqlite3.Connection, sql: str, params: tuple[object, ...]) -> None:
    """Run *sql* inside a short ``BEGIN IMMEDIATE`` write transaction.

    Used by the validate-session fast path so a successful read does
    not need a writer slot, but the rare write paths (idle delete,
    last_used refresh, expired sweep, fingerprint mismatch) still
    serialise through SQLite cleanly. A failure inside the body is
    rolled back and re-raised; the caller decides whether to log or
    propagate.

    Contract:

    * The caller MUST NOT have an open transaction on *conn* when
      invoking this helper — sqlite3 will raise ``OperationalError:
      cannot start a transaction within a transaction`` if a
      ``BEGIN`` is already open.  All in-tree callers go through the
      validate-session entry point or one of the public mutation
      helpers, neither of which holds an outer transaction.
    * On success the inner work is committed before this function
      returns.
    * On any exception the transaction is rolled back via the
      high-level ``rollback()`` (a safe no-op when nothing is open) and
      the exception is re-raised.
    """
    # ``with conn:`` commits on normal exit and rolls back on exception;
    # BEGIN IMMEDIATE here preserves write-lock semantics.
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(sql, params)


def _delete_session_with_commit(conn: sqlite3.Connection, token_hash: str) -> None:
    """Delete a session row AND its reauth ticket atomically.

    Both the session row and the matching reauth ticket are deleted
    inside the SAME ``BEGIN IMMEDIATE`` transaction.  Splitting them
    across two transactions would leave a window where the session
    was gone but the ticket survived — a stolen cookie + ticket pair
    would remain replayable for the rest of the ticket's TTL even
    though the legitimate session had been killed by idle expiry or
    fingerprint mismatch.

    The reauth-side delete is best-effort: if the
    ``revoke_reauth_by_hash`` helper itself raises (e.g. table
    missing), the whole transaction is rolled back and the caller
    sees the error.  Swallowing it and logging would be unsafe: it could
    leave the ticket alive.
    """
    # Local import to dodge the session_store -> reauth import cycle.
    from mediaman.web.auth.reauth import revoke_reauth_by_hash_in_tx

    # ``with conn:`` commits on normal exit and rolls back on exception;
    # BEGIN IMMEDIATE here preserves write-lock semantics.
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "DELETE FROM admin_sessions WHERE token_hash = ?",
            (token_hash,),
        )
        revoke_reauth_by_hash_in_tx(conn, token_hash)


def _refresh_last_used_with_commit(conn: sqlite3.Connection, token_hash: str, now_iso: str) -> None:
    _exec_with_commit(
        conn,
        "UPDATE admin_sessions SET last_used_at = ? WHERE token_hash = ?",
        (now_iso, token_hash),
    )


def _cleanup_expired_with_commit(conn: sqlite3.Connection, now_iso: str) -> None:
    """Sweep ended session rows (`_ENDED_SQL`) inside a short write transaction.

    The matching reauth tickets are also swept so the table cannot grow
    indefinitely with rows whose owning session is gone. The reauth sweep
    is best-effort — a failure here never aborts the session sweep.

    The ``expires_at < ?`` and ``last_used_at < ?`` comparisons are LEXICOGRAPHIC string
    compare, which only equals a chronological compare because every
    stored timestamp uses the identical canonical format
    ``now_utc().isoformat()`` → ``+00:00`` (no ``Z`` suffix, fixed offset
    spelling, fixed fractional precision). ``create_session`` is the sole
    writer and always uses that format, so the ordering is sound. A row
    written with a different offset spelling (e.g. ``Z``) could mis-sort;
    keep all writers on the canonical format.
    """
    _exec_with_commit(
        conn,
        f"DELETE FROM admin_sessions WHERE {_ENDED_SQL}",
        _ended_params(datetime.fromisoformat(now_iso), keep_signed_in(conn)),
    )
    # rationale: best-effort reauth sweep — a failure here must not abort the
    # session sweep that already ran, so we do not re-raise; but the failure
    # must stay operator-visible (DEBUG is off in production), hence WARNING
    # with the traceback. ``cleanup_expired_reauth`` is a single DELETE +
    # commit, so the catch is narrowed to ``sqlite3.Error`` — a non-DB
    # exception (a bug) propagates.
    try:
        from mediaman.web.auth.reauth import cleanup_expired_reauth

        cleanup_expired_reauth(conn, now_iso)
    except sqlite3.Error:
        logger.warning("session.cleanup: cleanup_expired_reauth failed", exc_info=True)
    # Same best-effort rule: unauthenticated logins for unknown usernames
    # add failure rows, so the sweep prunes the ones that hold no lock.
    try:
        from mediaman.web.auth.login_lockout import prune_stale_failures

        prune_stale_failures(conn)
    except sqlite3.Error:
        logger.warning("session.cleanup: prune_stale_failures failed", exc_info=True)


def _try_delete_session(conn: sqlite3.Connection, token_hash: str, *, reason: str) -> None:
    """Best-effort wrapper around `_delete_session_with_commit`.

    The atomic delete-session-and-revoke-ticket operation can in
    principle raise (e.g. transient lock contention).  ``validate_session``
    must NOT bubble that exception up to the request handler — the user
    is already on the unhappy path and a 500 helps nobody.  Log the
    failure and let the next request retry.
    """
    try:
        _delete_session_with_commit(conn, token_hash)
    # rationale: a transient DB failure (lock contention) on this best-effort
    # eviction write must not 500 the user during validation; log and let the
    # next request retry. The catch is narrowed to ``sqlite3.Error`` on
    # purpose — a non-DB exception (a bad import, a TypeError) is a real bug
    # on the security-critical eviction path and MUST propagate rather than
    # leave a stolen/expired session silently alive (fail closed).
    except sqlite3.Error:
        logger.warning(
            "session.delete_failed reason=%s",
            reason,
            exc_info=True,
        )
