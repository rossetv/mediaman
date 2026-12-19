"""previous_of hands the item it already read to Plex, so Plex does not read it again."""

from __future__ import annotations

from types import SimpleNamespace

from mediaman.domain.library.metadata.plex_watch import PlexItem
from mediaman.web.routes.watch.stream_api import previous_of


class _Plex:
    def __init__(self) -> None:
        self.asked: list[tuple[str, PlexItem | None]] = []

    def previous_episode(self, key: str, current: PlexItem | None = None) -> None:
        self.asked.append((key, current))


def test_the_item_already_read_is_passed_on_rather_than_read_again() -> None:
    item = SimpleNamespace(type="episode", rating_key="103")
    plex = _Plex()

    assert previous_of(plex, item) is None  # type: ignore[arg-type]

    assert plex.asked == [("103", item)]
