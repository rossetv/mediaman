"""A scan schedules nothing on a Plex date it fell back to because Radarr/Sonarr did not answer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.db import init_db
from mediaman.scanner.engine import ScanEngine
from mediaman.services.infra import SafeHTTPError

_NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
_SEASON_DIR = "/data/tv/Show/Season 03"


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


@pytest.fixture
def plex():
    client = MagicMock()
    client.get_movie_items.return_value = [
        {
            "plex_rating_key": "100",
            "title": "Film",
            "added_at": _NOW - timedelta(days=60),
            "file_path": "/data/movies/Film (2020)/Film.mkv",
            "file_size_bytes": 1_000,
        }
    ]
    client.get_show_seasons.return_value = [
        {
            "plex_rating_key": "500",
            "title": "Show",
            "show_title": "Show",
            "season_number": 3,
            # Plex's own date for the season: its first episode, 45 days ago.
            "added_at": _NOW - timedelta(days=45),
            "file_path": _SEASON_DIR,
            "file_size_bytes": 1_000,
            "episode_count": 6,
            "show_rating_key": "501",
        }
    ]
    client.get_watch_history.return_value = []
    client.get_season_watch_history.return_value = []
    return client


def _radarr(*, down: bool = False):
    client = MagicMock()
    if down:
        client.get_movies.side_effect = requests.ConnectionError("radarr down")
    else:
        client.get_movies.return_value = [
            {
                "id": 1,
                "movieFile": {
                    "path": "/movies/Film (2020)/Film.mkv",
                    "dateAdded": (_NOW - timedelta(days=60)).isoformat(),
                },
            }
        ]
    return client


def _sonarr(*, newest_days_ago: int = 6, failure: Exception | None = None):
    client = MagicMock()
    client.get_series.return_value = [{"id": 9, "path": "/tv/Show"}]
    if failure is not None:
        client.get_episode_files.side_effect = failure
    else:
        client.get_episode_files.return_value = [
            {
                "path": f"/tv/Show/Season 03/e{n}.mkv",
                "dateAdded": (_NOW - timedelta(days=days)).isoformat(),
            }
            for n, days in ((1, 45), (6, newest_days_ago))
        ]
    return client


def _scan(conn, plex, *, radarr, sonarr, dry_run=False):
    engine = ScanEngine(
        conn=conn,
        plex_client=plex,
        library_ids=["1", "2"],
        library_types={"1": "movie", "2": "show"},
        secret_key="test-key",
        min_age_days=30,
        inactivity_days=30,
        radarr_client=radarr,
        sonarr_client=sonarr,
        dry_run=dry_run,
    )
    engine.run_scan()
    rows = conn.execute("SELECT media_item_id FROM scheduled_actions").fetchall()
    return {row["media_item_id"] for row in rows}


def test_season_with_a_new_episode_is_not_scheduled_while_sonarr_answers(conn, plex, freezer):
    freezer.move_to(_NOW)
    assert _scan(conn, plex, radarr=_radarr(), sonarr=_sonarr()) == {"100"}


def test_old_season_is_scheduled_while_sonarr_answers(conn, plex, freezer):
    freezer.move_to(_NOW)
    scheduled = _scan(conn, plex, radarr=_radarr(), sonarr=_sonarr(newest_days_ago=40))
    assert scheduled == {"100", "500"}


@pytest.mark.parametrize(
    "failure",
    [
        SafeHTTPError(status_code=500, body_snippet="boom", url="http://sonarr"),
        requests.ConnectionError("sonarr restarting"),
    ],
    ids=["one-series-fails", "sonarr-down"],
)
def test_season_is_not_scheduled_when_sonarr_did_not_give_its_files(conn, plex, freezer, failure):
    freezer.move_to(_NOW)
    assert _scan(conn, plex, radarr=_radarr(), sonarr=_sonarr(failure=failure)) == {"100"}


def test_film_is_not_scheduled_when_radarr_did_not_answer(conn, plex, freezer):
    freezer.move_to(_NOW)
    scheduled = _scan(conn, plex, radarr=_radarr(down=True), sonarr=_sonarr(newest_days_ago=40))
    assert scheduled == {"500"}


def _audit_details(conn, media_id):
    rows = conn.execute(
        "SELECT action, detail FROM audit_log WHERE media_item_id = ?", (media_id,)
    ).fetchall()
    return [(row["action"], row["detail"]) for row in rows]


def test_scheduled_season_given_a_new_episode_is_taken_off_the_schedule(conn, plex, freezer):
    freezer.move_to(_NOW)
    assert "500" in _scan(conn, plex, radarr=_radarr(), sonarr=_sonarr(newest_days_ago=40))
    freezer.move_to(_NOW + timedelta(days=1))
    assert _scan(conn, plex, radarr=_radarr(), sonarr=_sonarr(newest_days_ago=3)) == {"100"}
    assert any(action == "delete_refused" for action, _ in _audit_details(conn, "500"))


@pytest.mark.parametrize(
    ("radarr_down", "sonarr_failure", "unscheduled"),
    [
        (False, requests.ConnectionError("sonarr down"), "500"),
        (True, None, "100"),
    ],
    ids=["sonarr-down", "radarr-down"],
)
def test_scheduled_item_whose_date_is_now_unknown_is_taken_off_the_schedule(
    conn, plex, freezer, radarr_down, sonarr_failure, unscheduled
):
    freezer.move_to(_NOW)
    first = _scan(conn, plex, radarr=_radarr(), sonarr=_sonarr(newest_days_ago=40))
    assert first == {"100", "500"}
    freezer.move_to(_NOW + timedelta(days=1))
    second = _scan(
        conn,
        plex,
        radarr=_radarr(down=radarr_down),
        sonarr=_sonarr(newest_days_ago=40, failure=sonarr_failure),
    )
    assert second == first - {unscheduled}


def test_scheduled_old_season_that_did_not_change_stays_scheduled(conn, plex, freezer):
    freezer.move_to(_NOW)
    _scan(conn, plex, radarr=_radarr(), sonarr=_sonarr(newest_days_ago=40))
    before = conn.execute("SELECT id, execute_at FROM scheduled_actions").fetchall()
    freezer.move_to(_NOW + timedelta(days=1))
    _scan(conn, plex, radarr=_radarr(), sonarr=_sonarr(newest_days_ago=40))
    after = conn.execute("SELECT id, execute_at FROM scheduled_actions").fetchall()
    assert [tuple(r) for r in after] == [tuple(r) for r in before]


def test_dry_run_leaves_a_scheduled_season_on_the_schedule(conn, plex, freezer):
    freezer.move_to(_NOW)
    _scan(conn, plex, radarr=_radarr(), sonarr=_sonarr(newest_days_ago=40))
    freezer.move_to(_NOW + timedelta(days=1))
    fresh = _sonarr(newest_days_ago=3)
    assert "500" in _scan(conn, plex, radarr=_radarr(), sonarr=fresh, dry_run=True)
