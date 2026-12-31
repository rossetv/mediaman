"""Tell Plex about new files by scanning the one folder they landed in.

A request is recorded as a planned scan, so one a restart interrupts is not lost. A planned
scan goes out once it has waited out the debounce (requests for one folder meanwhile are the
same request), at most one scan goes out per gap, and none while its section is already
refreshing. Plex is only ever asked to scan a folder inside a library, never the library.
For a pack, request the first episode's folder as it lands and the pack's folder at the end:
the second request is a new scan once the first has been sent.

The folder a request names is a path as mediaman sees it; Plex knows the library by its own
paths, so a mapper turns one into the other before a section is looked for. Scans already sent,
given up on, or never sent (Plex not set up) are deleted after a few days.

Nothing runs until start() is called; send_due() does one round by hand.
"""

from __future__ import annotations

import logging
import posixpath
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NamedTuple
from urllib.parse import quote_plus

import requests as http_requests
from plexapi.exceptions import PlexApiException

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import on_disk, plex_paths
from mediaman.platform.http import SSRFRefused

if TYPE_CHECKING:
    from mediaman.domain.library.metadata.plex import PlexClient

logger = logging.getLogger(__name__)

DEBOUNCE_SECONDS = 5.0
MIN_GAP_SECONDS = 10.0
TICK_SECONDS = 2.0
# A scan Plex keeps refusing is given up on, so a dead server is not asked for ever.
MAX_ATTEMPTS = 5
#: How long a scan that is sent, given up on, or still planned is kept.
KEEP_DAYS = 7
_PRUNE_EVERY_SECONDS = 3600.0

# A planned scan's section is found when it is sent; until then it is stored as this.
_UNKNOWN_SECTION = ""

PLEX_ERRORS = (PlexApiException, http_requests.RequestException, SSRFRefused, OSError)

PlexFor = Callable[[sqlite3.Connection], "PlexClient | None"]


class Section(NamedTuple):
    id: str
    locations: tuple[str, ...]
    refreshing: bool
    #: "movie" or "show" for a library an import can land in.
    type: str = ""


def read_sections(plex: Any) -> dict[str, Section]:
    """Every library Plex has now, with the folders it holds, whether it is refreshing and its
    type."""
    root = plex.server.query("/library/sections")
    found: dict[str, Section] = {}
    if root is None:
        return found
    for node in root.iter("Directory"):
        key = node.get("key")
        if not key:
            continue
        locations = tuple(
            posixpath.normpath(path) for loc in node.iter("Location") if (path := loc.get("path"))
        )
        refreshing = node.get("refreshing") == "1"
        found[key] = Section(key, locations, refreshing, node.get("type") or "")
    return found


def section_for(sections: dict[str, Section], folder: str) -> str | None:
    """The library whose folder holds *folder*, the deepest one when several do. A folder
    that is a library's own root, or outside every library, has none: scanning it would
    scan the library."""
    best: tuple[int, str] | None = None
    for section in sections.values():
        for location in section.locations:
            if folder.startswith(location.rstrip("/") + "/") and (
                best is None or len(location) > best[0]
            ):
                best = (len(location), section.id)
    return None if best is None else best[1]


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def plan_removed(
    conn: sqlite3.Connection, media_type: str, file_path: str | None, files: Iterable[object]
) -> None:
    """Plan a scan of each folder a removed film or season had its *files* in, or by the item's
    *file_path* where none is recorded, as part of the caller's transaction. Never fails it."""
    folders = {posixpath.dirname(path) for path in files if isinstance(path, str) and path}
    if not folders and file_path:
        # A film's path is its file, a season's its folder.
        folders = {posixpath.dirname(file_path) if media_type == "movie" else file_path}
    try:
        to_plex = plex_paths.ToPlex(lambda: conn)
        roots = {root for found in plex_paths.library_folders(conn).values() for root in found}
        for folder in sorted({_still_there(f, roots) for f in folders}):
            if posixpath.isabs(folder):
                state.add_scan(
                    conn,
                    _UNKNOWN_SECTION,
                    posixpath.normpath(to_plex.map(posixpath.normpath(folder))),
                    _iso(time.time()),
                )
    except (ValueError, sqlite3.Error) as exc:
        # Plex finds the files gone at its own next scan all the same.
        logger.warning("plex scan of removed files not planned: %s", exc)


def _still_there(folder: str, roots: set[str]) -> str:
    """*folder*, or where it is gone the nearest one above it that is not, short of a library's
    own: Plex may do nothing with a folder that is not there, and a library's own is a scan of
    the library."""
    chain = [posixpath.normpath(folder)]
    while any(posixpath.dirname(chain[-1]).startswith(r.rstrip("/") + "/") for r in roots):
        chain.append(posixpath.dirname(chain[-1]))
    found = on_disk.folders(chain)
    return next((f for f in chain if f in found), folder)


