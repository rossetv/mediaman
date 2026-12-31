"""Tests for the Watch stream and progress API, against a fake Plex."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import inspect
import json
import logging
import threading
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import urlsplit

import defusedxml.ElementTree as ET
import pytest
import requests
from fastapi.routing import iter_route_contexts

from mediaman.app import _start_stream_reaper, create_app
from mediaman.config import Config
from mediaman.domain.engine.library import store
from mediaman.domain.library.metadata import plex_stream
from mediaman.domain.library.metadata.plex_hover import HoverStreams
from mediaman.domain.library.metadata.plex_level import Levelled
from mediaman.domain.library.metadata.plex_quality import Decodes
from mediaman.domain.library.metadata.plex_stream import StreamManager
from mediaman.domain.library.metadata.plex_watch import (
    PlexChapter,
    PlexItem,
    PlexItemNotFound,
    PlexMarker,
    PlexMedia,
    PlexUnavailable,
    PlexWatch,
)
from mediaman.domain.library.scanner.repository.media_items import upsert_media_item
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository import track_choices
from mediaman.web.repository.watch_progress import save_progress, unmark_watched
from mediaman.web.routes.watch import stream_api

_real_get_item = PlexWatch.get_item

PLEX_HOST = "plex-lan.example.test"
PLEX_URL = f"http://{PLEX_HOST}:32400"
TOKEN = "tok-Zq81-only-in-tests"
TRANSCODE = "/video/:/transcode/universal"

CHILD_PLAYLIST = (
    "#EXTM3U\n"
    "#EXT-X-TARGETDURATION:8\n"
    f"# served by {PLEX_URL}/?X-Plex-Token={TOKEN}\n"
    "#EXTINF:8.0,\n"
    "00000.ts\n"
    "#EXT-X-ENDLIST\n"
)

MEDIA = "<Video><Media><Part>%s</Part></Media></Video>"

PART_ID = "31415926"

NO_STORE = "no-store, no-transform"


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status_code = status
        self.headers: dict[str, str] = {}
        self._body = body

    def iter_content(self, chunk_size: int = 65536):
        yield self._body

    def close(self) -> None:
        pass


class FakePlex:
    """Just enough of Plex's universal transcoder for a stream to start and play."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.unreachable = False
        self.video_decision = "copy"
        #: The item's audio and subtitle streams, as Plex lists them in its metadata.
        self.streams = ""
        #: Whether the decision plays the audio track asked for.
        self.knows_tracks = True
        #: Whether Plex refuses to change a part's selected tracks.
        self.refuses_puts = False
        self.refusal = ""
        #: How many of the decisions to come are answered 400.
        self.refusals = 0

    def request(self, method, url, *, params=None, headers=None, **kwargs):
        self.calls.append({"path": urlsplit(url).path, "params": dict(params or {})})
        if self.unreachable:
            raise requests.ConnectionError(f"cannot connect to {url}?X-Plex-Token={TOKEN}")
        path = urlsplit(url).path
        session = (params or {}).get("session")
        if method == "PUT" and self.refuses_puts:
            return FakeResponse(403)
        if path == f"{TRANSCODE}/start.m3u8":
            return FakeResponse(200, f"#EXTM3U\nsession/{session}/base/index.m3u8\n".encode())
        if path == f"{TRANSCODE}/decision" and self.refusals:
            self.refusals -= 1
            return FakeResponse(400)
        if path == f"{TRANSCODE}/decision":
            stream = f'<Stream streamType="1" decision="{self.video_decision}"/>'
            if "audioStreamID" in (params or {}) and self.knows_tracks:
                stream += f'<Stream id="{params["audioStreamID"]}" streamType="2" selected="1"/>'
            if "subtitleStreamID" in (params or {}):
                stream += (
                    f'<Stream id="{params["subtitleStreamID"]}" streamType="3" decision="burn"/>'
                )
            body = f"<MediaContainer {self.refusal}>{MEDIA % stream}</MediaContainer>"
            return FakeResponse(200, body.encode())
        if path.endswith("/base/index.m3u8"):
            return FakeResponse(200, CHILD_PLAYLIST.encode())
        if path.endswith("/base/00000.ts"):
            return FakeResponse(200, b"video bytes")
        return FakeResponse(200, b"<MediaContainer/>")

    def session_ids(self) -> set[str]:
        return {c["params"]["session"] for c in self.calls if "session" in c["params"]}


