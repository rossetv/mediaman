"""The import tells which app answers at each address, over real HTTP, against stand-ins."""

# ruff: noqa: F811 - pytest asks for the imported fixtures by their names

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mediaman.domain.engine.migrate import arr_read, service
from mediaman.web.routes import setup_import
from tests.unit.web.test_setup_import import (  # noqa: F401 - fixtures
    _clean_jobs,
    _job,
    _start_arr,
    _until,
    app,
    client_for,
)

_KEY = "made-up-key"


@pytest.fixture
def stand_in():
    """A server answering as an app of the given name with an empty library; its address. It
    speaks *api* below *base*, answers any other path with a page, and with *hangs* nothing."""
    servers = []
    let_go = threading.Event()

    def serve(name: str, *, api: str = "v3", base: str = "", hangs: bool = False) -> str:
        class App(BaseHTTPRequestHandler):
            def do_GET(self):
                if hangs:
                    let_go.wait(30)
                    return
                path = self.path.partition("?")[0]
                known = path.startswith(f"{base}/api/{api}/")
                answer = {
                    "system/status": {"appName": name},
                    "blocklist": {"totalRecords": 0, "records": []},
                }.get(path.removeprefix(f"{base}/api/{api}/"), [])
                good = self.headers["X-Api-Key"] == _KEY or not known
                self.send_response(200 if good else 401)
                self.end_headers()
                self.wfile.write(json.dumps(answer).encode() if known else b"<html></html>")

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), App)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield serve
    let_go.set()
    for server in servers:
        server.shutdown()
        server.server_close()


def _nothing_there() -> str:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{taken.getsockname()[1]}"


def _move(client, *apps: tuple[str, str]) -> setup_import._Job:
    body = {"apps": [{"url": url, "key": key} for url, key in apps]}
    return _until(_job(_start_arr(client, body)), "done", "failed")


def _asked(monkeypatch) -> list:
    """The series app and the films app, as each import was given them."""
    given: list = []
    real = service.apply

    def apply(conn, secret_key, *args, **kwargs):
        given.append(args[:2])
        return real(conn, secret_key, *args, **kwargs)

    monkeypatch.setattr(service, "apply", apply)
    return given


def test_each_app_is_read_as_what_it_says_it_is(client_for, stand_in, monkeypatch):
    films, series = stand_in("Radarr"), stand_in("Sonarr")
    given = _asked(monkeypatch)

    job = _move(client_for(), (films, _KEY), (series, _KEY))

    assert job.state == "done", job.error
    assert [target.url for target in given[0]] == [series, films]


@pytest.mark.parametrize("base", ["", "/films"])
def test_the_address_of_a_page_of_the_app_is_as_good_as_its_own(
    client_for, stand_in, monkeypatch, base
):
    films = stand_in("Radarr", base=base)
    given = _asked(monkeypatch)

    job = _move(client_for(), (f"{films}{base}/settings/general?tab=1#key", _KEY))

    assert job.state == "done", job.error
    assert given[0][1].url == films + base


def test_a_wrong_key_with_the_address_of_a_page_is_told_as_a_wrong_key(client_for, stand_in):
    job = _move(client_for(), (f"{stand_in('Radarr')}/settings/general", "wrong-key"))

    assert job.error["field"] == "key"


def test_an_app_that_keeps_indexers_is_told_where_those_go(client_for, stand_in):
    job = _move(client_for(), (stand_in("Prowlarr", api="v1"), _KEY))

    assert job.error["field"] == "url"
    assert "keeps indexers" in job.error["message"]
    assert "Somewhere to search" in job.error["message"]


def test_an_app_that_hangs_is_given_up_on_and_said_to_have_been_too_slow(
    client_for, stand_in, monkeypatch
):
    monkeypatch.setattr(arr_read, "_HELLO_SECONDS", 0.3)

    job = _move(client_for(), (stand_in("Radarr", hangs=True), _KEY))

    assert job.error["field"] == "url"
    assert "in time" in job.error["message"]


@pytest.mark.parametrize(
    ("answers", "key", "field", "words"),
    [
        ("Radarr", "wrong-key", "key", "That key was refused."),
        (None, _KEY, "url", "Nothing answered at that address."),
        ("Lidarr", _KEY, "url", "can’t bring a library from what answers"),
    ],
)
def test_what_cannot_be_read_says_which_field_and_why(
    client_for, stand_in, monkeypatch, answers, key, field, words
):
    monkeypatch.setattr(arr_read, "_PAUSE_SECONDS", 0)
    good = (stand_in("Sonarr"), _KEY)
    bad = (stand_in(answers) if answers else _nothing_there(), key)

    job = _move(client_for(), good, bad)

    assert (job.state, job.error["at"], job.error["field"]) == ("failed", 1, field)
    assert words in job.error["message"]


def test_two_addresses_of_one_kind_are_refused(client_for, stand_in):
    job = _move(client_for(), (stand_in("Radarr"), _KEY), (stand_in("Radarr"), _KEY))

    assert (job.state, job.error["at"]) == ("failed", 1)
    assert "films" in job.error["message"]
