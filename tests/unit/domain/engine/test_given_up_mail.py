"""The "couldn't find it" mail of a title that gave up is owed again after a lost close."""

from __future__ import annotations

import pytest

from mediaman.domain.downloads.notifications import record_download_notification
from mediaman.domain.engine import state
from mediaman.domain.engine.given_up_mail import send_owed
from mediaman.domain.engine.library import store

NOW = "2026-01-01T12:00:00+00:00"


@pytest.fixture
def show(conn):
    series = store.add_series(conn, tmdb_id=901, title="Example Show", now=NOW, tvdb_id=4242)
    for season in (1, 2):
        store.add_episode(conn, series, season, 1)
    return series


def _ask(conn, season):
    record_download_notification(
        conn, email=f"viewer{season}@example.invalid", title="Example Show", media_type="tv",
        service="sonarr", tvdb_id=4242, season_number=season,
    )  # fmt: skip
    conn.commit()


def _give_up(conn, series, season):
    for _ in range(state.FAILURE_CAP):
        state.record_failure(conn, "tv", series, NOW, season_number=season)
    conn.commit()


def _closed(conn):
    rows = conn.execute(
        "SELECT season_number, gave_up_at IS NOT NULL FROM download_notifications"
        " ORDER BY season_number"
    ).fetchall()
    return {r[0]: bool(r[1]) for r in rows}


def test_a_request_of_a_season_that_gave_up_with_its_close_lost_is_closed_at_start(conn, show):
    _ask(conn, 1)
    _ask(conn, 2)
    _give_up(conn, show, 1)  # as after a crash before the close: given up, request open

    send_owed(conn)

    assert _closed(conn) == {1: True, 2: False}


def test_closing_again_leaves_an_already_closed_request_as_it_was(conn, show):
    _ask(conn, 1)
    _give_up(conn, show, 1)
    send_owed(conn)
    first = conn.execute("SELECT gave_up_at FROM download_notifications").fetchone()[0]

    send_owed(conn)

    assert conn.execute("SELECT gave_up_at FROM download_notifications").fetchone()[0] == first
