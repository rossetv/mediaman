"""Storage for the OAuth 2.1 authorisation server that lets Claude connect as a mediaman user.

Clients are public (no secret). Codes, access tokens, refresh tokens and confirmation codes
are stored only as `hash_token` digests; the plain value is handed out once and never logged.
A connection is a row created when a code is exchanged. It inherits its user's role, read
fresh from ``admin_users`` on every call, and dies with the user's credentials.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.shared.time import now_utc

ACCESS_TOKEN_TTL = timedelta(hours=1)
REFRESH_TOKEN_TTL = timedelta(days=30)
CODE_TTL = timedelta(minutes=5)
CONFIRMATION_TTL = timedelta(minutes=5)
#: How long after a person starts in Profile one Claude can be connected to their account.
WINDOW_TTL = timedelta(minutes=10)
WINDOW_JUST_OVER = timedelta(hours=1)
#: How long the previous refresh token still answers after a rotation.
REFRESH_GRACE = timedelta(seconds=60)
#: Clients that never got an approval are purged after this long unseen.
UNAPPROVED_CLIENT_TTL = timedelta(hours=24)
UNAPPROVED_CLIENT_CAP = 500
#: A client seen this recently is mid sign-in, and is never evicted to make room.
UNAPPROVED_CLIENT_GRACE = timedelta(minutes=10)
#: Live connections one user may hold; a new one drops their oldest.
MAX_CONNECTIONS_PER_USER = 10
#: Approved clients with no connection left are purged after this long.
IDLE_CLIENT_TTL = timedelta(days=30)
_TOUCH_INTERVAL = timedelta(minutes=1)
_CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]{43,128}")

_ALLOWED_CALLBACKS = frozenset(
    {
        "https://claude.ai/api/mcp/auth_callback",
        "https://claude.com/api/mcp/auth_callback",
    }
)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class OAuthError(Exception):
    """A refusal, carrying the OAuth error code (``invalid_grant``, ``invalid_client_metadata`` ...)."""

    def __init__(self, error: str, description: str = "") -> None:
        super().__init__(error, description)
        self.error = error
        self.description = description


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str
    expires_in: int
    connection_public_id: str


@dataclass(frozen=True)
class Caller:
    """The connection behind a bearer token and the user it acts as, read fresh."""

    connection_id: int
    public_id: str
    user_id: int
    username: str
    role: str
    must_change_password: bool
    client_id: str
    display_name: str


@dataclass(frozen=True)
class Confirmation:
    payload: dict[str, Any]
    digest: str


@dataclass(frozen=True)
class Window:
    """A person's ten minutes for connecting a Claude, on the server's clock.

    ``ends_at`` stays after the window is over or spent; ``connected`` is the public id of the
    connection it made, which may have been revoked since.
    """

    open: bool
    ends_at: str | None
    now: str
    connected: str | None


def _now() -> datetime:
    return now_utc()


def _iso(moment: datetime) -> str:
    return moment.isoformat()


def is_claude_callback(uri: str) -> bool:
    return uri in _ALLOWED_CALLBACKS


def valid_redirect_uri(uri: str) -> bool:
    """True for the two Claude callbacks and for loopback http on any port, path ``/callback``."""
    if uri in _ALLOWED_CALLBACKS:
        return True
    try:
        parts = urlsplit(uri)
        parts.port  # noqa: B018 - raises ValueError on a malformed port
    except ValueError:
        return False
    return (
        parts.scheme == "http"
        and parts.hostname in _LOOPBACK_HOSTS
        and parts.path == "/callback"
        and not parts.query
        and not parts.fragment
        and parts.username is None
        and parts.password is None
    )


# --- clients ------------------------------------------------------------------------------


def register_client(conn: sqlite3.Connection, metadata: dict[str, Any]) -> str:
    """Store a public client and return its id. Refuses any redirect URI off the allowlist.

    Raises ``OAuthError("temporarily_unavailable")`` when no client can be evicted to make room.
    """
    uris = metadata.get("redirect_uris")
    if not isinstance(uris, list) or not uris:
        raise OAuthError("invalid_redirect_uri", "redirect_uris is required")
    for uri in uris:
        if not isinstance(uri, str) or not valid_redirect_uri(uri):
            raise OAuthError("invalid_redirect_uri", "redirect uri not allowed")
    if metadata.get("token_endpoint_auth_method", "none") != "none":
        raise OAuthError("invalid_client_metadata", "only public clients are supported")
    stored = {k: v for k, v in metadata.items() if k not in ("client_secret", "client_id")}
    name = metadata.get("client_name")
    client_id = secrets.token_urlsafe(24)
    now = _iso(_now())
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        evict_unapproved(conn, UNAPPROVED_CLIENT_CAP)
        # Seen at registration, so a new client keeps its place until its first authorize.
        conn.execute(
            "INSERT INTO oauth_clients (client_id, metadata, client_name, created_at, last_seen_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (client_id, json.dumps(stored), name if isinstance(name, str) else None, now, now),
        )
    return client_id


def get_client(conn: sqlite3.Connection, client_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT metadata, approved_at FROM oauth_clients WHERE client_id = ?", (client_id,)
    ).fetchone()
    if row is None:
        return None
    client: dict[str, Any] = json.loads(row["metadata"])
    client["client_id"] = client_id
    client["approved"] = row["approved_at"] is not None
    return client


def evict_unapproved(conn: sqlite3.Connection, cap: int) -> None:
    """Make room for one more unapproved client: drop the oldest ones past the cap.

    Does not commit. Approved clients, and clients seen within `UNAPPROVED_CLIENT_GRACE`, are
    never touched; raises ``OAuthError("temporarily_unavailable")`` when that leaves too few to drop.
    """
    over = (
        conn.execute("SELECT COUNT(*) FROM oauth_clients WHERE approved_at IS NULL").fetchone()[0]
        - cap
        + 1
    )
    if over > 0:
        cur = conn.execute(
            "DELETE FROM oauth_clients WHERE client_id IN ("
            " SELECT client_id FROM oauth_clients WHERE approved_at IS NULL"
            " AND (last_seen_at IS NULL OR last_seen_at <= ?)"
            " ORDER BY created_at, rowid LIMIT ?)",
            (_iso(_now() - UNAPPROVED_CLIENT_GRACE), over),
        )
        if cur.rowcount < over:
            raise OAuthError("temporarily_unavailable", "too many sign-ins are in progress")


# --- the ten minutes ----------------------------------------------------------------------


def open_window(conn: sqlite3.Connection, user_id: int) -> None:
    """Start the user's ten minutes afresh."""
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO claude_windows (user_id, expires_at) VALUES (?, ?)",
            (user_id, _iso(_now() + WINDOW_TTL)),
        )


