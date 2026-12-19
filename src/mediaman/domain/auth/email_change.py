"""A person's own change of email address, held until the link mailed to the new address is opened.

The change waits in the account's row (``pending_email``, when it was asked for and a nonce),
whether or not another account holds the address, so the asking tells nothing of other accounts.
Only a link for the waiting address, its nonce and the address the account has now applies it,
and applying or cancelling it, or any other change of the address, ends every link made for it.
"""

from __future__ import annotations

import hmac
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from mediaman.domain.auth.password_hash._user_crud import _held_by_another_user
from mediaman.platform.crypto import EmailChangeTokenPayload, email_change_token_is_from
from mediaman.shared.audit import security_event_or_raise
from mediaman.shared.email_validation import validate_email_address
from mediaman.shared.time import now_utc

#: How long a change waits for its link, as the link itself lives.
PENDING_LIFE = timedelta(hours=24)

_CLEAR = "pending_email = NULL, pending_email_at = NULL, pending_email_nonce = NULL"


@dataclass(frozen=True)
class PendingChange:
    """A change just asked for: what the link must carry, and whether a link may be sent."""

    user_id: int
    email: str
    current: str | None
    nonce: str
    free: bool


@dataclass(frozen=True)
class ConfirmResult:
    outcome: Literal["changed", "taken", "gone"]
    email: str = ""
    previous: str | None = None


def start_email_change(
    conn: sqlite3.Connection, username: str, email: str, *, audit_ip: str = ""
) -> PendingChange | None:
    """Hold *email* as the address *username* is changing to, ending any link made before.

    Returns ``None`` for an unknown user. ``free`` says no other account holds the address, so
    the link may go to it; the row is written the same either way.

    Raises:
        ValueError: the address is malformed.
    """
    normalised = email.strip()
    validate_email_address(normalised)
    nonce = secrets.token_urlsafe(16)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id, email FROM admin_users WHERE username = ?", (username,)
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE admin_users SET pending_email = ?, pending_email_at = ?,"
            " pending_email_nonce = ? WHERE id = ?",
            (normalised, now_utc().isoformat(), nonce, row["id"]),
        )
        free = not _held_by_another_user(conn, username, normalised)
        security_event_or_raise(
            conn,
            event="user.email_change_asked",
            actor=username,
            ip=audit_ip,
            detail={"email": normalised},
        )
    return PendingChange(row["id"], normalised, row["email"], nonce, free)


def _waiting(asked_at: str | None) -> bool:
    if not asked_at:
        return False
    try:
        return now_utc() - datetime.fromisoformat(asked_at) < PENDING_LIFE
    except (TypeError, ValueError):
        return False


def pending_email_of(conn: sqlite3.Connection, username: str) -> str | None:
    """The address *username* is waiting to confirm, or ``None``; a change over a day old is
    dropped here, so an address it named does not stay on the account."""
    row = conn.execute(
        "SELECT pending_email, pending_email_at FROM admin_users WHERE username = ?",
        (username,),
    ).fetchone()
    if row is None or not row["pending_email"]:
        return None
    if not _waiting(row["pending_email_at"]):
        cancel_email_change(conn, username)
        return None
    pending: str = row["pending_email"]
    return pending


def cancel_email_change(
    conn: sqlite3.Connection, username: str, *, audit_ip: str | None = None
) -> None:
    """Drop the change *username* is waiting on; with *audit_ip*, as the person's own act."""
    with conn:
        cleared = conn.execute(
            f"UPDATE admin_users SET {_CLEAR} WHERE username = ? AND pending_email IS NOT NULL",
            (username,),
        ).rowcount
        if audit_ip is not None and cleared > 0:
            security_event_or_raise(
                conn, event="user.email_change_cancelled", actor=username, ip=audit_ip
            )


_ROW = (
    "SELECT username, email, pending_email, pending_email_at, pending_email_nonce"
    " FROM admin_users WHERE id = ?"
)


def _fits(row: sqlite3.Row | None, link: EmailChangeTokenPayload, secret_key: str) -> bool:
    return (
        row is not None
        and bool(row["pending_email"])
        and bool(row["pending_email_nonce"])
        and hmac.compare_digest(row["pending_email_nonce"].encode(), link["n"].encode())
        and row["pending_email"] == link["new"]
        and _waiting(row["pending_email_at"])
        and email_change_token_is_from(link, row["email"], secret_key)
    )


def link_waiting(conn: sqlite3.Connection, link: EmailChangeTokenPayload, secret_key: str) -> bool:
    """Whether the change *link* was made for is still the one waiting; changes nothing."""
    return _fits(conn.execute(_ROW, (link["uid"],)).fetchone(), link, secret_key)


def confirm_email_change(
    conn: sqlite3.Connection,
    link: EmailChangeTokenPayload,
    secret_key: str,
    *,
    audit_ip: str = "",
) -> ConfirmResult:
    """Apply the change *link* was made for, if it is still the one waiting.

    ``gone`` when the change was applied, cancelled, asked again or is over a day old, or the
    account's address is no longer the one the link was made from; ``taken`` when another
    account has the address by now, which ends the change.
    """
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(_ROW, (link["uid"],)).fetchone()
        if not _fits(row, link, secret_key):
            return ConfirmResult("gone")
        username, previous, new = row["username"], row["email"], row["pending_email"]
        conn.execute(f"UPDATE admin_users SET {_CLEAR} WHERE id = ?", (link["uid"],))
        if _held_by_another_user(conn, username, new):
            return ConfirmResult("taken", new)
        conn.execute("UPDATE admin_users SET email = ? WHERE id = ?", (new, link["uid"]))
        security_event_or_raise(
            conn,
            event="user.email_updated",
            actor=username,
            ip=audit_ip,
            detail={"cleared": False, "email": new, "previous": previous, "by_link": True},
        )
    return ConfirmResult("changed", new, previous)
