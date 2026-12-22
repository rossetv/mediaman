"""The engine's indexer and download client settings routes."""

from __future__ import annotations

import io
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from fastapi.testclient import TestClient

from mediaman.domain.engine import config_store
from mediaman.domain.engine.clients import checks as client_checks
from mediaman.domain.engine.clients import nzbget
from mediaman.domain.engine.clients.base import ClientCategory, DownloadClientError
from mediaman.domain.engine.indexers import check as indexer_check
from mediaman.domain.engine.indexers.check import IndexerCheck
from mediaman.domain.mail import indexer_expiry
from mediaman.platform.http.client import _core
from mediaman.web.routes.settings import engine_clients, engine_indexers
from tests.unit.domain.engine.clients.test_checks import StubNzbget

KEY = "indexer-secret-0123"
PASSWORD = "client-secret-0123"
OTHER_SECRET = "a-secret-key-of-another-install-0123456789"
NOW = "2026-01-01T12:00:00+00:00"


@pytest.fixture(autouse=True)
def _engine_on(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")


@pytest.fixture(autouse=True)
def _nzbget_keeps_history(monkeypatch):
    """No test reaches a real NZBGet when a client is saved."""
    monkeypatch.setattr(nzbget, "NzbgetClient", lambda config: StubNzbget())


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
    assert client.get(path).status_code == 404
    assert client.post(path, json={}).status_code == 404


@pytest.mark.parametrize("path", ["/api/engine/indexers", "/api/engine/clients"])
def test_the_routes_refuse_a_caller_without_a_session(app_factory, conn, path):
    app = app_factory(engine_indexers.router, engine_clients.router, conn=conn)
    assert TestClient(app).get(path).status_code in (401, 403)


# --- indexers ---


def test_adding_changing_and_removing_an_indexer_each_tell_the_running_engine(client):
    told: list[int] = []
    client.app.state.engine = SimpleNamespace(
        indexers_changed=lambda: told.append(
            len(client.get("/api/engine/indexers").json()["indexers"])
        )
    )

    url = f"/api/engine/indexers/{_new_indexer(client).json()['indexer']['id']}"
    client.put(url, json={"enabled": False})
    client.delete(url)

    assert told == [1, 1, 0]


def test_an_indexer_is_never_sent_back_with_its_key(client, conn, secret_key):
    resp = _new_indexer(client, categories=[2000, 5040], priority=10)
    assert resp.status_code == 201
    created = resp.json()["indexer"]
    assert created["has_key"] is True
    assert created["categories"] == [2000, 5040]
    listed = client.get("/api/engine/indexers")
    assert KEY not in resp.text + listed.text
    assert "api_key" not in created
    stored = config_store.get_indexer(conn, secret_key, created["id"], with_secret=True)
    assert stored["api_key"] == KEY


def test_the_list_carries_each_indexers_status(client, conn):
    indexer_id = _new_indexer(client).json()["indexer"]["id"]
    config_store.put_indexer_status(
        conn, indexer_id, failure_count=3, last_failure_reason="timeout"
    )
    status = client.get("/api/engine/indexers").json()["indexers"][0]["status"]
    assert status["failure_count"] == 3
    assert status["last_failure_reason"] == "Its site is not answering."
    assert status["disabled_until"] is None


def test_an_empty_or_absent_key_keeps_the_stored_one(client, conn, secret_key):
    indexer_id = _new_indexer(client).json()["indexer"]["id"]
    url = f"/api/engine/indexers/{indexer_id}"
    assert client.put(url, json={"name": "Renamed", "api_key": ""}).status_code == 200
    assert client.put(url, json={"priority": 7}).status_code == 200
    row = config_store.get_indexer(conn, secret_key, indexer_id, with_secret=True)
    assert (row["name"], row["priority"], row["api_key"]) == ("Renamed", 7, KEY)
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

    edited = client.put(url, json={"priority": 3}).json()["indexer"]
    assert edited["expires_on"] == "2028-01-03"

    cleared = client.put(url, json={"expires_on": None}).json()["indexer"]
    assert (cleared["expires_on"], cleared["expires_in"]) == (None, None)


@pytest.mark.parametrize(
    "bad", ["3 Jan 2028", "2028-02-30", "20280103", "1999-12-31", "", 1830000000]
)
def test_a_malformed_expiry_date_is_refused_and_nothing_changes(client, bad):
    created = _new_indexer(client, expires_on="2028-01-03").json()["indexer"]

    resp = client.put(f"/api/engine/indexers/{created['id']}", json={"expires_on": bad})

    assert resp.status_code == 422
    assert client.get("/api/engine/indexers").json()["indexers"][0]["expires_on"] == "2028-01-03"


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
        {"priority": 0},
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


def test_an_indexer_can_be_removed_once(client):
    indexer_id = _new_indexer(client).json()["indexer"]["id"]
    url = f"/api/engine/indexers/{indexer_id}"
    assert client.delete(url).status_code == 200
    assert client.get("/api/engine/indexers").json()["indexers"] == []
    assert client.delete(url).status_code == 404
    assert client.put(url, json={"priority": 3}).status_code == 404


def test_the_indexer_test_uses_the_stored_key_and_never_returns_it(client, monkeypatch):
    seen = {}

    def fake(config, categories, **_):
        seen.update(key=config.api_key, url=config.base_url, categories=categories)
        return IndexerCheck(True, "The indexer answered a test search and accepted the key.")

    monkeypatch.setattr(indexer_check, "check_indexer", fake)
    indexer_id = _new_indexer(client, categories=[5040]).json()["indexer"]["id"]
    resp = client.post(f"/api/engine/indexers/{indexer_id}/test")
    assert resp.json()["ok"] is True
    assert seen == {"key": KEY, "url": "https://idx.example", "categories": [5040]}
    assert KEY not in resp.text


@pytest.mark.parametrize("noted", [True, False])
def test_the_indexer_test_reaches_an_inside_address_only_for_an_inside_indexer(
    client, conn, monkeypatch, noted
):
    asked = []

    def dispatch(caller, method, url, **kwargs):
        asked.append(url)
        answer = requests.Response()
        answer.status_code = 200
        answer.raw = io.BytesIO(b"<caps><searching/></caps>")
        answer.close = MagicMock()
        return answer

    monkeypatch.setattr(_core, "_dispatch", dispatch)
    indexer_id = _new_indexer(client, base_url="http://10.0.0.5:9117").json()["indexer"]["id"]
    conn.execute("UPDATE engine_indexers SET inside_address = ?", (noted,))
    conn.commit()
    client.post(f"/api/engine/indexers/{indexer_id}/test")
    assert bool(asked) is noted


def test_a_failed_indexer_test_reports_the_message_with_ok_false(client, monkeypatch):
    monkeypatch.setattr(
        indexer_check, "check_indexer", lambda *a, **_: IndexerCheck(False, "The key was refused.")
    )
    indexer_id = _new_indexer(client).json()["indexer"]["id"]
    body = client.post(f"/api/engine/indexers/{indexer_id}/test").json()
    assert (body["ok"], body["message"]) == (False, "The key was refused.")
    assert client.post("/api/engine/indexers/999/test").status_code == 404


def test_an_indexer_test_with_a_key_sealed_under_another_secret_asks_for_it_again(client, conn):
    config_store.add_indexer(
        conn,
        OTHER_SECRET,
        name="Old",
        base_url="https://old.example",
        api_key=KEY,
        now=NOW,
    )
    resp = client.post("/api/engine/indexers/1/test")
    assert resp.status_code == 200
    assert resp.json()["ok"] is False
    assert "enter it again" in resp.json()["message"]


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


def _keeping(monkeypatch, days):
    monkeypatch.setattr(nzbget, "NzbgetClient", lambda config: StubNzbget(keep_history=days))


def test_a_client_cannot_be_added_enabled_while_nzbget_keeps_no_history(client, monkeypatch):
    _keeping(monkeypatch, 0)
    resp = _new_client(client)
    assert resp.status_code == 422
    assert "KeepHistory" in resp.json()["message"]
    assert client.get("/api/engine/clients").json()["clients"] == []
    assert _new_client(client, enabled=False).status_code == 201


def test_a_client_cannot_be_enabled_later_while_nzbget_keeps_no_history(client, monkeypatch):
    _keeping(monkeypatch, 0)
    client_id = _new_client(client, enabled=False).json()["client"]["id"]
    url = f"/api/engine/clients/{client_id}"
    assert client.put(url, json={"enabled": True}).status_code == 422
    assert client.get("/api/engine/clients").json()["clients"][0]["enabled"] is False
    _keeping(monkeypatch, 7)
    assert client.put(url, json={"enabled": True}).status_code == 200


def test_a_client_that_cannot_be_asked_is_saved_as_before(client, monkeypatch):
    stub = StubNzbget()
    stub.broken["keep_history"] = DownloadClientError("connection refused")
    monkeypatch.setattr(nzbget, "NzbgetClient", lambda config: stub)
    assert _new_client(client).status_code == 201


def test_a_client_can_be_removed_with_its_path_mappings(client, conn):
    client_id = _new_client(client).json()["client"]["id"]
    config_store.add_path_mapping(conn, client_id, "/downloads", "/data/dl")
    assert client.delete(f"/api/engine/clients/{client_id}").status_code == 200
    assert client.get("/api/engine/clients").json()["clients"] == []
    assert config_store.list_path_mappings(conn) == []
    assert client.delete(f"/api/engine/clients/{client_id}").status_code == 404


class _Nzbget(StubNzbget):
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


def test_the_client_test_maps_each_category_to_its_library_folder(
    client, conn, tmp_path, monkeypatch
):
    _stub_nzbget(monkeypatch, tmp_path)
    _root(conn, tmp_path, "tv")
    client_id = _new_client(client, username="u", category_tv="tv-cat").json()["client"]["id"]
    resp = client.post(f"/api/engine/clients/{client_id}/test")
    body = resp.json()
    assert body["ok"] is True
    assert {r["level"] for r in body["results"]} <= {"ok", "slower"}
    assert any("tv-cat" in r["text"] for r in body["results"])
    config = _Nzbget.built[0]
    assert (config.url, config.username, config.password) == (
        "http://nzbget.lan:6789",
        "u",
        PASSWORD,
    )
    assert PASSWORD not in resp.text


def test_a_client_test_with_a_password_sealed_under_another_secret_asks_for_it_again(client, conn):
    config_store.add_client(
        conn, OTHER_SECRET, kind="nzbget", name="Old", url="http://old.example:6789", password="x1"
    )
    resp = client.post("/api/engine/clients/1/test")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert [r["level"] for r in body["results"]] == ["problem"]
    assert "enter it again" in body["results"][0]["text"]


def test_nzbget_keeping_no_history_is_a_problem_line(client, conn, tmp_path, monkeypatch):
    _stub_nzbget(monkeypatch, tmp_path, keep_history=0)
    _root(conn, tmp_path, "tv")
    client_id = _new_client(client, category_tv="tv-cat", enabled=False).json()["client"]["id"]
    body = client.post(f"/api/engine/clients/{client_id}/test").json()
    assert body["ok"] is False
    assert any(r["level"] == "problem" and "KeepHistory" in r["text"] for r in body["results"])


def test_a_category_missing_in_nzbget_is_a_problem_line(client, conn, tmp_path, monkeypatch):
    _stub_nzbget(monkeypatch, tmp_path, categories=("other",))
    _root(conn, tmp_path, "tv")
    client_id = _new_client(client, category_tv="tv-cat").json()["client"]["id"]
    body = client.post(f"/api/engine/clients/{client_id}/test").json()
    assert any(r["level"] == "problem" and "tv-cat" in r["text"] for r in body["results"])


def test_a_category_with_no_library_folder_or_no_category_at_all_is_a_problem(
    client, tmp_path, monkeypatch
):
    _stub_nzbget(monkeypatch, tmp_path)
    with_category = _new_client(client, category_movie="m").json()["client"]["id"]
    body = client.post(f"/api/engine/clients/{with_category}/test").json()
    assert body["ok"] is False
    assert any("library folder" in r["text"] and "movies" in r["text"] for r in body["results"])
    bare = _new_client(client).json()["client"]["id"]
    body = client.post(f"/api/engine/clients/{bare}/test").json()
    assert any(
        r["level"] == "problem" and "No library folder" in r["text"] for r in body["results"]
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
    client.post(f"/api/engine/clients/{client_id}/test")
    assert seen["mappings"] == [("/downloads", "/data/dl")]
    assert list(seen["categories"]) == ["ani"]
    assert [r.rsplit("/", 1)[-1] for r in seen["categories"]["ani"]] == ["lib-anime"]


def test_the_client_test_checks_the_default_category_of_a_kind_that_names_none(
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
    body = client.post(f"/api/engine/clients/{client_id}/test").json()
    return seen, body


def test_the_client_test_checks_the_folder_a_library_uses_not_the_first_of_its_kind(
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

    seen, body = _seen_categories(client, conn, monkeypatch, tmp_path, category_anime="ani")

    assert [r.rsplit("/", 1)[-1] for r in seen["ani"]] == ["lib-tv"]
    assert not any("library folder" in r["text"] for r in body["results"])


def test_kinds_sharing_a_category_have_every_one_of_their_folders_checked(
    client, conn, tmp_path, monkeypatch
):
    _library(conn, "1", "tv", _root(conn, tmp_path, "tv"))
    _library(conn, "2", "anime", _root(conn, tmp_path, "anime"))

    seen, _ = _seen_categories(
        client, conn, monkeypatch, tmp_path, category_tv="shared", category_anime="shared"
    )

    assert sorted(r.rsplit("/", 1)[-1] for r in seen["shared"]) == ["lib-anime", "lib-tv"]


@pytest.mark.parametrize(("mode", "marked"), [("on", True), ("shadow", False), ("off", False)])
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