def window_state(conn: sqlite3.Connection, user_id: int) -> Window:
    now = _iso(_now())
    row = conn.execute(
        "SELECT expires_at, used_at, connection_public_id FROM claude_windows WHERE user_id = ?",
        (user_id,),
    ).fetchone()
    if row is None:
        return Window(open=False, ends_at=None, now=now, connected=None)
    return Window(
        open=row["used_at"] is None and row["expires_at"] > now,
        ends_at=row["expires_at"] or None,
        now=now,
        connected=row["connection_public_id"],
    )


def window_just_over(conn: sqlite3.Connection, user_id: int) -> bool:
    """Whether the user's ten minutes, no longer open, ran out, were used or stopped lately."""
    row = conn.execute(
        "SELECT 1 FROM claude_windows WHERE user_id = ? AND COALESCE(used_at, expires_at) > ?",
        (user_id, _iso(_now() - WINDOW_JUST_OVER)),
    ).fetchone()
    return row is not None


def stop_window(conn: sqlite3.Connection, user_id: int) -> None:
    """End the user's ten minutes, with any approval Claude has not yet collected.

    A connection they already made stays, and `window_state` goes on naming it.
    """
    with conn:
        # The row is kept, with no end to show, so that a late arrival is told the time is over.
        conn.execute(
            "UPDATE claude_windows SET used_at = COALESCE(used_at, MIN(expires_at, ?)),"
            " expires_at = '' WHERE user_id = ?",
            (_iso(_now()), user_id),
        )
        conn.execute("DELETE FROM oauth_codes WHERE user_id = ? AND used = 0", (user_id,))


# --- codes and tokens ---------------------------------------------------------------------


