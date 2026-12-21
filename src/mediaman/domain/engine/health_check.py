"""What stands in the engine's way, in plain words for an admin: root folders it could not
clear an old file from, an NZBGet that forgets finished downloads, and grabs held for a fault
of ours."""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from collections.abc import Callable
from functools import partial

import requests
from cryptography.exceptions import InvalidTag

from mediaman.domain.engine import config_store, read_cache
from mediaman.domain.engine.clients.base import DownloadClient, DownloadClientError
from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig
from mediaman.domain.engine.failures import held_problems
from mediaman.domain.engine.library.store import list_root_folders
from mediaman.platform.crypto import CryptoInputError
from mediaman.platform.http import SSRFRefused
from mediaman.platform.storage.deletion import path_within_delete_roots

logger = logging.getLogger(__name__)

#: How long a health check waits on the download client before calling it not answering.
PROBE_SECONDS = 2.0


def _bounded[T](call: Callable[[], T]) -> T:
    """Run *call*, giving up after ``PROBE_SECONDS`` as a client that hangs rather than
    refuses would otherwise hold the page for the HTTP client's whole timeout. The stuck
    call is left to end on its own, in a daemon thread."""
    done = threading.Event()
    out: list[T] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            out.append(call())
        except BaseException as exc:  # handed to the caller below
            errors.append(exc)
        finally:
            done.set()

    threading.Thread(target=run, name="engine-health-probe", daemon=True).start()
    if not done.wait(PROBE_SECONDS):
        raise DownloadClientError(f"the download client did not answer in {PROBE_SECONDS:g}s")
    if errors:
        raise errors[0]
    return out[0]


def engine_problems(
    conn: sqlite3.Connection,
    secret_key: str,
    delete_roots: list[str],
    *,
    client_down: bool = False,
) -> list[str]:
    """Every problem found; empty when all is well. *delete_roots* are the folders mediaman
    may delete from (``MEDIAMAN_DELETE_ROOTS``). With *client_down* the caller already names
    a download client that does not answer, so its settings are not read."""
    return [
        *_roots_outside(conn, delete_roots),
        *([] if client_down else _history_dropped(conn, secret_key)),
        *held_problems(conn),
    ]


def client_answers(client: DownloadClient) -> bool:
    """Whether the download client answers now, asked for its version: cheap, and never
    kept, so an outage shows at once."""
    try:
        _bounded(client.version)
    except (DownloadClientError, SSRFRefused, requests.RequestException) as exc:
        logger.info("the download client did not answer: %s", exc)
        return False
    return True


def _roots_outside(conn: sqlite3.Connection, delete_roots: list[str]) -> list[str]:
    paths = [r["path"] for r in list_root_folders(conn)]
    if not paths:
        return []
    fix = "(MEDIAMAN_DELETE_ROOTS in your container settings)"
    if not delete_roots:
        return [
            "mediaman has no folders it may delete from, so the engine cannot remove the old"
            " file when it upgrades one and upgrades will stall. Add the folders that hold"
            f" your library to the folders mediaman may delete from {fix}."
        ]
    # A file in the root must be deletable, and the check refuses a delete root itself, so a
    # child of the root is what is asked about.
    outside = [
        p for p in paths if not path_within_delete_roots(os.path.join(p, "file"), delete_roots)
    ]
    if not outside:
        return []
    one = len(outside) == 1
    return [
        f"mediaman may not delete from the root folder{'' if one else 's'} {', '.join(outside)},"
        " so the engine cannot remove the old file when it upgrades one there and those"
        f" upgrades will stall. Add {'it' if one else 'them'} to the folders mediaman may delete"
        f" from {fix}."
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
                partial(_bounded, client.keep_history_days),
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
