"""Passkeys: making them, checking them and removing them.

The browser is given the options of `register_options` or `assert_options` with the id of a
challenge, and its answer comes back with that id to `register` or `check`. A challenge is used
once, right or wrong, so neither may run inside a transaction of the caller's: a refusal would
undo the use.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import timedelta
from typing import Any, Literal, NamedTuple

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.reauth import revoke_reauth_by_hash_in_tx
from mediaman.domain.auth.sign_in_policy import Site, passkey_site
from mediaman.platform.db.connection import write_transaction
from mediaman.shared.time import now_utc

# ``webauthn`` is imported inside the functions: it is heavy, and the start must not load it.

Purpose = Literal["sign_in", "register", "touch", "connect"]

_CHALLENGE_LIFE = timedelta(minutes=5)

#: Whether passkey ``p`` may be removed. A viewer's always; an admin keeps one, and keeps one for
#: the site (``:site``) while there is a site.
_REMOVABLE = (
    "((SELECT role FROM admin_users WHERE id = p.user_id) = 'viewer'"
    " OR EXISTS (SELECT 1 FROM passkeys AS o WHERE o.user_id = p.user_id AND o.id != p.id"
    " AND (p.rp_id IS NOT :site OR o.rp_id = :site)))"
)


class PasskeyError(Exception):
    """The passkey, or the challenge it answers, is refused."""


class Challenge(NamedTuple):
    challenge: bytes
    user_id: int | None
    context: str | None


class Passkey(NamedTuple):
    id: int
    public_id: str
    name: str
    rp_id: str
    created_at: str
    last_used_at: str | None
    can_remove: bool


class Checked(NamedTuple):
    """Whose passkey answered, and the context its challenge was made with."""

    username: str
    passkey_id: int
    public_id: str
    context: str | None


def _user_id(conn: sqlite3.Connection, username: str) -> int:
    row = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
    if row is None:
        raise PasskeyError("unknown user")
    return int(row["id"])


def _site(conn: sqlite3.Connection) -> Site:
    site = passkey_site(conn)
    if site is None:
        raise PasskeyError("passkeys do not work without an https web address")
    return site


def new_challenge(
    conn: sqlite3.Connection,
    purpose: Purpose,
    *,
    username: str | None = None,
    session_token: str | None = None,
    context: str | None = None,
) -> tuple[str, bytes]:
    """Store a challenge and return its id and bytes.

    Every purpose but ``sign_in`` is bound to a user and a session.
    """
    if purpose != "sign_in" and (username is None or session_token is None):
        raise ValueError(f"a {purpose} challenge needs a user and a session")
    user_id = None if username is None else _user_id(conn, username)
    session_hash = None if session_token is None else hash_token(session_token)
    challenge_id = secrets.token_urlsafe(32)
    challenge = secrets.token_bytes(32)
    now = now_utc()
    with write_transaction(conn):
        conn.execute("DELETE FROM auth_challenges WHERE expires_at < ?", (now.isoformat(),))
        conn.execute(
            "INSERT INTO auth_challenges (id_hash, challenge, purpose, user_id, session_hash,"
            " context, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                hash_token(challenge_id),
                challenge,
                purpose,
                user_id,
                session_hash,
                context,
                (now + _CHALLENGE_LIFE).isoformat(),
            ),
        )
    return challenge_id, challenge


def take_challenge(
    conn: sqlite3.Connection,
    challenge_id: object,
    purpose: Purpose,
    *,
    username: str | None = None,
    session_token: str | None = None,
    context: str | None = None,
) -> Challenge:
    """Use up a challenge and return it, or raise `PasskeyError`.

    The purpose must be the one it was made for, and so must the user, session and context.
    A ``sign_in`` challenge is the exception: nothing says who is signing in until the passkey
    does, so the user and context it was made with are returned for the caller to hold to.
    """
    if not isinstance(challenge_id, str) or not challenge_id.isascii():
        raise PasskeyError("no such challenge")
    with write_transaction(conn):
        row = conn.execute(
            "DELETE FROM auth_challenges WHERE id_hash = ? RETURNING *",
            (hash_token(challenge_id),),
        ).fetchone()
    if row is None:
        raise PasskeyError("no such challenge")
    if row["purpose"] != purpose:
        raise PasskeyError("the challenge is for something else")
    if row["expires_at"] < now_utc().isoformat():
        raise PasskeyError("the challenge is too old")
    if purpose != "sign_in":
        if username is None or row["user_id"] != _user_id(conn, username):
            raise PasskeyError("the challenge is another user's")
        if session_token is None or row["session_hash"] != hash_token(session_token):
            raise PasskeyError("the challenge is another session's")
        if row["context"] != context:
            raise PasskeyError("the challenge is for another request")
    return Challenge(bytes(row["challenge"]), row["user_id"], row["context"])


def _descriptors(conn: sqlite3.Connection, user_id: int, rp_id: str | None = None) -> list[Any]:
    """The user's passkeys as the browser names them; with *rp_id*, those of that site."""
    from webauthn.helpers.structs import AuthenticatorTransport, PublicKeyCredentialDescriptor

    rows = conn.execute(
        "SELECT credential_id, transports FROM passkeys WHERE user_id = ?"
        " AND rp_id = COALESCE(?, rp_id)",
        (user_id, rp_id),
    ).fetchall()
    return [
        PublicKeyCredentialDescriptor(
            id=bytes(row["credential_id"]),
            transports=[AuthenticatorTransport(t) for t in json.loads(row["transports"])] or None,
        )
        for row in rows
    ]


