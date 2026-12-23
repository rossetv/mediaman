"""Make room, from the row of a download that has none: what an admin is shown, the press, the
evictor's pass and what the row says of it, over real files."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import space, strip, titles
from mediaman.domain.downloads.queue import _reset_previous_queue
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.eviction import press, run
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.media_actions import deletion
from mediaman.platform.db import get_db
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import downloads_act, downloads_room
from tests.unit.domain.eviction.test_press import (  # noqa: F401 - fixtures
    gone,
    held,
    home,
    settings,
    told,
)
from tests.unit.domain.eviction.test_room_for_downloads import (  # noqa: F401 - fixtures
    UNIT,
    World,
    keep_forever,
    search,
    world,
)

KEY = "movie-1000"


class _Shared(World):
    """The world as each thread of the site reads it, by a connection of its own."""

    conn = property(lambda self: get_db(), lambda self, conn: None)


@pytest.fixture
def site(app_factory, home, monkeypatch):  # noqa: F811
    """The disks behind the site: a film of 8 there is no room for, and titles of 4 each."""

    def clear():
        _reset_previous_queue()
        strip.shared.clear()
        titles.forget_built()
        titles.reset()
        for limiter in (downloads_act._ITEM_ACTION_LIMITER, deletion._DELETES_WITHOUT_PASSWORD):
            limiter.reset()

    clear()
    home.conn.executemany(
        "INSERT INTO admin_users (username, password_hash, role, email, created_at)"
        " VALUES (?, 'x', ?, ?, '2026-01-01')",
        [("alex", "admin", "alex@example.com"), ("sam", "viewer", "sam@example.com")],
    )
    home.conn.commit()
    monkeypatch.setattr(space, "library_disks", lambda conn: run.library_disks(conn))
    monkeypatch.setattr(downloads_room, "plex_sessions", lambda conn, secret: [])
    monkeypatch.setattr(downloads_room, "_plex_libraries", lambda conn, secret: lambda: home.plex)
    # The world's clock, wherever a page or a press asks the time.
    monkeypatch.setattr(downloads_room, "now_utc", lambda: home.now)
    monkeypatch.setattr(press, "now_utc", lambda: home.now)
    monkeypatch.setattr(space, "now_utc", lambda: home.now)
    for _ in range(6):
        home.title(4)
    home.set_free(1)
    held(home)
    app = app_factory(downloads_room.router, conn=home.conn)

    def signed_in(name: str) -> TestClient:
        made = TestClient(app)
        made.cookies.set(HOST_SESSION_COOKIE, create_session(home.conn, name))
        return made

    home.signed_in = signed_in
    home.__class__ = _Shared
    yield home
    clear()


@pytest.fixture
def admin(site):
    return site.signed_in("alex")


def _room(client: TestClient, key: str = KEY):
    return client.get(f"/api/downloads/{key}/room")


def _press(client: TestClient, plan: str, key: str = KEY):
    return client.post(f"/api/downloads/{key}/room", json={"plan": plan})


def _row(site) -> dict[str, object]:
    """The row as an admin's page is told it now."""
    titles.forget_built()
    (found,) = titles.answer(site.conn, "0" * 64, "alex", admin=True)["items"]
    return found


def test_an_admin_sees_what_would_go_has_it_removed_and_the_row_tells_how_it_stands(site, admin):
    row = _row(site)
    assert (row["state"], row["stuck"], "room" in row["can"]) == ("needs_attention", "room", True)

    shown = _room(admin).json()
    assert [(t["id"], t["title"], t["bytes"], t["copy"]) for t in shown["titles"]] == [
        ("old1", "Old 1", 4 * UNIT, "not_asked"),
        ("old2", "Old 2", 4 * UNIT, "not_asked"),
    ]
    assert (shown["need"], shown["frees"]) == (8 * UNIT, 8 * UNIT)
    assert gone(site) == set()

    reply = _press(admin, shown["plan"])
    assert reply.status_code == 200, reply.text
    (row,) = reply.json()["items"]
    assert (row["state"], row["group"], row["can"]) == ("waiting_for_space", "way", ["stop"])
    assert (row["room"]["togo"], row["room"]["share"]) == (8 * UNIT, 0)
    assert (row["room"]["titles"], row["room"]["waits"]) == (["Old 1", "Old 2"], "")
    assert gone(site) == set(), "the press itself removes nothing"

    site.run_pass()
    assert gone(site) == {"old1", "old2"}
    row = _row(site)
    assert (row["state"], row["room"]["togo"], row["room"]["share"]) == (
        "waiting_for_space",
        None,
        100,
    )

    # The room went to something else before the download noticed it.
    site.set_free(1)
    site.now += timedelta(minutes=6)
    assert _row(site)["state"] == "needs_attention"


