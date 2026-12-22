"""When each media file landed on disk, as the download engine holds it.

Plex's ``addedAt`` does not follow a file that is upgraded or imported again, so a
scan dates what it stores from the engine's own import dates, matched on path keys
(see _path_key).

Kept apart from mediaman.domain.library.scanner.engine so that constructing the
scan engine reads nothing and the cache logic has a single clear home.
"""

from __future__ import annotations

import logging
import posixpath
import sqlite3
from collections import defaultdict
from datetime import datetime
from typing import TYPE_CHECKING, cast

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, EngineUnavailable
from mediaman.shared.time import parse_iso_utc

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)


def _parts(path: str) -> list[str]:
    return [part for part in path.split("/") if part]


def _path_key(path: str) -> str:
    """Return the key of an engine *path*: from its library folder's name on.

    Plex and mediaman mount the same folders under different roots
    (``/Volumes/disk/media/tv/Show`` and ``/tv/Show``), so a path is matched
    on its tail. The tail starts at the name of the library folder, taken to be
    the third part from the end, so a show of the same name in another library
    (``anime/Show``) is not taken for it.
    """
    key = _parts(path)[-3:]
    # A one-part key would match any file or folder of that name.
    return "/".join(key) if len(key) >= 2 else ""


def _normalise_path(path: str) -> str:
    """Return *path* without its first part when that is a generic root (data, media, share).

    The older key, kept beside _path_key's so that libraries with no folder
    between such a root and their titles (``/data/Film/f.mkv`` and
    ``/media/Film/f.mkv``) still match.
    """
    parts = path.strip("/").split("/", 1)
    if len(parts) < 2:
        return path
    if parts[0] in ("data", "media", "share"):
        return parts[1]
    return path.strip("/")


def _tails(path: str) -> list[str]:
    """Return the keys a Plex *path* may hold."""
    parts = _parts(path)
    return ["/".join(parts[i:]) for i in range(len(parts) - 1)] + [_normalise_path(path)]


def _without_shared_stamps(imported: Mapping[str, datetime]) -> dict[str, datetime]:
    """*imported* without the files stamped with an instant that files of other folders carry.

    The engine's first-run import from Plex stamps every file with the one moment it ran, which
    says nothing of when the file arrived: kept, it would make a whole library look new and
    stop its deletions for the inactivity window. Plex's own date stands for those files.
    """
    folders: dict[datetime, set[str]] = defaultdict(set)
    for path, at in imported.items():
        folders[at].add(posixpath.dirname(path))
    return {path: at for path, at in imported.items() if len(folders[at]) < 2}


class ArrDateCache:
    """Lazily-built lookup of file and folder paths to the engine's import dates.

    The cache is built at most once per instance: constructing it reads nothing,
    and the first call to get (or explicit ensure_loaded) reads the engine.

    When the engine cannot be read (off, starting, or failing) no date is known,
    and date_unknown says so: the Plex date that would stand in for one may be
    far older.
    """

    def __init__(self) -> None:
        self._dates: dict[str, str] = {}
        self._loaded = False
        self._engine_down = False

    def ensure_loaded(self) -> None:
        if not self._loaded:
            self._build()
            self._loaded = True

    def get(self, file_path: str) -> str | None:
        """Return the newest date *file_path* matches, None when it matches none."""
        self.ensure_loaded()
        dates = [self._dates[key] for key in _tails(file_path) if key in self._dates]
        # The newest, so that no key's date brings a deletion forward. Only parsed dates are kept.
        return max(dates, key=lambda date: cast(datetime, parse_iso_utc(date)), default=None)

    def date_unknown(self, file_path: str, *, movie: bool) -> bool:
        """Return True when the engine's dates could not be read, so *file_path* may have one."""
        self.ensure_loaded()
        return self._engine_down

    def _keep_newest(self, path: str, date_added: str) -> None:
        """Key *date_added* under each key of *path* a newer date does not already hold."""
        new_dt = parse_iso_utc(date_added)
        if new_dt is None:
            return
        for key in {_path_key(path), _normalise_path(path)} - {""}:
            existing = self._dates.get(key)
            existing_dt = parse_iso_utc(existing) if existing else None
            # Compared as datetimes: "...Z" and "...+00:00" sort wrongly as strings.
            if existing_dt is None or new_dt > existing_dt:
                self._dates[key] = date_added

    def _build(self) -> None:
        """Key the date each file the engine tracks was imported, by the file and by its folder
        (a season is dated by its newest episode)."""
        try:
            imported = current.engine().imported_at()
        except (EngineError, sqlite3.Error) as exc:
            logger.warning(
                "Could not read the engine's file dates — no title is scheduled for deletion "
                "in this scan: %s",
                exc,
                # Switched off or starting is no fault: it says so without a traceback.
                exc_info=not isinstance(exc, EngineUnavailable),
            )
            self._engine_down = True
            return
        for path, at in _without_shared_stamps(imported).items():
            self._keep_newest(path, at.isoformat())
            self._keep_newest(posixpath.dirname(path), at.isoformat())