def register_options(
    conn: sqlite3.Connection, username: str, *, session_token: str
) -> tuple[str, dict[str, Any]]:
    """The challenge id and the ``publicKey`` options that make a passkey for *username*."""
    from webauthn import generate_registration_options
    from webauthn.helpers import options_to_json_dict
    from webauthn.helpers.structs import (
        AttestationConveyancePreference,
        AuthenticatorSelectionCriteria,
        ResidentKeyRequirement,
        UserVerificationRequirement,
    )

    site = _site(conn)
    user_id = _user_id(conn, username)
    with write_transaction(conn):
        # The handle is what the device files the account under: made once, never changed.
        handle = conn.execute(
            "INSERT INTO sign_in_security (user_id, passkey_handle) VALUES (?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET"
            " passkey_handle = COALESCE(passkey_handle, excluded.passkey_handle)"
            " RETURNING passkey_handle",
            (user_id, secrets.token_bytes(32)),
        ).fetchone()[0]
    challenge_id, challenge = new_challenge(
        conn, "register", username=username, session_token=session_token
    )
    options = generate_registration_options(
        rp_id=site.rp_id,
        rp_name="mediaman",
        user_id=bytes(handle),
        user_name=username,
        challenge=challenge,
        attestation=AttestationConveyancePreference.NONE,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=_descriptors(conn, user_id),
    )
    return challenge_id, options_to_json_dict(options)