def test_a_press_sent_twice_removes_what_was_shown_once(site, admin):
    plan = _room(admin).json()["plan"]
    assert _press(admin, plan).status_code == 200
    assert _press(admin, plan).status_code == 200
    assert deletion._DELETES_WITHOUT_PASSWORD.remaining(_session(site)) == 1, "two of three"
    site.run_pass()
    assert _press(admin, plan).status_code == 409
    site.run_pass()
    assert gone(site) == {"old1", "old2"}
    asked = site.conn.execute("SELECT actor FROM audit_log WHERE action = 'room_asked'")
    assert [tuple(row) for row in asked.fetchall()] == [("alex",)]


def _session(site) -> str:
    """What the day's deletes without a password are counted by."""
    ((found,),) = site.conn.execute(
        "SELECT token_hash FROM admin_sessions ORDER BY rowid DESC LIMIT 1"
    ).fetchall()
    return found


def test_a_plan_that_no_longer_holds_removes_nothing_and_shows_the_new_one(site, admin):
    plan = _room(admin).json()["plan"]
    keep_forever(site.conn, "old1")
    reply = _press(admin, plan)
    assert (reply.status_code, reply.json()["error"]) == (409, "changed")
    assert [t["id"] for t in reply.json()["room"]["titles"]] == ["old2", "old3"]
    site.run_pass()
    assert gone(site) == set()

    assert _press(admin, reply.json()["room"]["plan"]).status_code == 200
    site.run_pass()
    assert gone(site) == {"old2", "old3"}


def test_a_title_kept_after_the_press_is_told_on_the_row_with_what_is_missing(site, admin):
    _press(admin, _room(admin).json()["plan"])
    keep_forever(site.conn, "old2")
    site.run_pass()
    row = _row(site)
    assert (row["state"], row["stuck"], "room" in row["can"]) == ("needs_attention", "room", True)
    said = row["room"]
    assert (said["said"], said["gone"], said["need"]) == ("stayed", [], 8 * UNIT)
    assert said["rest"] is True
    assert said["kept_back"] == [{"title": "Old 2", "why": "was kept meanwhile"}]


def test_the_row_says_that_it_waits_for_plex_and_then_that_nothing_went(site, admin, monkeypatch):
    _press(admin, _room(admin).json()["plan"])
    silent = PlayingNow(frozenset(), frozenset(), False)
    monkeypatch.setattr(run, "playing_now", lambda conn, read: silent)
    site.run_pass()
    row = _row(site)
    assert (row["state"], row["room"]["waits"]) == ("waiting_for_space", "plex")
    site.now += timedelta(minutes=10)
    site.run_pass()
    row = _row(site)
    assert (row["state"], row["room"]["said"], row["room"]["gone"]) == (
        "needs_attention",
        "plex",
        [],
    )


def test_what_is_not_enough_is_told_with_what_could_be_removed(site, admin):
    for n in range(1, 6):
        keep_forever(site.conn, f"old{n}")
    reply = _room(admin)
    assert (reply.status_code, reply.json()["error"]) == (409, "not_enough")
    assert reply.json()["message"].endswith("there can be removed.")


