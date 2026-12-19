# rationale: one cohesive security state machine — every function is part of
# a single lockout protocol (table bootstrap, counter UPSERT, decay, escalation,
# admin unlock + audit).  Splitting by layer (DDL / DML / public API) would
# fragment the protocol without adding a navigable concept boundary; the file
# owns exactly one concept.
"""Persistent login lockout, per username and client IP.

The existing rate limiter in `mediaman.platform.rate_limit` is per-IP
and in-memory: restarting the process wipes it.

This module keeps a DB-backed failure counter per username *and* client
IP (the full IPv4 address, or the /64 prefix for IPv6), so a sustained
brute-force from one source is locked out and the lock survives
restarts. Keying on the IP as well means wrong guesses from one address
lock out only that address: someone who knows a username cannot lock
its owner out from everywhere else. Admin unlock and a password proved
elsewhere act on every one of a user's per-IP counters. Behind a reverse
proxy that is not listed as trusted, every client shares the proxy's IP
and the lockout is in effect per username.

Semantics
---------

* 5-9 consecutive failures → username locked from that IP for 15 minutes.
* 10-14 consecutive failures → locked from that IP for 1 hour.
* 15+ consecutive failures → locked from that IP for 24 hours.
  The counter is **not** reset by hitting any threshold; it continues
  climbing while the attacker keeps trying during the lock window,
  which is what makes the escalation reachable.
* Successful login clears the counter and unlock timestamp.
* Decay: if 24 h has elapsed since ``first_failure_at`` and the account
  is not currently locked, the counter is reset on the next recorded
  failure (a legitimate user who mistyped once months ago doesn't stay
  at 1/5 forever).
* Lock state is **not** surfaced to the client — the caller returns
  the usual generic 401. Leaking lock state would let an attacker
  enumerate valid usernames.
* Once an account is locked, subsequent failures still bump the counter
  (so the 5/10/15 escalation remains reachable) but do NOT slide the
  ``locked_until`` window forwards. Otherwise an unauthenticated
  attacker can keep an admin permanently locked out by pinging the
  login endpoint in a loop — denial of service against the operator.
  An admin unlock path (``POST /api/users/{id}/unlock``) lets a fellow
  admin clear the lock once they've reauthenticated.

Guesses from many addresses
---------------------------

A lock per IP does not bound someone who has many addresses, so wrong
passwords are also counted per username across all of them. After
`_ACCOUNT_SLOW_AFTER` within `_DECAY_HOURS`, one login attempt per
`_ACCOUNT_SLOW_SECONDS` goes on to the password check and the rest are
refused as a wrong password is. This is never a lock: an address the
account signed in from in the last `_KNOWN_CLIENT_DAYS` days is not
slowed, so a stranger's guesses cannot keep the owner out. A sign-in
does not clear the count; it ends with its window, or by admin unlock.
A clock set back leaves times ahead of it: a count that began in the
future, or a next turn further off than `_ACCOUNT_SLOW_SECONDS`, is
read as one that cannot be read, and holds nobody back.

Nor is a browser the account signed in with in that time, wherever it
is now: it shows a cookie (see `mediaman.domain.auth.known_device`). The
cookie earns nothing else, and every other limit holds for a request
that carries it. Its wrong passwords are counted per browser as they
are per IP, and while a browser is locked its cookie counts for
nothing, so a copied cookie gives no more guesses than one address.

Concurrency
-----------

``record_failure`` uses ``INSERT ... ON CONFLICT DO UPDATE`` inside a
``BEGIN IMMEDIATE`` transaction so two concurrent failed logins from
different worker threads cannot race on the read-modify-write and
collide on the 5 / 10 / 15 threshold; a ``SELECT then UPDATE`` would lose
increments and delay (or skip) the escalation.
"""

from __future__ import annotations

import ipaddress
import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import NamedTuple, cast

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.shared.time import now_utc, parse_iso_strict_utc
from mediaman.shared.time import parse_iso_utc as _parse_iso

logger = logging.getLogger(__name__)

#: Threshold → lock duration (minutes). Ordered from highest to lowest
#: so the stricter lock wins when the count crosses both.
_LOCK_RULES: tuple[tuple[int, int], ...] = (
    (15, 24 * 60),  # 15+ failures → 24 hours
    (10, 60),  # 10-14 failures → 1 hour
    (5, 15),  # 5-9 failures → 15 minutes
)


