"""Single-use store for download confirmation tokens.

A token is used once its hash is in used_download_tokens, under a unique key: the INSERT is the
claim, so it holds for two presses at once and after a restart. A scheduled job purges the
expired rows.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3

from mediaman.platform.crypto.tokens import DownloadTokenPayload
from mediaman.platform.db import get_db
from mediaman.web.repository.download import (
    claim_download_token,
    download_token_claimed,
    release_download_token,
)

logger = logging.getLogger(__name__)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _mark_token_used(token: str, exp: int) -> bool:
    """Claim *token*; False if already used. A DB failure raises: never pass an unclaimed link."""
    return claim_download_token(get_db(), digest=_digest(token), exp=exp)


def _unmark_token_used(token: str) -> None:
    digest = _digest(token)
    try:
        release_download_token(get_db(), digest)
    except sqlite3.Error:
        # The request has its own answer to give; a failed release must not replace it.
        logger.exception("download token release failed for digest=%s", digest)


def is_token_used(conn: sqlite3.Connection, token: str) -> bool:
    return download_token_claimed(conn, _digest(token))


def token_account(
    conn: sqlite3.Connection, payload: DownloadTokenPayload
) -> tuple[str | None, str | None]:
    """The address a download link was sent to and the account it names: the account's current
    address and its name, or the address an older link carries and no name; (None, None) for a
    link minted for no one or an account gone."""
    uid = payload.get("uid")
    if uid is None:
        return payload.get("email") or None, None
    if not isinstance(uid, int) or isinstance(uid, bool):
        return None, None
    row = conn.execute("SELECT email, username FROM admin_users WHERE id = ?", (uid,)).fetchone()
    return ((row[0] or None), row[1]) if row is not None else (None, None)
