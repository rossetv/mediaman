from __future__ import annotations

import argparse
import getpass
import json
import sqlite3
import sys
from pathlib import Path
from typing import NoReturn

from mediaman.bootstrap.data_dir import DataDirNotWritableError, assert_data_dir_writable
from mediaman.config import Config, ConfigError, load_config
from mediaman.domain.auth.login_lockout import admin_unlock, admin_unlock_with_audit
from mediaman.domain.auth.password_hash import (
    ROLES,
    UserExistsError,
    account_name,
    create_user,
    get_user_role,
)
from mediaman.domain.auth.password_policy import password_issues
from mediaman.domain.auth.sign_in_policy import has_passkey, opens_at, passkey_site
from mediaman.platform.db import init_db
from mediaman.platform.db.connection import SchemaTooOldError
from mediaman.shared.audit import security_event_or_raise
from mediaman.shared.time import now_iso


def _prompt_username() -> str:
    """Prompt interactively for a non-empty username.

    Mirrors the password-prompt fallback so an operator running the
    standard ``docker compose exec mediaman mediaman-create-user`` (no
    flags) gets a guided flow rather than an argparse error. Re-prompts
    on empty input rather than letting an unusable empty string through.
    """
    for _ in range(3):
        candidate = input("Username: ").strip()
        if candidate:
            return candidate
        print("Username must not be empty.", file=sys.stderr)
    print("No username provided after 3 attempts; aborting.", file=sys.stderr)
    sys.exit(1)


def _read_password_from_stdin() -> str:
    """Read a password from stdin (no prompt, no echo handling).

    Used by ``--password-stdin`` so an operator can pipe a secret in via
    ``cat secret | mediaman-create-user --password-stdin`` without it
    appearing in the process table or shell history (the failure mode
    that ``--password`` exposes).
    """
    pw = sys.stdin.readline()
    # Strip exactly one trailing newline; preserve any internal whitespace
    # the operator may legitimately want as part of the password.
    return pw.rstrip("\n").rstrip("\r")


def _exit_no_terminal() -> NoReturn:
    print(
        "Error: no terminal to prompt on; pass --username and pipe the "
        "password with --password-stdin.",
        file=sys.stderr,
    )
    sys.exit(1)


def _resolve_credentials(args: argparse.Namespace) -> tuple[str, str]:
    """Acquire ``(username, password)`` from flags, stdin, or interactive prompt.

    Enforces the ``--password`` / ``--password-stdin`` mutual exclusion,
    then resolves the username (flag or interactive prompt) and the
    password (stdin, flag, or interactive prompt). Exits the process
    with the appropriate non-zero status on a mutual-exclusion clash or
    a password that fails the strength policy.
    """
    if args.password and args.password_stdin:
        print(
            "Error: --password and --password-stdin are mutually exclusive.",
            file=sys.stderr,
        )
        sys.exit(2)

    username = (args.username or "").strip()
    prompts = not username or not (args.password_stdin or args.password)
    # Checked up front: getpass and input() write prompts and a warning
    # before they notice there is nobody to answer.
    # sys.stdin is None when fd 0 is closed.
    if prompts and (sys.stdin is None or not sys.stdin.isatty()):
        _exit_no_terminal()
    try:
        username = username or _prompt_username()

        if args.password_stdin:
            password = _read_password_from_stdin()
        else:
            password = args.password or getpass.getpass("Password: ")
    except EOFError:
        _exit_no_terminal()

    issues = password_issues(password, username=username)
    if issues:
        print("Error: password does not meet the strength policy:", file=sys.stderr)
        for item in issues:
            print(f"  - {item}", file=sys.stderr)
        sys.exit(1)

    return username, password


def _preflight_data_dir(config: Config) -> Path:
    """Create the data dir if absent and confirm it is writable.

    Mirrors the bootstrap layer: runs the same data-dir writability
    preflight ``bootstrap_db`` uses so the operator gets the actionable
    ``chown`` hint instead of an opaque sqlite traceback when the bind
    mount is owned by the wrong uid. Exits the process with status 1 on
    a writability or creation failure; otherwise returns the data-dir
    `pathlib.Path`.
    """
    data_dir = Path(config.data_dir)
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        assert_data_dir_writable(data_dir)
    except DataDirNotWritableError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    except OSError as exc:
        print(
            f"Error: data dir {data_dir} could not be created: {exc}",
            file=sys.stderr,
        )
        sys.exit(1)
    return data_dir


