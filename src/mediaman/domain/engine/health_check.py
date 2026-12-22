"""What stands in the engine's way, in plain words for an admin: setup that downloading cannot
do without, root folders it could not clear an old file from, an NZBGet that forgets finished
downloads, a news server that gives it nothing, grabs held for a fault of ours, files that may be
another show's, and files Plex takes for another title's."""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Hashable
from functools import partial
from typing import cast

import requests
from cryptography.exceptions import InvalidTag

from mediaman.domain.engine import config_store, news_server, read_cache
from mediaman.domain.engine.clients.base import DownloadClient, DownloadClientError
from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetConfig
from mediaman.domain.engine.failures import held_problems
from mediaman.domain.engine.library import namesakes, plex_match
from mediaman.domain.engine.library.store import list_root_folders
from mediaman.domain.setup.progress import download_gaps
from mediaman.platform.crypto import CryptoInputError
from mediaman.platform.http import SSRFRefused
from mediaman.platform.storage.deletion import path_within_delete_roots

logger = logging.getLogger(__name__)

#: How long a health check waits on the download client before calling it not answering.
PROBE_SECONDS = 2.0

_GAP_PROBLEMS = {
    "indexer": "No indexer is set up, so nothing can be found to download. Add one in Settings,"
    " under Indexers.",
    "indexer_off": "No indexer is switched on, so nothing can be found to download. Switch one"
    " on in Settings, under Indexers.",
    "client_off": "The download client is switched off, so nothing can be downloaded. Switch it"
    " on in Settings, under Download clients.",
    "client": "No download client is set up, so nothing can be downloaded. Add NZBGet in"
    " Settings, under Download clients.",
    "tmdb": "No TMDB key is saved, so no new film or show can be added. Save a TMDB API Read"
    " Token in Settings, under Integrations.",
}


class _Flight:
    """One call to the download client, and how it ended."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.done = threading.Event()
        self.value: object = None
        self.error: BaseException | None = None


_flights_lock = threading.Lock()
# The calls still under way, by what they ask.
_flights: dict[Hashable, _Flight] = {}


def _bounded[T](key: Hashable, call: Callable[[], T]) -> T:
    """Run *call*, giving up after ``PROBE_SECONDS`` as a client that hangs rather than
    refuses would otherwise hold the page for the HTTP client's whole timeout. The stuck
    call is left to end on its own, in a daemon thread. At most one call of each *key* is
    under way: a caller that finds one waits for its answer within the same bound, and one
    under way longer than that is taken as not answering at once, so a client that hangs
    never piles up threads."""
    with _flights_lock:
        flight = _flights.get(key)
        if flight is None:
            flight = _flights[key] = _Flight()
            threading.Thread(
                target=_fly, args=(key, flight, call), name="engine-health-probe", daemon=True
            ).start()
    left = flight.started + PROBE_SECONDS - time.monotonic()
    if left <= 0 or not flight.done.wait(left):
        raise DownloadClientError(f"the download client did not answer in {PROBE_SECONDS:g}s")
    if flight.error is not None:
        raise flight.error
    return cast(T, flight.value)


def _fly(key: Hashable, flight: _Flight, call: Callable[[], object]) -> None:
    try:
        flight.value = call()
    except BaseException as exc:  # handed to the callers by _bounded
        flight.error = exc
    finally:
        with _flights_lock:
            if _flights.get(key) is flight:
                del _flights[key]
        flight.done.set()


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
        *(_GAP_PROBLEMS[gap] for gap in download_gaps(conn)),
        *_roots_outside(conn, delete_roots),
        *([] if client_down else _history_dropped(conn, secret_key)),
        *news_server.problems(conn),
        *held_problems(conn),
        *namesakes.problems(conn),
        *plex_match.problems(conn),
    ]


def client_paused(client: DownloadClient) -> bool | None:
    """Whether the whole download client is paused, asked now; None when it does not answer."""
    try:
        # The call under way holds the client, so no other client has its id meanwhile.
        return _bounded(("paused", id(client)), client.downloads_paused)
    except (DownloadClientError, SSRFRefused, requests.RequestException) as exc:
        logger.info("the download client did not answer: %s", exc)
        return None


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
            asked = ("keep_history_days", row["id"], row["url"], row["username"])
            days = read_cache.remembered(asked, partial(_bounded, asked, client.keep_history_days))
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