def _window_for_count(count: int) -> int | None:
    for threshold, minutes in _LOCK_RULES:
        if count >= threshold:
            return minutes
    return None


#: Every counter key that is not a plain login key starts with this mark.
#: Usernames have no character rule, so `login_key` escapes the rare
#: username that starts with it: no username can produce another
#: namespace's key.
_NAMESPACE_MARK = "\x1f"

#: Prefix of the re-auth failure counter keys (see `reauth_key`).
REAUTH_LOCKOUT_PREFIX = f"{_NAMESPACE_MARK}reauth:"

_ESCAPED_LOGIN_PREFIX = f"{_NAMESPACE_MARK}login:"


def login_key(username: str) -> str:
    """Return the login failure counter key for *username*.

    The username itself, unless it starts with the namespace mark.
    """
    if username.startswith(_NAMESPACE_MARK):
        return f"{_ESCAPED_LOGIN_PREFIX}{username}"
    return username


def reauth_key(username: str) -> str:
    """Return the re-auth failure counter key for *username*."""
    return f"{REAUTH_LOCKOUT_PREFIX}{username}"


_LOGIN_IP_PREFIX = f"{_NAMESPACE_MARK}login-ip:"


def _ip_bucket(client_ip: str) -> str:
    """Return the part of *client_ip* a login counter is kept for.

    The full IPv4 address, or the /64 prefix for IPv6: one IPv6 host is
    usually handed a whole /64, so a per-address key would let it step
    past its own lock. Never contains the namespace mark.
    """
    try:
        addr = ipaddress.ip_address(client_ip.strip())
    except ValueError:
        return client_ip.replace(_NAMESPACE_MARK, "")
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(ipaddress.IPv6Network((int(addr) >> 64 << 64, 64)))
    return str(addr)


def login_ip_key(username: str, client_ip: str) -> str:
    """Return the login failure counter key for *username* from *client_ip*.

    Case-folded, so every capitals variant of a name shares one counter
    whether or not an account has it.
    """
    return spelled_login_ip_key(username.casefold(), client_ip)


def spelled_login_ip_key(username: str, client_ip: str) -> str:
    """Return the per-IP key exactly as *username* is spelled, as keys were once stored."""
    return f"{_LOGIN_IP_PREFIX}{_ip_bucket(client_ip)}{_NAMESPACE_MARK}{username}"


_LOGIN_DEVICE_PREFIX = f"{_NAMESPACE_MARK}login-device:"


def login_device_key(username: str, device: str) -> str:
    """Return the login failure counter key for *username* from the known browser *device*.

    Shaped as `login_ip_key` is, the browser's id in place of the address.
    """
    return f"{_LOGIN_DEVICE_PREFIX}{device}{_NAMESPACE_MARK}{username.casefold()}"


_LOGIN_ACCOUNT_PREFIX = f"{_NAMESPACE_MARK}login-all:"

#: Wrong passwords for one username within `_DECAY_HOURS`, from every
#: address together, after which its login attempts are slowed.
_ACCOUNT_SLOW_AFTER = 50

#: Once slowed, the seconds from one attempt let through to the next.
_ACCOUNT_SLOW_SECONDS = 30

#: Days an address, or a browser, stays known to an account after a sign-in
#: from it: past the longest session (90 days), so that who signs in as one
#: ends is known.
_KNOWN_CLIENT_DAYS = 180


def login_account_key(username: str) -> str:
    """Return the key of *username*'s failure counter across every IP.

    Case-folded like `login_ip_key`. Its ``locked_until`` is no lock: it is
    when the next slowed attempt may go on.
    """
    return f"{_LOGIN_ACCOUNT_PREFIX}{username.casefold()}"


