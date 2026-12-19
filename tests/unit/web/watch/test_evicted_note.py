"""The one line a title's page says of what of it was evicted: when, and what the room went to,
with the disk named to an admin alone."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.web.repository import watch_library as lib
from mediaman.web.routes.watch.all_titles import evicted_note
from mediaman.web.routes.watch.catalog_api import fill_evicted
from tests.helpers.factories import insert_settings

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
    ],
)  # fmt: skip
def test_the_line_says_when_and_what_the_room_went_to(found, admin, kept, said) -> None:
    assert _note(found, admin=admin, kept=kept) == said


def test_the_day_is_the_one_on_the_admin_s_clock() -> None:
    late = [_evicted("2026-12-14T23:30:00+00:00", "for:Quiet Engines")]

    said = evicted_note(late, 500, admin=False, kept=False, now=NOW, zone=ZoneInfo("Europe/Berlin"))

    assert said == "Evicted today to make room for Quiet Engines."


def _evict(conn, detail: str) -> None:
    insert_settings(conn, plex_libraries='["1"]')
    audit_id = log_audit(conn, "201", "evicted", detail, space_bytes=8 << 30)
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie",
        tmdb_id=77,
        tvdb_id=None,
        season_number=None,
        title="Lantern",
    )
    conn.commit()


def _title(conn, *, admin: bool) -> dict[str, Any]:
    out: dict[str, Any] = {"evicted": None, "evicted_seasons": [], "evicted_note": None}
    fill_evicted(out, conn, ["1"], None, kind="movie", tmdb_id=77, admin=admin)
    return out


def test_a_viewer_is_never_told_the_disk_nor_the_size(conn) -> None:
    _evict(conn, "keep_free:/media/films")

    out = _title(conn, admin=False)

    assert out["evicted_note"] and out["evicted_note"].endswith("to make room.")
    said = json.dumps(out)
    assert "/media/films" not in said
    assert "GB" not in said


def test_an_admin_is_told_the_disk_and_the_size(conn) -> None:
    _evict(conn, "keep_free:/media/films")

    out = _title(conn, admin=True)

    assert "free on /media/films." in out["evicted_note"]
    assert out["evicted"]["size"] == "8 GB"