def register(
    conn: sqlite3.Connection,
    username: str,
    *,
    challenge_id: object,
    credential: object,
    session_token: str,
    name: str,
) -> Passkey:
    """Check the browser's new passkey and store it as *username*'s under *name*.

    Their other sign-ins still waiting to make a passkey end with it.
    """
    from webauthn import verify_registration_response
    from webauthn.helpers import parse_registration_credential_json
    from webauthn.helpers.exceptions import WebAuthnException

    taken = take_challenge(
        conn, challenge_id, "register", username=username, session_token=session_token
    )
    site = _site(conn)
    if not isinstance(credential, dict):
        raise PasskeyError("no passkey was sent")
    try:
        parsed = parse_registration_credential_json(credential)
        verified = verify_registration_response(
            credential=parsed,
            expected_challenge=taken.challenge,
            expected_rp_id=site.rp_id,
            expected_origin=site.origin,
            require_user_verification=True,
        )
    except (WebAuthnException, ValueError) as exc:
        raise PasskeyError("the new passkey does not check out") from exc

    public_id = secrets.token_urlsafe(16)
    transports = [t.value for t in parsed.response.transports or []]
    try:
        with write_transaction(conn):
            signed_in = conn.execute(
                "SELECT 1 FROM admin_sessions WHERE token_hash = ?", (hash_token(session_token),)
            ).fetchone()
            if signed_in is None:
                raise PasskeyError("the session has ended")
            conn.execute(
                "INSERT INTO passkeys (public_id, user_id, credential_id, public_key, sign_count,"
                " rp_id, name, transports, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    public_id,
                    taken.user_id,
                    verified.credential_id,
                    verified.credential_public_key,
                    verified.sign_count,
                    site.rp_id,
                    name,
                    json.dumps(transports),
                    now_utc().isoformat(),
                ),
            )
            others = conn.execute(
                "SELECT token_hash FROM admin_sessions WHERE username = ? AND token_hash != ?"
                " AND stage = 'enrol' AND passkey_id IS NULL",
                (username, hash_token(session_token)),
            ).fetchall()
            for other in others:
                revoke_reauth_by_hash_in_tx(conn, other["token_hash"])
                conn.execute(
                    "DELETE FROM admin_sessions WHERE token_hash = ?", (other["token_hash"],)
                )
    except sqlite3.IntegrityError as exc:
        raise PasskeyError("this passkey is already in use") from exc
    return next(p for p in list_for(conn, username) if p.public_id == public_id)


