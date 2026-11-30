"""Uploaded photos on disk, in ``<data_dir>/avatars`` beside the database, under random names.

Beside each photo stand the copies of it made smaller, named after it and their side
(``<name>-96``).
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Collection
from pathlib import Path

logger = logging.getLogger(__name__)

# A younger file may be one whose row is still being written.
_ORPHAN_AGE_SECONDS = 3600
_NAME_RE = re.compile(r"[0-9a-f]{32}")
# A photo, a copy of it at one side, and either of them still being written (under a name of
# its own, or the one a writer that kept to a single name left).
_FILE_RE = re.compile(r"([0-9a-f]{32})(-[0-9]+)?((?:\.[0-9a-f]{16})?\.part)?")


def folder(conn: sqlite3.Connection) -> Path:
    """The folder of the install *conn* is open on."""
    for _seq, name, path in conn.execute("PRAGMA database_list"):
        if name == "main" and path:
            return Path(path).parent / "avatars"
    raise RuntimeError("avatars need a database kept in a file")


def copy_name(name: str, side: int) -> str:
    """The name of the copy of the photo *name* made *side* pixels wide."""
    return f"{name}-{side}"


def write(where: Path, data: bytes, name: str | None = None) -> str:
    """Keep *data* in *where* under *name*, or a random one, and return the name.

    The file appears whole or not at all, and writers of one name do not meet: each writes under
    a name of its own, which a crash leaves for `sweep` and never blocks the next.
    """
    where.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = name or secrets.token_hex(16)
    part = where / f"{name}.{secrets.token_hex(8)}.part"
    handle = part.open("xb")
    try:
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part, where / name)
    except BaseException:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
        raise
    return name


def read(where: Path, name: str) -> bytes | None:
    """The bytes of the photo or copy *name*, or ``None`` when they cannot be read."""
    found = _FILE_RE.fullmatch(name)
    if found is None or found[3]:
        return None
    try:
        return (where / name).read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        logger.warning("could not read an avatar", exc_info=True)
        return None


def remove(where: Path, name: str | None) -> None:
    """Remove the photo *name* and its copies, if any; what cannot be removed now is left to
    `sweep`."""
    if name is None or not _NAME_RE.fullmatch(name):
        return
    try:
        for path in (where / name, *where.glob(f"{name}-*")):
            path.unlink(missing_ok=True)
    except OSError:
        logger.warning("could not remove an avatar", exc_info=True)


def sweep(where: Path, kept: Collection[str]) -> None:
    """Remove the files no row names, such as those a crash left; never one written just now."""
    before = time.time() - _ORPHAN_AGE_SECONDS
    try:
        for path in where.iterdir():
            found = _FILE_RE.fullmatch(path.name)
            if found is None or (found[1] in kept and not found[3]):
                continue
            if path.stat().st_mtime < before:
                path.unlink(missing_ok=True)
    except FileNotFoundError:
        return
    except OSError:
        logger.warning("could not sweep avatars", exc_info=True)
