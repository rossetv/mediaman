"""``mediaman-rotate-key``: re-encrypt the stored secrets under a new ``MEDIAMAN_SECRET_KEY``.

Run with ``MEDIAMAN_SECRET_KEY`` set to the new key and
``MEDIAMAN_SECRET_KEY_PREVIOUS`` to the old one, or their ``_FILE`` forms,
the same environment the app runs with, so
``docker compose exec mediaman mediaman-rotate-key`` works as is. The app may keep running: the pass takes the database's write lock,
and the app reads every setting through either key meanwhile.

It prints setting names and counts, never a value or a key.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path
from typing import NoReturn

from mediaman.config import ConfigError, load_config
from mediaman.core.audit import security_event
from mediaman.crypto import CryptoError, RotationError, RotationReport, reencrypt_settings
from mediaman.db import init_db
from mediaman.db.connection import SchemaTooOldError

# The longest a signed link mailed under the old key lasts: unsubscribe links and
# mailed posters last 180 days, and a mailed TMDB picture's expiry is rounded up
# to a whole UTC day, so up to 181. Keep links last a day past their deletion,
# longer only with a grace period over 180 days. docs/install.md states the same.
KEEP_PREVIOUS_DAYS = 181


def _fail(message: str) -> NoReturn:
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def _names(keys: tuple[str, ...]) -> str:
    return ", ".join(keys)


def _report(report: RotationReport) -> None:
    if report.reencrypted:
        print(
            f"Re-encrypted {len(report.reencrypted)} setting(s) under MEDIAMAN_SECRET_KEY: "
            f"{_names(report.reencrypted)}."
        )
    else:
        print(
            "Nothing to re-encrypt: every encrypted setting is already under MEDIAMAN_SECRET_KEY."
        )
    if report.already_current:
        print(
            f"Already under MEDIAMAN_SECRET_KEY, left as they were: "
            f"{_names(report.already_current)}."
        )
    print(
        f"Keep MEDIAMAN_SECRET_KEY_PREVIOUS set for {KEEP_PREVIOUS_DAYS} days, so links "
        "already mailed keep working, then remove it and restart mediaman."
    )


def rotate_key_cli() -> None:
    """CLI entry point: move every encrypted setting from the previous key to the current one.

    Exits 1, having changed nothing, on a bad configuration, a missing
    database, or a setting that decrypts under neither key. Running it again
    after it succeeded changes nothing and exits 0.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Re-encrypt mediaman's stored secrets from MEDIAMAN_SECRET_KEY_PREVIOUS to "
            "MEDIAMAN_SECRET_KEY. All or nothing; safe to run again."
        )
    )
    parser.parse_args()

    try:
        config = load_config()
    except ConfigError as exc:
        _fail(f"configuration is invalid: {exc}")
    if not config.secret_key_previous:
        _fail(
            "MEDIAMAN_SECRET_KEY_PREVIOUS is not set. Set it, or "
            "MEDIAMAN_SECRET_KEY_PREVIOUS_FILE, to the old key, and MEDIAMAN_SECRET_KEY "
            "to the new one, then run this again."
        )

    # Not init_db's job to create it here: a rotation of an empty new database
    # would only hide a wrong MEDIAMAN_DATA_DIR.
    db_path = Path(config.data_dir) / "mediaman.db"
    if not db_path.is_file():
        _fail(f"no database at {db_path}. Check MEDIAMAN_DATA_DIR.")
    try:
        conn = init_db(str(db_path))
    except SchemaTooOldError as exc:
        _fail(str(exc))
    except sqlite3.Error as exc:
        _fail(f"the database at {db_path} could not be opened ({exc}).")

    try:
        report = reencrypt_settings(conn, config.secret_key, config.secret_key_previous)
        if report.reencrypted:
            security_event(
                conn,
                event="aes.key_rotated",
                actor="cli",
                detail={"reencrypted": len(report.reencrypted)},
            )
    except RotationError as exc:
        _fail(str(exc))
    except CryptoError as exc:
        # A corrupt or tampered HKDF salt row; the message names no key or value.
        _fail(f"{str(exc).rstrip('.')}. Nothing was changed.")
    except sqlite3.Error as exc:
        _fail(f"the database could not be written ({exc}). Nothing was changed.")
    finally:
        conn.close()

    _report(report)
