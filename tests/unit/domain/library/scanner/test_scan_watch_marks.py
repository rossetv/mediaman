"""Marks in Watch (watched, not watched, dismissed) change nothing the scan stores."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.library.scanner._scan_library import scan_tv_library
from mediaman.shared.time import parse_iso_utc
from mediaman.web.repository import seen_titles
from mediaman.web.repository.ratings import RatedTitle, find_user_id
from mediaman.web.repository.watch_progress import (
    MarkTarget,
    dismiss,
    mark_watched,
    restore_marks,
    save_progress,
    unmark_watched,
)
from tests.unit.domain.library.scanner.test_scan_watch_credit import (
    SEASON,
    _delete_viewer,
    _old_unwatched_season,
    _scan,
    _StubEngine,
    viewer,
)

__all__ = ["viewer"]

NOW = datetime.now(UTC)
EPISODES = [MarkTarget(f"episode-{n}", SEASON, "show-1", 1500.0) for n in range(1, 6)]


def _mark(conn):
    return mark_watched(conn, "aoife", EPISODES, NOW)


def _unmark(conn):
    return unmark_watched(conn, "aoife", "season", SEASON)


def _nothing(conn):
    pass


def _mark_and_undo(conn):
    restore_marks(conn, "aoife", _mark(conn))


def _mark_and_unmark(conn):
    _mark(conn)
    _unmark(conn)


def _unmark_and_undo(conn):
    restore_marks(conn, "aoife", _unmark(conn))


def _unmark_then_mark(conn):
    _unmark(conn)
    _mark(conn)


def _dismiss(conn):
    dismiss(conn, "aoife", "show-1", NOW)


def _play(
    conn,
    days_ago: int,
    *,
    played: float,
    position: float = 1500.0,
    media_item_id: str | None = SEASON,
):
    when = NOW - timedelta(days=days_ago)
    save_progress(
        conn,
        username="aoife",
        rating_key="episode-3",
        media_item_id=media_item_id,
        show_rating_key="show-1",
        position_s=position,
        duration_s=1500.0,
        played_s=played,
        now=when,
    )
    return when


# What was played before the mark, and whether that play is the season's last watched time.
HISTORIES = {
    "never played": (lambda conn: None, False),
    "played yesterday": (lambda conn: _play(conn, 1, played=1500.0), True),
    "played part way yesterday": (
        lambda conn: _play(conn, 1, played=700.0, position=700.0),
        True,
    ),
    "played long ago": (lambda conn: _play(conn, 45, played=1500.0), True),
    "skipped through without credit": (lambda conn: _play(conn, 1, played=20.0), False),
    "played yesterday under no season": (
        lambda conn: _play(conn, 1, played=700.0, position=700.0, media_item_id=None),
        False,
    ),
}


@pytest.mark.parametrize("history", HISTORIES)
@pytest.mark.parametrize(
    "act",
    [
        _nothing,
        _mark,
        _unmark,
        _mark_and_undo,
        _mark_and_unmark,
        _unmark_and_undo,
        _unmark_then_mark,
        _dismiss,
    ],
)
def test_the_scan_stores_the_same_last_watched_with_and_without_a_mark(viewer, act, history):
    play, is_last_watched = HISTORIES[history]
    played_at = play(viewer)

    act(viewer)
    _scan(viewer)

    [stored] = viewer.execute(
        "SELECT last_watched_at FROM media_items WHERE id = ?", (SEASON,)
    ).fetchone()
    assert (parse_iso_utc(stored) if stored else None) == (played_at if is_last_watched else None)


def test_a_mark_is_no_watch_when_its_person_is_deleted(viewer):
    _mark(viewer)
    _delete_viewer(viewer)

    _scan(viewer)

    [stored] = viewer.execute(
        "SELECT last_watched_at FROM media_items WHERE id = ?", (SEASON,)
    ).fetchone()
    assert stored is None


def _mark_title(conn, *, in_library):
    title = RatedTitle("tv", 44, "Show", 2019)
    user_id = find_user_id(conn, "aoife")
    seen_titles.mark(conn, user_id, title, 9, NOW, in_library=in_library)


def _decisions(conn, act):
    act(conn)
    fetched = _old_unwatched_season()
    fetched.item["tmdb_id"] = 44
    summary = {"scanned": 0, "errors": 0}
    scan_tv_library(_StubEngine(conn, [fetched]), "2", summary)
    items = conn.execute("SELECT last_watched_at, tmdb_id FROM media_items").fetchall()
    return summary, [tuple(r) for r in items]


@pytest.mark.parametrize("history", HISTORIES)
@pytest.mark.parametrize("in_library", [False, True])
def test_a_mark_of_the_shows_title_changes_nothing_the_scan_stores(viewer, history, in_library):
    HISTORIES[history][0](viewer)
    viewer.commit()
    without = _decisions(viewer, _nothing)
    viewer.execute("DELETE FROM media_items")
    viewer.execute("DELETE FROM scheduled_actions")
    viewer.commit()

    marked = _decisions(viewer, lambda conn: _mark_title(conn, in_library=in_library))

    assert marked == without
    assert marked[1][0][1] == 44
