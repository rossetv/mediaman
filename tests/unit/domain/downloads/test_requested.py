"""Whose downloads are whose: a request is a person's while its title is on its way."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.downloads import requested
from mediaman.domain.downloads.strip import StripItem
from mediaman.platform.db import init_db

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path):
    conn = init_db(str(tmp_path / "db.sqlite"))
    for name in ("amy", "bob"):
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at) VALUES (?, 'h', '2026')",
            (name,),
        )
    conn.commit()
    yield conn
    conn.close()


def _film(tmdb_id: int, state: str = "downloading", finished: datetime | None = None) -> StripItem:
    return StripItem(
        key=f"radarr::{tmdb_id}",
        title="A film",
        kind="movie",
        state=state,  # type: ignore[arg-type]
        tmdb_id=tmdb_id,
        finished_at=finished.timestamp() if finished else None,
    )


def test_a_download_is_only_the_person_s_who_asked_for_it(conn):
    requested.record(conn, "amy", "movie", 7, NOON)
    items = [_film(7), _film(8)]
    assert set(requested.mine(conn, "amy", items)) == {"radarr::7"}
    assert set(requested.mine(conn, "bob", items)) == set()


def test_a_show_asked_for_is_not_a_film_of_the_same_id(conn):
    requested.record(conn, "amy", "tv", 7, NOON)
    show = StripItem(key="sonarr::7", title="A show", kind="show", state="searching", tmdb_id=7)
    assert set(requested.mine(conn, "amy", [_film(7), show])) == {"sonarr::7"}


def test_a_title_not_listed_yet_just_after_the_ask_stays_theirs(conn):
    requested.record(conn, "amy", "movie", 7, NOON)
    requested.settle(conn, [], NOON + timedelta(minutes=5))
    assert set(requested.mine(conn, "amy", [_film(7)])) == {"radarr::7"}


def test_once_it_finished_what_downloads_of_it_again_is_nobody_s(conn):
    requested.record(conn, "amy", "movie", 7, NOON)
    done = NOON + timedelta(minutes=40)
    ready = _film(7, "ready", finished=done)
    requested.settle(conn, [ready], done + timedelta(seconds=4))
    # the copy they asked for is still theirs to be told is ready
    assert set(requested.mine(conn, "amy", [ready])) == {"radarr::7"}
    # an upgrade Radarr makes by itself the next day is not
    upgrade = _film(7, "downloading")
    assert set(requested.mine(conn, "amy", [upgrade])) == set()
    later = _film(7, "ready", finished=done + timedelta(hours=3))
    assert set(requested.mine(conn, "amy", [later])) == set()


def test_a_title_still_looked_for_keeps_its_request_open(conn):
    requested.record(conn, "amy", "movie", 7, NOON)
    requested.settle(conn, [_film(7, "searching")], NOON + timedelta(days=3))
    assert set(requested.mine(conn, "amy", [_film(7, "downloading")])) == {"radarr::7"}


def test_asking_again_after_it_finished_makes_the_next_copy_theirs(conn):
    requested.record(conn, "amy", "movie", 7, NOON)
    requested.settle(conn, [], NOON + timedelta(hours=1))
    requested.record(conn, "amy", "movie", 7, NOON + timedelta(hours=2))
    assert set(requested.mine(conn, "amy", [_film(7)])) == {"radarr::7"}


def test_a_copy_finished_before_they_asked_is_not_theirs(conn):
    requested.record(conn, "amy", "movie", 7, NOON)
    old = _film(7, "ready", finished=NOON - timedelta(hours=1))
    assert set(requested.mine(conn, "amy", [old])) == set()


def test_requests_done_more_than_a_day_ago_are_forgotten(conn):
    requested.record(conn, "amy", "movie", 7, NOON)
    requested.settle(conn, [], NOON + timedelta(hours=1))
    requested.settle(conn, [], NOON + timedelta(days=2))
    assert conn.execute("SELECT COUNT(*) FROM user_download_requests").fetchone()[0] == 0


def test_a_note_that_cannot_be_written_does_not_fail_the_ask(conn):
    conn.execute("DROP TABLE user_download_requests")
    requested.record(conn, "amy", "movie", 7, NOON)


def test_a_person_s_requests_go_with_them(conn):
    requested.record(conn, "amy", "movie", 7, NOON)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("DELETE FROM admin_users WHERE username = 'amy'")
    assert conn.execute("SELECT COUNT(*) FROM user_download_requests").fetchone()[0] == 0


def test_a_download_says_when_they_asked_for_it(conn):
    requested.record(conn, "amy", "movie", 7, NOON)
    done = NOON + timedelta(minutes=40)
    assert requested.mine(conn, "amy", [_film(7)]) == {"radarr::7": NOON}
    assert requested.mine(conn, "amy", [_film(7, "ready", finished=done)]) == {"radarr::7": NOON}


def test_a_title_waiting_to_come_out_keeps_its_request_open(conn):
    requested.record(conn, "amy", "movie", 7, NOON)
    requested.record(conn, "amy", "tv", 8, NOON)
    upcoming = [{"media_type": "movie", "tmdb_id": 7}, {"media_type": "series", "tmdb_id": 8}]
    requested.settle(conn, [], NOON + timedelta(days=3), upcoming)
    show = StripItem(key="sonarr::8", title="A show", kind="show", state="queued", tmdb_id=8)
    assert set(requested.mine(conn, "amy", [_film(7), show])) == {"radarr::7", "sonarr::8"}


def test_an_email_is_the_person_s_whose_it_is_alone(conn):
    conn.execute("UPDATE admin_users SET email = 'Amy@Example.com' WHERE username = 'amy'")
    assert requested.owner_of(conn, "amy@example.com") == "amy"
    assert requested.owner_of(conn, "nobody@example.com") is None
    assert requested.owner_of(conn, None) is None
    conn.execute("UPDATE admin_users SET email = 'amy@example.com' WHERE username = 'bob'")
    assert requested.owner_of(conn, "amy@example.com") is None