def _item(key: str) -> PlexItem:
    """Plex items by key: 1xx movies, 2xx episodes of season 200 of show 199, 3xx elsewhere."""
    if key == "199":
        return PlexItem("show", key, "Show", "", None, 0, "1", None)
    if key.startswith("1"):
        return PlexItem("movie", key, "Film", "", 2020, 6000, "1", None)
    if key == "400":
        return PlexItem(
            "movie",
            key,
            "Detailed",
            "",
            2020,
            6000,
            "1",
            None,
            media=PlexMedia(1920, 800, "1080", 11000, True, PART_ID, "987654321", True),
            markers=(PlexMarker("intro", 5.0, 65.5, False),),
            chapters=(PlexChapter("One", 0.0, 600.0),),
        )
    if key.startswith("2"):
        return PlexItem(
            "episode",
            key,
            "Episode",
            "",
            None,
            1500,
            "1",
            None,
            parent_rating_key="200",
            grandparent_rating_key="199",
        )
    if key.startswith("3"):
        return PlexItem("movie", key, "Elsewhere", "", 2020, 6000, "9", None)
    if key.startswith("5"):
        raise PlexUnavailable("Plex could not be reached")
    raise PlexItemNotFound("Item not found in Plex")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def plex(monkeypatch, clock) -> FakePlex:
    fake = FakePlex()
    monkeypatch.setattr(
        plex_stream,
        "resolve_safe_outbound_url",
        lambda url, **kwargs: (True, PLEX_HOST, ("203.0.113.5",)),
    )
    monkeypatch.setattr(
        plex_stream,
        "_manager",
        StreamManager(lambda: (PLEX_URL, TOKEN), session=fake, clock=clock),
    )
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks: _item(key))
    monkeypatch.setattr(
        PlexWatch,
        "_metadata",
        lambda self, key, query="": (None, ET.fromstring(MEDIA % fake.streams)),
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
    return app_factory(stream_api.router, conn=conn)


@pytest.fixture
def alice(app, conn, authed_client):
    return authed_client(app, conn, username="alice")


@pytest.fixture
def bob(app, conn, authed_client):
    return authed_client(app, conn, username="bob")


def _start(client, rating_key: str = "101", quality: str = "best"):
    return client.post("/api/watch/stream", json={"rating_key": rating_key, "quality": quality})


def test_a_player_that_takes_gzip_gets_the_playlist_gzipped(alice):
    url = _start(alice).json()["playlist"]
    plain = alice.get(url, headers={"Accept-Encoding": "identity"})
    packed = alice.get(url, headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in plain.headers
    assert packed.headers["content-encoding"] == "gzip"
    assert packed.text == plain.text


def test_an_ask_whose_title_took_plex_too_long_gives_up_before_the_proxy_does(
    alice, plex, clock, monkeypatch
):
    def slow(self, key, marks):
        clock.now += plex_stream.ASK_DEADLINE_SECONDS
        return _item(key)

    monkeypatch.setattr(PlexWatch, "get_item", slow)
    resp = _start(alice)
    assert (resp.status_code, resp.json()) == (502, {"ok": False, "error": "unreachable"})
    assert not any(c["path"] == f"{TRANSCODE}/decision" for c in plex.calls)


def _hover(rating_key: str, stopped: bool = False) -> None:
    """A hover of carol's, stopped again where she has left it."""
    hovers = HoverStreams(plex_stream._manager)
    with hovers.starting("carol", "h" * 22) as hover:
        hovers.open(hover, rating_key, 40, hovers.now() + 8)
    if stopped:
        hovers.stop("carol", "h" * 22)


@pytest.mark.parametrize("stopped", [False, True], ids=["still playing", "just stopped"])
def test_a_play_refused_once_beside_a_hover_of_its_title_is_still_the_original_for_all(
    alice, bob, plex, clock, stopped
):
    _hover("400", stopped)
    plex.refusals = 1

    first = _start(alice, "400", "original").json()
    clock.now += 40
    second = _start(bob, "400", "original").json()

    for answer in (first, second):
        assert (answer["quality"], answer["original_why"]) == ("original", None)


def test_a_refusal_with_no_hover_of_the_title_is_believed_and_remembered(alice, bob, plex):
    _hover("101")
    plex.refusals = 1

    first = _start(alice, "400", "original").json()
    second = _start(bob, "400", "original").json()

    for answer in (first, second):
        assert answer["original_why"] == "plex_converts"
        assert answer["quality"] != "original"


def _stream(client, rating_key: str = "101") -> str:
    resp = _start(client, rating_key)
    assert resp.status_code == 200, resp.text
    return resp.json()["stream_id"]


def _progress_rows(conn) -> list[dict]:
    rows = conn.execute("SELECT * FROM watch_progress").fetchall()
    return [dict(r) for r in rows]


def test_a_subtitle_plex_selected_by_itself_is_not_burned_into_the_players_stream(alice, plex):
    # Plex selects a forced signs track in another language than the audio; nobody picked it.
    plex.streams = (
        '<Stream id="21" streamType="2" languageCode="eng" selected="1"/>'
        '<Stream id="31" streamType="3" languageCode="jpn" forced="1" selected="1"/>'
    )
    assert _start(alice).status_code == 200
    asked = [c["params"] for c in plex.calls if "subtitles" in c["params"]]
    assert asked and {p["subtitles"] for p in asked} == {"none"}
    assert not any("subtitleStreamID" in p for p in asked)


def test_the_players_stream_plays_the_persons_default_audio_and_subtitles(alice, conn, plex):
    conn.execute("UPDATE admin_users SET audio_lang = 'de', subtitle_lang = 'en'")
    conn.commit()
    plex.streams = (
        '<Stream id="21" streamType="2" languageCode="eng" selected="1"/>'
        '<Stream id="22" streamType="2" languageCode="ger"/>'
        '<Stream id="31" streamType="3" languageCode="eng"/>'
    )
    started = _start(alice).json()
    asked = [c["params"] for c in plex.calls if "subtitles" in c["params"]]
    assert {(p["audioStreamID"], p["subtitleStreamID"], p["subtitles"]) for p in asked} == {
        ("22", "31", "burn")
    }
    assert (started["audio"], started["subtitle"]) == ("22", "31")
    assert [t["id"] for t in started["audio_tracks"]] == ["21", "22"]


def test_tracks_plex_will_not_play_give_way_to_its_own_rather_than_no_picture(alice, conn, plex):
    conn.execute("UPDATE admin_users SET audio_lang = 'de'")
    conn.commit()
    plex.knows_tracks = False
    plex.streams = (
        '<Stream id="21" streamType="2" languageCode="eng" selected="1"/>'
        '<Stream id="22" streamType="2" languageCode="ger"/>'
    )
    resp = _start(alice)
    assert resp.status_code == 200
    assert resp.json()["audio"] == "21"
    decisions = [c["params"] for c in plex.calls if c["path"] == f"{TRANSCODE}/decision"]
    assert [d.get("audioStreamID") for d in decisions] == ["22", None]


def test_tracks_plex_refuses_to_select_give_way_to_its_own_and_the_answer_says_so(
    alice, conn, plex, monkeypatch
):
    conn.execute("UPDATE admin_users SET audio_lang = 'de'")
    conn.commit()
    plex.refuses_puts = True
    streams = (
        '<Stream id="21" streamType="2" languageCode="eng" selected="1"/>'
        '<Stream id="22" streamType="2" languageCode="ger"/>'
    )
    node = ET.fromstring(f'<Video><Media><Part id="77">{streams}</Part></Media></Video>')
    monkeypatch.setattr(PlexWatch, "_metadata", lambda self, key, query="": (None, node))

    resp = _start(alice)

    assert resp.status_code == 200
    assert resp.json()["audio"] == "21"
    assert [c["params"] for c in plex.calls if c["path"] == "/library/parts/77"] == [
        {"audioStreamID": "22"}
    ]
    decisions = [c["params"] for c in plex.calls if c["path"] == f"{TRANSCODE}/decision"]
    assert [d.get("audioStreamID") for d in decisions] == [None]
    # The selection the route read served: Plex's metadata was not read again.
    assert not any(c["path"].startswith("/library/metadata/") for c in plex.calls)


def test_started_stream_plays_through_mediaman_with_no_store_headers(alice, plex):
    resp = _start(alice)
    assert resp.status_code == 200
    stream_id = resp.json()["stream_id"]
    assert resp.json()["playlist"] == f"/api/watch/stream/{stream_id}/index.m3u8"

    playlist = alice.get(resp.json()["playlist"])
    assert playlist.status_code == 200
    assert playlist.headers["content-type"] == "application/vnd.apple.mpegurl"
    assert "seg/00000.ts" in playlist.text.splitlines()

    segment = alice.get(f"/api/watch/stream/{stream_id}/seg/00000.ts")
    assert segment.status_code == 200
    assert segment.content == b"video bytes"
    assert segment.headers["content-type"] == "video/mp2t"
    assert playlist.headers["cache-control"] == "no-store"
    assert segment.headers["cache-control"] == NO_STORE
    for r in (playlist, segment):
        assert r.headers["x-accel-buffering"] == "no"


@pytest.mark.parametrize(
    "rating_key",
    ["301", "199", "999"],
    ids=["outside the scanned libraries", "a show", "unknown to plex"],
)
def test_start_refuses_anything_but_a_movie_or_episode_in_the_scanned_libraries(
    alice, plex, rating_key
):
    resp = _start(alice, rating_key)
    assert resp.status_code == 404
    assert plex.calls == []


@pytest.mark.parametrize(
    "body",
    [
        {"rating_key": "101", "quality": "ultra"},
        {"rating_key": "../101", "quality": "best"},
        {"rating_key": "101"},
    ],
    ids=["unknown quality", "non-numeric key", "no quality"],
)
def test_start_refuses_a_malformed_request(alice, plex, body):
    assert alice.post("/api/watch/stream", json=body).status_code == 422
    assert plex.calls == []


def test_start_accepts_a_numeric_rating_key(alice):
    resp = alice.post("/api/watch/stream", json={"rating_key": 101, "quality": "low"})
    assert resp.status_code == 200


def test_start_answers_429_past_the_stream_limit(alice):
    for key in ("101", "102", "103"):
        _stream(alice, key)
    resp = _start(alice, "104")
    assert resp.status_code == 429
    assert resp.json()["error"] == "too_many_streams"


def test_start_says_not_set_up_when_plex_has_no_token(alice, conn, plex):
    conn.execute("DELETE FROM settings WHERE key = 'plex_token'")
    conn.commit()
    resp = _start(alice)
    assert resp.status_code == 503
    assert resp.json()["error"] == "not_set_up"


@pytest.mark.parametrize(
    ("tmdb_in_plex", "fetched", "error"),
    [(7002, True, "another_title"), (7001, True, None), (None, True, None), (7002, False, None)],
    ids=["another title's", "its own", "no id in Plex", "a file mediaman did not fetch"],
)
def test_a_file_fetched_for_one_title_does_not_play_as_the_one_plex_takes_it_for(
    alice, conn, plex, monkeypatch, tmdb_in_plex, fetched, error
):
    now = "2026-03-01T12:00:00+00:00"
    root = store.add_root_folder(conn, "tv", "/tv", now)
    show = store.add_series(
        conn, tmdb_id=7001, title="Harbour Lights", now=now, year=2001,
        root_folder_id=root, path="Harbour Lights",
    )  # fmt: skip
    episode = store.add_episode(conn, show, 1, 1)
    grab = (
        conn.execute(
            "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state,"
            " state_since, created_at, updated_at)"
            " VALUES ('t1', 'tv', ?, 'r', 'request', 'imported', ?, ?, ?)",
            (show, now, now, now),
        ).lastrowid
        if fetched
        else None
    )
    store.add_episode_file(conn, episode, "Season 1/one.mkv", now, imported_from_grab_id=grab)
    path = "/tv/Harbour Lights/Season 1/one.mkv"
    upsert_media_item(
        conn,
        item={
            "plex_rating_key": "200", "title": "Harbour Lights", "season_number": 1,
            "show_rating_key": "199", "tmdb_id": tmdb_in_plex,
            "tracked_files": [{"path": path, "size": 1}],
        },
        library_id="1", media_type="tv", import_date=now,
    )  # fmt: skip
    conn.commit()
    node = ET.fromstring(f'<Video><Media><Part file="{path}"/></Media></Video>')
    monkeypatch.setattr(PlexWatch, "_metadata", lambda self, key, query="": (None, node))

    resp = _start(alice, "201")

    assert (resp.status_code, resp.json().get("error")) == (422 if error else 200, error)
    if error:
        assert not [c for c in plex.calls if c["path"].startswith(TRANSCODE)]


@pytest.mark.parametrize(
    ("why", "error"),
    [
        (
            "File is unplayable. DoVi (Profile 5) color space is not supported.",
            "unplayable_dolby_vision_5",
        ),
        ("", "unplayable"),
    ],
)
def test_start_says_plex_cannot_play_the_file_without_starting_it(alice, plex, why, error):
    plex.refusal = (
        f'generalDecisionCode="2000" transcodeDecisionCode="2003" transcodeDecisionText="{why}"'
    )
    resp = _start(alice)
    assert (resp.status_code, resp.json()["error"]) == (422, error)
    assert "DoVi" not in resp.text
    assert not [c for c in plex.calls if c["path"] == f"{TRANSCODE}/start.m3u8"]


@pytest.mark.parametrize("where", ["item lookup", "transcoder"])
def test_start_says_unreachable_when_plex_fails(alice, plex, where):
    if where == "transcoder":
        plex.unreachable = True
    resp = _start(alice, "501" if where == "item lookup" else "101")
    assert resp.status_code == 502
    assert resp.json()["error"] == "unreachable"


def test_another_users_stream_is_gone_exactly_like_an_unknown_one(alice, bob):
    stream_id = _stream(alice)
    unknown = bob.get("/api/watch/stream/no-such-stream/index.m3u8")
    assert unknown.status_code == 410
    for resp in (
        bob.get(f"/api/watch/stream/{stream_id}/index.m3u8"),
        bob.get(f"/api/watch/stream/{stream_id}/seg/00000.ts"),
        bob.post(
            "/api/watch/progress",
            json={"stream_id": stream_id, "position_s": 10, "played_s": 10},
        ),
    ):
        assert resp.status_code == 410
        assert resp.content == unknown.content
        assert resp.headers["cache-control"] == NO_STORE
    assert alice.get(f"/api/watch/stream/{stream_id}/index.m3u8").status_code == 200


def test_bad_segment_name_is_404(alice):
    stream_id = _stream(alice)
    assert alice.get(f"/api/watch/stream/{stream_id}/seg/index.m3u8").status_code == 404


def test_stop_is_quiet_when_repeated_and_never_stops_someone_elses_stream(alice, bob):
    stream_id = _stream(alice)
    assert bob.post(f"/api/watch/stream/{stream_id}/stop").status_code == 204
    assert alice.get(f"/api/watch/stream/{stream_id}/index.m3u8").status_code == 200

    assert alice.post(f"/api/watch/stream/{stream_id}/stop").status_code == 204
    assert alice.post(f"/api/watch/stream/{stream_id}/stop").status_code == 204
    assert alice.get(f"/api/watch/stream/{stream_id}/index.m3u8").status_code == 410


def test_progress_is_saved_for_the_owner_with_item_season_and_duration_from_the_stream(
    alice, conn, clock
):
    stream_id = _stream(alice, "201")
    clock.now += 400
    resp = alice.post(
        "/api/watch/progress",
        json={"stream_id": stream_id, "position_s": 1400, "played_s": 400},
    )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "watched": True, "loud": "off"}
    [row] = _progress_rows(conn)
    assert row["username"] == "alice"
    assert row["rating_key"] == "201"
    assert row["media_item_id"] == "200"
    assert row["show_rating_key"] == "199"
    assert row["duration_s"] == 1500
    assert row["position_s"] == 1400
    assert row["credited_at"] is not None


@pytest.mark.parametrize(
    ("markers", "watched_from"),
    [
        ((("credits", 5000.0, True),), 5000),
        ((("credits", 5000.0, False),), 5400),
        ((("intro", 5000.0, True),), 5400),
        ((("credits", 3600.0, True),), 5400),
        ((("credits", 4200.0, True),), 5400),
        ((("credits", 4320.0, True),), 4320),
        ((("credits", 5700.0, True),), 5400),
        ((("credits", 4400.0, True), ("credits", 5000.0, True)), 5000),
        ((("credits", 4400.0, True), ("credits", 5000.0, False)), 4400),
        ((("credits", 4400.0, True), ("credits", 6000.0, True)), 4400),
    ],
    ids=[
        "final",
        "not final",
        "an intro",
        "at 60%",
        "at 70%",
        "at 72%",
        "past 90%",
        "two final",
        "a later one not final",
        "a later one at the end",
    ],
)
def test_a_title_is_watched_from_its_last_final_credits_or_ninety_percent(
    alice, monkeypatch, markers, watched_from
):
    item = replace(
        _item("101"), markers=tuple(PlexMarker(k, s, 6000.0, final) for k, s, final in markers)
    )
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks: item)
    stream_id = _stream(alice)

    answers = [
        alice.post(
            "/api/watch/progress",
            json={"stream_id": stream_id, "position_s": position, "played_s": 0},
        ).json()["watched"]
        for position in (watched_from - 10, watched_from)
    ]
    assert answers == [False, True]


