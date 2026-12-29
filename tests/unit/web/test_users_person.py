"""One person's page: what it shows, their weekly email and signing them out, admins only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import set_user_email, verify_password
from mediaman.domain.auth.reauth import grant_recent_reauth, has_recent_reauth
from mediaman.domain.auth.session_store import create_session, list_sessions_for, validate_session
from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.mail.choices import user_choices
from mediaman.domain.tv import players
from mediaman.domain.tv.players import Choice, Play, Players
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import tv as tv_routes
from mediaman.web.routes.users import router as users_router
from mediaman.web.routes.users.rate_limits import _SESSIONS_REVOKE_LIMITER
from tests.helpers.factories import insert_admin_user, insert_download_notification
from tests.helpers.fake_engine import FakeEngine
from tests.unit.web.test_account_connections import _connect

_KEY = "hash-of-the-tvs-token"


@pytest.fixture
def board(monkeypatch) -> Players:
    board = Players(clock=lambda: 1000.0)
    monkeypatch.setattr(players, "_players", board)
    return board


@pytest.fixture
def amy(app_factory, authed_client, conn, board) -> TestClient:
    """An admin with a fresh confirmation, and bob, a viewer."""
    app = app_factory(users_router, tv_routes.router, conn=conn)
    client = authed_client(app, conn, username="amy", with_reauth=True)
    insert_admin_user(conn, username="bob", role="viewer")
    return client


def _id(conn, name: str) -> int:
    return conn.execute("SELECT id FROM admin_users WHERE username = ?", (name,)).fetchone()[0]


def _played(conn, user: str, key: str, title: str, days_ago: int, *, show: str = "") -> None:
    conn.execute(
        "INSERT OR IGNORE INTO plex_links (username, plex_account_id, server_account_id,"
        " plex_name, server_id, linked_at) VALUES (?, ?, ?, ?, 's', '2026-01-01')",
        (user, f"p{user}", f"s{user}", user),
    )
    conn.execute(
        "INSERT INTO plex_plays (username, history_key, media_type, title, show_title,"
        " show_rating_key, season_number, episode_number, rating_key, viewed_at)"
        " VALUES (?, ?, ?, ?, ?, ?, 1, 1, ?, ?)",
        (
            user,
            f"{user}-{key}",
            "episode" if show else "movie",
            title,
            title if show else None,
            show or None,
            key,
            (datetime.now(UTC) - timedelta(days=days_ago)).isoformat(),
        ),
    )
    conn.commit()


def _pair(conn, user: str, name: str, token_hash: str = _KEY) -> None:
    conn.execute(
        "INSERT INTO tvs (owner_id, kind, name, token_hash, created_at)"
        " VALUES (?, 'page', ?, ?, '2026')",
        (_id(conn, user), name, token_hash),
    )
    conn.commit()


def _page(client: TestClient, conn, name: str) -> dict:
    answer = client.get(f"/api/users/{_id(conn, name)}/page")
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_the_page_tells_who_they_are_and_how_they_are_signed_in(amy, conn):
    set_user_email(conn, "bob", "bob@example.com")
    create_session(conn, "bob")
    create_session(conn, "bob")
    _pair(conn, "bob", "Den")
    _connect(conn, "bob", "Claude on the web")

    page = _page(amy, conn, "bob")

    assert (page["username"], page["role"], page["email"]) == ("bob", "viewer", "bob@example.com")
    assert page["created_at"] and page["avatar_url"]
    assert (page["devices"], page["tvs"], page["claudes"]) == (2, ["Den"], 1)


def test_watched_lately_is_the_persons_five_newest_titles_a_show_once(amy, conn):
    _played(conn, "bob", "1", "Monsoon Hotel", 1, show="s1")
    for n, title in enumerate(("Opal", "Longshot", "Black Kite", "Night Ferry", "Copper Moon"), 2):
        _played(conn, "bob", str(n * 10), title, n)
    _played(conn, "bob", "2", "Monsoon Hotel", 9, show="s1")
    _played(conn, "amy", "99", "Hollow Coast", 0)

    watched = _page(amy, conn, "bob")["watched"]

    assert [w["title"] for w in watched] == [
        "Monsoon Hotel",
        "Opal",
        "Longshot",
        "Black Kite",
        "Night Ferry",
    ]
    assert watched[0]["poster_url"] == "/api/poster/s1"
    assert watched[0]["at"] > watched[1]["at"]


def test_watched_lately_looks_past_a_long_run_of_one_show(amy, conn):
    for n in range(101):
        _played(conn, "bob", str(n), "Monsoon Hotel", 1, show="s1")
    _played(conn, "bob", "200", "Opal", 2)

    watched = _page(amy, conn, "bob")["watched"]

    assert [w["title"] for w in watched] == ["Monsoon Hotel", "Opal"]


def test_asked_for_holds_only_that_persons_own_requests(amy, conn, monkeypatch):
    engine = FakeEngine(now=datetime.now(UTC))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    for number, (who, title) in enumerate((("bob", "Paper Harbour"), ("amy", "Paper Orbit")), 1):
        engine.know_movie(number, title, year=2024)
        engine.add_title(TitleKey("movie", number))
        insert_download_notification(conn, title=title, tmdb_id=number, username=who)
    conn.commit()

    asked = _page(amy, conn, "bob")["asked"]

    assert [(row["title"], row["state"]) for row in asked] == [("Paper Harbour", "searching")]


def test_the_weekly_email_is_null_without_an_address(amy, conn):
    assert _page(amy, conn, "bob")["weekly"] is None


def test_the_weekly_switch_is_the_persons_own_setting(amy, conn):
    set_user_email(conn, "bob", "bob@example.com")
    amy.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "amy"))  # no confirmation

    answer = amy.put(f"/api/users/{_id(conn, 'bob')}/weekly", json={"on": False})

    assert answer.status_code == 200, answer.text
    assert _page(amy, conn, "bob")["weekly"] is False
    bob = TestClient(amy.app, cookies={HOST_SESSION_COOKIE: create_session(conn, "bob")})
    assert bob.get("/api/users/me/notifications").json()["weekly"] is False
    assert amy.put("/api/users/999/weekly", json={"on": True}).status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "page", None),
        ("PUT", "weekly", {"on": False}),
        ("POST", "sign-out", None),
    ],
)
def test_a_viewer_is_refused(amy, conn, method, path, body):
    token = create_session(conn, "bob")
    grant_recent_reauth(conn, token, "bob")  # so that only the role refuses them
    viewer = TestClient(amy.app, cookies={HOST_SESSION_COOKIE: token})

    answer = viewer.request(method, f"/api/users/{_id(conn, 'amy')}/{path}", json=body)

    assert answer.status_code == 403
    assert len(list_sessions_for(conn, "amy")) == 1
    assert user_choices(conn, "amy")["weekly"]


def test_signing_out_ends_their_devices_tvs_and_claude_and_keeps_the_password(amy, board, conn):
    theirs = [create_session(conn, "bob"), create_session(conn, "bob")]
    _pair(conn, "bob", "Den")
    _connect(conn, "bob", "Claude on the web")
    bob_id = _id(conn, "bob")
    board.poll(_KEY, ack=0, active=True, report=None)
    board.begin(_KEY, Play("bob", bob_id, "101", {"title": "Film"}, Choice(), 0, 0, 0), over=None)

    answer = amy.post(f"/api/users/{bob_id}/sign-out")

    assert answer.status_code == 200, answer.text
    assert answer.json()["revoked"] == 2
    assert [validate_session(conn, token) for token in theirs] == [None, None]
    page = _page(amy, conn, "bob")
    assert (page["devices"], page["tvs"], page["claudes"]) == (0, [], 0)
    assert board.view(_KEY)["play"] is None
    assert verify_password(conn, "bob", "password1234")
    amys = amy.cookies.get(HOST_SESSION_COOKIE)
    assert validate_session(conn, amys) == "amy"
    assert has_recent_reauth(conn, amys, "amy")
    event = conn.execute(
        "SELECT actor, detail FROM audit_log WHERE action = 'sec:user.signed_out'"
    ).fetchone()
    assert event["actor"] == "amy" and '"target_username":"bob"' in event["detail"]


def test_signing_out_stops_their_film_in_the_admins_name(amy, board, conn):
    bob_id = _id(conn, "bob")
    board.poll(_KEY, ack=0, active=True, report=None)
    board.begin(_KEY, Play("bob", bob_id, "101", {"title": "Film"}, Choice(), 0, 0, 0), over=None)

    assert amy.post(f"/api/users/{bob_id}/sign-out").status_code == 200

    assert board.view(_KEY)["play"] is None
    assert board.view(_KEY)["last"]["stopped_by"] == "amy"


def test_the_tvs_they_leave_are_recorded_as_removed_by_the_admin(amy, conn):
    _pair(conn, "bob", "Den")
    _pair(conn, "amy", "Kitchen", "hash-of-another-tv")
    conn.execute(
        "INSERT INTO tv_people (tv_id, user_id, paired_at)"
        " SELECT id, ?, '2027' FROM tvs WHERE name = 'Kitchen'",
        (_id(conn, "bob"),),
    )
    conn.commit()

    assert amy.post(f"/api/users/{_id(conn, 'bob')}/sign-out").status_code == 200

    events = conn.execute(
        "SELECT action, actor FROM audit_log WHERE action IN ('sec:tv.left', 'sec:tv.unpaired')"
    ).fetchall()
    assert sorted(map(tuple, events)) == [("sec:tv.left", "amy"), ("sec:tv.unpaired", "amy")]


def test_signing_out_asks_to_confirm_its_you(amy, conn):
    theirs = create_session(conn, "bob")
    amy.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "amy"))

    answer = amy.post(f"/api/users/{_id(conn, 'bob')}/sign-out")

    assert (answer.status_code, answer.json()["reauth_required"]) == (403, True)
    assert validate_session(conn, theirs) == "bob"


def test_ones_own_devices_are_left_to_profile(amy, conn):
    answer = amy.post(f"/api/users/{_id(conn, 'amy')}/sign-out")

    assert (answer.status_code, answer.json()["error"]) == (400, "cannot_sign_out_self")
    assert validate_session(conn, amy.cookies.get(HOST_SESSION_COOKIE)) == "amy"


def test_refused_tries_do_not_use_up_the_limit_of_signing_out(amy, conn):
    bob_id = _id(conn, "bob")
    for target in [_id(conn, "amy"), 999] * _SESSIONS_REVOKE_LIMITER.max_attempts:
        assert amy.post(f"/api/users/{target}/sign-out").status_code in (400, 404)

    assert amy.post(f"/api/users/{bob_id}/sign-out").status_code == 200
