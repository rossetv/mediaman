"""The download state of titles as Watch reads it, and how a page gets it.

The engine answers, from memory and its own database, so nothing is held between pages. While it
is switched off or still starting, a page gets a view that knows of no title and answers for none.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library.seasons import ShowSeasons

# The test suite's conftest clears these between tests.
_lock = threading.Lock()
_memo: dict[str, object] = {}
_generation = [0]
_building: dict[int, object] = {}
_background: list[Future[object]] = []


def _no_caches() -> dict[str, Any]:
    return {
        "radarr_movies": {},
        "radarr_queue_tmdb_ids": set(),
        "radarr_queue_progress": {},
        "sonarr_series": {},
        "sonarr_queue_tmdb_ids": set(),
        "sonarr_queue_progress": {},
    }


@dataclass(frozen=True, slots=True)
class ArrView:
    """What a page is told of titles' downloads. This one knows of none; the engine's
    (``EngineView``) answers."""

    caches: dict[str, Any] = field(default_factory=_no_caches)
    #: Whether the engine is on and not running yet, so asking again will tell more.
    starting: bool = False

    def answers_for(self, kind: str) -> bool:
        """Whether a title of *kind* missing from the view is truly not tracked."""
        return False

    def state(self, kind: str, tmdb_id: int) -> tuple[str | None, int | None]:
        """(download state, percent done) of a TMDB title."""
        return None, None

    def prime(self, keys: Iterable[tuple[str, int]]) -> None:
        """Read ahead the state of the titles *keys*."""

    def sonarr_tracked(self, tmdb_id: int) -> bool:
        return False

    def tvdb_id(self, tmdb_id: int) -> int | None:
        return None

    def tmdb_id_for_tvdb(self, tvdb_id: int) -> int | None:
        return None

    def show_seasons(
        self, tmdb_id: int | None, tvdb_id: int | None, air_dates: Mapping[int, str | None]
    ) -> ShowSeasons | None:
        """What is had of a show's seasons; None for a show that is not tracked."""
        return None

    def seasons_with_files(self, tmdb_id: int) -> set[int]:
        return set()


def arr_view(conn: sqlite3.Connection, secret_key: str, wait_s: float | None = None) -> ArrView:
    """The engine's view, or one that knows nothing while it is off or starting."""
    return held_arr_view()


def held_arr_view() -> ArrView:
    """As ``arr_view``, for callers with no connection."""
    try:
        engine = current.engine()
    except EngineUnavailable:
        return ArrView(starting=engine_mode() == "on")
    # Late import: the engine's view is built on this module's ArrView.
    from ._engine_view import EngineView

    return EngineView(engine=engine)


def invalidate() -> None:
    """Forget what is held of the downloads: nothing is, as the engine is asked every time."""
