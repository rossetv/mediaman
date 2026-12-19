"""When each person last used mediaman: written by what they do here, at most every few
minutes, and read to decide who the AI makes anything for."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from starlette.requests import Request

from mediaman.domain.auth.middleware import resolve_cached_session
from mediaman.domain.auth.session_store import create_session, validate_session
from mediaman.domain.library.activity import last_active as la
from mediaman.domain.library.scanner import scheduler
from mediaman.platform.db import init_db
from mediaman.web.repository.watch_progress import save_progress

NOW = datetime(2026, 5, 20, 12, 0, tzinfo=UTC)


@pytest.fixture
def conn(db_path, freezer):
    freezer.move_to(NOW)
    conn = init_db(str(db_path))
    # A stand-in hash: a real one takes a third of a second.
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at, role)"
        " VALUES ('amy', 'x', ?, 'viewer')",
        ((NOW - timedelta(days=100)).isoformat(),),
    )
    conn.commit()
    yield conn
    conn.close()


@pytest.fixture
def brought_forward(monkeypatch):
    calls: list[None] = []
    monkeypatch.setattr(scheduler, "make_picks_soon", lambda: calls.append(None))
    return calls


def test_signing_in_makes_a_person_active(conn):
    assert la.active_people(conn, NOW) == []
    create_session(conn, "amy")
    assert la.active_people(conn, NOW) == ["amy"]


def test_a_session_used_again_after_a_while_makes_its_person_active_again(conn, freezer):
    token = create_session(conn, "amy")
    later = NOW + timedelta(hours=2)
    freezer.move_to(later)
    # A page asking by itself is no sign of anyone there.
    assert validate_session(conn, token, extend=False) == "amy"
    assert la.last_active(conn, "amy") == NOW.isoformat()
    assert validate_session(conn, token) == "amy"
    assert la.last_active(conn, "amy") == later.isoformat()


def test_playing_here_makes_a_person_active(conn):
    save_progress(
        conn,
        username="amy",
        rating_key="k1",
        media_item_id=None,
        show_rating_key=None,
        position_s=60,
        duration_s=3600,
        played_s=60,
        now=NOW,
    )
    assert la.active_people(conn, NOW) == ["amy"]


def test_a_burst_of_use_is_written_once_every_few_minutes(conn):
    la.mark_active(conn, "amy", NOW)
    la.mark_active(conn, "amy", NOW + timedelta(minutes=4))
    assert la.last_active(conn, "amy") == NOW.isoformat()
    later = NOW + timedelta(minutes=6)
    la.mark_active(conn, "amy", later)
    assert la.last_active(conn, "amy") == later.isoformat()


def test_a_person_is_idle_once_14_days_pass_without_use(conn):
    la.mark_active(conn, "amy", NOW - timedelta(days=14, minutes=1))
    assert la.active_people(conn, NOW) == []
    assert la.active_people(conn, NOW - timedelta(days=1)) == ["amy"]


def test_coming_back_after_being_idle_has_picks_made_soon(conn, brought_forward):
    la.mark_active(conn, "amy", NOW - timedelta(days=20))
    brought_forward.clear()
    la.mark_active(conn, "amy", NOW)
    assert len(brought_forward) == 1
    # Still active: nothing more is brought forward.
    la.mark_active(conn, "amy", NOW + timedelta(days=1))
    assert len(brought_forward) == 1


def test_a_database_from_before_takes_each_persons_last_use_from_what_shows_it(db_path, conn):
    conn.execute(
        "INSERT INTO admin_sessions (token, username, created_at, expires_at, last_used_at)"
        " VALUES ('t', 'amy', ?, ?, ?)",
        ((NOW - timedelta(days=9)).isoformat(), NOW.isoformat(), "2026-05-17T12:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO watch_progress (username, rating_key, updated_at)"
        " VALUES ('amy', 'k', '2026-05-18T12:00:00+00:00')"
    )
    conn.commit()
    conn.close()
    again = init_db(str(db_path))
    try:
        assert la.last_active(again, "amy") == "2026-05-18T12:00:00+00:00"
    finally:
        again.close()


def _request(method: str, path: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "headers": [(b"user-agent", b"test")],
            "client": ("127.0.0.1", 1),
            "query_string": b"",
        }
    )


@pytest.mark.parametrize(
    ("method", "path", "counts"),
    [
        ("GET", "/api/tvs", False),
        ("GET", "/api/tvs/3", False),
        ("GET", "/api/downloads", False),
        ("GET", "/api/watch/another-copy/401", False),
        ("GET", "/api/activity", False),
        ("GET", "/api/activity/history", False),
        ("POST", "/api/tvs/3/commands", True),
        ("GET", "/watch", True),
    ],
)
def test_what_an_open_page_polls_by_itself_keeps_the_session_but_is_no_use_of_mediaman(
    conn, freezer, method, path, counts
):
    token = create_session(conn, "amy", user_agent="test", client_ip="127.0.0.1")
    later = NOW + timedelta(hours=1)
    freezer.move_to(later)
    assert resolve_cached_session(_request(method, path), conn, token) == "amy"
    used = conn.execute("SELECT last_used_at FROM admin_sessions").fetchone()[0]
    assert used == later.isoformat()
    assert la.last_active(conn, "amy") == (later if counts else NOW).isoformat()


def test_the_download_strip_neither_keeps_the_session_nor_counts(conn, freezer):
    token = create_session(conn, "amy", user_agent="test", client_ip="127.0.0.1")
    freezer.move_to(NOW + timedelta(hours=1))
    assert resolve_cached_session(_request("GET", "/api/downloads/strip"), conn, token) == "amy"
    used = conn.execute("SELECT last_used_at FROM admin_sessions").fetchone()[0]
    assert (used, la.last_active(conn, "amy")) == (NOW.isoformat(), NOW.isoformat())


def test_a_request_of_someone_back_counts_though_a_poll_just_kept_the_session(conn, freezer):
    token = create_session(conn, "amy", user_agent="test", client_ip="127.0.0.1")
    freezer.move_to(NOW + timedelta(hours=1))
    assert resolve_cached_session(_request("GET", "/api/tvs"), conn, token) == "amy"
    back = NOW + timedelta(hours=1, seconds=20)
    freezer.move_to(back)
    assert resolve_cached_session(_request("GET", "/watch"), conn, token) == "amy"
    assert la.last_active(conn, "amy") == back.isoformat()
