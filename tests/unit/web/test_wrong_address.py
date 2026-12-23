"""What is said when Plex, NZBGet or an indexer cannot be connected, over real HTTP against
stand-ins: a key or a login is called wrong only by the program it belongs to."""

from __future__ import annotations

import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from mediaman.domain.engine import nzbget_right
from mediaman.web.routes.settings import api, engine_clients, engine_indexers

KEY = "made-up-key-123"

_PAGE = '<!DOCTYPE html><html><head><meta charset="utf-8"></head><body>Hello</body></html>'
_DENIED = "<html><body><h1>401 Unauthorized</h1></body></html>"
_CAPS = '<caps><searching><search available="yes" supportedParams="q"/></searching></caps>'


def _error(code: int) -> str:
    return f'<error code="{code}" description="Made up {code}"/>'


def _web(status: int):
    return lambda path, query: (status, _PAGE, {})


def _plex(path, query):
    if path == "/identity":
        return 200, '<MediaContainer machineIdentifier="made-up-id"/>', {}
    return 401, _DENIED, {}


def _nzbget(path, query):
    return 401, "", {"WWW-Authenticate": 'Basic realm="NZBGet"'}


def _indexer(search_answer: tuple[int, str]):
    def answer(path, query):
        if path != "/api":
            return 404, _PAGE, {}
        return (200, _CAPS, {}) if query.get("t") == ["caps"] else (*search_answer, {})

    return answer


def _login_wall(path, query):
    """Turns a keyed request away, and shows its page to any other."""
    return (401, _DENIED, {}) if query["apikey"] != [""] else (200, _PAGE, {})


_STAND_INS = {
    "plex": _plex,
    "nzbget": _nzbget,
    "indexer": _indexer((200, _error(100))),
    "web401": _web(401),
    "web403": _web(403),
    "web200": _web(200),
    "web500": _web(500),
}


@pytest.fixture
def stand_in():
    """A server that answers as *what* does; its address. ``nothing`` is a free port."""
    servers = []

    def serve(what) -> str:
        if what == "nothing":
            with socket.socket() as taken:
                taken.bind(("127.0.0.1", 0))
                return f"http://127.0.0.1:{taken.getsockname()[1]}"
        answer = _STAND_INS[what] if isinstance(what, str) else what

        class Answers(BaseHTTPRequestHandler):
            def do_GET(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                parts = urlsplit(self.path)
                query = parse_qs(parts.query, keep_blank_values=True)
                status, body, headers = answer(parts.path, query)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body.encode())))
                self.end_headers()
                self.wfile.write(body.encode())

            do_POST = do_GET

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Answers)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    yield serve
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def client(app_factory, authed_client, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(nzbget_right, "look", lambda *_args, **_how: None)
    app = app_factory(api.router, engine_indexers.router, engine_clients.router, conn=conn)
    return authed_client(app, conn, with_reauth=True)


def _add_indexer(client, url):
    body = {"name": "Example", "base_url": url, "api_key": KEY}
    return client.post("/api/engine/indexers", json=body)


_EITHER_KEY = "Check the address and the key"


@pytest.mark.parametrize(
    ("what", "field", "words"),
    [
        ("plex", "key", _EITHER_KEY),
        ("nzbget", "key", _EITHER_KEY),
        ("web401", "key", _EITHER_KEY),
        ("web403", "key", _EITHER_KEY),
        (_login_wall, "address", "isn’t an indexer"),
        ("web200", "address", "isn’t an indexer"),
        ("web500", "address", "answers, but has trouble of its own right now (HTTP 500)"),
        ("nothing", "address", "isn’t answering right now"),
        ("indexer", "key", "refuses your key"),
        (_indexer((401, _DENIED)), "key", "refuses your key"),
        (_indexer((200, _error(101))), "key", "account there is suspended or has ended"),
        (_indexer((200, _error(102))), "key", "account there isn’t allowed"),
        (_indexer((200, _error(200))), "address", "it reports: Made up 200"),
        (_indexer((200, _error(910))), "address", "it reports: Made up 910"),
    ],
)
def test_an_indexer_that_is_not_added_says_what_is_wrong(client, stand_in, what, field, words):
    resp = _add_indexer(client, stand_in(what))

    assert (resp.status_code, resp.json()["field"]) == (422, field)
    assert words in resp.json()["message"]
    assert KEY not in resp.text


def test_who_answers_is_asked_without_the_key(client, stand_in):
    asked = []

    def turns_away(path, query):
        asked.append((query.get("t"), query.get("apikey")))
        return 401, _DENIED, {}

    _add_indexer(client, stand_in(turns_away))

    assert asked[-1] == (["caps"], [""])
    assert [key for _, key in asked].count([""]) == 1


def test_an_indexer_at_its_request_limit_is_added(client, stand_in):
    assert _add_indexer(client, stand_in(_indexer((200, _error(500))))).status_code == 201


def _nzbget_saying_no_more(path, query):
    return 200, '{"result": null, "error": "Access denied"}', {}


_EITHER_LOGIN = "If this is NZBGet’s address, check them; if not, check the address"


@pytest.mark.parametrize(
    ("what", "field", "words"),
    [
        ("nzbget", "password", _EITHER_LOGIN),
        ("plex", "password", _EITHER_LOGIN),
        ("web401", "password", _EITHER_LOGIN),
        ("web403", "password", _EITHER_LOGIN),
        ("indexer", "url", "what answers there isn’t NZBGet"),
        ("web200", "url", "what answers there isn’t NZBGet"),
        ("web500", "url", "has trouble of its own (HTTP 500)"),
        ("nothing", "url", "NZBGet isn’t answering"),
        (_nzbget_saying_no_more, "username", "can only add downloads"),
    ],
)
def test_nzbget_that_is_not_added_says_what_is_wrong(client, stand_in, what, field, words):
    body = {"name": "NZBGet", "url": stand_in(what), "username": "amy", "password": "made-up"}

    resp = client.post("/api/engine/clients", json=body)

    assert (resp.status_code, resp.json()["field"]) == (422, field)
    assert words in resp.json()["message"]


@pytest.mark.parametrize(
    ("what", "error", "words"),
    [
        ("plex", "auth_failed", "Plex refused the token."),
        ("nzbget", "not_plex", "No Plex server"),
        ("indexer", "not_plex", "No Plex server"),
        ("web401", "not_plex", "No Plex server"),
        ("web403", "not_plex", "No Plex server"),
        ("web200", "not_plex", "No Plex server"),
        ("web500", "server_error", "what answers there has trouble of its own"),
        ("nothing", "connection_refused", "Couldn’t reach"),
    ],
)
def test_plex_is_blamed_only_for_what_plex_answers(client, stand_in, what, error, words):
    body = {"plex_url": stand_in(what), "plex_token": "made-up-token"}

    said = client.post("/api/settings/test/plex", json=body).json()

    assert (said["ok"], said["error"]) == (False, error)
    assert words in said["message"]