def issue_code(
    conn: sqlite3.Connection,
    *,
    client_id: str,
    user_id: int,
    display_name: str,
    redirect_uri: str,
    code_challenge: str,
    resource: str | None = None,
) -> str:
    """Spend the user's window on an authorisation code and return it. Only its hash is kept.

    Raises ``OAuthError("invalid_request")`` unless the challenge is 43 to 128 base64url characters,
    and ``OAuthError("window_closed")`` unless the user has a window neither over nor spent.
    """
    if not _CHALLENGE_RE.fullmatch(code_challenge):
        raise OAuthError("invalid_request", "code_challenge is not a valid S256 challenge")
    code = secrets.token_urlsafe(32)
    now = _iso(_now())
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE claude_windows SET used_at = ?"
            " WHERE user_id = ? AND used_at IS NULL AND expires_at > ?",
            (now, user_id, now),
        )
        if cur.rowcount != 1:
            raise OAuthError("window_closed", "start connecting Claude from Profile")
        conn.execute(
            "INSERT INTO oauth_codes (code_hash, client_id, user_id, display_name, redirect_uri,"
            " code_challenge, resource, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                hash_token(code),
                client_id,
                user_id,
                display_name,
                redirect_uri,
                code_challenge,
                resource,
                _iso(_now() + CODE_TTL),
            ),
        )
    return code


def _pkce_matches(verifier: str, challenge: str) -> bool:
    digest = hashlib.sha256(verifier.encode(errors="replace")).digest()
    expected = base64.urlsafe_b64encode(digest).rstrip(b"=")
    return hmac.compare_digest(expected, challenge.encode(errors="replace"))


def _must_change(conn: sqlite3.Connection, user_id: int) -> bool:
    row = conn.execute(
        "SELECT must_change_password FROM admin_users WHERE id = ?", (user_id,)
    ).fetchone()
    return row is None or bool(row["must_change_password"])


def _mint_access_token(conn: sqlite3.Connection, connection_id: int, now: datetime) -> str:
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO oauth_access_tokens (token_hash, connection_id, expires_at) VALUES (?, ?, ?)",
        (hash_token(token), connection_id, _iso(now + ACCESS_TOKEN_TTL)),
    )
    return token


def exchange_code(
    conn: sqlite3.Connection,
    *,
    code: str,
    client_id: str,
    redirect_uri: str,
    code_verifier: str,
    resource: str | None = None,
) -> TokenPair:
    """Trade a code for a connection and its first token pair.

    The code is spent by the first attempt, right or wrong. Raises ``OAuthError("invalid_grant")``
    on a spent, expired or mismatched code, a PKCE mismatch, a resource other than the one the
    code was issued for, or a user who must change their password; ``invalid_client`` when the
    client is gone.
    """
    now = _now()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "UPDATE oauth_codes SET used = 1 WHERE code_hash = ? AND used = 0 AND expires_at > ?",
            (hash_token(code), _iso(now)),
        )
        if cur.rowcount != 1:
            raise OAuthError("invalid_grant", "code is invalid or already used")
        row = conn.execute(
            "SELECT * FROM oauth_codes WHERE code_hash = ?", (hash_token(code),)
        ).fetchone()
        if get_client(conn, client_id) is None:
            conn.commit()
            raise OAuthError("invalid_client", "unknown client")
        if (
            row["client_id"] != client_id
            or row["redirect_uri"] != redirect_uri
            or (resource is not None and resource != row["resource"])
            or not _pkce_matches(code_verifier, row["code_challenge"])
        ):
            conn.commit()  # keep the spent flag
            raise OAuthError("invalid_grant", "code does not match the request")
        if _must_change(conn, row["user_id"]):
            conn.commit()
            raise OAuthError("invalid_grant", "sign in to mediaman to change your password")
        refresh = secrets.token_urlsafe(32)
        public_id = secrets.token_urlsafe(12)
        cur = conn.execute(
            "INSERT INTO mcp_connections (public_id, user_id, client_id, display_name, created_at,"
            " refresh_hash, refresh_expires, resource) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                public_id,
                row["user_id"],
                client_id,
                row["display_name"],
                _iso(now),
                hash_token(refresh),
                _iso(now + REFRESH_TOKEN_TTL),
                row["resource"],
            ),
        )
        access = _mint_access_token(conn, int(cur.lastrowid or 0), now)
        # A window started again since this code was approved is still unspent: leave it be.
        conn.execute(
            "UPDATE claude_windows SET connection_public_id = ?"
            " WHERE user_id = ? AND used_at IS NOT NULL",
            (public_id, row["user_id"]),
        )
        conn.execute(
            "UPDATE oauth_clients SET approved_at = COALESCE(approved_at, ?), last_seen_at = ?"
            " WHERE client_id = ?",
            (_iso(now), _iso(now), client_id),
        )
        conn.execute(
            "DELETE FROM mcp_connections WHERE user_id = ? AND id NOT IN ("
            " SELECT id FROM mcp_connections WHERE user_id = ?"
            " ORDER BY created_at DESC, id DESC LIMIT ?)",
            (row["user_id"], row["user_id"], MAX_CONNECTIONS_PER_USER),
        )
    return TokenPair(access, refresh, int(ACCESS_TOKEN_TTL.total_seconds()), public_id)


