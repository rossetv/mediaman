"""The download state of titles as Watch reads it, and how a page gets it.

The engine answers, from memory and its own database, so nothing is held between pages. While it
is switched off or still starting, a page gets a view that knows of no title and answers for none.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable, Title
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library.seasons import ShowSeasons

if TYPE_CHECKING:
    from mediaman.domain.downloads.card_words import Says


@dataclass(frozen=True, slots=True)
class DownloadView:
    """What a page is told of titles' downloads. This one knows of none; the engine's
    (``EngineView``) answers."""

    #: Whether the engine is on and not running yet, so asking again will tell more.
    starting: bool = False
    #: Whether downloads are switched off, so nothing of any title is on its way.
    off: bool = False

    def answers_for(self, kind: str) -> bool:
        """Whether a title of *kind* missing from the view is truly not tracked."""
        return False

    def state(self, kind: str, tmdb_id: int) -> tuple[str | None, int | None]:
        """(download state, percent done) of a TMDB title."""
        return None, None

    def says(self, kind: str, tmdb_id: int, *, listed: bool = False) -> Says | None:
        """What a card says of the title while something brings it, as its own page does.
        *listed*: the library has the title, so its card says nothing of why it cannot play."""
        return None

    def prime(self, keys: Iterable[tuple[str, int]]) -> None:
        """Read ahead the state of the titles *keys*."""

    def show_tracked(self, tmdb_id: int) -> bool:
        return False

    def tracked_show(self, tmdb_id: int) -> Title | None:
        return None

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


def download_view() -> DownloadView:
    """The engine's view, or one that knows nothing while it is off or starting."""
    try:
        engine = current.engine()
    except EngineUnavailable:
        on = engine_mode() == "on"
        return DownloadView(starting=on, off=not on)
    # Late import: the engine's view is built on this module's DownloadView.
    from ._engine_view import EngineView

    return EngineView(engine=engine)
