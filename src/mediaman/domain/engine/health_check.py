"""What stands in the engine's way, in plain words for an admin: root folders it could not
clear an old file from, an NZBGet that forgets finished downloads, and grabs held for a fault
of ours."""

from __future__ import annotations

import logging
import os
import sqlite3

import requests
from cryptography.exceptions import InvalidTag

from mediaman.domain.engine import config_store, read_cache
from mediaman.domain.engine.clients.base import DownloadClientError
from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig
from mediaman.domain.engine.failures import held_problems
from mediaman.domain.engine.library.store import list_root_folders
from mediaman.platform.crypto import CryptoInputError
from mediaman.platform.http import SSRFRefused
from mediaman.platform.storage.deletion import path_within_delete_roots

logger = logging.getLogger(__name__)


def engine_problems(
    conn: sqlite3.Connection, secret_key: str, delete_roots: list[str]
) -> list[str]:
    """Every problem found; empty when all is well. *delete_roots* are the folders mediaman
    may delete from (``MEDIAMAN_DELETE_ROOTS``)."""
    return [
        *_roots_outside(conn, delete_roots),
        *_history_dropped(conn, secret_key),
        *held_problems(conn),
    ]


def _roots_outside(conn: sqlite3.Connection, delete_roots: list[str]) -> list[str]:
    paths = [r["path"] for r in list_root_folders(conn)]
    if not paths:
        return []
    if not delete_roots:
        return [
            "MEDIAMAN_DELETE_ROOTS is not set, so the engine cannot remove the old file when"
            " it upgrades one and upgrades will stall. Set it to the folders that hold your"
            " library."
        ]
    # A file in the root must be deletable, and the check refuses a delete root itself, so a
    # child of the root is what is asked about.
    return [
        f"The root folder {path} is not inside MEDIAMAN_DELETE_ROOTS, so the engine cannot"
        " remove the old file when it upgrades one there and those upgrades will stall."
        " Add it to MEDIAMAN_DELETE_ROOTS."
        for path in paths
        if not path_within_delete_roots(os.path.join(path, "file"), delete_roots)
    ]


def _history_dropped(conn: sqlite3.Connection, secret_key: str) -> list[str]:
    problems = []
    for listed in config_store.list_clients(conn, secret_key):
        if listed["kind"] != "nzbget" or not listed["enabled"]:
            continue
        name = listed["name"]
        try:
            row = config_store.get_client(conn, secret_key, listed["id"], with_secret=True)
        except (InvalidTag, CryptoInputError, ValueError):
            problems.append(f"The saved password of NZBGet {name} cannot be read; enter it again.")
            continue
        if row is None:  # removed meanwhile
            continue
        client = NzbgetClient(
            NzbgetConfig(row["url"], row["username"] or "", row["password"] or "")
        )
        try:
            days = read_cache.remembered(
                ("keep_history_days", row["id"], row["url"], row["username"]),
                client.keep_history_days,
            )
        except (DownloadClientError, SSRFRefused, requests.RequestException) as exc:
            logger.info("could not read the history setting of NZBGet %s: %s", name, exc)
            problems.append(
                f"Could not read the history setting of NZBGet {name}; check that it is"
                " running and its address and login are right."
            )
            continue
        if days == 0:
            problems.append(
                f"NZBGet {name} has KeepHistory set to 0, so finished downloads vanish before"
                " the engine can import them. Set it above 0 in NZBGet under Settings,"
                " Incoming NZBs."
            )
    return problems