def _post_played(client, stream_id: str, played_s: float):
    return client.post(
        "/api/watch/progress",
        json={"stream_id": stream_id, "position_s": 500, "played_s": played_s},
    )


def test_a_huge_played_time_sent_at_once_earns_no_credit(alice, conn):
    stream_id = _stream(alice)
    assert _post_played(alice, stream_id, 1e9).status_code == 200
    [row] = _progress_rows(conn)
    assert row["credited_at"] is None


def test_played_time_earned_before_a_restart_still_earns_credit(alice, conn, clock):
    first = _stream(alice)
    clock.now += 280
    _post_played(alice, first, 280)
    second = _stream(alice)  # the player restarts on 410 at its position
    clock.now += 20
    _post_played(alice, second, 300)
    [row] = _progress_rows(conn)
    assert row["credited_at"] is not None


@pytest.mark.parametrize("content_type", ["application/json", "text/plain;charset=UTF-8"])
def test_progress_accepts_a_beacon_body(alice, conn, content_type):
    stream_id = _stream(alice)
    body = json.dumps({"stream_id": stream_id, "position_s": 60.5, "played_s": 60})
    resp = alice.post("/api/watch/progress", content=body, headers={"Content-Type": content_type})
    assert resp.status_code == 200
    assert resp.json()["watched"] is False
    [row] = _progress_rows(conn)
    assert (row["rating_key"], row["media_item_id"], row["position_s"]) == ("101", "101", 60.5)


# Without a leveller, as here, a levelled stream is one that cannot be levelled.
@pytest.mark.parametrize(("on", "loud"), [(False, "off"), (True, "unavailable")])
def test_the_start_and_each_save_say_whether_the_stream_reduces_loud_sounds(alice, conn, on, loud):
    track_choices.set_reduces_loud(conn, "alice", on)
    started = _start(alice).json()
    saved = alice.post(
        "/api/watch/progress",
        json={"stream_id": started["stream_id"], "position_s": 60, "played_s": 60},
    )
    assert (started["loud"], saved.json()["loud"]) == (loud, loud)


def test_progress_on_another_users_stream_saves_nothing(alice, bob, conn):
    stream_id = _stream(alice)
    resp = bob.post(
        "/api/watch/progress",
        json={"stream_id": stream_id, "position_s": 5000, "played_s": 5000},
    )
    assert resp.status_code == 410
    assert _progress_rows(conn) == []


def test_stop_with_a_final_position_saves_it_then_stops(alice, conn, clock):
    stream_id = _stream(alice, "201")
    clock.now += 400
    body = json.dumps({"position_s": 1400, "played_s": 400})
    resp = alice.post(
        f"/api/watch/stream/{stream_id}/stop",
        content=body,
        headers={"Content-Type": "text/plain;charset=UTF-8"},
    )
    assert resp.status_code == 204
    [row] = _progress_rows(conn)
    assert (row["rating_key"], row["position_s"], row["duration_s"]) == ("201", 1400, 1500)
    assert row["credited_at"] is not None
    assert alice.get(f"/api/watch/stream/{stream_id}/index.m3u8").status_code == 410


_EARLIER = "2020-01-01T00:00:00+00:00"


def _saved_earlier(client, conn, clock, stream_id: str, position_s: float = 900.5) -> None:
    clock.now += 100
    place = {"stream_id": stream_id, "position_s": position_s, "played_s": 100}
    assert client.post("/api/watch/progress", json=place).status_code == 200
    conn.execute("UPDATE watch_progress SET updated_at = ?", (_EARLIER,))
    conn.commit()


@pytest.mark.parametrize("ended", ["live", "reaped", "restarted"])
def test_leaving_a_paused_player_does_not_count_as_playing(alice, conn, clock, ended):
    stream_id = _stream(alice, "201")
    _saved_earlier(alice, conn, clock, stream_id)
    if ended == "reaped":
        _reap_after_idle(clock)
    elif ended == "restarted":
        stream_id = _stream(alice, "201")

    alice.post(f"/api/watch/stream/{stream_id}/stop", json={"position_s": 900.5, "played_s": 100})

    [row] = _progress_rows(conn)
    assert row["updated_at"] == _EARLIER


def test_a_viewing_that_saved_nothing_leaves_the_place_held_from_before_as_it_was(
    alice, conn, clock
):
    save_progress(
        conn,
        username="alice",
        rating_key="201",
        media_item_id=None,
        show_rating_key=None,
        position_s=900.5,
        duration_s=1500,
        played_s=100,
        now=datetime(2020, 1, 1, tzinfo=UTC),
    )
    stream_id = _stream(alice, "201")

    alice.post(f"/api/watch/stream/{stream_id}/stop", json={"position_s": 900.5, "played_s": 0})

    [row] = _progress_rows(conn)
    assert row["updated_at"].startswith("2020-01-01")


