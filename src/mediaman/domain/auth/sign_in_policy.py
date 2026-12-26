"""Who needs which proof: the one place that decides.

Nothing here reads the request, so nothing a request sends can choose a weaker rule. The only
thing about the server that counts is its saved web address.
"""

from __future__ import annotations

import sqlite3
from typing import Literal, NamedTuple
from urllib.parse import urlsplit

from mediaman.domain.auth.password_hash import get_user_role
from mediaman.shared.settings_reader import get_string_setting

_DEFAULT_PORTS = {"http": 80, "https": 443}


class Site(NamedTuple):
    """The address passkeys are made for and used at."""

    rp_id: str
    origin: str


def passkey_site(conn: sqlite3.Connection) -> Site | None:
    """The site of the saved web address: ``https://`` with a DNS name, or ``localhost``.

    None for any other address, or none at all: passkeys do not work there.
    """
    try:
        parts = urlsplit(get_string_setting(conn, "base_url").strip())
        port = parts.port
        # As a browser names it: a name in another alphabet in its ASCII form.
        host = (parts.hostname or "").encode("idna").decode("ascii")
    except ValueError:
        return None
    if parts.scheme not in _DEFAULT_PORTS or not host:
        return None
    # A browser takes a host that ends in a number for an IP address.
    is_ip = ":" in host or host.rstrip(".").rsplit(".", 1)[-1].isdigit()
    if host != "localhost" and (parts.scheme != "https" or is_ip):
        return None
    shown_port = "" if port in (None, _DEFAULT_PORTS[parts.scheme]) else f":{port}"
    return Site(host, f"{parts.scheme}://{host}{shown_port}")


def has_passkey(conn: sqlite3.Connection, username: str, *, here: bool = False) -> bool:
    """Whether *username* has a passkey; with *here*, one for the site of the saved address."""
    sql = (
        "SELECT 1 FROM passkeys JOIN admin_users ON admin_users.id = passkeys.user_id"
        " WHERE admin_users.username = ?"
    )
    params: tuple[str, ...] = (username,)
    if here:
        site = passkey_site(conn)
        if site is None:
            return False
        sql += " AND passkeys.rp_id = ?"
        params += (site.rp_id,)
    return conn.execute(sql, params).fetchone() is not None


def _marked(conn: sqlite3.Connection, username: str, column: str) -> bool:
    row = conn.execute(
        f"SELECT 1 FROM sign_in_security AS s JOIN admin_users AS u ON u.id = s.user_id"
        f" WHERE u.username = ? AND s.{column} IS NOT NULL",
        (username,),
    ).fetchone()
    return row is not None


def two_step_on(conn: sqlite3.Connection, username: str) -> bool:
    return _marked(conn, username, "totp_on_at")


def codes_saved(conn: sqlite3.Connection, username: str) -> bool:
    return _marked(conn, username, "codes_saved_at")


def _is_viewer(conn: sqlite3.Connection, username: str) -> bool:
    # Anything but a viewer, an unknown name included, is held to the admin's rules.
    return get_user_role(conn, username) == "viewer"


def after_password(
    conn: sqlite3.Connection, username: str
) -> Literal["open", "passkey", "recovery", "code"]:
    """What a right password still needs before there is a session.

    ``passkey`` is the passkey or a recovery code, ``recovery`` a recovery code alone.
    """
    if not _is_viewer(conn, username) and has_passkey(conn, username):
        return "passkey" if has_passkey(conn, username, here=True) else "recovery"
    return "code" if two_step_on(conn, username) else "open"


def opens_at(
    conn: sqlite3.Connection, username: str, *, by_recovery: bool
) -> Literal["full", "enrol"]:
    """The stage of the session made once every step of signing in is done.

    ``enrol`` is for an admin where there is a site and something is still to do: a passkey to
    make, having none for it or having got in with a recovery code, or recovery codes to save.
    """
    if _is_viewer(conn, username) or passkey_site(conn) is None:
        return "full"
    done = has_passkey(conn, username, here=True) and codes_saved(conn, username)
    return "enrol" if by_recovery or not done else "full"


def still_holds(
    conn: sqlite3.Connection, username: str, *, passkey_id: int | None, was_viewer: bool = False
) -> bool:
    """Whether what a session just stored rests on still holds: the passkey it names is still
    *username*'s, and one who *was_viewer* has not been made an admin.

    Ask once it is stored: a later promotion or removal of the passkey ends the session itself.
    """
    if was_viewer and not _is_viewer(conn, username):
        return False
    if passkey_id is None:
        return True
    mine = conn.execute(
        "SELECT 1 FROM passkeys JOIN admin_users ON admin_users.id = passkeys.user_id"
        " WHERE passkeys.id = ? AND admin_users.username = ?",
        (passkey_id, username),
    ).fetchone()
    return mine is not None


def proof_needed(
    conn: sqlite3.Connection, username: str
) -> Literal["passkey", "either", "password", "make"]:
    """What a guarded action asks of *username*.

    ``either`` is the password or a passkey; ``make`` that a passkey has to be made first.
    """
    if _is_viewer(conn, username):
        return "either" if has_passkey(conn, username, here=True) else "password"
    if passkey_site(conn) is None:
        return "password"
    return "passkey" if has_passkey(conn, username, here=True) else "make"