def connection_for_token(conn: sqlite3.Connection, access_token: str) -> Caller | None:
    """The caller behind an access token, with role and password state read fresh."""
    row = conn.execute(
        "SELECT c.id, c.public_id, c.user_id, c.client_id, c.display_name,"
        " u.username, u.role, u.must_change_password"
        " FROM oauth_access_tokens t"
        " JOIN mcp_connections c ON c.id = t.connection_id"
        " JOIN admin_users u ON u.id = c.user_id"
        " WHERE t.token_hash = ? AND t.expires_at > ? AND u.must_change_password = 0",
        (hash_token(access_token), _iso(_now())),
    ).fetchone()
    if row is None:
        return None
    return Caller(
        connection_id=row["id"],
        public_id=row["public_id"],
        user_id=row["user_id"],
        username=row["username"],
        role=row["role"],
        must_change_password=bool(row["must_change_password"]),
        client_id=row["client_id"],
        display_name=row["display_name"],
    )


# The previous refresh token is the key that seals the current one for the grace window, so
# a retry gets the same token back while the database alone cannot reveal it.
def _grace_pad(previous_token: str) -> bytes:
    return hmac.new(previous_token.encode(), b"mediaman-refresh-grace", hashlib.sha256).digest()


def _seal(raw: bytes, previous_token: str) -> str:
    pad = _grace_pad(previous_token)
    return base64.urlsafe_b64encode(bytes(a ^ b for a, b in zip(raw, pad, strict=True))).decode()


def _unseal(blob: str, previous_token: str) -> str:
    pad = _grace_pad(previous_token)
    raw = bytes(a ^ b for a, b in zip(base64.urlsafe_b64decode(blob), pad, strict=True))
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def refresh(
    conn: sqlite3.Connection,
    *,
    refresh_token: str,
    client_id: str,
    resource: str | None = None,
) -> TokenPair:
    """Rotate a refresh token.

    The previous token still answers for `REFRESH_GRACE` after a rotation and gets the current
    pair back without a third being minted. Any older token the connection ever spent revokes it.
    Raises ``OAuthError("invalid_grant")`` on any refusal, including a ``resource`` other than the
    one the connection was granted.
    """
    now = _now()
    token_hash = hash_token(refresh_token)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM mcp_connections WHERE refresh_hash = ? OR prev_refresh_hash = ?",
            (token_hash, token_hash),
        ).fetchone()
        if row is None:
            spent = conn.execute(
                "SELECT connection_id FROM mcp_spent_refresh WHERE token_hash = ? AND expires_at > ?",
                (token_hash, _iso(now)),
            ).fetchone()
            if spent is not None:
                conn.execute("DELETE FROM mcp_connections WHERE id = ?", (spent["connection_id"],))
                conn.commit()
                raise OAuthError("invalid_grant", "refresh token was already used")
            raise OAuthError("invalid_grant", "refresh token is invalid")
        if (
            row["client_id"] != client_id
            or (resource is not None and resource != row["resource"])
            or row["refresh_expires"] <= _iso(now)
            or _must_change(conn, row["user_id"])
        ):
            raise OAuthError("invalid_grant", "refresh token is invalid")
        if row["refresh_hash"] == token_hash:
            raw = secrets.token_bytes(32)
            new_refresh = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
            cur = conn.execute(
                "UPDATE mcp_connections SET prev_refresh_hash = refresh_hash, refresh_hash = ?,"
                " rotated_at = ?, grace_blob = ?, refresh_expires = ?"
                " WHERE id = ? AND refresh_hash = ?",
                (
                    hash_token(new_refresh),
                    _iso(now),
                    _seal(raw, refresh_token),
                    _iso(now + REFRESH_TOKEN_TTL),
                    row["id"],
                    token_hash,
                ),
            )
            if cur.rowcount != 1:
                raise OAuthError("invalid_grant", "refresh token is invalid")
            conn.execute(
                "INSERT OR IGNORE INTO mcp_spent_refresh (token_hash, connection_id, expires_at)"
                " VALUES (?, ?, ?)",
                (token_hash, row["id"], _iso(now + REFRESH_TOKEN_TTL)),
            )
        else:
            rotated = row["rotated_at"]
            if (
                rotated is None
                or row["grace_blob"] is None
                or now - datetime.fromisoformat(rotated) > REFRESH_GRACE
            ):
                # An old token replayed: the family is compromised.
                conn.execute("DELETE FROM mcp_connections WHERE id = ?", (row["id"],))
                conn.commit()
                raise OAuthError("invalid_grant", "refresh token was already used")
            new_refresh = _unseal(row["grace_blob"], refresh_token)
        conn.execute(
            "UPDATE oauth_clients SET last_seen_at = ? WHERE client_id = ?", (_iso(now), client_id)
        )
        access = _mint_access_token(conn, row["id"], now)
    return TokenPair(access, new_refresh, int(ACCESS_TOKEN_TTL.total_seconds()), row["public_id"])


