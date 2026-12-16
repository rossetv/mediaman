"""Validate-session phase helpers.

`mediaman.web.auth.session_store.validate_session` is on every
authenticated request, so it is decomposed into ordered phases: read the
row, check idle expiry, check the fingerprint, refresh ``last_used_at``,
and opportunistically sweep expired rows. Each phase is one function
here; the public ``validate_session`` in the package `__init__`
calls them in order and is the only caller.

Phases 1-3 are read-only by default — only the idle/mismatch eviction
branches reach for a writer lock, via `._writes`. Phases 4-5 are
the throttled write paths.

The expired-row sweep throttle (``_last_cleanup_at`` and friends) lives
here because `_maybe_sweep_expired` is its only reader and writer;
it is process-wide module-level state guarded by ``_cleanup_lock``. The ``logger`` is bound to ``__package__`` so records carry the
canonical ``mediaman.web.auth.session_store`` name.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from typing import cast

from mediaman.core.time import parse_iso_strict_utc
from mediaman.web.auth._password_hash_helpers import _sanitise_log_field
from mediaman.web.auth._session_fingerprint import (
    _bound_ip,
    _client_fingerprint,
    _fingerprint_mode,
    _legacy_loose_fingerprint,
)
from mediaman.web.auth.session_store._writes import (
    _IDLE_TIMEOUT,
    _REMEMBERED_IDLE_TIMEOUT,
    _cleanup_expired_with_commit,
    _exec_with_commit,
    _refresh_last_used_with_commit,
    _try_delete_session,
)

# rationale: bind to the package logger, not ``__name__`` — the session
# store is one logging unit; a record from this private module must
# still surface under ``mediaman.web.auth.session_store``.
logger = logging.getLogger(__package__)

# Rate-limit state: tracks when the last expired-session sweep ran so consecutive
# requests on the same process only trigger a write transaction at most once per
# minute — kept global because the sweep is process-wide, not request-scoped.
_EXPIRED_CLEANUP_INTERVAL = 60.0
_last_cleanup_at = 0.0
_cleanup_lock = threading.Lock()

_SESSION_REFRESH_MIN_INTERVAL = timedelta(seconds=60)


def _parse_last_used(raw: str | None, username: str) -> datetime | None:
    """Parse ``last_used_at`` from ISO format; return ``None`` on a corrupt value.

    Logs a warning and returns ``None`` if the stored timestamp cannot be
    parsed.  Callers that need fail-closed behaviour (idle-expiry check)
    must treat a ``None`` return as a signal to invalidate the session.
    """
    if not raw:
        return None
    dt = parse_iso_strict_utc(raw)
    if dt is None:
        logger.warning(
            "session.corrupt_last_used user=%s last_used_at=%r",
            _sanitise_log_field(username),
            raw,
        )
    return dt


def _fetch_session_row(conn: sqlite3.Connection, token_hash: str) -> sqlite3.Row | None:
    """Phase 1: read-only SELECT of the session row.

    No BEGIN IMMEDIATE here — a vanilla SELECT against a WAL-mode SQLite
    is concurrent with writers.
    """
    return cast(
        sqlite3.Row | None,
        conn.execute(
            "SELECT username, created_at, expires_at, last_used_at, fingerprint, issued_ip, remembered "
            "FROM admin_sessions WHERE token_hash = ? LIMIT 1",
            (token_hash,),
        ).fetchone(),
    )


def _idle_expired(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    last_dt: datetime | None,
    token_hash: str,
    now_dt: datetime,
    keep: str | None,
) -> bool:
    """Phase 2: idle-expiry check; delete the session and return True when expired.

    *keep* is `keep_signed_in` for a remembered row, which has the longer idle window, and None
    for any other. Returns ``True`` if the caller must treat the session as invalid
    (corrupt timestamp or beyond the idle window) and a delete has been
    issued. Returns ``False`` when the session is still within its idle
    window.
    """
    if last_dt is None and row["last_used_at"]:
        # Corrupt timestamp — fail closed.
        logger.info(
            "session.idle_expired user=%s reason=corrupt_timestamp",
            _sanitise_log_field(row["username"]),
        )
        _try_delete_session(conn, token_hash, reason="corrupt_timestamp")
        return True
    idle_limit = _IDLE_TIMEOUT if keep is None else _REMEMBERED_IDLE_TIMEOUT
    if last_dt is not None and now_dt - last_dt > idle_limit:
        logger.info("session.idle_expired user=%s", _sanitise_log_field(row["username"]))
        _try_delete_session(conn, token_hash, reason="idle_expired")
        return True
    return False


def _fingerprint_mismatch(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    token_hash: str,
    user_agent: str | None,
    client_ip: str | None,
    *,
    request_supplied: bool,
    keep: str | None,
) -> bool:
    """Phase 3: fingerprint check; delete the session and return True on mismatch.

    A read-only comparison by default; only the mismatch branch reaches
    for the writer lock to evict the bound session.

    Fails closed against the no-request bypass: when fingerprint
    mode is enabled AND the row carries a stored fingerprint, but the
    validation was driven WITHOUT a request (``request_supplied=False``,
    the ``request=None`` overload), the binding cannot be verified — so
    the session is rejected rather than silently passed. A stolen cookie
    replayed through a no-Request path therefore cannot bypass the
    binding.

    When a request *is* supplied, the comparison always runs. A missing
    User-Agent or client IP is fingerprinted the same way `create_session`
    fingerprints it (an empty UA, an ``unknown`` IP bucket), so a session
    issued to a client without the header still validates for it, and any
    other client must match the stored binding. Mode ``"off"`` (binding
    disabled) and a legacy row with no stored fingerprint (nothing to bind
    to) both validate as before.

    A loose-mode row stored before the loose fingerprint hashed only the
    UA's stable parts still matches on its whole-UA hash, and is then
    rewritten to the current form, so a deploy signs nobody out.

    A remembered row (*keep* is `keep_signed_in` for it, None for any other row) roams only
    while Keep me signed in is set to any network. Switched to the same network only, a row
    that roamed is bound to the network it signed in from: its first use from there rebinds
    it, a use from any other network signs it out, and so does any use when that network was
    never known. Switched back to any network, a row bound to the network it signed in from
    roams again from its next use, wherever that is.
    """
    stored_fp = row["fingerprint"]
    mode = _fingerprint_mode()
    if mode == "off" or not stored_fp:
        return False

    if not request_supplied:
        logger.warning(
            "session.fingerprint_unverifiable user=%s reason=no_request mode=%s",
            _sanitise_log_field(row["username"]),
            mode,
        )
        _try_delete_session(conn, token_hash, reason="fingerprint_unverifiable")
        return True

    bound_ip = _bound_ip(client_ip, roams=keep == "anywhere", mode=mode)
    current_fp = _client_fingerprint(user_agent, bound_ip, mode=mode)
    if (
        current_fp != stored_fp
        and mode == "loose"
        and _legacy_loose_fingerprint(user_agent, bound_ip) == stored_fp
    ):
        _upgrade_fingerprint(conn, row, token_hash, current_fp)
        return False
    if (
        current_fp != stored_fp
        and keep is not None
        and mode != "strict"
        and _rebinds(row, stored_fp, current_fp, user_agent, roams=bound_ip is None, mode=mode)
    ):
        _upgrade_fingerprint(conn, row, token_hash, current_fp)
        return False
    if current_fp != stored_fp:
        logger.warning(
            "session.fingerprint_mismatch user=%s expected=%s got=%s ip=%s mode=%s",
            _sanitise_log_field(row["username"]),
            stored_fp,
            current_fp,
            client_ip,
            mode,
        )
        _try_delete_session(conn, token_hash, reason="fingerprint_mismatch")
        return True
    return False


def _rebinds(
    row: sqlite3.Row,
    stored_fp: str,
    current_fp: str,
    user_agent: str | None,
    *,
    roams: bool,
    mode: str,
) -> bool:
    """Whether a remembered row bound as Keep me signed in was before it changed takes the
    binding asked for now: roaming, from one bound to the network it signed in from; bound to
    that network, from one that roamed."""
    issued_ip = row["issued_ip"]
    if not issued_ip:
        return False
    issued_fp = _client_fingerprint(user_agent, issued_ip, mode=mode)
    if roams:
        return stored_fp == issued_fp
    return stored_fp == _client_fingerprint(user_agent, None, mode=mode) and current_fp == issued_fp


def _upgrade_fingerprint(
    conn: sqlite3.Connection, row: sqlite3.Row, token_hash: str, fingerprint: str
) -> None:
    """Store *fingerprint* in place of a row's old loose one; on failure the next request retries."""
    try:
        _exec_with_commit(
            conn,
            "UPDATE admin_sessions SET fingerprint = ? WHERE token_hash = ?",
            (fingerprint, token_hash),
        )
    except sqlite3.Error:
        logger.warning(
            "session.fingerprint_upgrade_failed user=%s",
            _sanitise_log_field(row["username"]),
            exc_info=True,
        )
        return
    logger.info("session.fingerprint_upgraded user=%s", _sanitise_log_field(row["username"]))


