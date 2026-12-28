"""The real mediaman app on 127.0.0.1, with Plex and TMDB answered by fakes in-process.

Run as ``python -m tests.e2e.server <data dir> <port>``. Before it serves, it seeds a library and
two people, and writes ``people.json`` (each person's session token) to the data dir. Any attempt
to reach a host other than this machine is refused and written to ``escaped.log`` there, one line
each, with the requests the app was answering, the test named in the data dir's ``test`` file, and
the code that tried.
"""

from __future__ import annotations

import io
import ipaddress
import json
import os
import secrets
import socket
import sys
import threading
import traceback
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import requests

PLEX = "http://plex.test:32400"
# Each fake's host and the address it is looked up at: never connected to, as the fakes answer.
FAKE_HOSTS = {
    "plex.test": "10.0.0.2",
    "api.themoviedb.org": "93.184.215.14",
    "image.tmdb.org": "93.184.215.14",
}
# Every visitor here comes from loopback, which says nothing of where they are, so the servers
# trust it as a proxy and each browser names its address. Public ones: no other kind counts.
TRUSTED_PEER = "127.0.0.1"
AT_HOME = {"X-Forwarded-For": "1.1.1.1"}
MOVIES = 40
SHOWS = 24
# Plex's own copies are this big; its photo transcoder answers at the size it is asked for.
ORIGINAL_POSTER = (1000, 1500)
ORIGINAL_ART = (1920, 1080)

_escaped_lock = threading.Lock()
# The requests the app is answering now, by their ASGI scope's id: "METHOD /path".
_serving: dict[int, str] = {}
# Frames of the app's own code named in an escape, the newest first.
_STACK_FRAMES = 10


def polled_number(http: Any, url: str, token: str) -> str:
    """The number the TV holding *token* shows, where no page of its own is there to read it."""
    polled = http.post(f"{url}/api/tv/device/poll", data={}, headers={"X-TV-Token": token})
    number: str = polled.json()["match"]
    return number


def pair_tv(
    http: Any, url: str, code: str, headers: dict[str, str], number: Callable[[], str]
) -> Any:
    """Pair as a phone does: ask about the TV's *code*, then give the *number* it shows."""
    opened = http.post(f"{url}/api/tvs/pair/open", data={"code": code}, headers=headers)
    assert opened.status == 200, opened.text()
    paired = http.post(
        f"{url}/api/tvs/pair", data={"code": code, "match": number()}, headers=headers
    )
    assert paired.status == 200, paired.text()
    return paired