def assert_options(
    conn: sqlite3.Connection,
    purpose: Literal["sign_in", "touch", "connect"],
    *,
    username: str | None = None,
    session_token: str | None = None,
    context: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """The challenge id and the ``publicKey`` options that use a passkey.

    With no *username* the device offers whichever passkeys it holds for the site.
    """
    from webauthn import generate_authentication_options
    from webauthn.helpers import options_to_json_dict
    from webauthn.helpers.structs import UserVerificationRequirement

    site = _site(conn)
    challenge_id, challenge = new_challenge(
        conn, purpose, username=username, session_token=session_token, context=context
    )
    options = generate_authentication_options(
        rp_id=site.rp_id,
        challenge=challenge,
        allow_credentials=(
            None if username is None else _descriptors(conn, _user_id(conn, username), site.rp_id)
        ),
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    return challenge_id, options_to_json_dict(options)


def check(
    conn: sqlite3.Connection,
    purpose: Literal["sign_in", "touch", "connect"],
    *,
    challenge_id: object,
    credential: object,
    username: str | None = None,
    session_token: str | None = None,
    context: str | None = None,
) -> Checked:
    """Check the browser's use of a passkey against the challenge it answers.

    Which account signed comes from the passkey itself. Where the challenge named one (every
    purpose but an open ``sign_in``), it has to be that one. See `take_challenge` for what
    *username*, *session_token* and *context* bind.
    """
    from webauthn import verify_authentication_response
    from webauthn.helpers import parse_authentication_credential_json
    from webauthn.helpers.exceptions import WebAuthnException

    taken = take_challenge(
        conn,
        challenge_id,
        purpose,
        username=username,
        session_token=session_token,
        context=context,
    )
    site = _site(conn)
    if not isinstance(credential, dict):
        raise PasskeyError("no passkey was sent")
    try:
        parsed = parse_authentication_credential_json(credential)
    except (WebAuthnException, ValueError) as exc:
        raise PasskeyError("the passkey's answer cannot be read") from exc

    row = conn.execute(
        "SELECT p.id, p.public_id, p.user_id, p.public_key, p.sign_count, p.rp_id,"
        " u.username, s.passkey_handle FROM passkeys AS p"
        " JOIN admin_users AS u ON u.id = p.user_id"
        " LEFT JOIN sign_in_security AS s ON s.user_id = p.user_id"
        " WHERE p.credential_id = ?",
        (parsed.raw_id,),
    ).fetchone()
    if row is None:
        raise PasskeyError("no such passkey")
    if taken.user_id is not None and row["user_id"] != taken.user_id:
        raise PasskeyError("the passkey is another account's")
    # A device may leave the handle out where the options named the passkeys, never otherwise.
    handle = parsed.response.user_handle
    if (handle is not None or taken.user_id is None) and handle != row["passkey_handle"]:
        raise PasskeyError("the passkey names another account")
    if row["rp_id"] != site.rp_id:
        raise PasskeyError("the passkey is for another web address")

    try:
        verified = verify_authentication_response(
            credential=parsed,
            expected_challenge=taken.challenge,
            expected_rp_id=site.rp_id,
            expected_origin=site.origin,
            credential_public_key=bytes(row["public_key"]),
            credential_current_sign_count=row["sign_count"],
            require_user_verification=True,
        )
    except (WebAuthnException, ValueError) as exc:
        raise PasskeyError("the passkey does not check out") from exc

    with write_transaction(conn):
        used = conn.execute(
            "UPDATE passkeys SET sign_count = ?, last_used_at = ? WHERE id = ?",
            (verified.new_sign_count, now_utc().isoformat(), row["id"]),
        )
    if used.rowcount != 1:
        raise PasskeyError("no such passkey")
    return Checked(row["username"], row["id"], row["public_id"], taken.context)


def list_for(conn: sqlite3.Connection, username: str) -> list[Passkey]:
    """*username*'s passkeys, oldest first, those for other web addresses among them."""
    site = passkey_site(conn)
    rows = conn.execute(
        "SELECT p.id, p.public_id, p.name, p.rp_id, p.created_at, p.last_used_at,"
        f" {_REMOVABLE} AS can_remove FROM passkeys AS p"
        " JOIN admin_users AS u ON u.id = p.user_id WHERE u.username = :username ORDER BY p.id",
        {"username": username, "site": site and site.rp_id},
    ).fetchall()
    return [Passkey(**{**dict(row), "can_remove": bool(row["can_remove"])}) for row in rows]


def remove(
    conn: sqlite3.Connection, username: str, public_id: str, *, keep_session: str
) -> Literal["removed", "last", "missing"]:
    """Remove a passkey of *username*'s and end the other sign-ins that used it.

    ``last`` is an admin's passkey that has to stay. The session of *keep_session*, the one the
    removal is made in, goes on. Claude connections are left alone.
    """
    site = passkey_site(conn)
    params = {"username": username, "public_id": public_id, "site": site and site.rp_id}
    mine = (
        "p.public_id = :public_id"
        " AND p.user_id = (SELECT id FROM admin_users WHERE username = :username)"
    )
    with write_transaction(conn):
        gone = conn.execute(
            f"DELETE FROM passkeys AS p WHERE {mine} AND {_REMOVABLE} RETURNING id", params
        ).fetchone()
        if gone is None:
            kept = conn.execute(f"SELECT 1 FROM passkeys AS p WHERE {mine}", params).fetchone()
            return "missing" if kept is None else "last"
        others = conn.execute(
            "SELECT token_hash FROM admin_sessions WHERE passkey_id = ? AND token_hash IS NOT ?",
            (gone["id"], hash_token(keep_session)),
        ).fetchall()
        for other in others:
            revoke_reauth_by_hash_in_tx(conn, other["token_hash"])
            conn.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (other["token_hash"],))
        conn.execute(
            "UPDATE admin_sessions SET passkey_id = NULL WHERE passkey_id = ?", (gone["id"],)
        )
        # A viewer left with no passkey and no two-step has nothing a recovery code stands for.
        bare = (
            "user_id = (SELECT u.id FROM admin_users AS u WHERE u.username = ?"
            " AND u.role = 'viewer'"
            " AND NOT EXISTS (SELECT 1 FROM passkeys AS p WHERE p.user_id = u.id)"
            " AND NOT EXISTS (SELECT 1 FROM sign_in_security AS s WHERE s.user_id = u.id"
            " AND s.totp_on_at IS NOT NULL))"
        )
        conn.execute(f"DELETE FROM recovery_codes WHERE {bare}", (username,))
        conn.execute(
            "UPDATE sign_in_security SET codes_salt = NULL, codes_saved_at = NULL,"
            f" codes_shown = NULL WHERE {bare}",
            (username,),
        )
    return "removed"
