"""A scan schedules nothing on a Plex date it fell back to because Radarr/Sonarr did not answer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.crypto import generate_keep_token
from mediaman.db import init_db
from mediaman.scanner.engine import ScanEngine
from mediaman.scanner.phases import upsert
from mediaman.scanner.repository.scheduled_actions import record_removed_files
from mediaman.services.infra import SafeHTTPError
from mediaman.services.scheduled_actions import is_pending, lookup_verified_action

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


_OUTAGES = pytest.mark.parametrize(
    ("radarr_down", "sonarr_failure", "outage_hits"),
    [
        (False, requests.ConnectionError("sonarr down"), "500"),
        (True, None, "100"),
    ],
    ids=["sonarr-down", "radarr-down"],
)


def _schedule_rows(conn):
    rows = conn.execute(
        "SELECT media_item_id, id, execute_at, token_hash, notified, token_used "
        "FROM scheduled_actions ORDER BY id"
    ).fetchall()
    return [tuple(row) for row in rows]


@pytest.fixture
def keep_tokens(monkeypatch):
    """The Keep token of each deletion scheduled, as the email carries it, by media id."""
    tokens: dict[str, str] = {}

    def capture(**kwargs):
        token = generate_keep_token(**kwargs)
        tokens[kwargs["media_item_id"]] = token
        return token

    monkeypatch.setattr(upsert, "generate_keep_token", capture)
    return tokens


def _announce(conn):
    conn.execute("UPDATE scheduled_actions SET notified = 1")
    conn.commit()


def _outage_scan(conn, plex, radarr_down, sonarr_failure):
    return _scan(
        conn,
        plex,
        radarr=_radarr(down=radarr_down),
        sonarr=_sonarr(newest_days_ago=40, failure=sonarr_failure),
    )


@_OUTAGES
def test_scheduled_item_whose_date_is_now_unknown_keeps_its_schedule_and_keep_link(
    conn, plex, freezer, keep_tokens, radarr_down, sonarr_failure, outage_hits
):
    freezer.move_to(_NOW)
    _scan(conn, plex, radarr=_radarr(), sonarr=_sonarr(newest_days_ago=40))
    _announce(conn)
    before = _schedule_rows(conn)
    freezer.move_to(_NOW + timedelta(days=1))
    _outage_scan(conn, plex, radarr_down, sonarr_failure)
    assert _schedule_rows(conn) == before
    assert not any(a == "delete_refused" for a, _ in _audit_details(conn, outage_hits))
    verified = lookup_verified_action(conn, keep_tokens[outage_hits], "test-key")
    assert verified is not None and is_pending(verified)


@_OUTAGES
def test_healthy_scan_after_an_outage_neither_announces_again_nor_restarts_the_grace(
    conn, plex, freezer, radarr_down, sonarr_failure, outage_hits
):
    freezer.move_to(_NOW)
    _scan(conn, plex, radarr=_radarr(), sonarr=_sonarr(newest_days_ago=40))
    _announce(conn)
    before = _schedule_rows(conn)
    freezer.move_to(_NOW + timedelta(days=1))
    _outage_scan(conn, plex, radarr_down, sonarr_failure)
    freezer.move_to(_NOW + timedelta(days=2))
    _scan(conn, plex, radarr=_radarr(), sonarr=_sonarr(newest_days_ago=40))
    assert _schedule_rows(conn) == before


@pytest.fixture
def film_on_disk(tmp_path, monkeypatch, plex, conn):
    """Put film 100 on disk, in a delete root, as both Plex and Radarr list it."""
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('plex_libraries', '[\"1\", \"2\"]', '2026')"
    )
    conn.commit()
    root = tmp_path / "movies"
    folder = root / "Film (2020)"
    folder.mkdir(parents=True)
    (root / "other.mkv").write_bytes(b"x")
    files = [folder / "Film.mkv", folder / "Film.en.srt"]
    for file in files:
        file.write_bytes(b"data")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    film = plex.get_movie_items.return_value[0]
    film["file_path"] = str(files[0])
    film["tracked_files"] = [{"path": str(file), "size": 4} for file in files]
    return files


def _radarr_on_disk(film, *, down=False):
    client = _radarr(down=down)
    if not down:
        client.get_movies.return_value[0]["movieFile"]["path"] = str(film)
    return client


def test_due_film_is_not_deleted_while_radarr_is_down_and_is_once_it_answers(
    conn, plex, freezer, film_on_disk
):
    film = film_on_disk[0]
    freezer.move_to(_NOW)
    assert "100" in _scan(conn, plex, radarr=_radarr_on_disk(film), sonarr=_sonarr())
    freezer.move_to(_NOW + timedelta(days=30))
    assert "100" in _scan(conn, plex, radarr=_radarr_on_disk(film, down=True), sonarr=_sonarr())
    assert film.exists()
    assert any("date could not be read" in d for _, d in _audit_details(conn, "100"))
    freezer.move_to(_NOW + timedelta(days=31))
    _scan(conn, plex, radarr=_radarr_on_disk(film), sonarr=_sonarr())
    assert not film.exists()


def test_due_film_not_evaluated_in_a_scan_is_not_deleted_while_radarr_is_down(
    conn, plex, freezer, film_on_disk
):
    film = film_on_disk[0]
    freezer.move_to(_NOW)
    assert "100" in _scan(conn, plex, radarr=_radarr_on_disk(film), sonarr=_sonarr())
    freezer.move_to(_NOW + timedelta(days=30))
    plex.get_watch_history.side_effect = requests.ConnectionError("plex history down")
    _scan(conn, plex, radarr=_radarr_on_disk(film, down=True), sonarr=_sonarr())
    assert film.exists()


def test_half_failed_deletion_survives_an_outage_and_is_finished_after(
    conn, plex, freezer, film_on_disk
):
    film, subtitle = film_on_disk
    freezer.move_to(_NOW)
    _scan(conn, plex, radarr=_radarr_on_disk(film), sonarr=_sonarr())
    action_id = conn.execute(
        "SELECT id FROM scheduled_actions WHERE media_item_id = '100'"
    ).fetchone()["id"]
    subtitle.unlink()
    record_removed_files(conn, action_id, [str(subtitle)], 4, {str(subtitle): 4}, [str(film)])
    conn.commit()
    freezer.move_to(_NOW + timedelta(days=30))
    _scan(conn, plex, radarr=_radarr_on_disk(film, down=True), sonarr=_sonarr())
    assert film.exists()
    assert conn.execute("SELECT 1 FROM scheduled_actions WHERE id = ?", (action_id,)).fetchone()
    freezer.move_to(_NOW + timedelta(days=31))
    _scan(conn, plex, radarr=_radarr_on_disk(film), sonarr=_sonarr())
    assert not film.exists()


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