class ServingMarker:
    """ASGI middleware that keeps each request while the app answers it, for an escape to name."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        key = id(scope)
        with _escaped_lock:
            _serving[key] = f"{scope['method']} {scope['path']}"
        try:
            await self.app(scope, receive, send)
        finally:
            with _escaped_lock:
                _serving.pop(key, None)


def _stack() -> str:
    """Where the attempt came from: the app's own frames, else the last frames outside this
    file, the newest first."""
    import mediaman

    app_root = str(Path(mediaman.__file__).parent)
    frames = [f for f in traceback.extract_stack() if f.filename != __file__]
    own = [f for f in frames if f.filename.startswith(app_root)] or frames[-3:]
    return " < ".join(
        f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in reversed(own[-_STACK_FRAMES:])
    )


def _escape_line(what: str, log: Path) -> str:
    with _escaped_lock:
        serving = sorted(_serving.values())
    named = log.parent / "test"
    test = named.read_text().strip() if named.exists() else "unknown"
    return f"{what} | serving {', '.join(serving) or 'no request'} | test {test} | from {_stack()}"


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _guard_sockets(log: Path) -> None:
    """Give the fakes' hosts addresses, and refuse every lookup or connection that would leave
    this machine."""
    real_lookup = socket.getaddrinfo
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def escaped(what: str) -> None:
        line = _escape_line(what, log)
        with _escaped_lock, log.open("a") as out:
            out.write(f"{line}\n")

    def getaddrinfo(host, port, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else str(host)
        if name in FAKE_HOSTS:
            return real_lookup(FAKE_HOSTS[name], port, *args, **kwargs)
        if not _is_loopback(name):
            escaped(f"lookup {name}")
            raise socket.gaierror(f"e2e: {name} is not looked up by the stand-in server")
        return real_lookup(host, port, *args, **kwargs)

    def guarded(real):
        def connect(sock, address):
            if isinstance(address, tuple) and not _is_loopback(address[0]):
                escaped(f"connect {address[0]}")
                raise OSError(f"e2e: {address[0]} is not reachable from the stand-in server")
            return real(sock, address)

        return connect

    socket.getaddrinfo = getaddrinfo
    socket.socket.connect = guarded(real_connect)
    socket.socket.connect_ex = guarded(real_connect_ex)


@cache
def _jpeg(width: int, height: int) -> bytes:
    from PIL import Image

    # Noise, so a picture's bytes grow with its pixels as a photo's do.
    picture = Image.effect_noise((width, height), 48).convert("RGB")
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=80)
    return out.getvalue()


def _answer(status: int, body: bytes | str, content_type: str) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status
    resp.raw = io.BytesIO(body.encode() if isinstance(body, str) else body)
    resp.headers["Content-Type"] = content_type
    return resp


def _movie_key(i: int) -> str:
    return str(1000 + i)


def _show_key(i: int) -> str:
    return str(3000 + i)


def _season_key(i: int) -> str:
    return str(4000 + i)


def _plex(path: str, query: dict[str, list[str]]) -> requests.Response:
    xml = "application/xml"
    if path == "/identity":
        return _answer(200, '<MediaContainer machineIdentifier="e2e"/>', xml)
    if path == "/photo/:/transcode":
        width = int(query["width"][0])
        source = query["url"][0]
        height = width * 9 // 16 if "/art/" in source else int(query["height"][0])
        return _answer(200, _jpeg(width, height), "image/jpeg")
    parts = path.strip("/").split("/")
    if parts[:2] != ["library", "metadata"] or len(parts) < 3:
        return _answer(404, "", xml)
    key = parts[2]
    if len(parts) > 3 and parts[3] in ("thumb", "art"):
        return _answer(
            200, _jpeg(*(ORIGINAL_ART if parts[3] == "art" else ORIGINAL_POSTER)), "image/jpeg"
        )
    pics = f'thumb="/library/metadata/{key}/thumb/1" art="/library/metadata/{key}/art/1"'
    number = int(key) % 1000
    if key.startswith("1"):
        node = (
            f'<Video type="movie" ratingKey="{key}" title="Film {number}" year="{2000 + number % 25}"'
            f' duration="6000000" summary="A film." {pics}><Media><Part id="{key}">'
            '<Stream id="1" streamType="1" codec="h264"/>'
            '<Stream id="2" streamType="2" selected="1" displayTitle="English"/></Part></Media>'
            "</Video>"
        )
        return _answer(200, f'<MediaContainer librarySectionID="1">{node}</MediaContainer>', xml)
    if key.startswith("3"):
        if parts[3:] == ["children"]:
            season = (
                f'<Directory type="season" ratingKey="{_season_key(number)}" index="1"'
                f' title="Season 1" leafCount="0" {pics}/>'
            )
            return _answer(
                200, f'<MediaContainer librarySectionID="2">{season}</MediaContainer>', xml
            )
        node = (
            f'<Directory type="show" ratingKey="{key}" title="Show {number}" year="2020"'
            f' summary="A show." {pics}/>'
        )
        return _answer(200, f'<MediaContainer librarySectionID="2">{node}</MediaContainer>', xml)
    return _answer(404, "", xml)


def _install_fakes(log: Path) -> None:
    from mediaman.domain.library.metadata import plex_stream
    from mediaman.platform.http.client import _core

    def dispatch(_caller, method, url, *, params=None, **_kwargs):
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        for key, value in (params or {}).items():
            query[key] = [str(value)]
        if parts.netloc == "plex.test:32400" and method == "GET":
            if parts.path == "/transcode/sessions":
                return _answer(200, json.dumps({"MediaContainer": {"size": 0}}), "application/json")
            return _plex(parts.path, query)
        if parts.hostname == "image.tmdb.org":
            return _answer(200, _jpeg(342, 513), "image/jpeg")
        if parts.hostname == "api.themoviedb.org":
            return _answer(200, '{"results": [], "page": 1, "total_pages": 0}', "application/json")
        line = _escape_line(f"{method} {url}", log)
        with _escaped_lock, log.open("a") as out:
            out.write(f"{line}\n")
        raise requests.ConnectionError(f"e2e: no fake answers {url}")

    class StreamSession:
        """What the stream manager talks to Plex through."""

        def request(self, method, url, *, params=None, **_kwargs):
            return dispatch(None, method, url, params=params)

        def close(self) -> None:
            pass

    make_manager = plex_stream.init_stream_manager

    def init_stream_manager(credentials, **kwargs):
        manager = make_manager(credentials, **kwargs)
        manager._session = StreamSession()
        return manager

    _core._dispatch = dispatch
    plex_stream.init_stream_manager = init_stream_manager


def _seed(data_dir: Path, secret_key: str) -> dict[str, str]:
    from mediaman.domain.auth.session_store import create_session
    from mediaman.platform.crypto import encrypt_value, is_canary_valid
    from mediaman.platform.db import init_db

    conn = init_db(str(data_dir / "mediaman.db"))
    # Seals the key check before any secret is stored, as a first start does.
    assert is_canary_valid(conn, secret_key)
    settings = {
        "plex_url": PLEX,
        "plex_libraries": '["1", "2"]',
    }
    secrets = {
        "plex_token": "plex-e2e",
        "tmdb_read_token": "tmdb-e2e",
    }
    for key, value in settings.items():
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, datetime('now'))",
            (key, value),
        )
    for key, value in secrets.items():
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 1, datetime('now'))",
            (key, encrypt_value(value, secret_key, conn=conn, aad=key.encode())),
        )
    # Within the days that count as recently added, whatever day it is.
    first_film = datetime.now(UTC) - timedelta(days=28)
    for i in range(MOVIES):
        conn.execute(
            "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
            " added_at, file_path, file_size_bytes, year)"
            " VALUES (?, ?, 'movie', 1, ?, ?, ?, 1000000, ?)",
            (
                _movie_key(i),
                f"Film {i}",
                _movie_key(i),
                (first_film + timedelta(days=i % 28)).isoformat(),
                f"/media/films/Film {i}.mkv",
                2000 + i % 25,
            ),
        )
    for i in range(SHOWS):
        conn.execute(
            "INSERT INTO media_items (id, title, media_type, show_title, season_number,"
            " plex_library_id, plex_rating_key, show_rating_key, added_at, file_path,"
            " file_size_bytes, year)"
            " VALUES (?, 'Season 1', 'tv_season', ?, 1, 2, ?, ?, ?, ?, 1000000, 2020)",
            (
                _season_key(i),
                f"Show {i}",
                _season_key(i),
                _show_key(i),
                f"2026-10-{1 + i % 28:02d}T12:00:00+00:00",
                f"/media/shows/Show {i}/Season 1",
            ),
        )
    people = {}
    for name, role in (("amy", "admin"), ("bob", "viewer")):
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at, role)"
            " VALUES (?, 'x', '2026-01-01', ?)",
            (name, role),
        )
        people[name] = create_session(conn, name)
    conn.commit()
    conn.close()
    return people


def main() -> None:
    data_dir, port = Path(sys.argv[1]), int(sys.argv[2])
    secret_key = secrets.token_hex(32)
    os.environ.update(
        {
            "MEDIAMAN_SECRET_KEY": secret_key,
            "MEDIAMAN_DATA_DIR": str(data_dir),
            "MEDIAMAN_PORT": str(port),
            "MEDIAMAN_BIND_HOST": "127.0.0.1",
            "MEDIAMAN_ENGINE": "off",
            "MEDIAMAN_ALLOWED_HOSTS": "127.0.0.1",
            "MEDIAMAN_TRUSTED_PROXIES": TRUSTED_PEER,
        }
    )
    escaped = data_dir / "escaped.log"
    escaped.touch()
    _guard_sockets(escaped)
    _install_fakes(escaped)
    people = _seed(data_dir, secret_key)
    (data_dir / "people.json").write_text(json.dumps(people))

    import uvicorn

    from mediaman import app as mediaman_app
    from mediaman.main import behind_proxies

    # No scans or jobs: the library is seeded, and they would only add requests to count.
    mediaman_app.bootstrap_scheduling = lambda _app, _config: False
    app = mediaman_app.create_app()
    app.add_middleware(ServingMarker)
    uvicorn.run(
        behind_proxies(app, TRUSTED_PEER),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
