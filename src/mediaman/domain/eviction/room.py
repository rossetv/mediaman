"""How much room a library disk has to give: its free space above what is kept free, plus
what the evictor would make, as the Available figure says."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.domain.library.activity.sources import PlexActivity, PlexSession
from mediaman.platform.http import allowed_outbound_hosts
from mediaman.platform.storage.disk_usage import is_same_disk
from mediaman.shared.settings_reader import get_string_setting

logger = logging.getLogger(__name__)


def plex_sessions(conn: sqlite3.Connection, secret_key: str) -> list[PlexSession]:
    """What plays on Plex now; raises when Plex cannot say."""
    plex = PlexActivity(
        get_string_setting(conn, "plex_url"),
        get_string_setting(conn, "plex_token", secret_key=secret_key),
        allowed_hosts=allowed_outbound_hosts(conn),
    )
    return plex.sessions()


def _disk_of(
    disks: list[LibraryDisk], paths: Sequence[str], reading: tuple[int, int] | None
) -> LibraryDisk | None:
    from mediaman.domain.eviction.disks import disk_of_path

    for path in paths:
        if path and (disk := disk_of_path(path, disks)) is not None:
            return disk
    # A service may see the folder under another path than mediaman does: its disk still reads alike.
    if reading is not None:
        same = [
            d for d in disks if d.trusted and is_same_disk(d.total_bytes, d.free_bytes, *reading)
        ]
        if len(same) == 1:
            return same[0]
    return None


def available_on(
    conn: sqlite3.Connection,
    secret_key: str,
    paths: Sequence[str],
    *,
    reading: tuple[int, int] | None = None,
    queue: Sequence[Mapping[str, Any]] | None = (),
) -> int | None:
    """Bytes Available on the library disk holding any of *paths*, else the one *reading*
    (total, free) is of; None where it is on no library disk, or the disk cannot be trusted, or
    eviction is not on, or Plex cannot say what plays (the evictor removes nothing then), so the
    caller reads free space as before (which is then the whole of it).

    *queue* is what the service is downloading (None where it could not be read); what plays in
    Plex is read here.
    """
    # Imported here: the evictor's line reads swaps, and swaps and self-care call this.
    from mediaman.domain.eviction.config import read_eviction_config
    from mediaman.domain.eviction.disks import library_disks
    from mediaman.domain.eviction.line import reclaimable_by_disk
    from mediaman.domain.eviction.playing import playing_now

    cfg = read_eviction_config(conn)
    if cfg.mode != "on":
        return None
    disks = library_disks(conn)
    disk = _disk_of(disks, paths, reading)
    if disk is None or not disk.trusted:
        return None
    playing = playing_now(conn, lambda: plex_sessions(conn, secret_key))
    if not playing.readable:
        return None
    (figures,) = reclaimable_by_disk(conn, [disk], playing=playing, queue=queue, cfg=cfg)
    return figures.available_bytes
