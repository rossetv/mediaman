"""The setup page's answers: its state, and finishing setup in one press."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import config_store
from mediaman.domain.engine.library import store
from mediaman.domain.engine.migrate import service
from mediaman.domain.setup import adopt_run, code, guard
from mediaman.platform.db import init_db
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import setup as setup_routes
from mediaman.web.routes import setup_import
from mediaman.web.routes.auth import _limiter
from mediaman.web.routes.auth import router as auth_router
from tests.helpers.factories import insert_settings
from tests.unit.domain.setup import test_adopt_run as plex_fakes

FIXTURES = json.loads(
    (Path(__file__).parent / "js" / "setup_fixtures.json").read_text(encoding="utf-8")
)
_HOME = ("10.0.0.5", 50000)
_BASE = "http://10.0.0.2:8282"
_HTTPS = "https://10.0.0.2:8282"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(guard, "_opened_at", None)
    monkeypatch.setattr(code, "_code", None)
    monkeypatch.setattr(code, "_wrong", 0)
    monkeypatch.setattr(code, "_spent_at", None)
    setup_import._jobs.clear()
    setup_import._START_LIMITER.reset()
    yield
    setup_import._jobs.clear()


@pytest.fixture
def app(app_factory, conn, db_path):
    return app_factory(setup_routes.router, conn=conn, state_extras={"db_path": str(db_path)})


@pytest.fixture
def client_for(app, conn):
    def build(name="amy", role="admin", recent=True) -> TestClient:
        create_user(conn, name, "x", enforce_policy=False, role=role)
        token = create_session(conn, name)
        if recent:
            grant_recent_reauth(conn, token, name)
        client = TestClient(app, base_url=_BASE, client=_HOME)
        client.cookies.set(HOST_SESSION_COOKIE, token)
        return client

    return build


@pytest.fixture
def jobs(monkeypatch):
    """The jobs started, none of which runs."""
    started: list[str] = []
    monkeypatch.setattr(setup_import, "_start", lambda work, *_: started.append(work.__name__))
    return started


def _plex_is_connected(conn):
    insert_settings(
        conn, plex_url="http://plex.example", plex_token="sealed", plex_libraries='["1"]'
    )
    root = store.add_root_folder(conn, "movie", "/media/films", "2026-01-01T00:00:00+00:00")
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=root)


def _setting(conn, key):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return None if row is None else row["value"]


def _finish(client):
    return client.post("/api/setup/finish", json={})


# The state


def test_only_an_admin_is_told_more_than_whether_an_account_can_be_made(client_for, app, conn):
    public = {"ok", "has_users", "refused", "cookie_kept", "admin"}
    nobody = TestClient(app, base_url=_BASE, client=_HOME)
    assert set(nobody.get("/api/setup/state").json()) == public
    assert set(client_for("bob", "viewer").get("/api/setup/state").json()) == public

    told = client_for().get("/api/setup/state").json()

    for name, made_up in FIXTURES["state"].items():
        if made_up.get("admin"):
            assert set(made_up) | {"source"} == set(told), name


# An install already in use


def _as_the_previous_version_left_it(conn, db_path):
    """Its setup never saved its end, and that version has looked at it once; then this one starts."""
    conn.execute(
        "UPDATE eviction_meta SET value = '2026-01-01T00:00:00+00:00'"
        " WHERE key = 'setup_finished_checked'"
    )
    conn.commit()
    init_db(str(db_path)).close()


def _sign_in(client, username):
    _limiter.reset()
    return client.post(
        "/login", data={"username": username, "password": "password1234"}, follow_redirects=False
    ).headers["location"]


@pytest.mark.parametrize("used", ["a second person", "a title asked for", "a title", None])
def test_an_install_in_use_is_never_sent_to_setup(app_factory, conn, db_path, templates_stub, used):
    app = app_factory(
        auth_router, setup_routes.router, conn=conn, state_extras={"templates": templates_stub}
    )
    create_user(conn, "amy", "password1234", enforce_policy=False)
    _plex_is_connected(conn)
    if used == "a title":
        store.add_movie(conn, tmdb_id=1, title="Film", now="2026-01-01T00:00:00+00:00")
    if used == "a second person":
        create_user(conn, "bob", "password1234", enforce_policy=False, role="viewer")
    if used == "a title asked for":
        conn.execute(
            "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at)"
            " SELECT id, 'movie', 1, '2026-01-02T00:00:00+00:00' FROM admin_users"
        )
    _as_the_previous_version_left_it(conn, db_path)
    client = TestClient(app, base_url=_HTTPS, client=_HOME)

    landed = _sign_in(client, "amy")

    assert landed == ("/" if used else "/setup")
    assert client.get("/api/setup/state").json()["finished"] is bool(used)
    if used == "a second person":
        assert _sign_in(TestClient(app, base_url=_HTTPS, client=_HOME), "bob") == "/"


def test_an_install_is_looked_at_once_so_a_setup_under_way_stays_open(conn, db_path):
    create_user(conn, "amy", "password1234", enforce_policy=False)
    create_user(conn, "bob", "password1234", enforce_policy=False, role="viewer")

    init_db(str(db_path)).close()

    assert _setting(conn, "setup_finished") is None


# The setup code


def test_a_wrong_code_counts_down_this_address_and_then_says_how_long_to_wait(app):
    guard.open_window(8282)
    client = TestClient(app, base_url=_BASE, client=_HOME)
    wrong = {"code": "NOTTHEONE"}

    told = [client.post("/api/setup/code", json=wrong).json()["tries_left"] for _ in range(5)]
    slowed = client.post("/api/setup/code", json=wrong).json()

    assert told == [4, 3, 2, 1, 0]
    assert slowed["error"] == "too_many_tries"
    assert 1 <= slowed["retry_after"] <= 60


def test_the_tries_left_are_the_codes_own_once_those_are_fewer(app, monkeypatch):
    guard.open_window(8282)
    monkeypatch.setattr(code, "_wrong", code.MAX_WRONG - 3)
    client = TestClient(app, base_url=_BASE, client=_HOME)

    assert client.post("/api/setup/code", json={"code": "NOTTHEONE"}).json()["tries_left"] == 2


# Finishing


def test_finishing_starts_reading_plex_once_however_often_it_is_pressed(client_for, conn, jobs):
    _plex_is_connected(conn)
    client = client_for()

    first, second = _finish(client).json(), _finish(client).json()

    assert first["job"] and second == {"ok": True, "job": None}
    assert jobs == ["_run_plex"]
    assert _setting(conn, "setup_finished") == "true"
    assert _setting(conn, "setup_source") == "plex_pending"


def test_finishing_reads_nothing_for_a_library_started_empty_and_drops_a_waiting_move(
    client_for, conn, jobs
):
    _plex_is_connected(conn)
    insert_settings(conn, setup_source="empty")
    waiting = setup_import._Job(username="amy", kind="arr", state="ready")
    setup_import._jobs["another-browser"] = waiting

    answer = _finish(client_for()).json()

    assert answer == {"ok": True, "job": None}
    assert (jobs, waiting.stop) == ([], True)
    assert _setting(conn, "setup_finished") == "true"


def test_a_reading_that_cannot_be_noted_as_owed_leaves_setup_unfinished(
    client_for, conn, monkeypatch
):
    _plex_is_connected(conn)

    def fails(*_):
        raise OSError("disk full")

    monkeypatch.setattr(setup_import, "start_reading", fails)

    with pytest.raises(OSError, match="disk full"):
        _finish(client_for())

    assert _setting(conn, "setup_finished") is None


def test_after_a_restart_between_the_two_writes_finishing_reads_again(client_for, conn, jobs):
    _plex_is_connected(conn)
    insert_settings(conn, setup_source="plex_pending")

    assert _finish(client_for()).json()["job"]
    assert jobs == ["_run_plex"]


def test_finishing_asks_for_the_password_again(client_for, conn, jobs):
    _plex_is_connected(conn)

    refused = _finish(client_for(recent=False))

    assert (refused.status_code, refused.json()["error"]) == (403, "reauth_required")
    assert (jobs, _setting(conn, "setup_finished")) == ([], None)


@pytest.mark.parametrize(("turned_on", "read_again"), [(["1", "2"], True), (["1"], False)])
def test_finishing_reads_a_library_turned_on_since_plex_was_read(
    client_for, conn, jobs, tmp_path, turned_on, read_again
):
    films, more = tmp_path / "films", tmp_path / "more"
    films.mkdir()
    more.mkdir()
    insert_settings(
        conn, plex_url="http://plex.example", plex_token="sealed", plex_libraries='["1"]'
    )
    adopt_run.prepare(conn, [{"plex_library": "1", "kind": "movie", "folder": str(films)}])
    plex = plex_fakes.FakePlex(movies={"1": []}, locations={"1": [str(films)]})
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('setup_synced_plex_libraries', '[\"1\"]', 0, '2026')"
    )
    conn.commit()
    adopt_run.run(conn, plex, None, lambda *_: None)
    insert_settings(conn, setup_source="plex")
    conn.execute(
        "UPDATE settings SET value = ? WHERE key = 'plex_libraries'", (json.dumps(turned_on),)
    )
    conn.commit()
    if "2" in turned_on:
        adopt_run.prepare(conn, [{"plex_library": "2", "kind": "movie", "folder": str(more)}])

    _finish(client_for())

    assert jobs == (["_run_plex"] if read_again else [])


def test_after_setup_the_library_stays_open_while_more_may_come(client_for, conn):
    insert_settings(conn, setup_finished="true", setup_source="arr")
    service.note_move_start(conn, "amy", ["radarr"])
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES ('plex_reading_missing', '{\"1\": 3}')"
    )
    conn.commit()

    library = client_for().get("/api/setup/state").json()["library"]

    assert (library["open"], library["more"], library["unfound"]) == (True, ["radarr"], 3)


def test_a_move_that_brought_nothing_leaves_the_library_question_open(client_for, conn, jobs):
    _plex_is_connected(conn)
    insert_settings(conn, setup_source="arr")
    client = client_for()
    assert client.get("/api/setup/state").json()["library"]["state"] == "ask"

    _finish(client)

    assert jobs == ["_run_plex"]
