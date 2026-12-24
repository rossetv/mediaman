"""Tests for the hover routes: who may preview what, from where, and what it leaves behind."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import requests
from defusedxml.ElementTree import fromstring

from mediaman.domain.engine.library import plex_match
from mediaman.domain.library.metadata import plex_hover, plex_stream
from mediaman.domain.library.metadata.plex_hover import init_hover_streams
from mediaman.domain.library.metadata.plex_stream import StreamManager
from mediaman.domain.library.metadata.plex_watch import (
    PlexItem,
    PlexItemNotFound,
    PlexWatch,
)
from mediaman.web.middleware.viewer_guard import ViewerGuardMiddleware
from mediaman.web.repository.watch_progress import save_progress
from mediaman.web.routes.watch import hover_api
from tests.unit.domain.library.metadata.test_plex_hover import PLEX_URL, TOKEN, HoverPlex

HOVER_ID = "h" * 22
PLAYLIST = f"/api/watch/hover/{HOVER_ID}/index.m3u8"
SEGMENT = f"/api/watch/hover/{HOVER_ID}/seg/00000.ts"
STOP = f"/api/watch/hover/{HOVER_ID}/stop"


def _item(key: str) -> PlexItem:
    """1xx movies of a scanned library, 2xx a show, 3xx a movie elsewhere, else unknown."""
    if key.startswith("1"):
        return PlexItem("movie", key, "Film", "", 2020, 6000, "1", None, True)
    if key.startswith("2"):
        return PlexItem("show", key, "Show", "", None, 0, "1", None, False)
    if key.startswith("3"):
        return PlexItem("movie", key, "Elsewhere", "", 2020, 6000, "9", None, False)
    raise PlexItemNotFound("Item not found in Plex")


@pytest.fixture
def plex(monkeypatch) -> HoverPlex:
    fake = HoverPlex()
    monkeypatch.setattr(
        plex_stream,
        "resolve_safe_outbound_url",
        lambda url, **kwargs: (True, "plex.test", ("203.0.113.5",)),
    )
    monkeypatch.setattr(plex_hover, "_hovers", None)
    init_hover_streams(StreamManager(lambda: (PLEX_URL, TOKEN), session=fake))
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks=False: _item(key))
    monkeypatch.setattr(
        PlexWatch,
        "item_node",
        lambda self, key: fromstring('<Video><Media><Part file="/films/a.mkv"/></Media></Video>'),
    )
    return fake


@pytest.fixture
def app(app_factory, conn, plex):
    for key, value in (
        ("plex_url", PLEX_URL),
        ("plex_token", TOKEN),
        ("plex_libraries", '["1"]'),
    ):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES (?, ?, 0, datetime('now'))",
            (key, value),
        )
    conn.commit()
    return app_factory(hover_api.router, conn=conn)


@pytest.fixture
def alice(app, conn, authed_client):
    return authed_client(app, conn, username="alice")


@pytest.fixture
def bob(app, conn, authed_client):
    return authed_client(app, conn, username="bob")


def _start(client, rating_key: str = "101", resume: bool = True, hover_id: str = HOVER_ID):
    body = {"id": hover_id, "rating_key": rating_key, "resume": resume}
    return client.post("/api/watch/hover", json=body)


def _saved(conn, position_s: float) -> None:
    save_progress(
        conn,
        username="alice",
        rating_key="101",
        media_item_id="101",
        show_rating_key=None,
        position_s=position_s,
        duration_s=6000,
        played_s=position_s,
        now=datetime(2026, 3, 1, 12, tzinfo=UTC),
    )


def test_a_hover_plays_through_mediaman_and_stops_on_plex(alice, plex):
    resp = _start(alice)

    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "playlist": PLAYLIST, "start_s": 0}
    playlist = alice.get(PLAYLIST)
    assert playlist.headers["cache-control"] == "no-store"
    segment = alice.get(SEGMENT)
    assert segment.content == b"video bytes"
    assert segment.headers["cache-control"] == "no-store, no-transform"
    for answer in (resp.text, playlist.text):
        assert TOKEN not in answer and "plex.test" not in answer and "mediaman-" not in answer
    assert alice.post(STOP).status_code == 204
    plex_hover.get_hover_streams().wait(5)
    assert plex.open == set()
    assert alice.get(PLAYLIST).status_code == 410


@pytest.mark.parametrize(
    ("saved_s", "resume", "start_s"),
    [(None, True, 0), (2400.5, False, 2400.5), (20, True, 20), (20, False, 0), (5900, True, 0)],
    ids=["never started", "resume", "just begun, resumed", "just begun", "watched"],
)
def test_a_hover_starts_where_a_play_would(alice, conn, plex, saved_s, resume, start_s):
    if saved_s is not None:
        _saved(conn, saved_s)

    assert _start(alice, resume=resume).json()["start_s"] == start_s
    assert plex.calls[0][1]["offset"] == str(int(start_s))


def test_watching_a_hover_saves_nothing(alice, conn, plex):
    _saved(conn, 2400)
    before = [tuple(r) for r in conn.execute("SELECT * FROM watch_progress")]

    _start(alice)
    alice.get(SEGMENT)
    alice.post(STOP, json={"position_s": 3000, "played_s": 600})

    assert [tuple(r) for r in conn.execute("SELECT * FROM watch_progress")] == before


@pytest.mark.parametrize("rating_key", ["201", "301", "999"])
def test_only_a_title_the_person_could_play_is_previewed(alice, plex, rating_key):
    assert _start(alice, rating_key).status_code == 404
    assert plex.calls == []


def test_a_file_of_another_title_is_not_previewed(alice, plex, monkeypatch):
    monkeypatch.setattr(plex_match, "plays_another_title", lambda *args: True)

    assert _start(alice).status_code == 422
    assert plex.calls == []


def test_another_persons_hover_is_gone_and_its_id_taken(alice, bob, plex):
    _start(alice)

    assert bob.get(PLAYLIST).status_code == 410
    assert bob.get(SEGMENT).status_code == 410
    assert bob.post(STOP).status_code == 204
    assert _start(bob).status_code == 409
    assert alice.get(PLAYLIST).status_code == 200


def test_a_stop_before_its_start_keeps_the_start_from_opening(alice, plex):
    assert alice.post(STOP).status_code == 204

    assert _start(alice).status_code == 410
    assert plex.calls == []


def test_the_fourth_persons_hover_is_refused(app, conn, authed_client, plex):
    answers = [
        _start(authed_client(app, conn, username=f"person{n}"), hover_id=str(n) * 22).status_code
        for n in range(4)
    ]

    assert answers == [200, 200, 200, 429]


def test_a_hover_says_nothing_of_plex_when_it_is_down(alice, plex, monkeypatch):
    def refuse(method, url, **kwargs):
        raise requests.ConnectionError(f"cannot connect to {url}?X-Plex-Token={TOKEN}")

    monkeypatch.setattr(plex, "request", refuse)

    resp = _start(alice)

    assert resp.status_code == 502
    assert TOKEN not in resp.text and "plex.test" not in resp.text


@pytest.mark.parametrize(
    "body",
    [
        {"id": "short", "rating_key": "101", "resume": True},
        {"id": "h" * 21 + "/", "rating_key": "101", "resume": True},
        {"id": HOVER_ID, "rating_key": "../1", "resume": True},
    ],
)
def test_a_malformed_start_is_refused(alice, plex, body):
    assert alice.post("/api/watch/hover", json=body).status_code == 422
    assert plex.calls == []


def test_a_viewer_account_may_hover(app, conn, authed_client, plex):
    app.add_middleware(ViewerGuardMiddleware)
    viewer = authed_client(app, conn, username="viewer")
    conn.execute("UPDATE admin_users SET role = 'viewer' WHERE username = 'viewer'")
    conn.commit()

    assert _start(viewer).status_code == 200
    assert viewer.get(PLAYLIST).status_code == 200
    assert viewer.get(SEGMENT).status_code == 200
    assert viewer.post(STOP).status_code == 204