def _log_fields(key: str) -> tuple[str, str, str]:
    """Return ``(scope, bucket, username)`` of a counter *key*, ready for a log line.

    The bucket is the IP bucket of a per-IP login key, the browser's id of a
    per-device one, ``-`` otherwise. Both it and the username are escaped: the
    bucket of an address that does not parse is the caller's own text.
    """
    for scope, prefix in (("login-ip", _LOGIN_IP_PREFIX), ("login-device", _LOGIN_DEVICE_PREFIX)):
        if key.startswith(prefix):
            bucket, _, name = key[len(prefix) :].partition(_NAMESPACE_MARK)
            return scope, _sanitise_log_field(bucket), _sanitise_log_field(name)
    if key.startswith(REAUTH_LOCKOUT_PREFIX):
        return "reauth", "-", _sanitise_log_field(key[len(REAUTH_LOCKOUT_PREFIX) :])
    if key.startswith(_ESCAPED_LOGIN_PREFIX):
        return "login", "-", _sanitise_log_field(key[len(_ESCAPED_LOGIN_PREFIX) :])
    return "login", "-", _sanitise_log_field(key)


def _user_login_keys(
    conn: sqlite3.Connection, username: str, *, devices: bool = False
) -> list[str]:
    """Return every stored login counter key of *username*, across all IPs and capitals.

    Includes the username-only key older rows were stored under, and with
    *devices* those of its known browsers. Matched by splitting each key
    in Python rather than with ``LIKE``, whose wildcards a username may
    contain.
    """
    folded = username.casefold()
    keys = []
    for prefix in (_LOGIN_IP_PREFIX, _LOGIN_DEVICE_PREFIX) if devices else (_LOGIN_IP_PREFIX,):
        rows = conn.execute(
            "SELECT username FROM login_failures WHERE substr(username, 1, ?) = ?",
            (len(prefix), prefix),
        ).fetchall()
        keys += [
            row["username"]
            for row in rows
            if row["username"][len(prefix) :].partition(_NAMESPACE_MARK)[2].casefold() == folded
        ]
    keys.append(login_key(username))
    return keys


#: After this long with no failures, reset the counter on the next
#: recorded failure. Stops one-off typos staying on the record forever.
_DECAY_HOURS = 24


def is_locked_out(conn: sqlite3.Connection, username: str) -> bool:
    """Return True if *username* is currently locked out.

    Does not mutate state. Intended to be called before the password
    check so a locked account short-circuits bcrypt entirely.

    The *username* is used verbatim as the lockout key — NOT lowercased.
    ``admin_users.username`` is a case-sensitive column (no ``NOCASE``
    collation), so the credential lookup in ``_verify_credentials_against_db``
    matches case-sensitively. Lowercasing the lockout key here would
    desynchronise the two: ``Admin`` and ``admin`` would share one
    counter but be two distinct rows, enabling a cross-case lockout-DoS
    (lock ``Admin`` to lock out the real ``admin``) and a success-path
    counter mismatch. Keep the lockout key identical to the authentication
    boundary's identity.
    """
    if not username:
        return False
    row = conn.execute(
        "SELECT locked_until FROM login_failures WHERE username = ?",
        (username,),
    ).fetchone()
    if row is None:
        return False
    raw_locked_until = row["locked_until"]
    # A NULL/empty ``locked_until`` is the legitimate "counted failures
    # but no active lock" state — not locked.
    if not raw_locked_until:
        return False
    # Strict parse + fail-closed: a NON-EMPTY but unparseable
    # ``locked_until`` is treated as STILL LOCKED, consistent with the
    # session store. An attacker who could corrupt the stored value
    # must not be able to escape the lock by garbling it.
    locked_until = parse_iso_strict_utc(raw_locked_until)
    if locked_until is None:
        scope, bucket, name = _log_fields(username)
        logger.warning(
            "auth.lockout_corrupt_locked_until scope=%s user=%s ip=%s "
            "locked_until=%r reason=fail_closed",
            scope,
            name,
            bucket,
            raw_locked_until,
        )
        return True
    return not locked_until <= now_utc()


def _update_failure_row(
    conn: sqlite3.Connection,
    username: str,
    now_iso: str,
) -> sqlite3.Row:
    """UPSERT the failure counter and return the updated row.

    The atomic UPSERT bumps failure_count in one shot so two
    concurrent writers cannot both observe the same pre-increment
    value and write the same post-increment value back.
    """
    conn.execute(
        """
        INSERT INTO login_failures
            (username, failure_count, first_failure_at, locked_until)
        VALUES (?, 1, ?, NULL)
        ON CONFLICT(username) DO UPDATE SET
            failure_count = failure_count + 1
        """,
        (username, now_iso),
    )
    return cast(
        sqlite3.Row,
        conn.execute(
            "SELECT failure_count, first_failure_at, locked_until "
            "FROM login_failures WHERE username = ?",
            (username,),
        ).fetchone(),
    )