def test_leaving_a_paused_player_keeps_a_mark_made_meanwhile(alice, conn, clock):
    stream_id = _stream(alice, "201")
    _saved_earlier(alice, conn, clock, stream_id)
    conn.execute("UPDATE watch_progress SET watched = 1")
    conn.commit()

    alice.post(f"/api/watch/stream/{stream_id}/stop", json={"position_s": 900.5, "played_s": 100})

    assert _progress_rows(conn)[0]["watched"] == 1


@pytest.mark.parametrize("ended", ["live", "reaped"])
def test_leaving_a_paused_player_keeps_a_not_watched_mark_made_meanwhile(alice, conn, clock, ended):
    stream_id = _stream(alice, "201")
    _saved_earlier(alice, conn, clock, stream_id, 1450.5)
    unmark_watched(conn, "alice", "episode", "201")
    if ended == "reaped":
        _reap_after_idle(clock)

    alice.post(f"/api/watch/stream/{stream_id}/stop", json={"position_s": 1450.5, "played_s": 100})

    [row] = _progress_rows(conn)
    assert (row["watched"], row["position_s"], row["seen_at"]) == (0, 0, None)


@pytest.mark.parametrize(
    ("position", "played"), [(950, 100), (900.5, 160)], ids=["moved", "played back to it"]
)
def test_a_final_stop_after_moving_or_playing_is_saved(alice, conn, clock, position, played):
    stream_id = _stream(alice, "201")
    _saved_earlier(alice, conn, clock, stream_id)
    clock.now += 60

    alice.post(
        f"/api/watch/stream/{stream_id}/stop", json={"position_s": position, "played_s": played}
    )

    [row] = _progress_rows(conn)
    assert (row["position_s"], row["updated_at"] > _EARLIER) == (position, True)


def test_stop_clamps_the_played_time_like_progress(alice, conn):
    stream_id = _stream(alice)
    alice.post(f"/api/watch/stream/{stream_id}/stop", json={"position_s": 500, "played_s": 1e9})
    [row] = _progress_rows(conn)
    assert row["credited_at"] is None


def test_stop_by_another_user_saves_nothing_and_leaves_the_stream(alice, bob, conn):
    stream_id = _stream(alice)
    resp = bob.post(
        f"/api/watch/stream/{stream_id}/stop", json={"position_s": 5000, "played_s": 5000}
    )
    assert resp.status_code == 204
    assert _progress_rows(conn) == []
    assert alice.get(f"/api/watch/stream/{stream_id}/index.m3u8").status_code == 200


def test_stop_with_a_bad_body_still_stops(alice, conn):
    stream_id = _stream(alice)
    resp = alice.post(f"/api/watch/stream/{stream_id}/stop", content="not json")
    assert resp.status_code == 204
    assert _progress_rows(conn) == []
    assert alice.get(f"/api/watch/stream/{stream_id}/index.m3u8").status_code == 410


def _reap_after_idle(clock) -> None:
    clock.now += plex_stream.IDLE_TIMEOUT_SECONDS + 1
    assert plex_stream.get_stream_manager().reap() == 1


def test_a_manager_given_no_saver_saves_no_place_a_tv_read_to(alice, conn):
    manager = plex_stream.get_stream_manager()
    stream_id = _stream(alice)
    read = plex_stream.SegmentRead(stream_id, "alice", by_tv=True)
    manager.claim_read(read)
    segment = manager.segment(read, "00000.ts")
    b"".join(segment.chunks)
    segment.close()
    manager.release_read(read)

    manager.end(stream_id, "alice")

    assert _progress_rows(conn) == []


def test_a_stop_arriving_after_the_reaper_still_saves_the_final_position(alice, conn, clock):
    stream_id = _stream(alice, "201")
    clock.now += 400
    assert alice.get(f"/api/watch/stream/{stream_id}/index.m3u8").status_code == 200
    _reap_after_idle(clock)
    resp = alice.post(
        f"/api/watch/stream/{stream_id}/stop", json={"position_s": 1400, "played_s": 400}
    )
    assert resp.status_code == 204
    [row] = _progress_rows(conn)
    assert (row["username"], row["rating_key"], row["position_s"]) == ("alice", "201", 1400)
    assert row["credited_at"] is not None


def test_a_progress_beacon_after_the_reaper_saves_and_still_says_gone(alice, conn, clock):
    stream_id = _stream(alice)
    _reap_after_idle(clock)
    resp = alice.post(
        "/api/watch/progress", json={"stream_id": stream_id, "position_s": 60, "played_s": 60}
    )
    assert resp.status_code == 410
    [row] = _progress_rows(conn)
    assert (row["rating_key"], row["position_s"]) == ("101", 60)


def test_a_reaped_stream_credits_no_played_time_past_its_last_use(alice, conn, clock):
    stream_id = _stream(alice)
    clock.now += 600
    plex_stream.get_stream_manager().reap()
    alice.post(f"/api/watch/stream/{stream_id}/stop", json={"position_s": 600, "played_s": 600})
    [row] = _progress_rows(conn)
    assert row["credited_at"] is None


def test_another_user_cannot_save_into_a_reaped_stream(alice, bob, conn, clock):
    stream_id = _stream(alice)
    _reap_after_idle(clock)
    bob.post(f"/api/watch/stream/{stream_id}/stop", json={"position_s": 500, "played_s": 500})
    bob.post(
        "/api/watch/progress", json={"stream_id": stream_id, "position_s": 500, "played_s": 500}
    )
    assert _progress_rows(conn) == []


def test_a_late_save_from_a_reaped_stream_never_overwrites_a_newer_stream_of_the_same_item(
    alice, conn, clock
):
    old_id = _stream(alice)
    _reap_after_idle(clock)
    new_id = _stream(alice)
    alice.post("/api/watch/progress", json={"stream_id": new_id, "position_s": 900, "played_s": 0})
    alice.post("/api/watch/progress", json={"stream_id": old_id, "position_s": 60, "played_s": 0})
    alice.post(f"/api/watch/stream/{old_id}/stop", json={"position_s": 60, "played_s": 0})
    [row] = _progress_rows(conn)
    assert row["position_s"] == 900


@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize(("newer_saved", "kept"), [(True, 900), (False, 60)])
def test_a_late_save_from_a_reaped_stream_gives_way_only_to_a_newer_one_that_saved(
    alice, conn, clock, newer_saved, kept, ended
):
    old_id = _stream(alice)
    _reap_after_idle(clock)
    new_id = _stream(alice)
    place = {"position_s": 900, "played_s": 0}
    if newer_saved:
        alice.post("/api/watch/progress", json={"stream_id": new_id, **place})
    if ended:
        alice.post(f"/api/watch/stream/{new_id}/stop")
    alice.post("/api/watch/progress", json={"stream_id": old_id, "position_s": 60, "played_s": 0})
    alice.post(f"/api/watch/stream/{old_id}/stop", json={"position_s": 60, "played_s": 0})
    [row] = _progress_rows(conn)
    assert row["position_s"] == kept


def test_a_stream_reaped_long_ago_saves_nothing(alice, conn, clock):
    stream_id = _stream(alice)
    _reap_after_idle(clock)
    clock.now += plex_stream.REAPED_KEEP_SECONDS + 1
    plex_stream.get_stream_manager().reap()
    alice.post(f"/api/watch/stream/{stream_id}/stop", json={"position_s": 60, "played_s": 60})
    assert _progress_rows(conn) == []


def test_no_response_or_log_line_reveals_plex_address_session_or_token(alice, bob, plex, caplog):
    caplog.set_level(logging.DEBUG)
    stream_id = _stream(alice)
    responses = [
        alice.get(f"/api/watch/stream/{stream_id}/index.m3u8"),
        alice.get(f"/api/watch/stream/{stream_id}/seg/00000.ts"),
        alice.post(
            "/api/watch/progress",
            json={"stream_id": stream_id, "position_s": 1, "played_s": 1},
        ),
        bob.get(f"/api/watch/stream/{stream_id}/index.m3u8"),
    ]
    plex.unreachable = True
    responses += [
        alice.get(f"/api/watch/stream/{stream_id}/index.m3u8"),
        alice.get(f"/api/watch/stream/{stream_id}/seg/00000.ts"),
        _start(alice, "102"),
        alice.post(f"/api/watch/stream/{stream_id}/stop"),
    ]
    assert [r.status_code for r in responses[4:7]] == [502, 502, 502]
    secrets = {TOKEN, PLEX_HOST, "32400", *plex.session_ids()}
    for resp in responses:
        seen = resp.text + json.dumps(dict(resp.headers))
        assert not [s for s in secrets if s in seen], resp.request.url
    assert not [s for s in secrets if s in caplog.text]


