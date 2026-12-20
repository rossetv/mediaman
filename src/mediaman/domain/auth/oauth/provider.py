"""The OAuth 2.1 authorisation-server rules that sit between the HTTP routes and the store.

Nothing here knows about requests: each function takes a connection and plain values, and
refuses with `OAuthError`, `UnknownClient` or `RedirectError`. Tokens and codes are never
logged or put in an error.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.oauth import store
from mediaman.domain.auth.oauth.store import OAuthError, TokenPair
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_utc

MAX_STATE_LEN = 1024
_CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]{43,128}")
_NAME_MAX = 200
_GRANTS = frozenset({"authorization_code", "refresh_token"})
_METADATA_KEYS = (
    "client_name",
    "redirect_uris",
    "grant_types",
    "response_types",
    "token_endpoint_auth_method",
    "client_uri",
    "logo_uri",
)


class UnknownClient(Exception):
    """The authorise request cannot be trusted with a redirect: show a page instead."""

    def __init__(self, *, removed: bool) -> None:
        super().__init__(removed)
        #: True when the client id is not on record, so the connection was removed.
        self.removed = removed


class RedirectError(Exception):
    """An authorise request refused after its redirect address was trusted."""

    def __init__(self, error: str, description: str, redirect_uri: str, state: str | None) -> None:
        super().__init__(error, description)
        self.error = error
        self.description = description
        self.redirect_uri = redirect_uri
        self.state = state


@dataclass(frozen=True)
class AuthorizeRequest:
    client_id: str
    redirect_uri: str
    state: str | None
    code_challenge: str
    resource: str


def oauth_base_url(conn: sqlite3.Connection) -> str | None:
    """The configured public address, or None where the feature is off: not set, or not https."""
    raw = (get_string_setting(conn, "base_url") or "").strip()
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
        return None
    return raw.rstrip("/")


def resource_for(base: str) -> str:
    return f"{base}/mcp"


# --- registration -------------------------------------------------------------------------


def register(conn: sqlite3.Connection, body: object) -> dict[str, Any]:
    """Register a public client from a dynamic-registration body; the RFC 7591 answer."""
    if not isinstance(body, dict):
        raise OAuthError("invalid_client_metadata", "the body must be a JSON object")
    metadata: dict[str, Any] = {k: body[k] for k in _METADATA_KEYS if k in body}
    name = metadata.get("client_name")
    if name is not None and (not isinstance(name, str) or len(name) > _NAME_MAX):
        raise OAuthError("invalid_client_metadata", "client_name is not valid")
    for key, allowed in (("grant_types", _GRANTS), ("response_types", frozenset({"code"}))):
        values = metadata.setdefault(
            key, ["authorization_code"] if key == "grant_types" else ["code"]
        )
        if not isinstance(values, list) or not values or not set(values) <= allowed:
            raise OAuthError("invalid_client_metadata", f"{key} is not supported")
    if "authorization_code" not in metadata["grant_types"]:
        raise OAuthError("invalid_client_metadata", "grant_types must include authorization_code")
    for key in ("client_uri", "logo_uri"):
        if key in metadata and not isinstance(metadata[key], str):
            raise OAuthError("invalid_client_metadata", f"{key} is not valid")
    metadata.setdefault("token_endpoint_auth_method", "none")
    client_id = store.register_client(conn, metadata)
    return {
        **metadata,
        "client_id": client_id,
        "client_id_issued_at": int(now_utc().timestamp()),
    }


# --- authorize ----------------------------------------------------------------------------


def touch_client(conn: sqlite3.Connection, client_id: str) -> None:
    """Note that a client is mid-flow, so the sweep keeps it."""
    with conn:
        conn.execute(
            "UPDATE oauth_clients SET last_seen_at = ? WHERE client_id = ?",
            (now_utc().isoformat(), client_id),
        )


def validate_authorize(
    conn: sqlite3.Connection, params: Mapping[str, str], *, resource: str
) -> AuthorizeRequest:
    """Check an authorise request. Raises `UnknownClient` before a redirect address is trusted
    and `RedirectError` after; S256 is the only challenge method.
    """
    client_id = params.get("client_id", "")
    client = store.get_client(conn, client_id) if client_id else None
    if client is None:
        raise UnknownClient(removed=True)
    registered = client.get("redirect_uris") or []
    redirect_uri = params.get("redirect_uri") or (registered[0] if len(registered) == 1 else "")
    if redirect_uri not in registered:
        raise UnknownClient(removed=False)
    touch_client(conn, client_id)

    state = params.get("state")
    if state is not None and len(state) > MAX_STATE_LEN:
        raise RedirectError("invalid_request", "state is too long", redirect_uri, None)

    def refuse(error: str, description: str) -> RedirectError:
        return RedirectError(error, description, redirect_uri, state)

    if params.get("response_type") != "code":
        raise refuse("unsupported_response_type", "only response_type=code is supported")
    challenge = params.get("code_challenge", "")
    if params.get("code_challenge_method") != "S256" or not _CHALLENGE_RE.fullmatch(challenge):
        raise refuse("invalid_request", "a code_challenge with method S256 is required")
    asked = params.get("resource")
    if asked is not None and asked != resource:
        raise refuse("invalid_target", "unknown resource")
    return AuthorizeRequest(client_id, redirect_uri, state, challenge, resource)


# --- token --------------------------------------------------------------------------------


def token_request(conn: sqlite3.Connection, form: Mapping[str, str]) -> TokenPair:
    """Answer a token request: `OAuthError` with an RFC 6749 code on any refusal."""
    grant = form.get("grant_type", "")
    if grant not in _GRANTS:
        raise OAuthError(
            "unsupported_grant_type" if grant else "invalid_request", "grant_type is not supported"
        )
    client_id = form.get("client_id", "")
    if not client_id:
        raise OAuthError("invalid_request", "client_id is required")
    resource = form.get("resource") or None
    if grant == "authorization_code":
        code, redirect_uri, verifier = (
            form.get("code", ""),
            form.get("redirect_uri", ""),
            form.get("code_verifier", ""),
        )
        if not (code and redirect_uri and verifier):
            raise OAuthError("invalid_request", "code, redirect_uri and code_verifier are required")
        return store.exchange_code(
            conn,
            code=code,
            client_id=client_id,
            redirect_uri=redirect_uri,
            code_verifier=verifier,
            resource=resource,
        )
    refresh_token = form.get("refresh_token", "")
    if not refresh_token:
        raise OAuthError("invalid_request", "refresh_token is required")
    if store.get_client(conn, client_id) is None:
        raise OAuthError("invalid_client", "unknown client")
    return store.refresh(conn, refresh_token=refresh_token, client_id=client_id, resource=resource)


# --- revoke -------------------------------------------------------------------------------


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
