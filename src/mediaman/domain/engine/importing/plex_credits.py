"""Ask Plex for the intros and credits of each file imported into the library, or moved in it.

Plex looks for them the moment it adds a file, but may find none, as it has not matched the file
to a title yet, and tries again only in its nightly task: a film watched the same day would have
no "skip credits". So each such file is noted, and Plex is asked once it has matched it: for an
episode's intros and credits, and for a film's credits.
"""

from __future__ import annotations

import logging
import posixpath
import sqlite3
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from xml.etree.ElementTree import ParseError

from plexapi.exceptions import PlexApiException

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing import plex_scan
from mediaman.platform.db import write_transaction
from mediaman.platform.http import SafeHTTPError

if TYPE_CHECKING:
    from mediaman.domain.library.metadata.plex import PlexClient

logger = logging.getLogger(__name__)

# Plex is given time to scan the folder and match what it finds.
WAIT_SECONDS = 120
# A file Plex has not matched by then is left to its nightly task.
GIVE_UP_SECONDS = 6 * 3600

# How the guid of an item Plex has not matched starts.
_UNMATCHED = "local://"

# Plex answered, but not for this file: the others may fare better. SafeHTTPError is an answer
# over the size cap.
_REFUSED = (PlexApiException, ParseError, SafeHTTPError)


def note(conn: sqlite3.Connection, to_plex: PathMapper, file: str, now: datetime) -> None:
    """Record that Plex is to be asked for the intros and credits of *file*, a path as mediaman
    sees it, which *to_plex* maps to Plex's. One noted already starts its wait again. Part of the
    caller's transaction, where it has one open."""
    try:
        file = posixpath.normpath(to_plex.map(posixpath.normpath(file)))
    except ValueError:
        logger.warning("plex not to be asked about a file: it is not at a usable path")
        return
    if not posixpath.isabs(file):
        logger.warning("plex not to be asked about %s: it is not a full path", file)
        return
    with write_transaction(conn):
        conn.execute(
            "INSERT OR REPLACE INTO engine_plex_credits (file, noted_at) VALUES (?, ?)",
            (file, now.isoformat()),
        )


def ask_due(conn: sqlite3.Connection, plex_for: plex_scan.PlexFor, now: datetime) -> None:
    """Ask Plex for the intros and credits of each file that has waited long enough and is matched
    now; one that is not waits for the next round, until it is given up on."""
    with state.own_transaction(conn):
        given_up = conn.execute(
            "DELETE FROM engine_plex_credits WHERE noted_at < ?",
            ((now - timedelta(seconds=GIVE_UP_SECONDS)).isoformat(),),
        ).rowcount
    if given_up:
        logger.info(
            "plex not asked for intros and credits of %d files: given up after %d hours",
            given_up,
            GIVE_UP_SECONDS // 3600,
        )
    due = conn.execute(
        "SELECT file, noted_at FROM engine_plex_credits WHERE noted_at <= ? ORDER BY noted_at",
        ((now - timedelta(seconds=WAIT_SECONDS)).isoformat(),),
    ).fetchall()
    if not due:
        return
    try:
        plex = plex_for(conn)
        if plex is None:
            return
        sections = plex_scan.read_sections(plex)
        if not sections:
            logger.warning("plex not asked for intros and credits: Plex listed no library")
            return
        for file, noted_at in due:
            try:
                if not _is_done(plex, sections, file):
                    continue
            except _REFUSED as exc:
                logger.warning("plex gave no answer of use for a file: %s", type(exc).__name__)
                continue
            with state.own_transaction(conn):
                # By its time too: an import may have noted the file again meanwhile.
                conn.execute(
                    "DELETE FROM engine_plex_credits WHERE file = ? AND noted_at = ?",
                    (file, noted_at),
                )
    except plex_scan.PLEX_ERRORS as exc:
        logger.warning("plex not asked for intros and credits: %s", type(exc).__name__)


def _is_done(plex: PlexClient, sections: dict[str, plex_scan.Section], file: str) -> bool:
    """Ask for the intros and credits of *file* if Plex has matched it. False while it has not; a
    file no library holds is done with too."""
    section_id = plex_scan.section_for(sections, posixpath.dirname(file))
    if section_id is None:
        logger.warning(
            "plex not asked for intros and credits: no Plex library holds %s; check that the"
            " library folders are mapped to Plex's",
            file,
        )
        return True
    shows = sections[section_id].type == "show"
    items = plex.items_of_file(section_id, file, shows=shows)
    if not items or any(not guid or guid.startswith(_UNMATCHED) for _, guid in items):
        return False
    # Asking for credits rebuilds an item's marks, and may lose the intro it had.
    asks = (plex.ask_for_intros, plex.ask_for_credits) if shows else (plex.ask_for_credits,)
    refused = None
    for key, _ in items:
        for ask in asks:
            try:
                ask(key)
            except _REFUSED as exc:
                # A server that refuses one must still be asked for the rest.
                refused = exc
    if refused:
        raise refused
    logger.info("plex asked about a file in section %s", section_id)
    return True