def test_reaper_keeps_running_after_a_failed_round_and_stops_on_shutdown():
    rounds: list[int] = []
    second_round = threading.Event()

    def reap() -> int:
        rounds.append(1)
        if len(rounds) == 1:
            raise RuntimeError("one bad round")
        second_round.set()
        return 0

    shutdown = _start_stream_reaper(reap, 0.001)
    assert second_round.wait(timeout=5)
    shutdown()
    assert not [t for t in threading.enumerate() if t.name == "watch-stream-reaper"]


def test_the_real_app_serves_watch_stream_and_account_routes():
    routes = {
        (method, route.path_format)
        for route in iter_route_contexts(create_app().routes)
        for method in route.methods or {"GET"}
    }
    assert {
        ("GET", "/watch"),
        ("GET", "/account"),
        ("POST", "/api/watch/stream"),
        ("GET", "/api/watch/stream/{stream_id}/index.m3u8"),
        ("GET", "/api/watch/stream/{stream_id}/seg/{name}"),
        ("POST", "/api/watch/stream/{stream_id}/stop"),
        ("POST", "/api/watch/progress"),
    } <= routes


def test_stop_runs_off_the_event_loop():
    """Stop does blocking Plex and SQLite work, so it must be a threadpool (plain def) handler."""
    assert not inspect.iscoroutinefunction(stream_api.stop_stream)


def test_a_viewers_beacon_reaches_progress_through_the_real_app(
    conn, secret_key, viewer_client, plex
):
    set_connection(conn)
    application = create_app()
    application.state.config = Config(secret_key=secret_key)
    application.state.db = conn
    client = viewer_client(application, conn)
    resp = client.post(
        "/api/watch/progress",
        content=json.dumps({"stream_id": "gone-stream", "position_s": 1, "played_s": 1}),
        headers={"Content-Type": "text/plain;charset=UTF-8", "Origin": "http://testserver"},
    )
    assert resp.status_code == 410


def test_start_says_what_the_title_offers(alice):
    body = _start(alice, "400", "auto").json()

    assert body["quality"] == "1080p-8000"
    assert [r["id"] for r in body["qualities"]][:3] == ["original", "auto", "1080p-10000"]
    assert body["markers"] == [{"kind": "intro", "start_s": 5.0, "end_s": 65.5, "final": False}]
    assert body["chapters"] == [
        {"title": "One", "start_s": 0.0, "end_s": 600.0, "has_thumb": False}
    ]
    assert body["previews"] == {"interval_s": 5, "count": 1200}


def test_start_of_a_title_without_details_offers_original_and_the_basic_three(alice):
    body = _start(alice).json()

    assert body["quality"] == "best"
    assert [r["id"] for r in body["qualities"]] == ["original", "best", "medium", "low"]
    assert (body["markers"], body["chapters"], body["previews"]) == ([], [], None)


def test_the_start_answer_holds_nothing_of_plex(alice, plex):
    text = _start(alice, "400").text

    for secret in (PART_ID, "987654321", "library", TOKEN, PLEX_HOST, *plex.session_ids()):
        assert secret not in text


def test_an_original_plex_stops_copying_plays_as_automatic_and_says_why(alice, plex):
    assert _start(alice, "400", "original").json()["quality"] == "original"
    plex.video_decision = "transcode"

    body = _start(alice, "400", "original").json()

    assert (body["quality"], body["original_why"]) == ("1080p-8000", "start_failed")
    assert body["qualities"][0]["id"] == "original"


def test_original_says_why_when_plex_would_convert_it(alice, plex):
    plex.video_decision = "transcode"

    body = _start(alice, "400", "original").json()

    assert (body["quality"], body["original_why"]) == ("1080p-8000", "plex_converts")
    assert body["qualities"][0]["id"] == "original"


def test_the_stream_remembers_where_its_preview_frames_are(alice, plex):
    stream_id = _start(alice, "400").json()["stream_id"]

    info = plex_stream.get_stream_manager().peek(stream_id, "alice").info
    assert info["preview"] == {"part_id": PART_ID, "part_size": "987654321", "count": 1200}


@pytest.mark.parametrize(
    "quality", [*plex_stream.QUALITY_PRESETS, "auto", "original"], ids=lambda q: q
)
def test_start_accepts_every_known_quality(alice, quality):
    assert _start(alice, "400", quality).status_code == 200


class HeldPlex:
    """Holds every segment at Plex until told to let go, and counts those it holds."""

    def __init__(self, plex, monkeypatch) -> None:
        self.held = 0
        self.most = 0
        self.arrived = threading.Semaphore(0)
        self.fail = False
        self._lock = threading.Lock()
        self._go = threading.Semaphore(0)
        self._request = plex.request
        monkeypatch.setattr(plex, "request", self.request)

    def request(self, method, url, **kwargs):
        if not urlsplit(url).path.endswith(".ts"):
            return self._request(method, url, **kwargs)
        with self._lock:
            self.held += 1
            self.most = max(self.most, self.held)
        self.arrived.release()
        assert self._go.acquire(timeout=5)
        with self._lock:
            self.held -= 1
        if self.fail:
            raise requests.ConnectionError("gone")
        return self._request(method, url, **kwargs)

    def let_go(self, n: int = 1) -> None:
        for _ in range(n):
            self._go.release()

    def wait_for(self, n: int) -> None:
        for _ in range(n):
            assert self.arrived.acquire(timeout=5)


@pytest.fixture
def held(plex, monkeypatch) -> HeldPlex:
    monkeypatch.setattr(stream_api, "_SLOT_POLL_SECONDS", 0.005)
    return HeldPlex(plex, monkeypatch)


@pytest.fixture
def pool():
    with ThreadPoolExecutor(8) as executor:
        yield executor


def _segment(client, stream_id: str):
    return client.get(f"/api/watch/stream/{stream_id}/seg/00000.ts")


def _until(condition) -> None:
    for _ in range(1000):
        if condition():
            return
        time.sleep(0.005)
    pytest.fail("never came true")


@pytest.mark.parametrize("at_once", [1, 2, 3], ids=["hls.js", "safari", "safari filling up"])
def test_a_player_fetching_ahead_is_never_refused_and_plex_sees_two_at_most(
    alice, held, pool, at_once
):
    stream_id = _stream(alice)
    answers = []
    for _ in range(3):
        batch = [pool.submit(_segment, alice, stream_id) for _ in range(at_once)]
        held.wait_for(min(at_once, 2))
        if at_once > 2:
            _until(lambda: stream_api._waiting[stream_id])
            # Many polls long: one that waits is not refused at the next.
            time.sleep(0.05)
        held.let_go(at_once)
        answers += [f.result(5) for f in batch]
        for _ in range(max(0, at_once - 2)):
            held.wait_for(1)

    assert {r.status_code for r in answers} == {200}
    assert held.most == min(at_once, 2)


def test_fetches_past_the_limit_are_refused_with_retry_after_and_others_play_on(
    alice, bob, held, pool, monkeypatch
):
    monkeypatch.setattr(stream_api, "_SLOT_WAIT_SECONDS", 0.02)
    mine, other, bobs = _stream(alice), _stream(alice, "102"), _stream(bob)
    inside = [pool.submit(_segment, alice, mine) for _ in range(2)]
    held.wait_for(2)

    refused = _segment(alice, mine)

    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) > 0
    assert refused.headers["cache-control"] == NO_STORE
    assert held.most == 2
    playing = [pool.submit(_segment, alice, other), pool.submit(_segment, bob, bobs)]
    held.wait_for(2)
    held.let_go(4)
    assert [f.result(5).status_code for f in inside + playing] == [200] * 4


def test_only_a_few_fetches_wait_and_the_rest_are_refused_at_once(alice, held, pool, monkeypatch):
    monkeypatch.setattr(stream_api, "_SLOT_WAIT_SECONDS", 60)
    monkeypatch.setattr(stream_api, "_MAX_WAITING_PER_STREAM", 1)
    stream_id = _stream(alice)
    inside = [pool.submit(_segment, alice, stream_id) for _ in range(2)]
    held.wait_for(2)
    waiting = pool.submit(_segment, alice, stream_id)
    _until(lambda: stream_api._waiting[stream_id])

    assert _segment(alice, stream_id).status_code == 429

    held.let_go(3)
    assert [f.result(5).status_code for f in [*inside, waiting]] == [200] * 3
    assert not stream_api._waiting


def test_a_failure_at_plex_gives_the_slot_back(alice, held, pool):
    stream_id = _stream(alice)
    held.fail = True
    held.let_go(3)
    assert [_segment(alice, stream_id).status_code for _ in range(3)] == [502] * 3
    held.fail = False
    held.let_go()
    assert _segment(alice, stream_id).status_code == 200


def test_a_bad_segment_name_gives_the_slot_back(alice):
    stream_id = _stream(alice)
    for _ in range(3):
        assert alice.get(f"/api/watch/stream/{stream_id}/seg/x.m3u8").status_code == 404
    assert _segment(alice, stream_id).status_code == 200


