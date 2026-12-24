"""What Settings and setup ask while NZBGet is being set right: answered at once, never held for it."""

from __future__ import annotations

import shutil
import threading

import pytest

from mediaman.domain.engine import config_store, health_check, nzbget_right, read_cache
from mediaman.domain.engine.clients import nzbget_setup
from mediaman.domain.engine.library import store
from mediaman.web.routes.settings import engine_clients, router
from tests.unit.domain.engine.clients.test_nzbget_setup import StandInNzbget, _Clock

NOW = "2026-01-01T12:00:00+00:00"
CLIENTS = "/api/engine/clients"
DOWNLOADING = "/api/engine/downloading"


class _Held(StandInNzbget):
    """An NZBGet that keeps the call *at* unanswered until ``let_go``."""

    at = ""

    def __init__(self, fake_http, fake_response):
        self.reached, self.let_go = threading.Event(), threading.Event()
        #: The calls whose caller waited to the end.
        self.outlasted: list[str] = []
        super().__init__(fake_http, fake_response)

    def _answer(self, url, **kwargs):
        called = (kwargs.get("json") or {}).get("method")
        if called in ("history", "editqueue"):
            return self._reply(b"[]" if called == "history" else b"false")
        if kwargs["auth"][1] == "wrong":
            return self._response(status=401)
        response = super()._answer(url, **kwargs)
        if self.methods[-1] == self.at and not self.let_go.is_set():
            self.reached.set()
            if not self.let_go.wait(5):
                self.outlasted.append(self.at)
                self.let_go.set()
        return response


@pytest.fixture
def nzbget(fake_http, fake_response, monkeypatch):
    clock = _Clock()
    for module in (nzbget_setup, nzbget_right):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(nzbget_setup, "_unsettled", None)
    monkeypatch.setattr(nzbget_right, "_stand", None)
    monkeypatch.setattr(nzbget_right, "_key", ())
    usage = shutil.disk_usage("/")._replace(free=10**12)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: usage)
    read_cache.forget_all()
    held = _Held(fake_http, fake_response)
    yield held
    held.let_go.set()
    nzbget_right._thread.join(20)


@pytest.fixture
def shows(tmp_path):
    folder = tmp_path / "tv"
    folder.mkdir()
    return folder


@pytest.fixture
def api(app_factory, authed_client, conn, nzbget, shows, tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    config_store.set_library_settings(
        conn, "1", kind="tv", root_folder_id=store.add_root_folder(conn, "tv", str(shows), NOW)
    )
    return authed_client(app_factory(router, conn=conn), conn, with_reauth=True)


def _connected(api, nzbget, at: str) -> int:
    """The id of an NZBGet just connected, which mediaman is now held at the call *at* of; with
    none, one that is set right."""
    nzbget.at = at
    body = {"name": "NZBGet", "url": "http://nzbget.example.invalid:6789", "username": "a"}
    connected = api.post(CLIENTS, json=body | {"password": "pw"})
    assert connected.status_code == 201, connected.text
    if at:
        assert nzbget.reached.wait(5)
    else:
        nzbget_right._thread.join(20)
    return connected.json()["client"]["id"]


@pytest.mark.parametrize("at", ["testdiskspeed", "saveconfig", "reload"])
def test_no_request_waits_while_nzbget_is_tested_written_or_restarted(api, nzbget, shows, at):
    client = _connected(api, nzbget, at)
    told = {"client_id": client, "remote_prefix": "/shows", "local_prefix": str(shows)}
    during = [
        api.get(DOWNLOADING),
        api.post(f"{DOWNLOADING}/check", json={"what": "nzbget"}),
        api.post("/api/engine/path-mappings", json=told),
        api.put(f"{CLIENTS}/{client}", json={"username": "b"}),
    ]

    assert not nzbget.outlasted
    assert [r.status_code for r in during] == [200, 200, 201, 200]
    for read in during[:2]:
        [said] = [p for p in read.json()["problems"] if p["code"] == "category_missing"]
        assert (said["what"], said["level"]) == ("setting", "wait")

    nzbget.let_go.set()
    nzbget_right._thread.join(20)
    assert nzbget_right._stand.state == "right"


@pytest.mark.parametrize("silent", [2, 10**6])
def test_a_login_saved_while_mediaman_restarts_nzbget_is_tried_until_it_is_back(
    api, conn, nzbget, monkeypatch, silent
):
    monkeypatch.setattr(engine_clients, "time", _Clock(), raising=False)
    client = _connected(api, nzbget, "reload")
    nzbget._down = silent

    saved = api.put(f"{CLIENTS}/{client}", json={"username": "b"})

    nzbget._down = 0
    row = api.get(CLIENTS).json()["clients"][0]
    if silent == 2:
        assert (saved.status_code, row["username"]) == (200, "b")
    else:
        assert (saved.status_code, row["username"]) == (422, "a")
        assert "mediaman is restarting NZBGet" in saved.json()["message"]


def test_a_password_to_be_saved_is_tried_itself_while_the_page_asks_with_the_old_one(
    api, conn, nzbget, secret_key
):
    client = _connected(api, nzbget, "")
    nzbget.at = "status"
    row = config_store.get_client(conn, secret_key, client, with_secret=True)
    page = threading.Thread(target=health_check.ask, args=(row,))
    page.start()
    assert nzbget.reached.wait(5)

    saved = api.put(f"{CLIENTS}/{client}", json={"password": "wrong"})

    nzbget.let_go.set()
    page.join(5)
    assert (saved.status_code, saved.json().get("field")) == (422, "password")
    kept = config_store.get_client(conn, secret_key, client, with_secret=True)
    assert kept["password"] == "pw"


def test_an_address_that_does_not_answer_is_not_blamed_on_the_restart(api, nzbget, monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(engine_clients, "time", clock)
    client = _connected(api, nzbget, "reload")
    nzbget._down = 10**6
    began = clock.now

    saved = api.put(f"{CLIENTS}/{client}", json={"url": "http://other.example.invalid:6789"})

    nzbget._down = 0
    assert saved.status_code == 422
    assert "restarting" not in saved.json()["message"]
    assert clock.now == began
