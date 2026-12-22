"""The Test the engine routes: start a run, read how it goes."""

from __future__ import annotations

import importlib
import json
import sys

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.engine import config_store, test_run
from mediaman.domain.engine.library.store import add_root_folder
from mediaman.web.routes.settings import engine_test

KEY = "indexer-secret-0123"
NOW = "2026-01-01T12:00:00+00:00"


@pytest.fixture(autouse=True)
def _engine_on(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    monkeypatch.setattr(test_run, "_runs", {})


@pytest.fixture
def app(app_factory, conn):
    return app_factory(engine_test.router, conn=conn)


@pytest.fixture
def client(app, authed_client, conn):
    return authed_client(app, conn)


@pytest.fixture
def configured(conn, secret_key):
    config_store.add_indexer(
        conn,
        secret_key,
        name="Example indexer",
        base_url="https://idx.example",
        api_key=KEY,
        now=NOW,
    )
    config_store.add_indexer(
        conn,
        secret_key,
        name="Turned off",
        base_url="https://off.example",
        api_key=KEY,
        now=NOW,
        enabled=False,
    )
    config_store.add_client(
        conn,
        secret_key,
        kind="nzbget",
        name="Box",
        url="http://nzbget.example:6789",
        password="pw-0123",
    )
    add_root_folder(conn, "tv", "/media/tv", NOW)
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
        ("disk_thresholds", '{"1": {"path": "/media/films", "threshold": 90}}', NOW),
    )
    conn.commit()


@pytest.fixture
def started(monkeypatch):
    """Runs started, by their setup; none of them is run."""
    setups = []

    def _start(setup, on_end=None):
        run = test_run.TestRun(setup, on_end=on_end)
        test_run._runs[run.run_id] = run
        setups.append(setup)
        return run, True

    monkeypatch.setattr(test_run, "start", _start)
    return setups


def _start(client, **kw):
    return client.post("/api/engine/test-run", json={"title": "Example Show", "kind": "tv"} | kw)


def test_the_routes_are_absent_while_the_engine_is_off(client, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    assert _start(client).status_code == 404
    assert client.get("/api/engine/test-run/abc").status_code == 404


def test_the_routes_refuse_a_caller_without_a_session(app):
    assert TestClient(app).get("/api/engine/test-run/abc").status_code in (401, 403)


def test_a_run_is_given_the_searching_indexers_the_client_and_the_library_roots(
    client, configured, started
):
    got = _start(client)

    assert got.status_code == 202
    (setup,) = started
    assert [i.name for i in setup.indexers] == ["Example indexer"]
    assert setup.indexers[0].client._config.api_key == KEY
    assert setup.title == "Example Show" and setup.kind == "tv"
    assert {"/media/tv", "/media/films"} <= set(setup.roots)
    assert KEY not in got.text
    run = got.json()["run"]
    status = client.get(f"/api/engine/test-run/{run['run_id']}").json()["run"]
    assert status["running"] is True
    assert [s["state"] for s in status["steps"]] == ["pending"] * 5


def test_how_the_last_real_download_went_is_kept_once_it_is_over(client, conn, configured, started):
    run_id = _start(client).json()["run"]["run_id"]
    run = test_run.get(run_id)
    run._code = "disk_full"
    run.finished = True

    run._on_end(run)

    [value] = conn.execute("SELECT value FROM engine_meta WHERE key = 'last_test_run'").fetchone()
    kept = json.loads(value)
    assert (kept["ok"], kept["code"], kept["title"]) == (False, "disk_full", "Example Show")


def test_without_an_indexer_the_run_is_refused_in_plain_words(client, started):
    got = _start(client)

    assert got.status_code == 422
    assert "indexer" in got.json()["message"]
    assert started == []


def test_a_key_sealed_under_another_secret_is_refused_in_plain_words(client, conn, started):
    config_store.add_indexer(
        conn,
        "a-secret-key-of-another-install-0123456789",
        name="Old",
        base_url="https://old.example",
        api_key=KEY,
        now=NOW,
    )

    got = _start(client)

    assert got.status_code == 422
    assert "enter it again" in got.json()["message"]
    assert started == []


def test_a_turned_off_indexer_with_an_unreadable_key_does_not_stop_a_run(
    client, conn, configured, started
):
    config_store.add_indexer(
        conn,
        "a-secret-key-of-another-install-0123456789",
        name="Old",
        base_url="https://old.example",
        api_key=KEY,
        now=NOW,
        enabled=False,
    )

    assert _start(client).status_code == 202
    assert [i.name for i in started[0].indexers] == ["Example indexer"]


def test_a_second_run_is_refused_with_the_one_going(client, configured, started):
    first = _start(client).json()["run"]

    again = _start(client)

    assert again.status_code == 409
    assert again.json()["run"]["run_id"] == first["run_id"]
    assert len(started) == 1


def test_starting_runs_is_rate_limited(client, configured, started):
    codes = []
    for _ in range(11):
        codes.append(_start(client).status_code)
        test_run._runs.clear()
    assert codes[-1] == 429 and 202 in codes


def test_an_unknown_run_is_not_found(client):
    assert client.get("/api/engine/test-run/nope").status_code == 404


@pytest.mark.parametrize("title", ["", "   ", "two\nlines", "x" * 201])
def test_a_title_that_cannot_be_searched_is_refused(client, configured, started, title):
    assert _start(client, title=title).status_code == 422
    assert started == []


def test_loading_the_routes_loads_no_engine_module(monkeypatch):
    engine = "mediaman.domain.engine."
    for name in [n for n in sys.modules if n.startswith(engine) and n != engine + "gate"]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.delitem(sys.modules, engine_test.__name__)

    importlib.import_module(engine_test.__name__)

    assert [n for n in sys.modules if n.startswith(engine) and n != engine + "gate"] == []
