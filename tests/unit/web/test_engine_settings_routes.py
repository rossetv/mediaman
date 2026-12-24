"""The engine's indexer and download client settings routes."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.engine import config_store, health_check, nzbget_right
from mediaman.domain.engine.clients import checks as client_checks
from mediaman.domain.engine.clients import nzbget
from mediaman.domain.engine.clients.base import ClientCategory
from mediaman.domain.mail import indexer_expiry
from mediaman.platform.db import get_db
from mediaman.web.routes.settings import engine_clients, engine_indexers
from tests.helpers.fake_engine import FakeEngine
from tests.unit.domain.engine.clients.test_checks import StubNzbget
from tests.unit.web.test_engine_downloading_routes import StandIns

KEY = "indexer-secret-0123"
PASSWORD = "client-secret-0123"
NOW = "2026-01-01T12:00:00+00:00"


@pytest.fixture(autouse=True)
def _engine_on(monkeypatch):
    monkeypatch.setattr(nzbget_right, "look", lambda *_args, **_how: None)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")


class _Usable(StubNzbget):
    def pauses(self):
        return False, False


@pytest.fixture(autouse=True)
def _all_answer(fake_http, fake_response, monkeypatch, tmp_path):
    """What is typed here works, and no test reaches a real indexer or NZBGet."""
    fake_http.handler(StandIns(fake_response, tmp_path))
    monkeypatch.setattr(nzbget, "NzbgetClient", lambda config: _Usable())


@pytest.fixture
def client(app_factory, authed_client, conn):
    app = app_factory(engine_indexers.router, engine_clients.router, conn=conn)
    return authed_client(app, conn, with_reauth=True)


@pytest.fixture
def no_reauth(app_factory, authed_client, conn):
    app = app_factory(engine_indexers.router, engine_clients.router, conn=conn)
    return authed_client(app, conn, username="second", with_reauth=False)


def _new_indexer(client, **kw):
    body = {"name": "Example", "base_url": "https://idx.example", "api_key": KEY} | kw
    return client.post("/api/engine/indexers", json=body)


def _new_client(client, **kw):
    body = {"name": "Box", "url": "http://nzbget.lan:6789", "password": PASSWORD} | kw
    return client.post("/api/engine/clients", json=body)


# --- the gate and the door ---


@pytest.mark.parametrize("path", ["/api/engine/indexers", "/api/engine/clients"])
def test_the_routes_are_absent_while_the_engine_is_off(client, monkeypatch, path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    assert client.post(path, json={}).status_code == 404


@pytest.mark.parametrize("path", ["/api/engine/indexers", "/api/engine/clients"])
def test_the_routes_refuse_a_caller_without_a_session(app_factory, conn, path):
    app = app_factory(engine_indexers.router, engine_clients.router, conn=conn)
    assert TestClient(app).post(path, json={}).status_code in (401, 403)


# --- indexers ---


def test_adding_changing_and_removing_an_indexer_each_tell_the_running_engine(client, secret_key):
    told: list[int] = []
    # Told on the request's thread, so it reads through that thread's connection.
    client.app.state.engine = SimpleNamespace(
        indexers_changed=lambda: told.append(len(config_store.list_indexers(get_db(), secret_key))),
        indexer_answered=lambda *answer: None,
    )

    url = f"/api/engine/indexers/{_new_indexer(client).json()['indexer']['id']}"
    client.put(url, json={"enabled": False})
    client.delete(url)

    assert told == [1, 1, 0]


def test_an_indexer_is_never_sent_back_with_its_key(client, conn, secret_key):
    resp = _new_indexer(client, categories=[2000, 5040])
    assert resp.status_code == 201
    created = resp.json()["indexer"]
    assert created["has_key"] is True
    assert created["categories"] == [2000, 5040]
    assert KEY not in resp.text
    assert "api_key" not in created
    stored = config_store.get_indexer(conn, secret_key, created["id"], with_secret=True)
    assert stored["api_key"] == KEY


def test_an_indexer_is_answered_with_its_status(client, conn):
    indexer_id = _new_indexer(client).json()["indexer"]["id"]
    config_store.put_indexer_status(
        conn, indexer_id, failure_count=3, last_failure_reason="timeout"
    )
    answer = client.put(f"/api/engine/indexers/{indexer_id}", json={})
    status = answer.json()["indexer"]["status"]
    assert status["failure_count"] == 3
    assert status["last_failure_reason"] == "Its site is not answering."
    assert status["disabled_until"] is None


def test_an_empty_or_absent_key_keeps_the_stored_one(client, conn, secret_key):
    indexer_id = _new_indexer(client).json()["indexer"]["id"]
    url = f"/api/engine/indexers/{indexer_id}"
    assert client.put(url, json={"name": "Renamed", "api_key": ""}).status_code == 200
    assert client.put(url, json={"enabled": False}).status_code == 200
    row = config_store.get_indexer(conn, secret_key, indexer_id, with_secret=True)
    assert (row["name"], row["enabled"], row["api_key"]) == ("Renamed", False, KEY)
    assert client.put(url, json={"api_key": "new-key-9"}).json()["indexer"]["has_key"] is True
    row = config_store.get_indexer(conn, secret_key, indexer_id, with_secret=True)
    assert row["api_key"] == "new-key-9"


def test_an_expiry_date_is_taken_listed_kept_by_an_edit_and_cleared(
    client, conn, secret_key, monkeypatch
):
    monkeypatch.setattr(indexer_expiry, "local_today", lambda conn: date(2027, 12, 24))
    created = _new_indexer(client, expires_on="2028-01-03").json()["indexer"]
    assert (created["expires_on"], created["expires_in"]) == ("2028-01-03", 10)
    url = f"/api/engine/indexers/{created['id']}"
    # Typed with 10 days left: the 30 and 14 day notices are behind it.
    assert config_store.get_indexer(conn, secret_key, created["id"])["expiry_notice"] == 14

    edited = client.put(url, json={"enabled": False}).json()["indexer"]
    assert edited["expires_on"] == "2028-01-03"

    cleared = client.put(url, json={"expires_on": None}).json()["indexer"]
    assert (cleared["expires_on"], cleared["expires_in"]) == (None, None)


@pytest.mark.parametrize(
    "bad", ["3 Jan 2028", "2028-02-30", "20280103", "1999-12-31", "", 1830000000]
)
def test_a_malformed_expiry_date_is_refused_and_nothing_changes(client, conn, secret_key, bad):
    created = _new_indexer(client, expires_on="2028-01-03").json()["indexer"]

    resp = client.put(f"/api/engine/indexers/{created['id']}", json={"expires_on": bad})

    assert resp.status_code == 422
    stored = config_store.get_indexer(conn, secret_key, created["id"])
    assert stored["expires_on"] == "2028-01-03"


def test_a_daily_limit_can_be_cleared_with_null(client):
    indexer_id = _new_indexer(client, daily_query_limit=50).json()["indexer"]["id"]
    resp = client.put(f"/api/engine/indexers/{indexer_id}", json={"daily_query_limit": None})
    assert resp.json()["indexer"]["daily_query_limit"] is None


@pytest.mark.parametrize(
    "bad",
    [
        {"base_url": "ftp://idx.example"},
        {"base_url": "https://user:pw@idx.example"},
        {"base_url": "https://idx.example/?apikey=x"},
        {"categories": ["movies"]},
        {"priority": 10},
        {"daily_grab_limit": -1},
        {"api_path": "api"},
        {"api_key": ""},
        {"name": " "},
        {"unknown": 1},
    ],
)
def test_input_that_cannot_be_used_is_refused(client, bad):
    assert _new_indexer(client, **bad).status_code == 422


def test_a_null_for_a_field_that_needs_a_value_is_refused(client):
    indexer_id = _new_indexer(client).json()["indexer"]["id"]
    resp = client.put(f"/api/engine/indexers/{indexer_id}", json={"categories": None})
    assert resp.status_code == 422


def test_moving_an_indexer_or_adding_one_needs_a_recent_password_check(client, no_reauth):
    indexer_id = _new_indexer(client).json()["indexer"]["id"]
    refused = _new_indexer(no_reauth)
    assert (refused.status_code, refused.json()["reauth_required"]) == (403, True)
    url = f"/api/engine/indexers/{indexer_id}"
    assert no_reauth.put(url, json={"base_url": "https://elsewhere.example"}).status_code == 403
    assert no_reauth.put(url, json={"api_key": "other-key-1"}).status_code == 403
    # Saving the form as it is, or changing something harmless, needs none.
    same = {"base_url": "https://idx.example", "name": "Same address", "api_key": ""}
    assert no_reauth.put(url, json=same).status_code == 200


def test_an_indexer_can_be_removed_once(client, conn, secret_key):
    indexer_id = _new_indexer(client).json()["indexer"]["id"]
    url = f"/api/engine/indexers/{indexer_id}"
    assert client.delete(url).status_code == 200
    assert config_store.list_indexers(conn, secret_key) == []
    assert client.delete(url).status_code == 404
    assert client.put(url, json={"enabled": False}).status_code == 404


# --- the order of the indexers ---


def _three(client):
    return [
        _new_indexer(client, name=n, base_url=f"https://{n}.example").json()["indexer"]["id"]
        for n in ("alpha", "beta", "gamma")
    ]


def _priorities(client, conn, secret_key):
    return {r["id"]: r["priority"] for r in config_store.list_indexers(conn, secret_key)}


def _order(client, levels):
    return client.put("/api/engine/indexers/order", json={"levels": levels})


def test_the_order_is_saved_read_back_and_told_to_the_engine(client, conn, secret_key):
    a, b, c = _three(client)
    told: list[int] = []
    client.app.state.engine = SimpleNamespace(indexers_changed=lambda: told.append(1))

    resp = _order(client, [[c], [a, b]])

    assert (resp.status_code, resp.json()) == (200, {"ok": True, "levels": [[c], [a, b]]})
    assert _priorities(client, conn, secret_key) == {c: 1, a: 2, b: 2}
    assert told == [1]


def test_one_level_stands_level_with_an_indexer_added_later(client, conn, secret_key):
    a, b, c = _three(client)
    _order(client, [[c], [a], [b]])

    assert _order(client, [[a, b, c]]).status_code == 200

    later = _new_indexer(client, name="delta", base_url="https://delta.example")
    assert set(_priorities(client, conn, secret_key).values()) == {
        later.json()["indexer"]["priority"]
    }


@pytest.mark.parametrize("wrong", ["missing", "unknown"])
def test_an_order_of_other_indexers_than_the_saved_ones_writes_nothing(
    client, conn, secret_key, wrong
):
    a, b, c = _three(client)
    before = _priorities(client, conn, secret_key)

    resp = _order(client, [[c], [a]] if wrong == "missing" else [[c], [a], [b], [999]])

    assert (resp.status_code, resp.json()["error"]) == (409, "indexers_changed")
    assert _priorities(client, conn, secret_key) == before


@pytest.mark.parametrize("levels", [[], [[]], [[1], [1]], [[1, 1]], [1], [[n] for n in range(51)]])
def test_an_order_that_cannot_be_used_is_refused(client, levels):
    assert _order(client, levels).status_code == 422


def test_the_order_is_for_an_admin_only_and_needs_no_password_check(
    app_factory, conn, client, no_reauth
):
    indexer_id = _new_indexer(client).json()["indexer"]["id"]
    stranger = TestClient(app_factory(engine_indexers.router, conn=conn))
    assert _order(stranger, [[indexer_id]]).status_code in (401, 403)
    assert _order(no_reauth, [[indexer_id]]).status_code == 200


def test_an_indexer_is_saved_while_the_stand_in_engine_runs(app_factory, authed_client, conn):
    stand_in = FakeEngine(now=datetime(2026, 1, 1, tzinfo=UTC))
    app = app_factory(engine_indexers.router, conn=conn, state_extras={"engine": stand_in})
    assert _new_indexer(authed_client(app, conn, with_reauth=True)).status_code == 201


# --- download clients ---


def test_a_client_is_never_sent_back_with_its_password(client, conn, secret_key):
    resp = _new_client(client, username="admin", category_tv="tv", priority_user=50)
    assert resp.status_code == 201
    created = resp.json()["client"]
    assert created["has_password"] is True
    assert (created["username"], created["category_tv"], created["priority_user"]) == (
        "admin",
        "tv",
        50,
    )
    assert PASSWORD not in resp.text + client.get("/api/engine/clients").text
    stored = config_store.get_client(conn, secret_key, created["id"], with_secret=True)
    assert stored["password"] == PASSWORD


def test_a_client_without_a_password_says_so(client):
    assert _new_client(client, password=None).json()["client"]["has_password"] is False
    assert _new_client(client, password="").json()["client"]["has_password"] is False


def test_adding_an_nzbget_at_another_address_never_makes_a_second(client, conn, secret_key):
    _new_client(client)

    refused = _new_client(client, url="http://other.lan:6789", password=None)

    assert refused.status_code == 409
    (row,) = config_store.list_clients(conn, secret_key)
    assert row["url"] == "http://nzbget.lan:6789"


def test_an_empty_password_keeps_the_stored_one(client, conn, secret_key):
    client_id = _new_client(client).json()["client"]["id"]
    url = f"/api/engine/clients/{client_id}"
    assert client.put(url, json={"password": "", "category_movie": "movies"}).status_code == 200
    row = config_store.get_client(conn, secret_key, client_id, with_secret=True)
    assert (row["password"], row["category_movie"]) == (PASSWORD, "movies")


@pytest.mark.parametrize(
    "bad",
    [{"kind": "sabnzbd"}, {"url": "file:///etc/passwd"}, {"priority_auto": 500}, {"enabled": None}],
)
def test_a_client_that_cannot_be_used_is_refused(client, bad):
    assert _new_client(client, **bad).status_code == 422


def test_a_new_address_or_password_for_a_client_needs_a_recent_password_check(client, no_reauth):
    client_id = _new_client(client).json()["client"]["id"]
    url = f"/api/engine/clients/{client_id}"
    assert no_reauth.put(url, json={"url": "http://elsewhere:6789"}).status_code == 403
    assert no_reauth.put(url, json={"password": "another-1"}).status_code == 403
    assert no_reauth.put(url, json={"enabled": False}).status_code == 200
    assert _new_client(no_reauth).status_code == 403


def test_a_client_is_saved_though_nzbget_keeps_no_history_so_the_page_can_say_so(
    client, monkeypatch
):
    monkeypatch.setattr(nzbget, "NzbgetClient", lambda config: _Usable(keep_history=0))
    assert _new_client(client).status_code == 201
    assert client.get("/api/engine/clients").json()["clients"][0]["enabled"] is True


@pytest.mark.parametrize(
    ("change", "kept"),
    [
        (lambda client, url: client.put(url, json={"url": "http://other.lan:6789"}), False),
        (lambda client, url: client.put(url, json={"username": "someone"}), True),
        (lambda client, url: client.put(url, json={"priority_user": 10}), True),
        (lambda client, url: client.delete(url), False),
    ],
)
def test_what_a_check_kept_of_nzbget_is_dropped_with_its_address(client, conn, change, kept):
    client_id = _new_client(client).json()["client"]["id"]
    key = f"client_seen:{client_id}"
    conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, '{}')", (key,))
    conn.commit()
    assert change(client, f"/api/engine/clients/{client_id}").status_code == 200
    row = conn.execute("SELECT 1 FROM engine_meta WHERE key = ?", (key,)).fetchone()
    assert (row is not None) is kept


def test_a_client_can_be_removed_with_its_path_mappings(client, conn):
    client_id = _new_client(client).json()["client"]["id"]
    config_store.add_path_mapping(conn, client_id, "/downloads", "/data/dl")
    assert client.delete(f"/api/engine/clients/{client_id}").status_code == 200
    assert client.get("/api/engine/clients").json()["clients"] == []
    assert config_store.list_path_mappings(conn) == []
    assert client.delete(f"/api/engine/clients/{client_id}").status_code == 404


class _Nzbget(_Usable):
    built = []

    def __init__(self, config, **kw):
        super().__init__(**kw)
        _Nzbget.built.append(config)


def _stub_nzbget(monkeypatch, tmp_path, *, keep_history=7, categories=("tv-cat",)):
    dest = tmp_path / "incoming"
    dest.mkdir()
    cats = [ClientCategory(name, str(dest)) for name in categories]
    _Nzbget.built = []
    monkeypatch.setattr(
        nzbget,
        "NzbgetClient",
        lambda config: _Nzbget(config, categories=cats, keep_history=keep_history),
    )


def _root(conn, tmp_path, kind, name=None):
    folder = tmp_path / (name or f"lib-{kind}")
    folder.mkdir()
    cursor = conn.execute(
        "INSERT INTO engine_root_folders (kind, path, added_at) VALUES (?, ?, ?)",
        (kind, str(folder), NOW),
    )
    conn.commit()
    return cursor.lastrowid


def _library(conn, library_id, kind, root_id):
    conn.execute(
        "INSERT INTO engine_library_settings (plex_library_id, kind, root_folder_id)"
        " VALUES (?, ?, ?)",
        (library_id, kind, root_id),
    )
    conn.commit()


def _check(client, conn, client_id):
    """What the check of the saved client finds."""
    secret_key = client.app.state.config.secret_key
    row = config_store.get_client(conn, secret_key, client_id, with_secret=True)
    return health_check.client_check(conn, row, client_id)()


def test_the_client_check_maps_each_category_to_its_library_folder(
    client, conn, tmp_path, monkeypatch
):
    _stub_nzbget(monkeypatch, tmp_path)
    _root(conn, tmp_path, "tv")
    client_id = _new_client(client, username="u", category_tv="tv-cat").json()["client"]["id"]
    results = _check(client, conn, client_id)
    assert {r.level.value for r in results} <= {"ok", "slower"}
    assert any("tv-cat" in r.text for r in results)
    config = _Nzbget.built[0]
    assert (config.url, config.username, config.password) == (
        "http://nzbget.lan:6789",
        "u",
        PASSWORD,
    )
    assert not any(PASSWORD in r.text for r in results)


def test_nzbget_keeping_no_history_is_a_problem_line(client, conn, tmp_path, monkeypatch):
    _stub_nzbget(monkeypatch, tmp_path, keep_history=0)
    _root(conn, tmp_path, "tv")
    client_id = _new_client(client, category_tv="tv-cat", enabled=False).json()["client"]["id"]
    results = _check(client, conn, client_id)
    assert any(r.level is client_checks.Level.PROBLEM and "KeepHistory" in r.text for r in results)


def test_a_category_missing_in_nzbget_is_a_problem_line(client, conn, tmp_path, monkeypatch):
    _stub_nzbget(monkeypatch, tmp_path, categories=("other",))
    _root(conn, tmp_path, "tv")
    client_id = _new_client(client, category_tv="tv-cat").json()["client"]["id"]
    results = _check(client, conn, client_id)
    assert any(r.level is client_checks.Level.PROBLEM and "tv-cat" in r.text for r in results)


def test_a_category_with_no_library_folder_or_no_category_at_all_is_a_problem(
    client, conn, tmp_path, monkeypatch
):
    _stub_nzbget(monkeypatch, tmp_path)
    with_category = _new_client(client, category_movie="m").json()["client"]["id"]
    results = _check(client, conn, with_category)
    assert any("library folder" in r.text and "movies" in r.text for r in results)
    bare = _new_client(client).json()["client"]["id"]
    results = _check(client, conn, bare)
    assert any(
        r.level is client_checks.Level.PROBLEM and "No library folder" in r.text for r in results
    )


def test_the_clients_path_mappings_are_given_to_the_check(client, conn, tmp_path, monkeypatch):
    _stub_nzbget(monkeypatch, tmp_path)
    seen = {}

    def fake(nzbget, categories, mappings):
        seen.update(categories=categories, mappings=list(mappings))
        return []

    monkeypatch.setattr(client_checks, "check_nzbget", fake)
    _root(conn, tmp_path, "anime")
    client_id = _new_client(client, category_anime="ani").json()["client"]["id"]
    config_store.add_path_mapping(conn, client_id, "/downloads", "/data/dl")
    _check(client, conn, client_id)
    assert seen["mappings"] == [("/downloads", "/data/dl")]
    assert list(seen["categories"]) == ["ani"]
    assert [r.rsplit("/", 1)[-1] for r in seen["categories"]["ani"]] == ["lib-anime"]


def test_the_client_check_checks_the_default_category_of_a_kind_that_names_none(
    client, conn, tmp_path, monkeypatch
):
    _root(conn, tmp_path, "movie")

    seen, _ = _seen_categories(client, conn, monkeypatch, tmp_path)

    # Nothing for TV or anime, which have no folder here.
    assert list(seen) == ["mm-movies"]


def _seen_categories(client, conn, monkeypatch, tmp_path, **categories):
    _stub_nzbget(monkeypatch, tmp_path)
    seen = {}

    def fake(nzbget, cats, mappings):
        seen.update(cats)
        return []

    monkeypatch.setattr(client_checks, "check_nzbget", fake)
    client_id = _new_client(client, **categories).json()["client"]["id"]
    results = _check(client, conn, client_id)
    return seen, results


def test_the_client_check_checks_the_folder_a_library_uses_not_the_first_of_its_kind(
    client, conn, tmp_path, monkeypatch
):
    _root(conn, tmp_path, "tv", "first-tv")
    used = _root(conn, tmp_path, "tv", "used-tv")
    _library(conn, "7", "tv", used)

    seen, _ = _seen_categories(client, conn, monkeypatch, tmp_path, category_tv="tv-cat")

    assert [r.rsplit("/", 1)[-1] for r in seen["tv-cat"]] == ["used-tv"]


def test_an_anime_library_on_a_tv_folder_is_checked_against_that_folder(
    client, conn, tmp_path, monkeypatch
):
    tv = _root(conn, tmp_path, "tv")
    _library(conn, "9", "anime", tv)

    seen, results = _seen_categories(client, conn, monkeypatch, tmp_path, category_anime="ani")

    assert [r.rsplit("/", 1)[-1] for r in seen["ani"]] == ["lib-tv"]
    assert not any("library folder" in r.text for r in results)


def test_kinds_sharing_a_category_have_every_one_of_their_folders_checked(
    client, conn, tmp_path, monkeypatch
):
    _library(conn, "1", "tv", _root(conn, tmp_path, "tv"))
    _library(conn, "2", "anime", _root(conn, tmp_path, "anime"))

    seen, _ = _seen_categories(
        client, conn, monkeypatch, tmp_path, category_tv="shared", category_anime="shared"
    )

    assert sorted(r.rsplit("/", 1)[-1] for r in seen["shared"]) == ["lib-anime", "lib-tv"]


@pytest.mark.parametrize(("mode", "marked"), [("on", True), ("off", False)])
def test_a_saved_root_is_marked_only_while_the_engine_is_on(
    app_factory, authed_client, conn, monkeypatch, tmp_path, mode, marked
):
    from mediaman.domain.engine.importing import run
    from mediaman.web.routes.settings import engine_media

    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    seen = []
    monkeypatch.setattr(run, "mark_root", lambda root: seen.append(root) or True)
    api = authed_client(app_factory(engine_media.router, conn=conn), conn, with_reauth=True)
    resp = api.post("/api/engine/roots", json={"kind": "tv", "path": str(tmp_path)})
    assert resp.status_code == (201 if mode != "off" else 404)
    assert seen == ([str(tmp_path)] if marked else [])