def _apply_decay(
    conn: sqlite3.Connection,
    username: str,
    now: datetime,
    now_iso: str,
    count: int,
    first_failure: datetime | None,
    currently_locked: bool,
) -> tuple[int, datetime | None]:
    """Reset the counter if the streak is stale and the account is unlocked.

    Decay: a streak older than 24 h that isn't currently locked is
    stale. Reset to 1 (we just counted this attempt) and bump the
    first_failure marker to now. A locked account never decays —
    otherwise an attacker who waits out 24 h could reset the
    counter by trying one more time.

    Returns the (possibly updated) count and first_failure values.
    """
    if (
        first_failure is not None
        and (now - first_failure) > timedelta(hours=_DECAY_HOURS)
        and not currently_locked
    ):
        count = 1
        first_failure = now
        conn.execute(
            "UPDATE login_failures "
            "SET failure_count = 1, first_failure_at = ?, locked_until = NULL "
            "WHERE username = ?",
            (now_iso, username),
        )
    return count, first_failure


def _ensure_first_failure(
    conn: sqlite3.Connection,
    username: str,
    now: datetime,
    now_iso: str,
    first_failure: datetime | None,
) -> datetime:
    if first_failure is None:
        conn.execute(
            "UPDATE login_failures SET first_failure_at = ? WHERE username = ?",
            (now_iso, username),
        )
        return now
    return first_failure


def _apply_lockout(
    conn: sqlite3.Connection,
    username: str,
    now: datetime,
    count: int,
    currently_locked: bool,
) -> int | None:
    """Write the lockout row and log if a threshold is crossed.

    Apply the strictest threshold hit at this count.

    Window-extension policy:

    * If the account is NOT currently locked, slide the window
      forward to ``now + minutes``. This makes a sustained attack burn against
      an ever-fresh timer.
    * If the account IS currently locked AND the new threshold is
      STRICTER than the previous threshold this row was last
      locked at (10-failure / 15-failure escalation), promote the
      window. We compare *threshold band*, not *expiry timestamp*
      — otherwise every additional sub-threshold failure would
      slide the window forwards by a few microseconds, and a sustained
      attacker could keep the account locked out indefinitely.
    * If the account IS currently locked AND we're still in the
      same severity band, leave ``locked_until`` alone. Otherwise
      an unauthenticated attacker can keep an admin permanently
      locked out by pinging the login endpoint in a loop.

    The counter still climbs (so the 10 / 15 thresholds remain
    reachable) — we only refuse to slide an existing window
    forwards on bad attempts that don't escalate the severity.
    """
    minutes = _window_for_count(count)
    if minutes is not None:
        # Derive the previous threshold band from the count BEFORE
        # this attempt, so the very first failure that crosses a
        # threshold (5, 10, 15) is recognised as an escalation
        # rather than a same-band re-lock.
        previous_minutes = _window_for_count(count - 1)
        should_promote = (
            not currently_locked or previous_minutes is None or minutes > previous_minutes
        )
        if should_promote:
            conn.execute(
                "UPDATE login_failures SET locked_until = ? WHERE username = ?",
                ((now + timedelta(minutes=minutes)).isoformat(), username),
            )
            scope, bucket, name = _log_fields(username)
            logger.warning(
                "auth.account_locked scope=%s user=%s ip=%s count=%d minutes=%d",
                scope,
                name,
                bucket,
                count,
                minutes,
            )
        else:
            scope, bucket, name = _log_fields(username)
            logger.info(
                "auth.lock_window_unchanged scope=%s user=%s ip=%s count=%d minutes=%d "
                "reason=already_locked_no_escalation",
                scope,
                name,
                bucket,
                count,
                minutes,
            )
    return minutes


