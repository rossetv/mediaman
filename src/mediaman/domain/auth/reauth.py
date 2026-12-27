"""Re-authentication helpers: the proof a session has given, by password or passkey.

`grant_recent_reauth` / `has_recent_reauth` issue and check a
server-side "recent reauth" ticket bound to the caller's session token
hash. Privilege-establishing endpoints (admin creation, sensitive
settings, admin unlock, password change) call `has_recent_reauth` to
demand proof that is recent enough. Which method counts, and for how
long, follows `sign_in_policy.proof_needed`. The ticket is keyed on the
session's token-hash so:

* Routes that destroy or rotate a session call `revoke_reauth`
  or `revoke_all_reauth_for` so the ticket dies with the
  session. Stranded rows for sessions destroyed via other paths are
  harmless — they expire on their own and the SHA-256 token-hash
  primary key makes accidental reuse by a fresh session vanishingly
  unlikely.
* A separate session that never reauthenticated cannot piggy-back on a
  reauth granted to a different session.
* Restarts and multi-worker deployments share one source of truth.

Failed reauth attempts feed a `mediaman.domain.auth.login_lockout` counter
under the re-auth namespace (`mediaman.domain.auth.login_lockout.reauth_key`)
so an attacker who steals a session cookie cannot mount an offline-style
password oracle against the reauth endpoint either — the same escalating
5/10/15 thresholds that gate plain login also gate reauth, on a counter
of its own.

A password counts for 5 minutes by default; it can be tuned via the
``MEDIAMAN_REAUTH_WINDOW_SECONDS`` environment variable for stricter
deployments. The window is intentionally short — long enough to chain a
"prompt for password, then perform the action" flow without a second
prompt, short enough that a stolen session cookie observed once cannot be
used hours later for privilege-establishing actions. An admin's passkey
counts for 24 hours on the sign-in that gave it, but for a change to an
account or to the web address only as long as a password does.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, timedelta
from typing import Literal, NamedTuple

import bcrypt

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth._token_hashing import hash_token as _hash_token
from mediaman.domain.auth.login_lockout import REAUTH_LOCKOUT_PREFIX as REAUTH_LOCKOUT_PREFIX
from mediaman.domain.auth.login_lockout import reauth_key
from mediaman.shared.time import now_utc, parse_iso_strict_utc

logger = logging.getLogger(__name__)

#: Default lifetime of a "recent reauth" ticket. Five minutes — comfortable
#: for a "prompt then submit" UX, short enough that a leaked cookie cannot
#: be used hours later for privilege-establishing actions.
_DEFAULT_REAUTH_WINDOW_SECONDS = 300

#: Longest window a single grant may ask for (first-run setup asks for this
#: much). A configured default above it still wins.
_MAX_GRANT_SECONDS = 1800

#: How long a passkey's ticket lasts: a day.
_PASSKEY_TICKET_SECONDS = 24 * 60 * 60

#: What gave a ticket: the password, a passkey, or making the first account.
Method = Literal["password", "passkey", "setup"]

#: Environment override so paranoid deployments can shorten the window.
_REAUTH_WINDOW_ENV = "MEDIAMAN_REAUTH_WINDOW_SECONDS"


def reauth_window_seconds() -> int:
    """Return the configured reauth window in seconds.

    Falls back to `_DEFAULT_REAUTH_WINDOW_SECONDS` when the env var
    is unset, blank, or non-numeric. A value below 30 s is clamped up — the
    UX of a sub-30-second window is awful and there's no security benefit
    short of "session is stolen *and* the attacker is racing the user in
    the same second."
    """
    raw = os.environ.get(_REAUTH_WINDOW_ENV, "").strip()
    if not raw:
        return _DEFAULT_REAUTH_WINDOW_SECONDS
    try:
        value = int(raw)
    except ValueError:
        return _DEFAULT_REAUTH_WINDOW_SECONDS
    if value < 30:
        return 30
    if value > 3600:
        return 3600
    return value


def _longest_window_seconds(method: str) -> int:
    if method == "passkey":
        return _PASSKEY_TICKET_SECONDS
    return max(_MAX_GRANT_SECONDS, reauth_window_seconds())


def _accepted_ages(conn: sqlite3.Connection, username: str) -> dict[str, int]:
    """The methods that count for *username*, each with the oldest its ticket may be."""
    # sign_in_policy reaches back to this module through password_hash.
    from mediaman.domain.auth.sign_in_policy import proof_needed

    proof = proof_needed(conn, username)
    if proof == "passkey":
        return {"passkey": _PASSKEY_TICKET_SECONDS}
    if proof == "either":
        window = reauth_window_seconds()
        return {"password": window, "passkey": window}
    longest = _longest_window_seconds("password")
    if proof == "password":
        return {"password": longest, "setup": longest}
    # "make": a passkey already given still counts, so a wrong web address can be put right.
    return {"setup": longest, "passkey": _PASSKEY_TICKET_SECONDS}


def _now() -> datetime:
    return now_utc()


def verify_reauth_password(
    conn: sqlite3.Connection,
    admin: str,
    password: str,
) -> bool:
    """Verify *password* and feed failures into a separate lockout namespace.

    On success: returns True and clears the reauth-namespace failure
    counter for *admin*.

    On failure: returns False and records the failure into
    `mediaman.domain.auth.login_lockout` under *admin*'s re-auth key. This
    means:

    * Repeated wrong-password attempts at the reauth endpoint trip the
      same escalating 5/10/15 thresholds as the login endpoint.
    * The plain-login counter for ``admin`` is never bumped and a login
      lockout never blocks re-auth — otherwise an attacker with a session
      cookie could lock the legitimate user out of the login flow without
      ever knowing the password, and an attacker hammering the login form
      could lock a live session out of re-auth.
    * The re-auth lock blocks reauth attempts *only*; the user can still
      sign in normally if their session expires.

    The function intentionally returns False (rather than raising) when
    the namespace is locked, so the caller renders the same generic
    "wrong password" response — the lock state is not leaked to the
    client.
    """
    from mediaman.domain.auth.login_lockout import (
        clear_unlocked_login_failures,
        is_locked_out,
        one_attempt_at_a_time,
        record_failure,
        record_success,
    )
    from mediaman.domain.auth.password_hash import verify_password

    namespace = reauth_key(admin)

    with one_attempt_at_a_time(namespace):
        # Short-circuit if the reauth namespace is locked. We still burn a
        # bcrypt cycle so the timing of "locked" matches the wrong-password
        # path — otherwise an attacker with a stolen session cookie can
        # detect the lock state by latency alone (the locked-and-returns-
        # immediately path is ~0 ms, the unlocked-but-wrong-password path
        # is ~150 ms+ on cost-12 bcrypt).
        if is_locked_out(conn, namespace):
            # Burn a bcrypt cycle with ``bcrypt.checkpw`` against the dummy hash,
            # as ``change_password`` does: ``authenticate`` short-circuits on an
            # empty username before reaching bcrypt, so it would not burn one.
            from mediaman.domain.auth._password_hash_helpers import (
                _get_dummy_hash,
                _prepare_bcrypt_input,
            )

            bcrypt.checkpw(_prepare_bcrypt_input(password), _get_dummy_hash())
            # Bump the counter so a sustained attack escalates the lock window.
            record_failure(conn, namespace)
            logger.warning(
                "auth.reauth_locked user=%s reason=lockout_active",
                _sanitise_log_field(admin),
            )
            return False

        if verify_password(conn, admin, password):
            record_success(conn, namespace)
            clear_unlocked_login_failures(conn, admin)
            return True

        record_failure(conn, namespace)
        return False


def grant_recent_reauth(
    conn: sqlite3.Connection,
    session_token: str,
    username: str,
    *,
    method: Method = "password",
    window_seconds: int | None = None,
) -> None:
    """Persist a "this session reauthenticated at T" marker.

    Keyed on ``sha256(session_token)`` so:

    * Two sessions for the same user maintain independent reauth state.
    * The plaintext token never appears in this table.
    * Session-destruction sites (logout, idle-expiry, fingerprint
      mismatch, expired-row sweep, bulk revocation on password change)
      explicitly delete the matching ticket via `revoke_reauth` /
      `revoke_reauth_by_hash` / `revoke_all_reauth_for`,
      so the marker dies in lockstep with the session it was bound to.

    Idempotent: re-granting before the previous ticket expires extends
    the window. Callers must commit themselves so the grant lands in the
    same transaction as the calling endpoint's bookkeeping.
    """
    if not session_token or not username:
        return
    if window_seconds is None:
        window_seconds = _PASSKEY_TICKET_SECONDS if method == "passkey" else reauth_window_seconds()
    window_seconds = max(0, min(window_seconds, _longest_window_seconds(method)))
    now = _now()
    expires = now + timedelta(seconds=window_seconds)
    _store_ticket(conn, session_token, username, method, now.isoformat(), expires.isoformat())


def _store_ticket(
    conn: sqlite3.Connection,
    session_token: str,
    username: str,
    method: str,
    granted_at: str,
    expires_at: str,
) -> None:
    with conn:
        conn.execute(
            """
            INSERT INTO reauth_tickets
                (session_token_hash, username, method, granted_at, expires_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(session_token_hash) DO UPDATE SET
                method = excluded.method,
                granted_at = excluded.granted_at,
                expires_at = excluded.expires_at,
                username = excluded.username
            """,
            (_hash_token(session_token), username, method, granted_at, expires_at),
        )


class PasskeyTicket(NamedTuple):
    """A passkey's ticket as it was stored, to hand on to a replacing session."""

    username: str
    granted_at: str
    expires_at: str


def read_passkey_ticket(
    conn: sqlite3.Connection, session_token: str | None, username: str
) -> PasskeyTicket | None:
    """The passkey ticket of *session_token*, if any.

    Read it before whatever ends that session, which takes the ticket with it.
    """
    row = conn.execute(
        "SELECT granted_at, expires_at FROM reauth_tickets"
        " WHERE session_token_hash = ? AND username = ? AND method = 'passkey'",
        (_hash_token(session_token or ""), username),
    ).fetchone()
    return None if row is None else PasskeyTicket(username, row["granted_at"], row["expires_at"])


def carry_passkey_ticket(
    conn: sqlite3.Connection, new_token: str, ticket: PasskeyTicket | None
) -> None:
    """Give the session of *new_token* the ticket of the one it replaces, with both its times
    unchanged, so it never has longer than the old one had.
    """
    if ticket is not None:
        _store_ticket(
            conn, new_token, ticket.username, "passkey", ticket.granted_at, ticket.expires_at
        )


def _accepted_until(
    conn: sqlite3.Connection,
    session_token: str | None,
    username: str,
    max_age_seconds: int | None = None,
) -> datetime | None:
    """When the ticket of *session_token* stops counting for *username*; None if it never did."""
    if not session_token or not username:
        return None
    row = conn.execute(
        "SELECT username, method, granted_at, expires_at FROM reauth_tickets"
        " WHERE session_token_hash = ?",
        (_hash_token(session_token),),
    ).fetchone()
    if row is None or row["username"] != username:
        return None
    age = _accepted_ages(conn, username).get(row["method"])
    granted = parse_iso_strict_utc(row["granted_at"])
    expires = parse_iso_strict_utc(row["expires_at"])
    if age is None or granted is None or expires is None:
        return None
    if max_age_seconds is not None:
        # A negative age means nothing: 0, "brand new", is the strictest there is.
        age = max(0, min(max_age_seconds, age))
    return min(expires, granted + timedelta(seconds=age))


def has_recent_reauth(
    conn: sqlite3.Connection,
    session_token: str | None,
    username: str,
    *,
    max_age_seconds: int | None = None,
) -> bool:
    """Return True when *session_token* holds a reauth ticket that still counts.

    The ticket must:

    * Exist for the SHA-256 hash of *session_token*.
    * Belong to *username* (cross-session swap protection).
    * Be of a method that `proof_needed` accepts for *username*.
    * Not be past the ``expires_at`` it was granted with, nor older than
      that method may be, whatever the row says.
    * Not be older than ``max_age_seconds`` when a caller passes one, to
      demand a stricter window per call for especially destructive actions.
    """
    ends = _accepted_until(conn, session_token, username, max_age_seconds)
    return ends is not None and _now() <= ends


def has_fresh_reauth(conn: sqlite3.Connection, session_token: str | None, username: str) -> bool:
    """`has_recent_reauth` for a change to an account or to the web address: a passkey's
    ticket counts for these only as long as a password does.

    The first account's own ticket keeps its time: a password given in its place would not
    count once an https address is saved, and set-up could not be finished.
    """
    passkey = read_passkey_ticket(conn, session_token, username) is not None
    max_age = reauth_window_seconds() if passkey else None
    return has_recent_reauth(conn, session_token, username, max_age_seconds=max_age)


def reauth_seconds_left(conn: sqlite3.Connection, session_token: str | None, username: str) -> int:
    """Whole seconds `has_recent_reauth` goes on saying yes; 0 when it says no.

    A hint of when to ask for proof, never a reason to skip the check itself.
    """
    ends = _accepted_until(conn, session_token, username)
    return 0 if ends is None else max(0, int((ends - _now()).total_seconds()))


def revoke_reauth(conn: sqlite3.Connection, session_token: str) -> None:
    """Delete the reauth ticket for *session_token* if any.

    Called on logout, password-change, and session revocation paths so a
    session whose security context has changed cannot continue to
    perform privileged actions on the strength of an earlier reauth.
    """
    if not session_token:
        return
    revoke_reauth_by_hash(conn, _hash_token(session_token))


def revoke_reauth_by_hash(conn: sqlite3.Connection, token_hash: str) -> None:
    """Delete the reauth ticket whose key is *token_hash*.

    Used by the session validator's idle-expiry, fingerprint-mismatch,
    and expired-row sweep paths — they only have the SHA-256 hash on
    hand (the raw token is intentionally not stored in
    ``admin_sessions``).  Without this helper those paths could not
    revoke the matching reauth ticket and a leaked session cookie
    plus a freshly granted ticket could remain replayable for the
    rest of the ticket TTL after the legitimate session was killed.

    Owns its own commit — used by callers that are NOT already inside
    an open transaction (logout, password-change, etc).  Callers that
    are in a transaction (the session-store atomic-delete path) must
    use `revoke_reauth_by_hash_in_tx` instead.
    """
    if not token_hash:
        return
    with conn:
        conn.execute(
            "DELETE FROM reauth_tickets WHERE session_token_hash = ?",
            (token_hash,),
        )


def revoke_reauth_by_hash_in_tx(conn: sqlite3.Connection, token_hash: str) -> None:
    """In-transaction variant of `revoke_reauth_by_hash`.

    Identical body but does NOT call ``commit()`` — the caller is
    expected to have already opened a ``BEGIN IMMEDIATE`` and will
    issue the COMMIT itself.  Lets the session-store delete the
    session row and revoke the matching reauth ticket inside a single
    atomic transaction so a failure on either side rolls both back.
    Without this single-transaction approach the session could be
    deleted but the ticket left alive if the reauth side failed,
    leaving a replayable ticket for a session that no longer exists.

    A no-op when *token_hash* is empty so callers do not have to
    pre-validate input.
    """
    if not token_hash:
        return
    conn.execute(
        "DELETE FROM reauth_tickets WHERE session_token_hash = ?",
        (token_hash,),
    )


def cleanup_expired_reauth(conn: sqlite3.Connection, now_iso: str | None = None) -> int:
    """Sweep reauth tickets whose ``expires_at`` is in the past.

    Mirrors the periodic ``admin_sessions`` expired-row sweep so dead
    tickets do not pile up.  Returns the number of rows deleted.
    """
    cutoff = now_iso or _now().isoformat()
    with conn:
        cur = conn.execute(
            "DELETE FROM reauth_tickets WHERE expires_at < ?",
            (cutoff,),
        )
    return cur.rowcount or 0


def revoke_all_reauth_for(conn: sqlite3.Connection, username: str) -> int:
    """Delete every reauth ticket belonging to *username*.

    Used by the password-change flow (the user's sessions are all
    revoked, so the tickets bound to those sessions must die too) and by
    administrative session-purge flows.
    """
    if not username:
        return 0
    with conn:
        cur = conn.execute(
            "DELETE FROM reauth_tickets WHERE username = ?",
            (username,),
        )
    return cur.rowcount or 0