def _maybe_refresh_last_used(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    last_dt: datetime | None,
    token_hash: str,
    now_dt: datetime,
    now_iso: str,
) -> bool:
    """Phase 4: refresh ``last_used_at`` only when the throttle interval has elapsed; returns
    whether it was refreshed.

    Throttling keeps a rapid burst of requests from queueing up serial
    write transactions on the same session.
    """
    needs_refresh = last_dt is None or now_dt - last_dt >= _SESSION_REFRESH_MIN_INTERVAL
    if not needs_refresh:
        return False
    try:
        _refresh_last_used_with_commit(conn, token_hash, now_iso)
    # rationale: best-effort session writes — refreshing last_used_at
    # is a freshness signal, not a correctness gate; never fail the
    # request because the timestamp didn't update. Narrowed to
    # ``sqlite3.Error`` for consistency with the other write helpers — a
    # non-DB exception is a bug and propagates.
    except sqlite3.Error:
        logger.warning(
            "session.last_used_at_refresh_failed user=%s",
            _sanitise_log_field(row["username"]),
            exc_info=True,
        )
        return False
    return True


def _maybe_sweep_expired(conn: sqlite3.Connection, now_iso: str) -> None:
    """Phase 5: opportunistic expired-row sweep gated to ≤ once per minute.

    Invariant: stamp ``_last_cleanup_at`` with the moment the cleanup
    FINISHED, not the moment `validate_session` was entered.
    Otherwise a slow sweep would let the next request fire another sweep
    almost immediately after this one returned, defeating the
    once-per-minute throttle.
    """
    global _last_cleanup_at
    mono = time.monotonic()
    if mono - _last_cleanup_at < _EXPIRED_CLEANUP_INTERVAL:
        return
    with _cleanup_lock:
        if mono - _last_cleanup_at >= _EXPIRED_CLEANUP_INTERVAL:
            try:
                _cleanup_expired_with_commit(conn, now_iso)
            finally:
                _last_cleanup_at = time.monotonic()