class PlexScanner:
    def __init__(
        self,
        connect: Callable[[], sqlite3.Connection],
        plex_for: PlexFor,
        *,
        to_plex: PathMapper | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """*connect* gives the calling thread's connection; *plex_for* the Plex client;
        *to_plex* maps a folder as mediaman sees it to the same folder as Plex does, when the
        two differ (a folder it does not cover is taken to be the same in both)."""
        self._connect = connect
        self._plex_for = plex_for
        self._to_plex = to_plex or PathMapper([])
        self._last_pruned: float | None = None
        self._clock = clock
        self._lock = threading.Lock()
        self._last_sent: float | None = None
        self._attempts: dict[int, int] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def request(self, folder: str) -> int | None:
        """Plan a scan of *folder*; the scan's id, or None when the folder is not a usable
        path. Plex is not asked here: the library that holds the folder is looked up when
        the scan is sent, so an import never waits on Plex."""
        try:
            folder = posixpath.normpath(self._to_plex.map(posixpath.normpath(folder)))
        except ValueError:
            logger.warning("plex scan request not planned: the folder is not a usable path")
            return None
        if not posixpath.isabs(folder):
            logger.warning("plex scan request not planned: %s is not a full path", folder)
            return None
        return state.plan_scan(self._connect(), _UNKNOWN_SECTION, folder, _iso(self._clock()))

    def trash_stays(self) -> bool:
        """``PlexClient.trash_stays`` of the Plex set up; True with none, which drops nothing."""
        try:
            plex = self._plex_for(self._connect())
            return plex is None or plex.trash_stays()
        except PLEX_ERRORS as exc:
            logger.warning("plex not asked about its trash: %s", type(exc).__name__)
            return False

    def send_due(self) -> bool:
        """Send the oldest scan that is due, if the gap since the last one allows and its
        section is not refreshing. True when one was sent."""
        with self._lock:
            now = self._clock()
            self._prune(now)
            if self._last_sent is not None and now - self._last_sent < MIN_GAP_SECONDS:
                return False
            conn = self._connect()
            due = [
                (int(scan_id), str(section_id), str(folder))
                for scan_id, section_id, folder, requested in conn.execute(
                    "SELECT id, section_id, folder, requested_at FROM engine_plex_scans"
                    " WHERE state = 'planned' ORDER BY id"
                )
                if now - datetime.fromisoformat(requested).timestamp() >= DEBOUNCE_SECONDS
            ]
            if not due:
                return False
            try:
                plex = self._plex_for(conn)
                if plex is None:
                    return False
                sections = read_sections(plex)
            except PLEX_ERRORS as exc:
                logger.warning("plex scan not sent: %s", type(exc).__name__)
                self._last_sent = now
                return False
            for scan_id, planned_section, folder in due:
                section_id = planned_section or section_for(sections, folder)
                if section_id is None:
                    logger.warning(
                        "plex scan not sent: no Plex library holds %s; check that the"
                        " library folders are mapped to Plex's",
                        folder,
                    )
                    state.set_scan_state(conn, scan_id, "failed", _iso(now))
                    continue
                section = sections.get(section_id)
                if section is None or not section_id.isdigit():
                    state.set_scan_state(conn, scan_id, "failed", _iso(now))
                    continue
                if section.refreshing or not state.claim_scan(conn, scan_id):
                    continue
                self._last_sent = now
                return self._send(conn, plex, scan_id, section_id, folder, now)
            return False

    def _prune(self, now: float) -> None:
        if self._last_pruned is not None and now - self._last_pruned < _PRUNE_EVERY_SECONDS:
            return
        self._last_pruned = now
        cutoff = _iso(now - KEEP_DAYS * 86400)
        conn = self._connect()
        with state.own_transaction(conn):
            # A scan still planned that long has outlived its use: Plex has scanned by then.
            conn.execute(
                "DELETE FROM engine_plex_scans WHERE state IN ('sent', 'failed', 'planned')"
                " AND COALESCE(sent_at, requested_at) < ?",
                (cutoff,),
            )

    def _send(
        self,
        conn: sqlite3.Connection,
        plex: Any,
        scan_id: int,
        section_id: str,
        folder: str,
        now: float,
    ) -> bool:
        try:
            plex.server.query(f"/library/sections/{section_id}/refresh?path={quote_plus(folder)}")
        except PLEX_ERRORS as exc:
            attempts = self._attempts.get(scan_id, 0) + 1
            logger.warning(
                "plex scan of section %s failed (try %d): %s",
                section_id,
                attempts,
                type(exc).__name__,
            )
            if attempts >= MAX_ATTEMPTS:
                self._attempts.pop(scan_id, None)
                state.set_scan_state(conn, scan_id, "failed", _iso(now))
            else:
                self._attempts[scan_id] = attempts
                state.set_scan_state(conn, scan_id, "planned", _iso(now))
            return False
        self._attempts.pop(scan_id, None)
        state.set_scan_state(conn, scan_id, "sent", _iso(now))
        return True

    def start(self) -> None:
        """Take back scans a crash left half sent, then send due scans in the background."""
        if self._thread is not None:
            return
        conn = self._connect()
        for (scan_id,) in conn.execute(
            "SELECT id FROM engine_plex_scans WHERE state = 'sending'"
        ).fetchall():
            state.set_scan_state(conn, int(scan_id), "planned", _iso(self._clock()))
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="plex-scan", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.send_due()
            except Exception:
                logger.exception("plex scan round failed")
            self._stop.wait(TICK_SECONDS)