def _record_failure_in_tx(
    conn: sqlite3.Connection,
    username: str,
    now: datetime,
    now_iso: str,
) -> int | None:
    """Orchestrate the failure-recording steps inside an open transaction.

    Assumes ``BEGIN IMMEDIATE`` has already been issued by the caller so
    the read-modify-write is serialised across worker threads.
    """
    row = _update_failure_row(conn, username, now_iso)
    count = int(row["failure_count"] or 1)
    first_failure = _parse_iso(row["first_failure_at"])
    locked_until = _parse_iso(row["locked_until"])
    currently_locked = locked_until is not None and locked_until > now

    count, first_failure = _apply_decay(
        conn, username, now, now_iso, count, first_failure, currently_locked
    )
    _ensure_first_failure(conn, username, now, now_iso, first_failure)
    return _apply_lockout(conn, username, now, count, currently_locked)


#: Minimum seconds between prunes started from `record_failure`.
_PRUNE_INTERVAL = 60.0
_last_prune_at = float("-inf")
_prune_lock = threading.Lock()


def _maybe_prune_stale_failures(conn: sqlite3.Connection) -> None:
    """Prune stale failure rows at most once per `_PRUNE_INTERVAL`, never raising.

    Failed logins for unknown usernames add rows with no session in play,
    so the session sweep alone cannot bound the table. A prune error must
    not break the login attempt whose failure was just recorded.
    """
    global _last_prune_at
    if time.monotonic() - _last_prune_at < _PRUNE_INTERVAL:
        return
    with _prune_lock:
        mono = time.monotonic()
        if mono - _last_prune_at < _PRUNE_INTERVAL:
            return
        _last_prune_at = mono
    try:
        prune_stale_failures(conn)
    except Exception:
        logger.warning("auth.lockout_prune_failed", exc_info=True)


def record_failure(conn: sqlite3.Connection, username: str) -> int | None:
    """Record a failed login attempt for *username*.

    Atomically increments the counter inside a ``BEGIN IMMEDIATE``
    transaction and applies the escalating lockout window (5 / 10 / 15
    thresholds → 15 min / 1 h / 24 h). Applies the 24 h decay for stale
    streaks that are not currently locked.

    Returns the lock-duration in minutes that now applies, or ``None``
    when no threshold is crossed. Callers can use this to surface a
    429 + ``Retry-After`` without re-querying the DB (lock state is
    still not exposed to the HTTP client — the caller translates the
    duration into a generic retry window).

    The *username* is used verbatim as the lockout key — NOT lowercased —
    so the counter aligns with the case-sensitive ``admin_users.username``
    lookup at the authentication boundary (see `is_locked_out`).
    """
    if not username:
        return None
    now = now_utc()
    now_iso = now.isoformat()

    # BEGIN IMMEDIATE acquires the writer lock before reading, so the
    # read-modify-write pattern below is serialised across worker
    # threads / connections instead of racing on the counter.
    # ``with conn:`` commits on normal exit and rolls back on exception;
    # the explicit BEGIN IMMEDIATE here preserves the write-lock semantics.
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        minutes = _record_failure_in_tx(conn, username, now, now_iso)
    _maybe_prune_stale_failures(conn)
    return minutes


def _in_window(first_failure: datetime | None, now: datetime) -> bool:
    """Whether a count begun at *first_failure* still counts at *now*.

    Not one begun in the future: the clock was set back, and how long ago it began is unknown.
    """
    return first_failure is not None and timedelta(0) <= now - first_failure <= timedelta(
        hours=_DECAY_HOURS
    )


def _slowed(row: sqlite3.Row | None, now: datetime) -> bool:
    """Whether the account-wide counter *row* slows its username's login attempts at *now*."""
    if row is None or int(row["failure_count"] or 0) < _ACCOUNT_SLOW_AFTER:
        return False
    return _in_window(_parse_iso(row["first_failure_at"]), now)


def _must_wait(next_turn_at: str | None, now: datetime) -> bool:
    """Whether a slowed attempt at *now* has to wait for the turn stored as *next_turn_at*.

    A time that cannot be read holds nobody back, and neither does one further off than a
    turn ever is, which a clock set back leaves: this must never become a lock.
    """
    next_turn = _parse_iso(next_turn_at)
    return next_turn is not None and now < next_turn <= now + timedelta(
        seconds=_ACCOUNT_SLOW_SECONDS
    )


def _signed_in_from(conn: sqlite3.Connection, username: str, client_ip: str) -> bool:
    """Whether *username*'s account signed in from *client_ip* in the last `_KNOWN_CLIENT_DAYS`."""
    from mediaman.shared.audit import sign_in_addresses

    since = now_utc() - timedelta(days=_KNOWN_CLIENT_DAYS)
    bucket = _ip_bucket(client_ip)
    return any(_ip_bucket(ip) == bucket for ip in sign_in_addresses(conn, username, since))


