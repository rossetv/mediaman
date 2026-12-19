"""The credential-verification path.

Owns `authenticate` (the login check, gated by the login lockout) and
`verify_password` (the bare password check behind it, which re-auth and
password change use with their own counter). The "constant time across
the meaningful branches" property — a real-username probe and a
fake-username probe burn the same bcrypt latency — is implemented here:
see `verify_password`'s dummy bcrypt cycle.

User CRUD lives in `._user_crud`; password rotation in
`._change_password`.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from contextlib import ExitStack

import bcrypt

from mediaman.domain.auth._password_hash_helpers import (
    _get_dummy_hash,
    _prepare_bcrypt_input,
    _sanitise_log_field,
)

logger = logging.getLogger(__name__)


def _short_circuit_authenticate(
    conn: sqlite3.Connection,
    username: str,
    client_ip: str,
    device: str | None,
    on_slowed: Callable[[], None] | None,
) -> bool | None:
    """Return a definite answer for the no-bcrypt fast paths.

    Returns ``False`` when the request is rejected without bcrypt
    (empty username, the username is locked from *client_ip*, or its attempts are slowed and
    this one must wait, which *on_slowed* is then told). Returns ``None`` when the
    caller must continue with the bcrypt verification path.

    The locked branch bumps `record_failure` so the escalation thresholds
    (5 → 10 → 15 failures → 15 min / 1 h / 24 h) stay reachable: counting
    the continued hammering is what keeps the anti-DoS band-promotion
    design working. See ``test_login_lockout.py``.
    """
    from mediaman.domain.auth.login_lockout import (
        is_locked_out,
        login_ip_key,
        login_key,
        record_failure,
        spelled_login_ip_key,
        take_login_turn,
    )

    # Reject empty usernames before touching bcrypt. Otherwise an
    # unauthenticated attacker can stream empty-username requests at
    # the login endpoint and burn server CPU at one bcrypt round per
    # request — a cheap CPU-DoS.
    if not username:
        return False

    # Check lockout first. A locked account already has a "no" answer
    # without re-running bcrypt — skip the dummy round and save the
    # CPU. record_failure keeps acquiring the writer lock, which is
    # the price of the escalation property.
    key = login_ip_key(username, client_ip)
    # A lock stored under the bare username predates per-IP keys, and one under
    # the name as spelled predates case-folded keys; both still hold. They are
    # only read: nothing writes those keys any more, so they cannot be extended
    # and age out or are cleared by admin unlock. The refusal matches a per-IP
    # lock, failure count included, so it reveals nothing.
    if (
        is_locked_out(conn, key)
        or is_locked_out(conn, spelled_login_ip_key(username, client_ip))
        or is_locked_out(conn, login_key(username))
    ):
        record_failure(conn, key)
        logger.warning(
            "auth.account_locked user=%s ip=%s reason=lockout_active",
            _sanitise_log_field(username),
            client_ip,
        )
        return False

    # After the lock, so that an address locked out takes no turn from the others. Counted
    # against no address or browser: the password was not read.
    if not take_login_turn(conn, username, client_ip, device):
        logger.warning(
            "auth.account_slowed user=%s ip=%s reason=slowdown_active",
            _sanitise_log_field(username),
            client_ip,
        )
        if on_slowed is not None:
            on_slowed()
        return False

    return None


def verify_password(conn: sqlite3.Connection, username: str, password: str) -> bool:
    """Check *password* against the stored hash for *username*.

    Reads and writes no failure counter and ignores any lock: callers
    bring their own. Burns a constant-time dummy bcrypt cycle on the
    "user not found" path so a real-username probe and a fake-username
    probe take ~the same wall time — timing cannot enumerate valid
    usernames.
    """
    row = conn.execute(
        "SELECT password_hash FROM admin_users WHERE username=?", (username,)
    ).fetchone()
    if row is None:
        bcrypt.checkpw(_prepare_bcrypt_input(password), _get_dummy_hash())
        return False
    return bcrypt.checkpw(_prepare_bcrypt_input(password), row["password_hash"].encode())


def _verify_credentials_against_db(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    client_ip: str,
    device: str | None,
) -> bool:
    """Run `verify_password` and update the login failure counters.

    A wrong password counts for *client_ip*, for the known browser *device* and for the
    username across every IP; a right one clears the first two and leaves the third, which
    is of other people's guesses.
    """
    from mediaman.domain.auth.login_lockout import (
        login_device_key,
        login_ip_key,
        record_account_failure,
        record_failure,
        record_success,
    )

    keys = [login_ip_key(username, client_ip)]
    if device is not None:
        keys.append(login_device_key(username, device))
    ok = verify_password(conn, username, password)
    if ok:
        for key in keys:
            record_success(conn, key)
    else:
        for key in keys:
            record_failure(conn, key)
        record_account_failure(conn, username)
    return ok


def authenticate(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    *,
    client_ip: str,
    device: str | None = None,
    on_slowed: Callable[[], None] | None = None,
) -> bool:
    """Verify username/password credentials for a login from *client_ip*.

    The lockout counts failures per username and client IP (see
    `mediaman.domain.auth.login_lockout`), so wrong guesses from one address
    do not lock the user out from another. Guesses from many addresses
    are slowed per username instead, except from an address the account
    signed in from, or with a browser it signed in with: *device*, the id
    `mediaman.domain.auth.known_device.known_device` read from its cookie.

    Always performs a bcrypt check — even for nonexistent users — to
    prevent timing-based username enumeration.

    Three short-circuit paths skip the bcrypt cycle deliberately:

    * Empty username — there is no user to authenticate, and burning a
      bcrypt round per request would let an unauthenticated attacker
      DoS the server's CPU by streaming empty-username login attempts.
    * Username already locked from this IP — `mediaman.domain.auth.login_lockout`
      already knows the answer is "no" without re-checking the hash.
      Skipping bcrypt here cuts the cost of a sustained brute-force
      hammering a locked account from one bcrypt round per attempt
      to zero. The ``record_failure`` writer-lock acquisition is
      retained even on the locked path because the escalation
      thresholds (5 → 10 → 15 failures → 15 min / 1 h / 24 h) are
      reachable only while the counter keeps climbing during the
      lock window — see ``test_login_lockout.py``.
      Without the continued counter bump the escalation-window logic in
      `mediaman.domain.auth.login_lockout` cannot escalate to the 1-hour
      and 24-hour windows.
    * Username slowed and this attempt not let through — saving the
      bcrypt round is half the point of slowing. The count is kept by
      the typed name, so a name with no account is refused the same way.
      *on_slowed* is called for it, and for no other refusal: the caller
      answers as for a wrong password, but the password was never read
      and its own record should not say it was wrong.

    The "constant-time" property is preserved across the *meaningful*
    branches: an attacker sending a real username gets the same
    bcrypt-cycle latency whether the user exists or not, since the
    "user not found" path still burns a dummy bcrypt round. The empty,
    locked and slowed paths are a different (and visible) latency, but the
    information they leak — "you sent no username" or "this account is
    rate-limited" — is information the attacker already controls or
    can deduce from response volume anyway.
    """
    from mediaman.domain.auth.login_lockout import (
        login_device_key,
        login_ip_key,
        one_attempt_at_a_time,
    )

    with ExitStack() as turns:
        turns.enter_context(one_attempt_at_a_time(login_ip_key(username, client_ip)))
        if device is not None:
            # One cookie sent from many addresses at once: each must see the browser's lock
            # as the one before left it. Always taken second, so the two cannot deadlock.
            turns.enter_context(one_attempt_at_a_time(login_device_key(username, device)))
        short_circuit = _short_circuit_authenticate(conn, username, client_ip, device, on_slowed)
        if short_circuit is not None:
            return short_circuit
        return _verify_credentials_against_db(conn, username, password, client_ip, device)
