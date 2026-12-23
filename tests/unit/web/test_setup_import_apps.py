"""The import tells which app answers at each address, over real HTTP, against stand-ins."""

# ruff: noqa: F811 - pytest asks for the imported fixtures by their names

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mediaman.domain.engine.migrate import arr_read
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
    """A server answering as an app of the given name with an empty library; its address."""
    servers = []

    def serve(name: str) -> str:
        class App(BaseHTTPRequestHandler):
            def do_GET(self):
                path = self.path.partition("?")[0].removeprefix("/api/v3/")
                answer = {
                    "system/status": {"appName": name},
                    "blocklist": {"totalRecords": 0, "records": []},
                }.get(path, [])
                self.send_response(200 if self.headers["X-Api-Key"] == _KEY else 401)
                self.end_headers()
                self.wfile.write(json.dumps(answer).encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), App)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield serve
    for server in servers:
        server.shutdown()
        server.server_close()


def _nothing_there() -> str:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{taken.getsockname()[1]}"


def _move(client, *apps: tuple[str, str]) -> setup_import._Job:
    body = {"apps": [{"url": url, "key": key} for url, key in apps]}
    return _until(_job(_start_arr(client, body)), "ready", "failed")


def test_each_app_is_read_as_what_it_says_it_is(client_for, stand_in):
    films, series = stand_in("Radarr"), stand_in("Sonarr")

    job = _move(client_for(), (films, _KEY), (series, _KEY))

    assert job.state == "ready", job.error
    assert [target.url for target in job.targets] == [series, films]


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