def touch(conn: sqlite3.Connection, connection_id: int) -> None:
    """Note that a connection was used, at most once a minute."""
    now = _now()
    with conn:
        conn.execute(
            "UPDATE mcp_connections SET last_used_at = ? WHERE id = ?"
            " AND (last_used_at IS NULL OR last_used_at <= ?)",
            (_iso(now), connection_id, _iso(now - _TOUCH_INTERVAL)),
        )


def touch_client(conn: sqlite3.Connection, client_id: str) -> None:
    """Note that a client is mid-flow, so the sweep keeps it, at most once a minute."""
    now = _now()
    with conn:
        conn.execute(
            "UPDATE oauth_clients SET last_seen_at = ? WHERE client_id = ?"
            " AND (last_seen_at IS NULL OR last_seen_at <= ?)",
            (_iso(now), client_id, _iso(now - _TOUCH_INTERVAL)),
        )


# --- connections --------------------------------------------------------------------------


def revoke_connection(conn: sqlite3.Connection, user_id: int, public_id: str) -> bool:
    """End one of the user's own connections. False when it is not theirs or is gone."""
    with conn:
        cur = conn.execute(
            "DELETE FROM mcp_connections WHERE public_id = ? AND user_id = ?",
            (public_id, user_id),
        )
    return cur.rowcount > 0


def revoke_token(conn: sqlite3.Connection, token: str, client_id: str) -> None:
    """End the connection that a refresh or access token of this client belongs to.

    A token that is unknown, or another client's, changes nothing.
    """
    digest = hash_token(token)
    with conn:
        conn.execute(
            "DELETE FROM mcp_connections WHERE client_id = ? AND (refresh_hash = ?"
            " OR prev_refresh_hash = ? OR id IN (SELECT connection_id FROM oauth_access_tokens"
            " WHERE token_hash = ?))",
            (client_id, digest, digest, digest),
        )


def revoke_all_for_user(conn: sqlite3.Connection, user_id: int) -> None:
    """Delete the user's connections, their tokens, codes and window. Does not commit.

    Call it inside the transaction that changes the credential, so the two stand or fall together.
    """
    conn.execute(
        "DELETE FROM oauth_access_tokens WHERE connection_id IN"
        " (SELECT id FROM mcp_connections WHERE user_id = ?)",
        (user_id,),
    )
    conn.execute(
        "DELETE FROM mcp_confirmations WHERE connection_id IN"
        " (SELECT id FROM mcp_connections WHERE user_id = ?)",
        (user_id,),
    )
    conn.execute("DELETE FROM mcp_connections WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM oauth_codes WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM claude_windows WHERE user_id = ?", (user_id,))


def revoke_all_for_username(conn: sqlite3.Connection, username: str) -> None:
    """`revoke_all_for_user` for a caller that holds the username. Does not commit."""
    row = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
    if row is not None:
        revoke_all_for_user(conn, row["id"])


def connection_owner(conn: sqlite3.Connection, public_id: str) -> tuple[str, str] | None:
    """The username behind a connection and the name it is listed under."""
    row = conn.execute(
        "SELECT u.username, c.display_name FROM mcp_connections c"
        " JOIN admin_users u ON u.id = c.user_id WHERE c.public_id = ?",
        (public_id,),
    ).fetchone()
    return None if row is None else (row["username"], row["display_name"])