def test_a_waiting_fetch_ends_with_its_stream(alice, held, pool, monkeypatch):
    monkeypatch.setattr(stream_api, "_SLOT_WAIT_SECONDS", 60)
    stream_id = _stream(alice)
    inside = [pool.submit(_segment, alice, stream_id) for _ in range(2)]
    held.wait_for(2)
    waiting = pool.submit(_segment, alice, stream_id)
    _until(lambda: stream_api._waiting[stream_id])

    alice.post(f"/api/watch/stream/{stream_id}/stop")

    assert waiting.result(5).status_code == 410
    held.let_go(2)
    assert [f.result(5).status_code for f in inside] == [410, 410]


def _leaving_client(
    app, client, stream_id: str, leave: threading.Event, *, half_way: bool = False, after=None
) -> int:
    """GET a segment as a client that goes away once *leave* is set; the status it would get.

    With *half_way* it sets *leave* itself at the first piece of the body, which it never takes.
    *after* runs once the app is done with the request, on a loop that goes on, as a server's does.
    """
    status = []
    pieces = []

    async def receive():
        if not receive.asked:
            receive.asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        while not leave.is_set():
            await asyncio.sleep(0.005)
        return {"type": "http.disconnect"}

    receive.asked = False

    async def send(message):
        if message["type"] == "http.response.start":
            status.append(message["status"])
        elif half_way and message.get("body"):
            pieces.append(len(message["body"]))
            if len(pieces) == 1:
                leave.set()
                await asyncio.sleep(60)

    request = client.build_request("GET", f"/api/watch/stream/{stream_id}/seg/00000.ts")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": request.url.path,
        "raw_path": request.url.raw_path,
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower(), v) for k, v in request.headers.raw],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
    }

    async def serve():
        await app(scope, receive, send)
        if after:
            after()

    asyncio.run(serve())
    return status[0]


class _SameLeveller:
    """Gives a segment back as it is."""

    def level(self, segment, warm_up=(), hold=None, heard=None):
        return Levelled(segment, ())


class _BigSegment(FakeResponse):
    def __init__(self) -> None:
        super().__init__(200)

    def iter_content(self, chunk_size: int = 65536):
        for _ in range(8):
            yield bytes(1 << 20)


@pytest.mark.parametrize("cap", [32 << 20, 6 << 20], ids=["levelled", "too big to level"])
def test_a_client_that_leaves_half_way_leaves_nothing_of_the_segment_in_memory(
    app, alice, conn, plex, monkeypatch, cap
):
    monkeypatch.setattr(plex_stream, "_SEGMENT_MAX_BYTES", cap)
    monkeypatch.setattr(plex_stream._manager, "_leveller", _SameLeveller())
    track_choices.set_reduces_loud(conn, "alice", True)
    stream_id = _stream(alice)
    real = plex.request
    monkeypatch.setattr(
        plex,
        "request",
        lambda method, url, **kwargs: (
            _BigSegment() if url.endswith(".ts") else real(method, url, **kwargs)
        ),
    )

    held: list[int] = []

    # Without the cycle collector, as the cancelled send leaves a cycle it alone would free.
    gc.disable()
    tracemalloc.start()
    try:
        status = _leaving_client(
            app,
            alice,
            stream_id,
            threading.Event(),
            half_way=True,
            after=lambda: held.append(tracemalloc.get_traced_memory()[0]),
        )
    finally:
        tracemalloc.stop()
        gc.enable()

    assert status == 200
    assert held[0] < 2 << 20, f"{held[0]} bytes held"


def test_a_fetch_whose_client_left_while_it_waited_never_reaches_plex(
    app, alice, held, pool, monkeypatch
):
    monkeypatch.setattr(stream_api, "_SLOT_WAIT_SECONDS", 60)
    stream_id = _stream(alice)
    inside = [pool.submit(_segment, alice, stream_id) for _ in range(2)]
    held.wait_for(2)
    leave = threading.Event()
    leaving = pool.submit(_leaving_client, app, alice, stream_id, leave)
    _until(lambda: stream_api._waiting[stream_id])

    leave.set()

    assert leaving.result(5) == 429
    held.let_go(2)
    assert [f.result(5).status_code for f in inside] == [200, 200]
    assert not held.arrived.acquire(blocking=False)


def test_a_fetch_whose_client_left_drops_what_plex_sends_and_gives_its_slot_back(
    app, alice, plex, pool
):
    stream_id = _stream(alice)
    leave = threading.Event()
    read_on = []

    def chunks(chunk_size):
        yield b"one"
        leave.set()
        for _ in range(1000):
            time.sleep(0.005)
            yield b"more"
        read_on.append(True)

    real = plex.request
    answer = FakeResponse(200)
    answer.iter_content = chunks
    plex.request = lambda method, url, **kw: (
        answer if url.endswith(".ts") else real(method, url, **kw)
    )
    _leaving_client(app, alice, stream_id, leave)
    plex.request = real

    assert not read_on
    for _ in range(3):
        assert _segment(alice, stream_id).status_code == 200


def _three_calls(client, stream_id: str) -> list:
    place = {"stream_id": stream_id, "position_s": 10, "played_s": 10}
    return [
        client.get(f"/api/watch/stream/{stream_id}/index.m3u8"),
        _segment(client, stream_id),
        client.post("/api/watch/progress", json=place),
    ]


def test_every_call_of_a_stream_a_newer_start_replaced_says_so(alice):
    old = _stream(alice)
    new = _stream(alice)

    for resp in _three_calls(alice, old):
        assert resp.status_code == 410
        assert resp.json()["error"] == "replaced"
        assert resp.headers["cache-control"] == NO_STORE
    assert [r.status_code for r in _three_calls(alice, new)] == [200] * 3


def _start_from(client, page: str, asked_s: float | None = None):
    body = {"rating_key": "101", "quality": "best", "page": page}
    if asked_s is not None:
        body["asked_s"] = asked_s
    return client.post("/api/watch/stream", json=body)


def test_a_replaced_stream_says_which_page_plays_the_title_now(alice):
    old = _start_from(alice, "phone-page-1").json()["stream_id"]
    _start_from(alice, "tv-page-0001")

    assert {r.json().get("by") for r in _three_calls(alice, old)} == {"tv-page-0001"}


def test_a_start_made_by_itself_is_answered_replaced_where_another_page_was_asked_since(
    alice, clock
):
    _start_from(alice, "phone-page-1")
    clock.now += 10
    tv = _start_from(alice, "tv-page-0001").json()["stream_id"]
    clock.now += 5

    refused = _start_from(alice, "phone-page-1", asked_s=15)

    assert (refused.status_code, refused.headers["cache-control"]) == (410, NO_STORE)
    assert refused.json() == {"ok": False, "error": "replaced", "by": "tv-page-0001"}
    assert [r.status_code for r in _three_calls(alice, tv)] == [200] * 3
    # A press there plays there.
    assert _start_from(alice, "phone-page-1", asked_s=0).status_code == 200
    assert {r.json().get("by") for r in _three_calls(alice, tv)} == {"phone-page-1"}


def test_a_start_asked_before_another_page_s_is_refused_however_long_plex_took_over_the_title(
    alice, clock, monkeypatch
):
    _start_from(alice, "tv-page-0001")
    clock.now += 1

    def slow_item(self, key, marks):
        clock.now += 10
        return _item(key)

    monkeypatch.setattr(PlexWatch, "get_item", slow_item)
    refused = _start_from(alice, "phone-page-1", asked_s=2)

    assert (refused.status_code, refused.json().get("by")) == (410, "tv-page-0001")


@pytest.mark.parametrize(
    "extra", [{"page": "a b"}, {"page": "x" * 65}, {"page": "phone-page-1", "asked_s": -1}]
)
def test_start_refuses_a_malformed_page_or_time(alice, plex, extra):
    body = {"rating_key": "101", "quality": "best"} | extra
    assert alice.post("/api/watch/stream", json=body).status_code == 422
    assert plex.calls == []


def test_a_start_replaces_nothing_of_another_title_or_another_person(alice, bob):
    film, bobs = _stream(alice), _stream(bob)
    _stream(alice, "102")

    for client, stream_id in ((alice, film), (bob, bobs)):
        assert [r.status_code for r in _three_calls(client, stream_id)] == [200] * 3


def test_a_replaced_stream_is_to_anyone_else_like_an_unknown_one(alice, bob):
    old = _stream(alice)
    _stream(alice)

    unknown = _three_calls(bob, "no-such-stream")
    assert [r.content for r in _three_calls(bob, old)] == [r.content for r in unknown]
    assert {r.json()["error"] for r in unknown} == {"gone"}


