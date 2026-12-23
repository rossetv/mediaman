"""What a viewer may fetch never names the download client: only an admin can put it right."""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.config import Config
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import coming_up, requested, strip, titles
from mediaman.domain.downloads.queue import _reset_previous_queue
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    CLIENT_NOT_ANSWERING,
    CLIENT_PAUSED,
    EpisodeRef,
    Health,
    QueueStatus,
    Release,
    TitleKey,
)
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.problems import Problem
from mediaman.domain.library.catalog import clear_library_index
from mediaman.main import create_app
from mediaman.platform.db import set_connection
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from tests.unit.web.test_viewer_route_enumeration import _VIEWER_MAY_REACH

FILM, SHOW = TitleKey("movie", 501), TitleKey("tv", 601)
# A stream, a picture, or what another person or a TV holds the key to: no words of downloads.
_WITHOUT_WORDS = re.compile(
    r"/stream/|/cast/|/img/|/thumb/|/poster|/avatars?|/tv/device/|/tvs|/oauth/|/healthz|/readyz"
)
# What stands for each part of an address, for the film and for the show that are on their way.
_PARTS = {
    "ref": ("tmdb-movie-501", "tmdb-tv-601"),
    "name": ("paper-lanterns-501", "salt-road-601"),
    "season": ("season-1",),
    "number": ("1",),
    "media_type": ("movie", "tv"),
    "tmdb_id": ("501", "601"),
    "kind": ("movie", "tv"),
    "key": ("movie-501", "tv-601"),
    "row": ("library", "asked"),
}


@pytest.fixture
def engine(monkeypatch):
    def clear():
        _reset_previous_queue()
        strip.shared.clear()
        titles.reset()
        coming_up.forget()
        clear_library_index()

    clear()
    fake = FakeEngine(now=now_utc() - timedelta(minutes=1))
    fake.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    past = date(2026, 1, 1)
    fake.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [past, past]})
    for key, name, episodes in (
        (FILM, "Paper.Lanterns", ()),
        (SHOW, "Salt.Road", (EpisodeRef(1, 1),)),
    ):
        fake.add_title(key)
        fake.offer(Release(key, name, 1, "Indexer A", name, "1080p", 1000, 1, episodes=episodes))
    fake.run_searches()
    monkeypatch.setattr(current, "_published", [fake])
    yield fake
    clear()


@pytest.fixture
def viewer(conn, monkeypatch, engine, secret_key, tmp_path):
    # Not create_user: hashing a password takes a second.
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('guest', 'x', 'viewer', '2026-01-01')"
    )
    for key in (FILM, SHOW):
        requested.record(conn, "guest", key.kind, key.tmdb_id, now_utc() - timedelta(days=1))
    set_connection(conn)
    app = create_app()
    app.state.config = Config(secret_key=secret_key, data_dir=str(tmp_path))
    app.state.db = conn
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    client = TestClient(app, raise_server_exceptions=False)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "guest"))
    return client


def _refs(engine):
    return [q.ref for q in engine.queue() if q.status is not QueueStatus.SEARCHING]


def _each(engine, do):
    for ref in _refs(engine):
        do(ref)


def _stopped(engine, monkeypatch, code, text):
    engine.pause_client() if code == "nzbget_paused" else engine.set_trouble(None)
    said = Health((text,), (Problem(code, "stop", "get", "nzbget", text),))
    monkeypatch.setattr(engine, "health", lambda: said)


HOW = {
    "each paused by itself": lambda e, m: _each(e, e.pause),
    "all of it paused": lambda e, m: _stopped(e, m, "nzbget_paused", CLIENT_PAUSED),
    "not answering": lambda e, m: _stopped(e, m, "nzbget_down", CLIENT_NOT_ANSWERING),
    "stuck": lambda e, m: _each(e, lambda ref: e.hold(ref, "NZBGet could not unpack it")),
    "failed": lambda e, m: _each(e, lambda ref: e.fail(ref, "NZBGet deleted it")),
}


def _addresses():
    for method, template in sorted(_VIEWER_MAY_REACH):
        if method != "GET" or _WITHOUT_WORDS.search(template):
            continue
        for n in (0, 1):
            yield re.sub(
                r"\{([^}]+)\}",
                lambda part, n=n: (_PARTS.get(part[1], ("1",)) * 2)[n],
                template,
            )
    for asked in ("?q=paper", "?q=salt"):
        yield from (f"{p}{asked}" for p in ("/api/search", "/api/watch/search", "/search"))
    yield "/api/download/status?service=radarr&tmdb_id=501"


@pytest.mark.parametrize("how", HOW)
def test_no_answer_to_a_viewer_names_the_download_client(viewer, engine, monkeypatch, how):
    HOW[how](engine, monkeypatch)
    read, named = 0, {}
    for address in dict.fromkeys(_addresses()):
        answer = viewer.get(address, follow_redirects=False)
        read += answer.status_code == 200
        found = re.search(r".{0,60}nzbget.{0,40}", answer.text, re.I | re.S)
        if found:
            named[address] = found[0]

    assert named == {}
    # The answers that tell of downloads were among them.
    told = viewer.get("/api/downloads/strip").json()
    assert read > 20 and {i["title"] for i in told["items"]} == {"Paper Lanterns", "Salt Road"}