def list_connections(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    """The user's connections, the newest approved first."""
    rows = conn.execute(
        "SELECT public_id, client_id, display_name, created_at, last_used_at"
        " FROM mcp_connections WHERE user_id = ? ORDER BY created_at DESC, id DESC",
        (user_id,),
    ).fetchall()
    return [dict(r) for r in rows]


# --- two-step confirmations ---------------------------------------------------------------


def confirmation_put(
    conn: sqlite3.Connection,
    *,
    connection_id: int,
    user_id: int,
    action: str,
    payload: dict[str, Any],
    digest: str,
) -> str:
    """Store what a preview showed and return the code that confirms it."""
    code = secrets.token_urlsafe(16)
    with conn:
        conn.execute(
            "INSERT INTO mcp_confirmations (code_hash, connection_id, user_id, action, payload,"
            " digest, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                hash_token(code),
                connection_id,
                user_id,
                action,
                json.dumps(payload),
                digest,
                _iso(_now() + CONFIRMATION_TTL),
            ),
        )
    return code


def _confirmation_row(
    conn: sqlite3.Connection, code: str, connection_id: int, user_id: int, action: str
) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT payload, digest FROM mcp_confirmations WHERE code_hash = ? AND connection_id = ?"
        " AND user_id = ? AND action = ? AND used = 0 AND expires_at > ?",
        (hash_token(code), connection_id, user_id, action, _iso(_now())),
    ).fetchone()
    return row


def confirmation_peek(
    conn: sqlite3.Connection, *, code: str, connection_id: int, user_id: int, action: str
) -> Confirmation | None:
    """Read a usable confirmation without spending it."""
    row = _confirmation_row(conn, code, connection_id, user_id, action)
    return None if row is None else Confirmation(json.loads(row["payload"]), row["digest"])


def confirmation_take(
    conn: sqlite3.Connection, *, code: str, connection_id: int, user_id: int, action: str
) -> Confirmation | None:
    """Spend a usable confirmation atomically; None when it is spent, expired or not theirs."""
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _confirmation_row(conn, code, connection_id, user_id, action)
        if row is None:
            return None
        cur = conn.execute(
            "UPDATE mcp_confirmations SET used = 1 WHERE code_hash = ? AND used = 0",
            (hash_token(code),),
        )
        if cur.rowcount != 1:
            return None
    return Confirmation(json.loads(row["payload"]), row["digest"])


# --- housekeeping -------------------------------------------------------------------------


def sweep(conn: sqlite3.Connection) -> int:
    """Delete what has expired, stale clients and spent graces. Returns the rows changed."""
    now = _now()
    stamp = _iso(now)
    removed = 0
    with conn:
        for sql, arg in (
            ("DELETE FROM oauth_codes WHERE expires_at <= ?", stamp),
            ("DELETE FROM oauth_access_tokens WHERE expires_at <= ?", stamp),
            ("DELETE FROM mcp_confirmations WHERE expires_at <= ?", stamp),
            ("DELETE FROM mcp_connections WHERE refresh_expires <= ?", stamp),
            ("DELETE FROM mcp_spent_refresh WHERE expires_at <= ?", stamp),
            (
                "UPDATE mcp_connections SET grace_blob = NULL"
                " WHERE grace_blob IS NOT NULL AND rotated_at < ?",
                _iso(now - REFRESH_GRACE),
            ),
            (
                "DELETE FROM oauth_clients WHERE approved_at IS NOT NULL AND COALESCE(last_seen_at, approved_at) < ?"
                " AND NOT EXISTS (SELECT 1 FROM mcp_connections c"
                "                 WHERE c.client_id = oauth_clients.client_id)"
                " AND NOT EXISTS (SELECT 1 FROM oauth_codes k"
                "                 WHERE k.client_id = oauth_clients.client_id)",
                _iso(now - IDLE_CLIENT_TTL),
            ),
            (
                "DELETE FROM oauth_clients WHERE approved_at IS NULL"
                " AND COALESCE(last_seen_at, created_at) <= ?",
                _iso(now - UNAPPROVED_CLIENT_TTL),
            ),
        ):
            removed += conn.execute(sql, (arg,)).rowcount
    return removed