def test_changing_the_quality_or_reloading_plays_on_whichever_of_stop_and_start_comes_first(alice):
    first = _stream(alice)
    assert alice.post(f"/api/watch/stream/{first}/stop").status_code == 204
    second = _start(alice, quality="low").json()["stream_id"]
    third = _start(alice, quality="best").json()["stream_id"]
    assert alice.post(f"/api/watch/stream/{second}/stop").status_code == 204

    assert [r.status_code for r in _three_calls(alice, third)] == [200] * 3
    assert {r.json()["error"] for r in _three_calls(alice, first)} == {"gone"}


def test_a_fetch_under_way_when_its_stream_is_replaced_says_so(alice, held, pool):
    old = _stream(alice)
    inside = pool.submit(_segment, alice, old)
    held.wait_for(1)
    _stream(alice)
    held.let_go()

    assert inside.result(5).json()["error"] == "replaced"


def test_starts_past_the_limit_are_told_to_try_again_without_asking_plex(alice, plex):
    manager = plex_stream.get_stream_manager()
    with contextlib.ExitStack() as held:
        for n in range(plex_stream.MAX_STARTS_PER_USER):
            held.enter_context(manager.starting("alice", str(n)))
        refused = _start(alice)

    assert (refused.status_code, refused.json()["error"]) == (429, "rate_limited")
    assert int(refused.headers["retry-after"]) > 0
    assert plex.calls == []
    assert _start(alice).status_code == 200


def test_a_start_that_waits_for_plex_s_word_on_the_title_counts(alice, monkeypatch):
    def slow_item(self, key, marks):
        assert len(plex_stream.get_stream_manager()._starting) == 1
        return _item(key)

    monkeypatch.setattr(PlexWatch, "get_item", slow_item)
    assert _start(alice).status_code == 200
    assert not plex_stream.get_stream_manager()._starting


@pytest.mark.parametrize(
    ("why", "status", "error"),
    [
        (plex_stream.TooManyStarts("hung"), 429, "rate_limited"),
        (plex_stream.StreamReplaced("newer"), 410, "replaced"),
    ],
)
def test_a_start_given_up_while_plex_fails_is_not_answered_as_a_failure_to_try_again(
    alice, plex, monkeypatch, why, status, error
):
    def failing_item(self, key, marks):
        [start] = plex_stream.get_stream_manager()._starting
        start.give_up(why)
        raise PlexUnavailable("Plex could not be reached")

    monkeypatch.setattr(PlexWatch, "get_item", failing_item)
    answer = _start(alice)

    assert (answer.status_code, answer.json()["error"]) == (status, error)
    assert plex.calls == []


def test_the_question_about_the_title_ends_before_a_start_counts_as_hung(alice, monkeypatch):
    asked = []

    def item(self, key, marks):
        asked.append(sum(self._http._default_timeout))
        return _item(key)

    monkeypatch.setattr(PlexWatch, "get_item", item)
    assert _start(alice).status_code == 200
    assert 0 < asked[0] <= plex_stream.HUNG_START_SECONDS


class _Breaking(FakeResponse):
    """A segment Plex gives up on after its first *sent* chunks."""

    def __init__(self, sent: list[bytes]) -> None:
        super().__init__(200)
        self.sent = sent

    def iter_content(self, chunk_size: int = 65536):
        yield from self.sent
        raise requests.ConnectionError("reset")


def _segment_answer(plex, monkeypatch, answer) -> None:
    real = plex.request

    def request(method, url, **kwargs):
        return answer if url.endswith("/base/00000.ts") else real(method, url, **kwargs)

    monkeypatch.setattr(plex, "request", request)


def test_a_segment_plex_gives_up_on_part_way_is_broken_off_and_frees_its_read(
    alice, plex, monkeypatch
):
    stream_id = _stream(alice)
    alice.get(f"/api/watch/stream/{stream_id}/index.m3u8")
    _segment_answer(plex, monkeypatch, _Breaking([b"first "]))

    # Never a whole answer: the player would play what came as the segment.
    with pytest.raises(stream_api.SegmentBrokenOff):
        alice.get(f"/api/watch/stream/{stream_id}/seg/00000.ts")
    assert plex_stream.get_stream_manager()._reads == set()


def test_a_segment_plex_gives_up_on_at_once_is_refused_and_frees_its_read(alice, plex, monkeypatch):
    stream_id = _stream(alice)
    alice.get(f"/api/watch/stream/{stream_id}/index.m3u8")
    _segment_answer(plex, monkeypatch, _Breaking([]))

    assert alice.get(f"/api/watch/stream/{stream_id}/seg/00000.ts").status_code == 502
    assert plex_stream.get_stream_manager()._reads == set()


def test_a_segment_says_the_length_plex_gave_it(alice, plex, monkeypatch):
    stream_id = _stream(alice)
    alice.get(f"/api/watch/stream/{stream_id}/index.m3u8")
    answer = FakeResponse(200, b"video bytes")
    answer.headers["Content-Length"] = "11"
    _segment_answer(plex, monkeypatch, answer)

    segment = alice.get(f"/api/watch/stream/{stream_id}/seg/00000.ts")

    assert (segment.headers["content-length"], segment.content) == ("11", b"video bytes")


def test_a_segment_nobody_reads_gives_its_read_back_when_its_time_runs_out(monkeypatch):
    monkeypatch.setattr(stream_api, "SEGMENT_DEADLINE_SECONDS", 0.05)
    given_back = []
    segment = plex_stream.Segment(iter([b"rest"]), "video/mp2t", None)
    answer = stream_api._SegmentResponse(
        stream_api._rest_of(b"first", segment.chunks), segment, lambda: given_back.append(1)
    )
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "method": "GET"}

    async def receive():
        await asyncio.sleep(3600)

    async def send(message):
        # A client that has stopped reading.
        if message["type"] == "http.response.body":
            await asyncio.sleep(3600)

    async def _given():
        while not given_back:
            await asyncio.sleep(0.005)

    async def main():
        sending = asyncio.create_task(answer(scope, receive, send))
        # Until the deadline gives the read back, however slow the machine; never cancelled first.
        await asyncio.wait_for(_given(), 10)
        held = list(given_back)
        sending.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sending
        return held

    assert asyncio.run(main()) == [1]
    assert given_back == [1]


@pytest.mark.parametrize(
    ("level", "quality", "why"),
    [(True, "1080p-8000", "too_big_to_level"), (False, "original", None)],
)
def test_an_original_too_big_to_level_is_said_so_while_sound_is_levelled(
    alice, conn, monkeypatch, level, quality, why
):
    detailed = _item("400")
    big = replace(detailed, media=replace(detailed.media, bitrate_kbps=90000))
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks: big)
    monkeypatch.setattr(stream_api, "loud_available", lambda: True)
    track_choices.set_reduces_loud(conn, "alice", level)

    body = _start(alice, "400", "original").json()

    assert (body["quality"], body["original_why"]) == (quality, why)


def _hevc(monkeypatch, **video) -> None:
    detailed = _item("400")
    video = {"bit_depth": 10, "hdr": True, **video}
    hevc = replace(detailed.media, plain_h264=False, video_codec="hevc", **video)
    monkeypatch.setattr(
        PlexWatch, "get_item", lambda self, key, marks: replace(detailed, media=hevc)
    )


@pytest.mark.parametrize(
    ("decodes", "copied", "why"),
    [
        ({"hevc_mp4": True, "main10": True, "hdr": True}, "hevc-10-hdr-mp4", None),
        ({"hevc_mp4": True, "main10": True}, None, "browser_cannot_play"),
        (None, None, "browser_cannot_play"),
    ],
)
def test_a_browser_that_decodes_the_video_is_sent_it_as_it_is(
    alice, plex, monkeypatch, decodes, copied, why
):
    _hevc(monkeypatch)
    body = {"rating_key": "400", "quality": "original", "decodes": decodes}

    answer = alice.post("/api/watch/stream", json=body).json()

    assert (answer["copied"], answer["original_why"]) == (copied, why)
    assert answer["qualities"][0]["id"] == "original"
    decision = [c for c in plex.calls if c["path"].endswith("/decision")][-1]
    profile = decision["params"].get("X-Plex-Client-Profile-Extra", "")
    assert ("container=mp4&videoCodec=h264,hevc" in profile) is bool(copied)


@pytest.mark.parametrize(
    ("hevc_ts", "quality", "copied", "why"),
    [
        (True, "original", "hevc-10-hdr", None),
        # Only MPEG-TS sound can be levelled: the person is told how to have Original.
        (False, "1080p-8000", None, "cannot_level"),
    ],
)
def test_an_hevc_original_whose_sound_is_levelled_goes_as_it_is_where_the_browser_plays_mpeg_ts(
    alice, conn, plex, monkeypatch, hevc_ts, quality, copied, why
):
    _hevc(monkeypatch)
    monkeypatch.setattr(stream_api, "loud_available", lambda: True)
    track_choices.set_reduces_loud(conn, "alice", True)
    decodes = {"hevc_ts": hevc_ts, "hevc_mp4": True, "main10": True, "hdr": True}
    body = {"rating_key": "400", "quality": "original", "decodes": decodes}

    answer = alice.post("/api/watch/stream", json=body).json()

    assert (answer["quality"], answer["copied"], answer["original_why"]) == (quality, copied, why)
    decision = [c for c in plex.calls if c["path"].endswith("/decision")][-1]
    profile = decision["params"].get("X-Plex-Client-Profile-Extra", "")
    assert ("container=mpegts&videoCodec=h264,hevc" in profile) is bool(copied)


