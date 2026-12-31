"""The one line said of what of a title was evicted: when, and what the room went to, with the
disk named to an admin alone."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from mediaman.web.repository import watch_library as lib
from mediaman.web.routes.watch.all_titles import evicted_note

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def _evicted(at: str, detail: str, season: int | None = None) -> lib.Evicted:
    return lib.Evicted(
        audit_id=1,
        media_key="201",
        kind="movie" if season is None else "tv",
        title="Lantern",
        season_number=season,
        tmdb_id=77,
        tvdb_id=None,
        evicted_at=at,
        size_bytes=8 << 30,
        detail=detail,
        asked=False,
    )


def _note(found: list[lib.Evicted], *, admin: bool = False, kept: bool = False) -> str | None:
    return evicted_note(found, 500, admin=admin, kept=kept, now=NOW, zone=UTC)


@pytest.mark.parametrize(
    ("found", "admin", "kept", "said"),
    [
        ([_evicted("2026-12-15T09:00:00+00:00", "for:Quiet Engines")], False, False,
         "Evicted today to make room for Quiet Engines."),
        ([_evicted("2026-12-12T09:00:00+00:00", "for:Quiet Engines")], False, True,
         "Evicted on 12 December to make room for Quiet Engines. Your place is kept."),
        ([_evicted("2026-12-12T09:00:00+00:00", "keep_free:/media/films")], True, False,
         "Evicted on 12 December to keep 500 GB free on /media/films."),
        ([_evicted("2026-12-12T09:00:00+00:00", "keep_free:/media/films")], False, False,
         "Evicted on 12 December to make room."),
        ([_evicted("2025-11-02T09:00:00+00:00", "")], False, False,
         "Evicted on 2 November 2025 to make room."),
        ([_evicted("2026-12-12T09:00:00+00:00", "for:Quiet Engines", 1),
          _evicted("2026-12-12T10:00:00+00:00", "for:Quiet Engines", 2)], False, False,
         "Seasons 1–2 were evicted on 12 December to make room for Quiet Engines."),
        ([_evicted("2026-12-14T09:00:00+00:00", "keep_free:/media/tv", 3)], False, False,
         "Season 3 was evicted yesterday to make room."),
        ([_evicted("2026-12-15T09:00:00+00:00", "for:Quiet Engines \u00b7 Season 1")], False, False,
         "Evicted today to make room for Season 1 of Quiet Engines."),
        ([_evicted("2026-12-15T09:00:00+00:00", "for:Quiet Engines \u00b7 Specials")], False, False,
         "Evicted today to make room for the specials of Quiet Engines."),
        ([_evicted("2026-12-15T09:00:00+00:00", "disk_gone")], False, True,
         "Not here any more. You can get it again. Your place is kept."),
        ([_evicted("2026-12-15T09:00:00+00:00", "disk_gone", 1),
          _evicted("2026-12-15T09:00:00+00:00", "disk_gone", 2),
          _evicted("2026-12-14T09:00:00+00:00", "for:Quiet Engines", 3)], False, False,
         "Season 3 was evicted yesterday to make room for Quiet Engines."
         " Seasons 1–2 are not here any more. You can get them again."),
    ],
)  # fmt: skip
def test_the_line_says_when_and_what_the_room_went_to(found, admin, kept, said) -> None:
    assert _note(found, admin=admin, kept=kept) == said


def test_the_day_is_the_one_on_the_admin_s_clock() -> None:
    late = [_evicted("2026-12-14T23:30:00+00:00", "for:Quiet Engines")]

    said = evicted_note(late, 500, admin=False, kept=False, now=NOW, zone=ZoneInfo("Europe/Berlin"))

    assert said == "Evicted today to make room for Quiet Engines."