def test_more_titles_than_the_days_deletes_ask_for_the_password(site, admin, monkeypatch):
    plan = _room(admin).json()["plan"]
    for _ in range(2):
        deletion._DELETES_WITHOUT_PASSWORD.reserve(_session(site))
    reply = _press(admin, plan)
    assert (reply.status_code, reply.json()["error"]) == (403, "reauth_required")
    assert reply.json()["reauth_required"] is True
    site.run_pass()
    assert gone(site) == set()

    monkeypatch.setattr(downloads_room, "has_recent_reauth", lambda *a: True)
    assert _press(admin, plan).status_code == 200
    site.run_pass()
    assert gone(site) == {"old1", "old2"}


def test_a_viewer_neither_sees_nor_makes_room(site, admin):
    plan = _room(admin).json()["plan"]
    viewer = site.signed_in("sam")
    assert _room(viewer).status_code == 403
    assert _press(viewer, plan).status_code == 403
    assert TestClient(viewer.app).get(f"/api/downloads/{KEY}/room").status_code == 401
    site.run_pass()
    assert gone(site) == set()


def test_each_refusal_says_why_and_removes_nothing(site, admin, monkeypatch):
    def error(reply) -> tuple[int, str]:
        assert reply.json()["message"]
        return reply.status_code, reply.json()["error"]

    assert error(_room(admin, "movie-9")) == (404, "gone")
    with monkeypatch.context() as patch:
        patch.setattr(
            run, "playing_now", lambda conn, read: PlayingNow(frozenset(), frozenset(), False)
        )
        assert error(_room(admin)) == (503, "plex_unread")
    with monkeypatch.context() as patch:
        patch.setenv("MEDIAMAN_ENGINE", "off")
        assert error(_room(admin)) == (503, "unavailable")
    site.conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, detail, updated_at)"
        " VALUES (?, 'stopped', 'no_rise', '2026-06-01T12:00:00+00:00')",
        (str(site.library),),
    )
    site.conn.commit()
    assert error(_room(admin)) == (409, "disk_stopped")
    site.conn.execute("DELETE FROM eviction_notices")
    site.conn.commit()
    _press(admin, _room(admin).json()["plan"])
    # Another film short of room on the same disk waits its turn.
    held(site, "Birch", 4)
    ((number,),) = site.conn.execute(
        "SELECT tmdb_id FROM engine_movies WHERE title = 'Birch'"
    ).fetchall()
    assert error(_room(admin, f"movie-{number}")) == (409, "busy")
    assert error(_room(admin)) == (409, "not_stuck")


def test_no_room_is_offered_for_a_download_that_may_be_another_titles(site, admin):
    site.conn.execute("UPDATE engine_grabs SET unsure = 1")
    site.conn.commit()
    row = _row(site)
    assert row["stuck"] == "room" and "room" not in row["can"]
    assert _room(admin).status_code == 409


def test_nothing_is_offered_until_the_library_is_moved_in(site, monkeypatch):
    monkeypatch.setattr(titles, "library_still_in_arr", lambda conn: True)
    assert "room" not in _row(site)["can"]


def test_a_film_found_that_has_no_room_is_offered_it_too(site, admin, search):  # noqa: F811
    site.set_free(1)
    assert search(6) == "no_space"
    shown = _room(admin, "movie-77").json()
    # Beside the 8 of the one that is held, which goes first.
    assert [t["id"] for t in shown["titles"]] == ["old1", "old2", "old3", "old4"]


def test_activity_says_room_is_made_while_it_is_and_no_longer(site, admin):
    from mediaman.domain.engine import current

    def lines() -> list[str]:
        return [
            line.line for line in space.Space(site.conn, current.engine(), stored=True).disk_lines()
        ]

    assert lines() == []
    _press(admin, _room(admin).json()["plan"])
    assert lines() == ["Making room for Amber"]
    site.run_pass()
    assert lines() == []
    # Until the download has noticed its room, nobody need see to it.
    waits = space.Space(site.conn, current.engine()).waits
    assert waits(TitleKey("movie", 1000), "Amber", "Amber")
    site.now += timedelta(minutes=6)
    waits = space.Space(site.conn, current.engine()).waits
    assert not waits(TitleKey("movie", 1000), "Amber", "Amber")