def test_the_wish_to_level_keeps_nothing_from_the_original_where_the_server_cannot_level(
    alice, conn, plex, monkeypatch
):
    """With no leveller the switch says levelling is not available here, so the original plays."""
    _hevc(monkeypatch)
    track_choices.set_reduces_loud(conn, "alice", True)
    decodes = {"hevc_ts": False, "hevc_mp4": True, "main10": True, "hdr": True}
    body = {"rating_key": "400", "quality": "original", "decodes": decodes}

    answer = alice.post("/api/watch/stream", json=body).json()

    assert (answer["quality"], answer["copied"], answer["original_why"]) == (
        "original",
        "hevc-10-hdr-mp4",
        None,
    )


@pytest.mark.parametrize(("mp4_first", "why"), [(True, "cannot_level"), (False, "plex_converts")])
def test_only_the_web_player_is_told_levelled_sound_keeps_it_from_the_original(
    clock, mp4_first, why
):
    """A cast or TV start, which plays no MP4 segments first, has never heard of that code."""
    detailed = _item("400")
    item = replace(
        detailed,
        media=replace(detailed.media, plain_h264=False, video_codec="hevc", bit_depth=10, hdr=True),
    )
    decodes = Decodes(hevc_mp4=True, main10=True, hdr=True)
    manager = StreamManager(lambda: (PLEX_URL, "tok"), clock=clock)

    said = stream_api.original_why_for(
        manager,
        item,
        "alice",
        decodes,
        level=True,
        unburned=False,
        burned_why="image_subtitles",
        mp4_first=mp4_first,
    )

    assert said == why


def test_a_segment_cut_short_reaches_a_client_of_the_real_server_cut_short(
    app_factory, conn, alice, plex, monkeypatch, caplog
):
    import http.client
    import socket

    import uvicorn

    from mediaman.shared.scrub_filter import install_root_filter
    from mediaman.web import register_security_middleware

    install_root_filter()
    stream_id = _stream(alice)
    alice.get(f"/api/watch/stream/{stream_id}/index.m3u8")
    _segment_answer(plex, monkeypatch, _Breaking([b"first "]))
    served = app_factory(stream_api.router, conn=conn)
    register_security_middleware(served)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(served, log_config=None, lifespan="off"))
    running = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    running.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.01)
        client = http.client.HTTPConnection(*sock.getsockname(), timeout=5)
        # By its address: in tests every name resolves to one outside.
        client.sock = socket.socket()
        client.sock.settimeout(5)
        client.sock.connect(sock.getsockname())
        client.request(
            "GET",
            f"/api/watch/stream/{stream_id}/seg/00000.ts",
            headers={"Cookie": f"{HOST_SESSION_COOKIE}={alice.cookies.get(HOST_SESSION_COOKIE)}"},
        )
        answer = client.getresponse()
        assert answer.status == 200
        with pytest.raises(http.client.IncompleteRead):
            answer.read()
        client.close()
    finally:
        server.should_exit = True
        running.join(5)
        sock.close()
    # Said once, as what it is, and no traceback of the server's.
    assert "a segment ended part way" in caplog.text
    assert "Exception in ASGI application" not in caplog.text


def test_a_dolby_vision_5_original_the_browser_cannot_show_goes_straight_to_a_conversion(
    alice, plex, monkeypatch
):
    _hevc(monkeypatch, hdr=False, dovi_profile=5)
    decodes = {"hevc_mp4": True, "main10": True, "hdr": True, "uhd": True}
    body = {"rating_key": "400", "quality": "original", "decodes": decodes}

    answer = alice.post("/api/watch/stream", json=body).json()

    assert (answer["quality"], answer["original_why"]) == ("1080p-8000", "dolby_vision")
    assert answer["qualities"][0]["id"] == "original"
    decisions = [c["params"] for c in plex.calls if c["path"].endswith("/decision")]
    assert [p.get("maxVideoBitrate") for p in decisions] == ["8000"]


def test_an_original_plex_would_convert_for_the_browser_plays_converted_and_says_so(
    alice, plex, monkeypatch
):
    _hevc(monkeypatch)
    plex.video_decision = "transcode"
    decodes = {"hevc_mp4": True, "main10": True, "hdr": True}
    body = {"rating_key": "400", "quality": "original", "decodes": decodes}

    answer = alice.post("/api/watch/stream", json=body).json()

    assert (answer["quality"], answer["copied"]) == ("1080p-8000", None)
    assert answer["original_why"] == "start_failed"


def test_an_original_the_browser_kept_as_failing_is_offered_and_not_played(
    alice, plex, monkeypatch
):
    _hevc(monkeypatch)
    decodes = {"hevc_mp4": True, "main10": True, "hdr": True, "failed": ["hevc-10-hdr-mp4"]}
    body = {"rating_key": "400", "quality": "original", "decodes": decodes}

    answer = alice.post("/api/watch/stream", json=body).json()

    assert (answer["quality"], answer["copied"]) == ("1080p-8000", None)
    assert answer["original_failed"] == "hevc-10-hdr-mp4"
    assert answer["original_why"] == "browser_cannot_play"
    assert answer["qualities"][0]["id"] == "original"


@pytest.mark.parametrize(
    ("sound", "codecs"),
    [
        ({"eac3_fmp4": True}, "eac3,aac"),
        ({"eac3": True, "ac3": True}, None),
        ({}, None),
    ],
)
def test_a_browser_that_decodes_dolby_sound_in_the_copys_segments_is_sent_it(
    alice, plex, monkeypatch, sound, codecs
):
    _hevc(monkeypatch)
    decodes = {"hevc_mp4": True, "main10": True, "hdr": True, **sound}
    body = {"rating_key": "400", "quality": "original", "decodes": decodes}

    assert alice.post("/api/watch/stream", json=body).status_code == 200

    decision = [c for c in plex.calls if c["path"].endswith("/decision")][-1]
    profile = decision["params"]["X-Plex-Client-Profile-Extra"]
    assert (f"audioCodec={codecs}&" in profile) if codecs else ("audioCodec=aac&" in profile)
    assert ("audio.channels" in profile) is (codecs is None)


def test_a_start_reads_the_title_from_plex_once(alice, plex, monkeypatch):
    read: list[str] = []
    node = ET.fromstring(
        '<Video type="movie" ratingKey="101" librarySectionID="1" title="Film"><Media>'
        f'<Part id="{PART_ID}">{plex.streams}</Part></Media></Video>'
    )

    def metadata(self, key, query=""):
        read.append(key)
        return ET.fromstring("<MediaContainer librarySectionID='1'/>"), node

    monkeypatch.setattr(PlexWatch, "get_item", _real_get_item)
    monkeypatch.setattr(PlexWatch, "_metadata", metadata)

    assert _start(alice).status_code == 200
    assert read == ["101"]


TWO_FILES = (
    '<Video type="movie" ratingKey="101" librarySectionID="1" title="Film">'
    '<Media><Part id="1" exists="0" accessible="0">'
    '<Stream id="11" streamType="2" selected="1" language="French"/></Part></Media>'
    '<Media><Part id="2" exists="1" accessible="1">'
    '<Stream id="22" streamType="2" selected="1" language="German"/></Part></Media></Video>'
)


def test_a_title_whose_first_file_is_gone_plays_the_second_with_its_tracks(
    alice, plex, monkeypatch
):
    monkeypatch.setattr(plex_stream, "_versions", {})
    container = ET.fromstring("<MediaContainer librarySectionID='1'/>")
    monkeypatch.setattr(PlexWatch, "get_item", _real_get_item)
    monkeypatch.setattr(
        PlexWatch, "_metadata", lambda self, key, query="": (container, ET.fromstring(TWO_FILES))
    )

    resp = _start(alice)

    assert [t["id"] for t in resp.json()["audio_tracks"]] == ["22"]
    sent = {c["params"]["mediaIndex"] for c in plex.calls if "mediaIndex" in c["params"]}
    assert sent == {"1"}


def test_a_hover_of_a_title_whose_first_file_is_gone_plays_the_second(conn, monkeypatch):
    monkeypatch.setattr(plex_stream, "_versions", {})

    stream_api.refuse_another_title(conn, "101", _item("101"), ET.fromstring(TWO_FILES))

    assert plex_stream._session_params("s", "101", "best", False)["mediaIndex"] == "1"