def _open_db() -> sqlite3.Connection:
    """Load the config and open the database, exiting 1 on a bad config, data dir or too-old database."""
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"Error: configuration is invalid: {exc}", file=sys.stderr)
        sys.exit(1)

    data_dir = _preflight_data_dir(config)
    try:
        return init_db(str(data_dir / "mediaman.db"))
    except SchemaTooOldError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


def create_user_cli() -> None:
    """CLI entry point for creating users (admins unless ``--role viewer``).

    ``--username`` and ``--password`` are both optional and prompted
    interactively when omitted. ``--password`` on the command line is
    accepted but discouraged (it leaks via ``ps``, shell history, and
    audit logs); ``--password-stdin`` is the preferred non-interactive
    path.
    """
    parser = argparse.ArgumentParser(description="Create a mediaman user")
    parser.add_argument(
        "--username",
        help="Admin username (prompted interactively if omitted)",
    )
    parser.add_argument(
        "--password",
        help=(
            "Password (prompted if omitted). Avoid in production — the value "
            "is captured by the process table and shell history. Prefer "
            "--password-stdin."
        ),
    )
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the password from stdin (one line). Mutually exclusive with --password.",
    )
    parser.add_argument(
        "--role",
        choices=ROLES,
        default="admin",
        help="Role for the new user: admin (default) or viewer (watch, search and request only).",
    )
    args = parser.parse_args()

    username, password = _resolve_credentials(args)

    conn = _open_db()

    try:
        create_user(conn, username, password, role=args.role)
        print(f"{args.role.capitalize()} user '{username}' created successfully.")
    except (ValueError, UserExistsError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        conn.close()


def unlock_user_cli() -> None:
    """CLI entry point for clearing a user's login lockout.

    Takes the username as an argument and never prompts, so it runs from
    ``docker exec`` without a terminal. Exits 1 for an unknown user and
    changes nothing; a user who is not locked is reported and exits 0.
    """
    parser = argparse.ArgumentParser(description="Clear a mediaman user's login lockout")
    parser.add_argument("username", help="The locked user's name")
    args = parser.parse_args()

    conn = _open_db()
    try:
        username = account_name(conn, args.username)
        row = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
        if row is None:
            print(f"Error: no such user '{args.username}'.", file=sys.stderr)
            sys.exit(1)
        was_locked, cleared = admin_unlock_with_audit(
            conn, username, audit_actor="cli", target_id=row["id"]
        )
    finally:
        conn.close()

    if was_locked:
        print(f"Cleared the login lockout and failure count for '{username}'.")
    elif cleared:
        print(f"User '{username}' was not locked; cleared the failed-login count.")
    else:
        print(f"User '{username}' is not locked; nothing to clear.")


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _reset_sign_in(conn: sqlite3.Connection, username: str, user_id: int) -> str:
    """Remove everything *username* signs in with but the password; what was removed, in words.

    Paired TVs and Claude connections stay.
    """
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        passkeys = conn.execute("DELETE FROM passkeys WHERE user_id = ?", (user_id,)).rowcount
        codes = conn.execute("DELETE FROM recovery_codes WHERE user_id = ?", (user_id,)).rowcount
        two_step = conn.execute(
            "SELECT 1 FROM sign_in_security WHERE user_id = ? AND totp_on_at IS NOT NULL",
            (user_id,),
        ).fetchone()
        for table in ("sign_in_security", "sign_in_steps", "auth_challenges"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        sessions = conn.execute(
            "DELETE FROM admin_sessions WHERE username = ?", (username,)
        ).rowcount
        conn.execute("DELETE FROM reauth_tickets WHERE username = ?", (username,))
        locks = admin_unlock(conn, username)
        security_event_or_raise(
            conn,
            event="user.sign_in_reset",
            actor="cli",
            detail={
                "target_id": user_id,
                "target_username": username,
                "passkeys": passkeys,
                "two_step": two_step is not None,
                "recovery_codes": codes,
                "sessions": sessions,
            },
        )

    removed = [
        _count(number, noun)
        for number, noun in ((passkeys, "passkey"), (codes, "recovery code"), (sessions, "sign-in"))
        if number
    ]
    if two_step:
        removed.append("two-step sign-in")
    if locks:
        removed.append("the count of failed attempts")
    return ", ".join(removed) or "nothing, as there was nothing to remove"


def _address_refusal(address: str) -> str | None:
    """Why *address* is refused, as the Web address field in Settings would refuse it."""
    # Imported here: only this command needs the web package.
    from pydantic import ValidationError

    from mediaman.web.models import SettingsUpdate
    from mediaman.web.routes.settings.core import validate_url_fields

    if not address:
        return "Web address is empty; --no-web-address clears it."
    try:
        SettingsUpdate(base_url=address)
    except ValidationError as exc:
        return f"Web address was refused: {exc.errors()[0]['msg']}"
    refused = validate_url_fields({"base_url": address})
    if refused is None:
        return None
    return str(json.loads(bytes(refused.body))["message"])


def _save_web_address(conn: sqlite3.Connection, secret_key: str, address: str) -> None:
    from mediaman.web.repository.settings import write_settings

    write_settings(
        conn,
        body_dict={"base_url": address},
        allowed_keys={"base_url"},
        secret_key=secret_key,
        now=now_iso(),
        audit={
            "event": "settings.write",
            "actor": "cli",
            "detail": {"keys": ["base_url"], "sensitive_keys": ["base_url"]},
        },
    )


def _passkeys_now(conn: sqlite3.Connection) -> str:
    """What signing in asks of admins at the saved address."""
    site = passkey_site(conn)
    if site is None:
        return (
            "No passkey works until an https address is set. An admin with a passkey signs in "
            "with the password and a recovery code, any other admin with the password alone."
        )
    admins = [
        row["username"]
        for row in conn.execute("SELECT username FROM admin_users")
        if get_user_role(conn, row["username"]) == "admin"
    ]
    ready = sum(has_passkey(conn, name, here=True) for name in admins)
    return (
        f"Passkeys made for {site.rp_id} work: {ready} of {_count(len(admins), 'admin')} "
        f"{'has' if ready == 1 else 'have'} one. An admin whose passkeys are for another "
        "address signs in with the password and a recovery code, then makes a new one; an admin "
        "with no passkey signs in with the password, then makes one."
    )


def _reset_web_address(address: str | None) -> None:
    """Save *address* as the web address, None clearing it, and say what follows."""
    if address is not None:
        refusal = _address_refusal(address)
        if refusal is not None:
            print(f"Error: {refusal}", file=sys.stderr)
            sys.exit(1)

    conn = _open_db()
    try:
        _save_web_address(conn, load_config().secret_key, address or "")
        print(f"Web address set to {address}." if address else "Web address cleared.")
        print(_passkeys_now(conn))
    finally:
        conn.close()
    if not address:
        print("Links in mails, and connecting a Claude, need a web address.")
    print("For an admin with no recovery codes: mediaman-reset-sign-in <name>")


def reset_sign_in_cli() -> None:
    """CLI entry point for getting back in: reset one person's sign-in, or the web address.

    Never prompts. Exits 1 for an unknown user or a refused address and changes nothing.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Remove a person's passkeys, two-step sign-in, recovery codes, sign-ins and locks, "
            "or put mediaman's web address right. Passwords, TVs and Claude connections stay."
        )
    )
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("username", nargs="?", help="Whose sign-in to reset")
    what.add_argument(
        "--web-address",
        metavar="URL",
        help="Save this web address, which passkeys belong to",
    )
    what.add_argument("--no-web-address", action="store_true", help="Clear the web address")
    args = parser.parse_args()

    if args.username is None:
        _reset_web_address(None if args.no_web_address else args.web_address.strip())
        return

    conn = _open_db()
    try:
        username = account_name(conn, args.username)
        row = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
        if row is None:
            print(f"Error: no such user '{args.username}'.", file=sys.stderr)
            sys.exit(1)
        removed = _reset_sign_in(conn, username, row["id"])
        makes_passkey = opens_at(conn, username, by_recovery=False) == "enrol"
    finally:
        conn.close()

    print(f"Reset sign-in for '{username}'. Removed: {removed}.")
    print("The password, paired TVs and Claude connections are unchanged.")
    print(
        "Next: sign in with the password, then make a new passkey."
        if makes_passkey
        else "Next: sign in with the password."
    )