def _signed_in_with(conn: sqlite3.Connection, username: str, device: str | None) -> bool:
    """Whether *device* is a browser known to *username*'s account that is not locked."""
    return device is not None and not is_locked_out(conn, login_device_key(username, device))


def take_login_turn(
    conn: sqlite3.Connection, username: str, client_ip: str, device: str | None = None
) -> bool:
    """Return whether a login attempt on *username* from *client_ip* may check its password.

    Always, until the username is slowed (see the module docstring), and
    for an address its account signed in from or a known browser *device*
    that is not locked. Otherwise only when `_ACCOUNT_SLOW_SECONDS` have
    passed since the last attempt let through, which this one then
    becomes. A refusal writes nothing and waits for no write lock, so
    refused attempts never push the next turn back, nor hold up a write.
    """
    key = login_account_key(username)
    row = conn.execute(
        "SELECT failure_count, first_failure_at, locked_until FROM login_failures"
        " WHERE username = ?",
        (key,),
    ).fetchone()
    # The clock is read after the row, here and below: a turn stored by then is never
    # further off than a turn lasts, unless the clock was set back.
    now = now_utc()
    if (
        not _slowed(row, now)
        or _signed_in_with(conn, username, device)
        or _signed_in_from(conn, username, client_ip)
    ):
        return True
    if _must_wait(row["locked_until"], now):
        return False
    # Read again under the write lock, so that of attempts sent at once only one takes the turn.
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT locked_until FROM login_failures WHERE username = ?", (key,)
        ).fetchone()
        now = now_utc()
        if row is not None and _must_wait(row["locked_until"], now):
            return False
        conn.execute(
            "UPDATE login_failures SET locked_until = ? WHERE username = ?",
            ((now + timedelta(seconds=_ACCOUNT_SLOW_SECONDS)).isoformat(), key),
        )
    return True


def record_account_failure(conn: sqlite3.Connection, username: str) -> None:
    """Count a wrong login password for *username* towards the slowing of its attempts."""
    key = login_account_key(username)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        # Read under the lock: a count another attempt began a moment ago is not in the future.
        now = now_utc()
        now_iso = now.isoformat()
        row = _update_failure_row(conn, key, now_iso)
        if not _in_window(_parse_iso(row["first_failure_at"]), now):
            conn.execute(
                "UPDATE login_failures "
                "SET failure_count = 1, first_failure_at = ?, locked_until = NULL "
                "WHERE username = ?",
                (now_iso, key),
            )
        elif int(row["failure_count"]) == _ACCOUNT_SLOW_AFTER:
            logger.warning(
                "auth.account_slowed user=%s count=%d seconds=%d",
                _sanitise_log_field(username),
                _ACCOUNT_SLOW_AFTER,
                _ACCOUNT_SLOW_SECONDS,
            )


_turns_guard = threading.Lock()
_turns: dict[str, tuple[threading.Lock, int]] = {}


@contextmanager
def one_attempt_at_a_time(username: str) -> Iterator[None]:
    """Hold *username*'s turn while its password is checked and the result counted.

    Each attempt then reads the lock as the attempts before it left it, and none is refused
    for a lock that an attempt still being checked may yet take back. The process runs one
    worker, so a lock in memory holds every attempt.
    """
    with _turns_guard:
        turn, waiting = _turns.get(username, (threading.Lock(), 0))
        _turns[username] = (turn, waiting + 1)
    try:
        with turn:
            yield
    finally:
        with _turns_guard:
            turn, waiting = _turns[username]
            if waiting == 1:
                del _turns[username]
            else:
                _turns[username] = (turn, waiting - 1)


def record_success(conn: sqlite3.Connection, username: str) -> None:
    """Clear the failure counter after a successful login.

    The *username* is used verbatim — matching the key written by
    `record_failure` and looked up by `is_locked_out`.
    """
    if not username:
        return
    with conn:
        conn.execute(
            "DELETE FROM login_failures WHERE username = ?",
            (username,),
        )


def clear_unlocked_login_failures(conn: sqlite3.Connection, username: str) -> None:
    """Clear *username*'s login failure counters, from every IP, that hold no lock.

    For a password proved outside the login form (re-auth, password
    change): it ends a streak of typos, but must not lift a lock that
    someone else's guesses set.
    """
    # The write lock is taken before the check, so a lock set by a
    # concurrent failure cannot land between the check and the delete.
    # ``is_locked_out`` is the one definition of "locked", corrupt
    # ``locked_until`` values included (those stay locked).
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for key in _user_login_keys(conn, username):
            if not is_locked_out(conn, key):
                conn.execute("DELETE FROM login_failures WHERE username = ?", (key,))


def prune_stale_failures(conn: sqlite3.Connection) -> int:
    """Delete failure rows that no longer count and hold no active lock.

    A row whose streak began more than `_DECAY_HOURS` ago and whose lock
    (if any) has ended is one the next failure would reset to 1 anyway,
    so deleting it changes nothing the lockout counts. A row with an
    active lock, or one whose ``locked_until`` cannot be parsed (fail
    closed, as in `is_locked_out`), is never deleted. Returns the
    number of rows deleted. Commits.
    """
    now = now_utc()
    cutoff = (now - timedelta(hours=_DECAY_HOURS)).isoformat()
    with conn:
        # The write lock is taken first, so a lock set by a concurrent
        # failure cannot land between the check and the delete.
        conn.execute("BEGIN IMMEDIATE")
        deleted = conn.execute(
            "DELETE FROM login_failures WHERE first_failure_at < ? "
            "AND (locked_until IS NULL OR locked_until = '')",
            (cutoff,),
        ).rowcount
        for row in conn.execute(
            "SELECT username, locked_until FROM login_failures "
            "WHERE first_failure_at < ? AND locked_until != ''",
            (cutoff,),
        ).fetchall():
            locked_until = parse_iso_strict_utc(row["locked_until"])
            if locked_until is not None and locked_until <= now:
                conn.execute("DELETE FROM login_failures WHERE username = ?", (row["username"],))
                deleted += 1
    return deleted or 0


def admin_unlock(conn: sqlite3.Connection, username: str) -> bool:
    """Clear the login (from every IP and known browser) and re-auth failure counters and locks
    for *username*.

    The count that slows its login attempts goes with them.

    Returns True when there was an existing record to delete, False
    when *username* was already unlocked (or never existed). Callers
    can use the return value to decide whether to log a "no-op" event.

    Does NOT commit — the caller commits inside the wider transaction
    that records the audit row, so the unlock and audit land
    atomically.
    """
    if not username:
        return False
    keys = [
        *_user_login_keys(conn, username, devices=True),
        reauth_key(username),
        login_account_key(username),
    ]
    cur = conn.executemany(
        "DELETE FROM login_failures WHERE username = ?",
        [(key,) for key in keys],
    )
    return (cur.rowcount or 0) > 0


class UnlockResult(NamedTuple):
    """Outcome of `admin_unlock_with_audit`."""

    #: A login or re-auth lock was in force (not merely a failure count).
    was_locked: bool
    #: Any failure record existed and was deleted.
    cleared: bool


def admin_unlock_with_audit(
    conn: sqlite3.Connection,
    target_username: str,
    *,
    audit_actor: str,
    audit_ip: str = "",
    target_id: int,
) -> UnlockResult:
    """Clear *target_username*'s lock and audit-log the unlock atomically.

    Wraps `admin_unlock` and `security_event_or_raise` in a
    single ``BEGIN IMMEDIATE`` block so the unlock and the audit row
    land together — if the audit insert fails, the unlock rolls back.
    The result tells the caller whether a lock was in force and whether
    any failure record was cleared; the audit row's ``had_lock`` is the
    former.
    """
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        was_locked = any(
            is_locked_out(conn, key)
            for key in [*_user_login_keys(conn, target_username), reauth_key(target_username)]
        )
        cleared = admin_unlock(conn, target_username)
        from mediaman.shared.audit import security_event_or_raise

        security_event_or_raise(
            conn,
            event="user.unlocked",
            actor=audit_actor,
            ip=audit_ip,
            detail={
                "target_id": target_id,
                "target_username": target_username,
                "had_lock": was_locked,
            },
        )
    return UnlockResult(was_locked, cleared)
