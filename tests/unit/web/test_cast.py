"""Tests for the streams a TV reads with a ticket, against a fake Plex."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urljoin, urlsplit

import defusedxml.ElementTree as ET
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import Response

from mediaman.config import Config
from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.password_hash import (
    change_password,
    create_user,
    delete_user,
    reset_password,
    set_must_change_password,
)
from mediaman.domain.auth.session_store import (
    create_session,
    destroy_all_sessions_for,
    destroy_session,
    end_other_session,
)
from mediaman.domain.auth.session_store._writes import _cleanup_expired_with_commit
from mediaman.domain.library.metadata import plex_stream, subtitle_files
from mediaman.domain.library.metadata.plex_quality import Decodes as plex_stream_decodes
from mediaman.domain.library.metadata.plex_stream import (
    IDLE_TIMEOUT_SECONDS,
    TV_IDLE_TIMEOUT_SECONDS,
    StreamInfo,
    StreamManager,
)
from mediaman.domain.library.metadata.plex_watch import (
    PlexEpisode,
    PlexItemNotFound,
    PlexUnavailable,
    PlexWatch,
)
from mediaman.domain.tv.cast import tickets
from mediaman.domain.tv.cast.tickets import TICKET_SECONDS, TicketStore
from mediaman.domain.tv.cast.tracks import Pick
from mediaman.domain.tv.players import Choice as plex_players_choice
from mediaman.main import create_app
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import limiters
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware import viewer_guard
from mediaman.web.repository import track_choices
from mediaman.web.repository.watch_progress import save_progress
from mediaman.web.routes import auth as auth_routes
from mediaman.web.routes import cast
from mediaman.web.routes.auth import router as auth_router
from mediaman.web.routes.watch import stream_api
from mediaman.web.routes.watch.stream_api import save_tv_place
from tests.helpers.node_batch import run_node
from tests.unit.domain.library.metadata.test_subtitle_files import _fake, tiny_mkv
from tests.unit.web.watch.test_player_js import EPISODE, _markup, run

PAIR_HARNESS = Path(__file__).parent / "js" / "play_on_pair_harness.js"
PLEX_URL = "http://plex-lan.example.test:32400"
TOKEN = "tok-Cq52-only-in-tests"
TRANSCODE = "/video/:/transcode/universal"
PLAYLIST = "#EXTM3U\n#EXT-X-TARGETDURATION:8\n#EXTINF:8.0,\n00000.ts\n#EXT-X-ENDLIST\n"

ITEM = """<MediaContainer librarySectionID="{section}"><Video type="movie" ratingKey="{key}"
 title="Film" duration="6000000"><Media><Part id="7">
 <Stream id="11" streamType="1"/>
 <Stream id="21" streamType="2" selected="1" displayTitle="English (AC3 5.1)" languageCode="eng"
  language="English" codec="ac3" channels="6"/>
 <Stream id="22" streamType="2" displayTitle="Polski (AAC Stereo)" languageCode="pol"/>
 <Stream id="31" streamType="3" displayTitle="English" languageCode="eng"/>
 <Stream id="32" streamType="3" displayTitle="Polski" languageCode="pol"/>
</Part></Media><Marker type="credits" final="1" startTimeOffset="5000000" endTimeOffset="6000000"/>
<Chapter tag="The boat" startTimeOffset="0" endTimeOffset="3000000"/>
<Chapter tag="The shore" startTimeOffset="3000000" endTimeOffset="6000000"/>
</Video></MediaContainer>"""

# A subtitle file beside the video, which Plex gives whole.
BESIDE = (
    '<Stream id="33" streamType="3" codec="srt" key="/library/streams/33" languageCode="eng"'
    ' displayTitle="English (SRT External)"/>'
)
SIDECAR = b"1\r\n00:00:02,499 --> 00:00:06,416\r\nSigns.\r\n\r\n"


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
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.knows_tracks = True
        self.subtitle_decision = "burn"
        self.reads_fail = False
        self.playlist = PLAYLIST
        self.refusal = ""
        self.on_start = lambda: None
        #: What the decision says of the video: "copy", "transcode", or nothing of it.
        self.video_decision = ""
        #: More of the decision's audio track, as its codec and what Plex does with it.
        self.audio_decided = ""

    def request(self, method, url, *, params=None, headers=None, **kwargs):
        path, params = urlsplit(url).path, dict(params or {})
        self.calls.append((path, params))
        if path == f"{TRANSCODE}/decision":
            audio = params.get("audioStreamID", "21") if self.knows_tracks else "21"
            sub = params.get("subtitleStreamID", "31") if self.knows_tracks else "31"
            video = (
                self.video_decision and f'<Stream streamType="1" decision="{self.video_decision}"/>'
            )
            return FakeResponse(
                200,
                f'<MediaContainer {self.refusal}><Media selected="1">{video}'
                f'<Stream id="{audio}" streamType="2" selected="1" {self.audio_decided}/>'
                f'<Stream id="{sub}" streamType="3" decision="{self.subtitle_decision}"/></Media>'
                "</MediaContainer>".encode(),
            )
        if path == f"{TRANSCODE}/start.m3u8":
            self.on_start()
            return FakeResponse(
                200, f"#EXTM3U\nsession/{params['session']}/base/index.m3u8".encode()
            )
        if path.endswith("/base/index.m3u8"):
            return FakeResponse(500 if self.reads_fail else 200, self.playlist.encode())
        if path.startswith("/library/streams/"):
            return FakeResponse(200, SIDECAR)
        if path.endswith(".ts") and "/base/" in path:
            return FakeResponse(500 if self.reads_fail else 200, b"video bytes")
        return FakeResponse(200, b"<MediaContainer/>")

    def decision(self) -> dict:
        return next(p for path, p in reversed(self.calls) if path == f"{TRANSCODE}/decision")


class Clock:
    now = 1000.0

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
        lambda url, **kwargs: (True, "plex-lan.example.test", ("203.0.113.5",)),
    )
    manager = StreamManager(
        lambda: (PLEX_URL, TOKEN), session=fake, clock=clock, place_saver=save_tv_place
    )
    monkeypatch.setattr(plex_stream, "_manager", manager)
    monkeypatch.setattr(tickets, "_store", TicketStore(clock=clock))
    monkeypatch.setattr(plex_stream, "SEGMENT_RETRY_SECONDS", 0)

    def metadata(self, key, query=""):
        if not key.startswith(("1", "3")):
            raise PlexItemNotFound("Item not found in Plex")
        root = ET.fromstring(ITEM.format(key=key, section="1" if key[0] == "1" else "9"))
        return root, root[0]

    monkeypatch.setattr(PlexWatch, "_metadata", metadata)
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
    return app_factory(cast.router, stream_api.router, conn=conn)


@pytest.fixture
def alice(app, conn, authed_client):
    return authed_client(app, conn, username="alice")


@pytest.fixture
def tv(app):
    return TestClient(app)


def _start(client, rating_key: str = "101", **body):
    return client.post("/api/cast/stream", json={"rating_key": rating_key, **body})


def _cast(client, rating_key: str = "101", **body) -> dict:
    resp = _start(client, rating_key, **body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _bodies_the_page_builds(tmp_path_factory) -> dict[str, list[dict]]:
    markup = _markup(tmp_path_factory, EPISODE)
    # In the order they are sent below: the server refuses an ask older than the one it just had.
    return {
        "a title's page": json.loads(run_node(PAIR_HARNESS, "aloneTracks").stdout)["bodies"],
        "player to Chromecast": run(markup, "away_cast_ask"),
        "player to AirPlay": run(markup, "away_air_ask"),
    }


def test_the_server_takes_every_start_the_pages_build_for_a_tv_of_the_browsers_own(
    alice, beside, tmp_path_factory
):
    for way, bodies in _bodies_the_page_builds(tmp_path_factory).items():
        assert bodies, way
        for body in bodies:
            # The title and the track are the harness's; every field is the page's own.
            sent = {**body, "rating_key": "101"}
            if sent.get("subtitle", "off") != "off":
                sent["subtitle"] = "33"
            if "audio" in sent:
                sent["audio"] = "22"
            resp = alice.post("/api/cast/stream", json=sent)
            assert resp.status_code == 200, f"{way}: {sent} -> {resp.text}"


def test_a_chromecast_is_asked_for_text_tracks_when_a_film_starts_and_when_it_is_changed(
    tmp_path_factory,
):
    bodies = _bodies_the_page_builds(tmp_path_factory)
    cast = bodies["player to Chromecast"]
    assert [body.get("text_tracks") for body in cast] == [True, True]
    assert cast[1]["subtitle"] == "71"
    # An AirPlay TV is given the address alone: a subtitle is drawn into its picture.
    assert not any("text_tracks" in body for body in bodies["player to AirPlay"])


def _segment_url(url: str) -> str:
    return url.replace("index.m3u8", "seg/00000.ts")


def _ticket(url: str) -> str:
    return url.split("/")[3]


def _first_uri(playlist: str) -> str:
    return next(line for line in playlist.splitlines() if not line.startswith("#"))


def test_a_tv_plays_the_stream_with_no_session(alice, tv):
    url = _cast(alice)["url"]
    assert url.startswith("/api/cast/")
    playlist = tv.get(url)
    assert playlist.status_code == 200
    assert playlist.headers["content-type"] == "application/vnd.apple.mpegurl"
    segment_url = urljoin(url, _first_uri(playlist.text))
    assert segment_url == _segment_url(url)
    segment = tv.get(segment_url)
    assert (segment.status_code, segment.content) == (200, b"video bytes")
    assert playlist.headers["cache-control"] == "no-store"
    for resp in (playlist, segment):
        assert resp.headers["access-control-allow-origin"] == "*"
        assert "access-control-allow-credentials" not in resp.headers


def test_a_tv_that_takes_gzip_gets_the_playlist_gzipped(alice, tv):
    url = _cast(alice)["url"]
    plain = tv.get(url, headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers
    packed = tv.get(url, headers={"Accept-Encoding": "deflate, gzip;q=0.8"})
    assert packed.headers["content-encoding"] == "gzip"
    assert packed.text == plain.text
    for resp in (plain, packed):
        assert "accept-encoding" in resp.headers["vary"].lower()
    refused = tv.get(url, headers={"Accept-Encoding": "gzip;q=0, deflate"})
    assert "content-encoding" not in refused.headers


def test_a_player_that_sends_no_accept_encoding_gets_a_plain_playlist_a_proxy_may_unpack(alice, tv):
    url = _cast(alice)["url"]
    bare = tv.get(url, headers={"Accept-Encoding": ""})
    assert "content-encoding" not in bare.headers
    assert bare.text.startswith("#EXTM3U")
    packed = tv.get(url, headers={"Accept-Encoding": "gzip"})
    assert packed.headers["content-encoding"] == "gzip"
    assert "accept-encoding" in packed.headers["vary"].lower()
    for resp in (bare, packed, tv.head(url)):
        assert "no-transform" not in resp.headers["cache-control"]


def test_an_ask_whose_title_took_plex_too_long_gives_up_before_the_proxy_does(
    alice, plex, clock, monkeypatch
):
    looked_up = PlexWatch._metadata

    def slow(self, key, query=""):
        clock.now += plex_stream.ASK_DEADLINE_SECONDS
        return looked_up(self, key, query)

    monkeypatch.setattr(PlexWatch, "_metadata", slow)
    resp = _start(alice)
    assert (resp.status_code, resp.json()) == (502, {"ok": False, "error": "unreachable"})
    assert not any(path == f"{TRANSCODE}/decision" for path, _ in plex.calls)


def test_a_slow_plex_naming_the_previous_episode_does_not_stretch_the_ask_past_its_deadline(
    alice, clock, monkeypatch
):
    looked_up = PlexWatch._metadata
    held = threading.Event()

    def slow(self, key, query=""):
        clock.now += cast.ASK_DEADLINE_SECONDS - 0.3
        return looked_up(self, key, query)

    monkeypatch.setattr(PlexWatch, "_metadata", slow)
    monkeypatch.setattr(cast, "previous_of", lambda plex, item: held.wait(30) or {"title": "x"})
    began = time.monotonic()
    body = _cast(alice)
    held.set()
    assert time.monotonic() - began < 10
    assert body["previous"] is None
    assert body["url"]


def test_the_previous_episode_is_asked_for_while_the_stream_starts(alice, plex, monkeypatch):
    asked = threading.Event()
    monkeypatch.setattr(cast, "previous_of", lambda plex, item: asked.set() or {"title": "x"})
    seen_at_start = []
    plex.on_start = lambda: seen_at_start.append(asked.wait(2))
    assert _cast(alice)["previous"] == {"title": "x"}
    assert seen_at_start == [True]


@pytest.mark.parametrize("refused", ["track", "plex"])
def test_a_start_refused_early_cancels_its_previous_episode_lookup(
    alice, plex, monkeypatch, refused
):
    queued: list[Future] = []

    class Lookups:
        def submit(self, *args):
            queued.append(Future())
            return queued[-1]

    monkeypatch.setattr(cast, "_lookups", Lookups())
    if refused == "plex":
        plex.knows_tracks = False
        resp = _start(alice, audio="22")
    else:
        resp = _start(alice, subtitle="999")

    assert resp.status_code == 409
    assert [asked.cancelled() for asked in queued] == [True]


def test_repeated_slow_previous_episode_lookups_do_not_pile_up_threads(monkeypatch):
    held = threading.Event()
    monkeypatch.setattr(cast, "previous_of", lambda plex, item: held.wait(30) or None)
    before = threading.active_count()
    try:
        for _ in range(12):
            asked = cast._lookups.submit(cast.previous_of, None, "item")
            assert cast._previous_within(asked, 0.01) is None
        assert threading.active_count() - before <= 2
    finally:
        held.set()


def test_the_previous_episode_is_not_waited_for_once_the_deadline_is_spent(monkeypatch):
    held = threading.Event()
    asked = cast._lookups.submit(held.wait, 30)
    try:
        began = time.monotonic()
        assert cast._previous_within(asked, -1) is None
        assert time.monotonic() - began < 1
    finally:
        held.set()


def test_a_segment_may_be_kept_by_the_tv_alone_and_not_by_a_proxy(alice, tv):
    segment = tv.get(_segment_url(_cast(alice)["url"]))
    assert segment.status_code == 200
    directives = {d.strip() for d in segment.headers["cache-control"].split(",")}
    assert {"private", "no-transform"} <= directives
    assert "no-store" not in directives
    assert any(d.startswith("max-age=") and int(d[8:]) > 0 for d in directives)


def test_head_answers_for_a_held_ticket_without_fetching_from_plex(alice, tv, plex):
    url = _cast(alice)["url"]
    before = len(plex.calls)
    for path, kind in (
        (url, "application/vnd.apple.mpegurl"),
        (_segment_url(url), "video/mp2t"),
    ):
        resp = tv.head(path)
        assert resp.status_code == 200
        assert resp.headers["content-type"] == kind
        assert "content-length" not in resp.headers
    assert len(plex.calls) == before


def test_preflight_is_the_same_for_a_held_and_a_made_up_ticket(alice, tv):
    url = _cast(alice)["url"]
    real, made_up = tv.options(url), tv.options("/api/cast/nope/index.m3u8")
    assert real.status_code == made_up.status_code == 204
    assert real.headers == made_up.headers
    assert "Range" in real.headers["access-control-allow-headers"]
    assert tv.options(_segment_url(url)).status_code == 204


@pytest.fixture
def posters(monkeypatch) -> dict[str, bytes]:
    """Posters by key, as the poster code would serve them; any other key has none."""
    held: dict[str, bytes] = {}

    def serve(config, rating_key, scope):
        if rating_key not in held:
            return Response(status_code=404)
        return Response(held[rating_key], media_type="image/jpeg")

    monkeypatch.setattr(cast, "_serve_poster", serve)
    return held


def _poster_url(url: str) -> str:
    return url.replace("index.m3u8", "poster")


def test_a_tv_shows_the_poster_of_the_film_its_ticket_plays(alice, tv, posters):
    posters["101"] = b"film poster"
    resp = tv.get(_poster_url(_cast(alice)["url"]))
    assert (resp.status_code, resp.content) == (200, b"film poster")
    assert resp.headers["access-control-allow-origin"] == "*"
    assert "access-control-allow-credentials" not in resp.headers


def test_an_episodes_poster_is_its_shows(alice, tv, posters):
    posters["555"] = b"show poster"
    started = _cast(alice)
    manager = plex_stream.get_stream_manager()
    manager._streams[started["stream_id"]].info["show_rating_key"] = "555"
    assert tv.get(_poster_url(started["url"])).content == b"show poster"


def test_a_poster_is_refused_alike_for_a_made_up_an_ended_and_a_posterless_ticket(
    alice, tv, posters
):
    never = tv.get(f"/api/cast/{'x' * 43}/index.m3u8")
    no_poster = _cast(alice, "102")
    ended = _cast(alice)
    posters["101"] = b"film poster"
    _stop(alice, None, None, ended)
    for path in (
        f"/api/cast/{'x' * 43}/poster",
        _poster_url(ended["url"]),
        _poster_url(no_poster["url"]),
    ):
        resp = tv.get(path)
        assert (resp.status_code, resp.content) == (404, never.content)
        assert resp.headers == never.headers


def _progress(client, stream_id: str):
    return client.post(
        "/api/watch/progress", json={"stream_id": stream_id, "position_s": 5, "played_s": 1}
    )


def test_a_cast_stopped_from_another_device_is_said_to_be_stopped(alice, conn):
    started = _cast(alice)
    phone = TestClient(alice.app, headers=dict(alice.headers))
    phone.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "alice"))
    assert phone.post(f"/api/watch/stream/{started['stream_id']}/stop").status_code == 204
    resp = _progress(alice, started["stream_id"])
    assert resp.status_code == 410
    assert (resp.json()["error"], resp.json().get("reason")) == ("gone", "stopped")


def test_a_cast_stopped_after_the_reaper_ended_it_is_still_said_to_be_stopped(alice, clock):
    started = _cast(alice)
    _reaped(alice, None, clock, started)
    alice.post(f"/api/watch/stream/{started['stream_id']}/stop")
    assert _progress(alice, started["stream_id"]).json().get("reason") == "stopped"


def test_a_cast_lost_in_a_restart_or_to_the_reaper_is_only_gone(alice, clock, monkeypatch):
    reaped = _cast(alice, "101")
    _reaped(alice, None, clock, reaped)
    lost = _cast(alice, "102")
    alice.post(f"/api/watch/stream/{lost['stream_id']}/stop")
    restarted = StreamManager(lambda: (PLEX_URL, TOKEN), session=FakePlex(), clock=clock)
    for stream_id, manager in (
        (reaped["stream_id"], plex_stream.get_stream_manager()),
        (lost["stream_id"], restarted),
    ):
        monkeypatch.setattr(plex_stream, "_manager", manager)
        resp = _progress(alice, stream_id)
        assert (resp.status_code, resp.json()["error"]) == (410, "gone")
        assert "reason" not in resp.json()


def _quiet_phone(alice, tv, conn, clock, plex, wall_s: float, segment: int):
    """The row of a cast of the 6000 second film whose phone saved 5 seconds in and went
    quiet; *wall_s* later its TV read *segment*, of ten seconds each, and it was reaped."""
    plex.playlist = (
        "#EXTM3U\n#EXT-X-TARGETDURATION:10\n"
        + "".join(f"#EXTINF:10.0,\n{n:05d}.ts\n" for n in range(600))
        + "#EXT-X-ENDLIST\n"
    )
    started = _cast(alice)
    _progress(alice, started["stream_id"])
    clock.now += wall_s
    url = started["url"].replace("index.m3u8", f"seg/{segment:05d}.ts")
    assert tv.get(url).status_code == 200
    _reaped(alice, conn, clock, started)
    return conn.execute(
        "SELECT position_s, watched, credited_at FROM watch_progress WHERE rating_key = '101'"
    ).fetchone()


@pytest.mark.parametrize(
    ("wall_s", "place"),
    [
        # The read starts 1000 seconds in, and the TV may hold 30 of them ahead.
        (2000, 970.0),
        # Saved at 5, ten minutes before.
        (600, 605.0),
    ],
)
def test_a_cast_whose_phone_went_quiet_keeps_a_place_short_of_what_the_tv_read(
    alice, tv, conn, clock, plex, wall_s, place
):
    row = _quiet_phone(alice, tv, conn, clock, plex, wall_s, 100)

    assert row["position_s"] == place


def test_a_cast_whose_tv_never_read_the_end_is_neither_watched_nor_counted_as_a_play(
    alice, tv, conn, clock, plex
):
    row = _quiet_phone(alice, tv, conn, clock, plex, 6000, 590)

    assert (row["watched"], row["credited_at"]) == (0, None)
    assert row["position_s"] < 0.9 * 6000


def test_a_cast_whose_tv_read_the_last_segment_is_watched(alice, tv, conn, clock, plex):
    row = _quiet_phone(alice, tv, conn, clock, plex, 6000, 599)

    assert row["watched"] == 1
    assert row["credited_at"] is not None


def _unsaved_cast(
    alice,
    tv,
    conn,
    clock,
    plex,
    stored_s: float | None,
    segment: int,
    wall_s: float = 60,
    *,
    marked: bool = False,
):
    """The row of a cast of the 6000 second film, whose credits begin at 5000, stored at
    *stored_s* before, and *marked* watched, that no page saved; *wall_s* in its TV read
    *segment*, of ten seconds each, and it was reaped."""
    if stored_s is not None:
        save_progress(
            conn,
            username="alice",
            rating_key="101",
            media_item_id=None,
            show_rating_key=None,
            position_s=stored_s,
            duration_s=6000,
            played_s=0,
            now=now_utc(),
        )
    if marked:
        conn.execute("UPDATE watch_progress SET watched = 1")
        conn.commit()
    plex.playlist = (
        "#EXTM3U\n#EXT-X-TARGETDURATION:10\n"
        + "".join(f"#EXTINF:10.0,\n{n:05d}.ts\n" for n in range(600))
        + "#EXT-X-ENDLIST\n"
    )
    started = _cast(alice)
    clock.now += wall_s
    url = started["url"].replace("index.m3u8", f"seg/{segment:05d}.ts")
    assert tv.get(url).status_code == 200
    _reaped(alice, conn, clock, started)
    return conn.execute(
        "SELECT position_s, watched, credited_at FROM watch_progress WHERE rating_key = '101'"
    ).fetchone()


@pytest.mark.parametrize("stored_s", [None, 1000.0])
def test_a_cast_no_page_saved_keeps_no_place_past_where_it_began_and_the_time_since(
    alice, tv, conn, clock, plex, stored_s
):
    row = _unsaved_cast(alice, tv, conn, clock, plex, stored_s, 599)

    assert row["watched"] == 0
    assert row["position_s"] <= (stored_s or 0.0) + 60


def test_a_cast_no_page_saved_resumed_near_the_end_is_watched_once_its_tv_reads_the_end(
    alice, tv, conn, clock, plex
):
    row = _unsaved_cast(alice, tv, conn, clock, plex, 5900.0, 599)

    assert row["watched"] == 1


def test_a_cast_no_page_saved_never_moves_a_watched_place_back(alice, tv, conn, clock, plex):
    row = _unsaved_cast(alice, tv, conn, clock, plex, 5900.0, 590)

    assert (row["position_s"], row["watched"]) == (5900.0, 1)


@pytest.mark.parametrize(
    ("stored_s", "segment", "wall_s"), [(0, 1, 60), (0, 560, 6000), (3000, 540, 2600)]
)
def test_a_cast_no_page_saved_leaves_a_title_marked_watched_watched(
    alice, tv, conn, clock, plex, stored_s, segment, wall_s
):
    row = _unsaved_cast(alice, tv, conn, clock, plex, stored_s, segment, wall_s, marked=True)

    assert row["watched"] == 1


def test_a_cast_no_page_saved_of_a_title_marked_watched_that_reads_the_end_saves_it(
    alice, tv, conn, clock, plex
):
    row = _unsaved_cast(alice, tv, conn, clock, plex, 0, 599, 6000, marked=True)

    assert (row["position_s"], row["watched"]) == (5960.0, 1)


@pytest.mark.parametrize(
    ("stored_s", "wall_s"),
    [
        # Short of the mark where the stream stopped for a restart, and played through.
        (2990, 2955),
        (4999, 455),
        (4900, 1040),
        # An ending watched again.
        (4000, 1900),
    ],
)
def test_a_cast_no_page_saved_resumed_short_of_the_mark_is_watched_once_its_tv_reads_the_end(
    alice, tv, conn, clock, plex, stored_s, wall_s
):
    row = _unsaved_cast(alice, tv, conn, clock, plex, stored_s, 599, wall_s)

    assert row["watched"] == 1
    assert row["credited_at"] is not None


def test_a_cast_no_page_saved_whose_tv_read_only_the_end_is_not_counted_as_a_play(
    alice, tv, conn, clock, plex
):
    row = _unsaved_cast(alice, tv, conn, clock, plex, None, 599, wall_s=400)

    assert (row["watched"], row["credited_at"]) == (0, None)


def test_starting_needs_a_session_and_is_not_open_to_other_origins(alice, tv):
    assert _start(tv).status_code == 401
    assert "access-control-allow-origin" not in _start(alice).headers


def _sign_out(client, conn, clock, started):
    destroy_session(conn, client.cookies[HOST_SESSION_COOKIE])


def _new_password(client, conn, clock, started):
    assert change_password(
        conn, "alice", "password1234", "another-long-pass-77", enforce_policy=False
    )


def _delete_user(client, conn, clock, started):
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at, role)"
        " VALUES ('root', 'x', '2026-01-01', 'admin')"
    )
    conn.commit()
    (user_id,) = conn.execute("SELECT id FROM admin_users WHERE username='alice'").fetchone()
    assert delete_user(conn, user_id, "root")


def _user_row_gone(client, conn, clock, started):
    conn.execute("DELETE FROM admin_users WHERE username = 'alice'")
    conn.commit()


def _must_change(client, conn, clock, started):
    set_must_change_password(conn, "alice", True)


def _session_over(client, conn, clock, started):
    conn.execute("UPDATE admin_sessions SET expires_at = '2020-01-01T00:00:00+00:00'")
    conn.commit()


def _stop(client, conn, clock, started):
    client.post(f"/api/watch/stream/{started['stream_id']}/stop")


def _start_anew(client, conn, clock, started):
    _cast(client)


def _reaped(client, conn, clock, started):
    clock.now += TV_IDLE_TIMEOUT_SECONDS + 1
    plex_stream.get_stream_manager().reap()


def _ran_out(client, conn, clock, started):
    clock.now += TICKET_SECONDS


@pytest.mark.parametrize(
    "end",
    [
        _sign_out,
        _new_password,
        _delete_user,
        _user_row_gone,
        _must_change,
        _stop,
        _start_anew,
        _reaped,
        _ran_out,
    ],
)
def test_a_ticket_ends_like_one_that_never_was(alice, tv, conn, clock, end):
    started = _cast(alice)
    url = started["url"]
    assert tv.get(url).status_code == 200
    end(alice, conn, clock, started)
    never = tv.get(f"/api/cast/{'x' * 43}/index.m3u8")
    assert never.status_code == 404
    for path in (url, _segment_url(url)):
        resp = tv.get(path)
        assert (resp.status_code, resp.content) == (404, never.content)
        assert resp.headers == never.headers
        assert tv.head(path).status_code == 404


@pytest.mark.parametrize("how", ["cast", "airplay"])
def test_a_tv_plays_on_past_the_end_of_the_session_that_started_it(alice, tv, conn, how):
    url = _cast(alice)["url"] if how == "cast" else _watch(alice, airplay=True)["airplay"]
    assert tv.get(url).status_code == 200
    _session_over(alice, conn, None, None)
    assert tv.get(url).status_code == 200
    # The sweep of the sessions that ran out takes the row.
    _cleanup_expired_with_commit(conn, "2026-01-01T00:00:00+00:00")
    assert conn.execute("SELECT COUNT(*) FROM admin_sessions").fetchone()[0] == 0
    plex_stream.get_stream_manager().reap()
    for path in (url, _segment_url(url)):
        assert tv.get(path).status_code == 200


def test_a_ticket_does_not_come_back_when_its_user_may_watch_again(alice, tv, conn):
    url = _cast(alice)["url"]
    set_must_change_password(conn, "alice", True)
    assert tv.get(url).status_code == 404
    set_must_change_password(conn, "alice", False)
    assert tv.get(url).status_code == 404


def test_one_persons_sign_out_leaves_another_session_of_theirs_casting(alice, tv, conn):
    url = _cast(alice)["url"]
    destroy_session(conn, create_session(conn, "alice"))
    assert tv.get(url).status_code == 200


@pytest.mark.parametrize("name", ["index.m3u8", "0.exe", "..ts", "00000.ts.ts"])
def test_a_ticket_reads_nothing_but_segments(alice, tv, name):
    url = _cast(alice)["url"]
    never = tv.get(f"/api/cast/{'x' * 43}/index.m3u8")
    for method in (tv.get, tv.head):
        resp = method(url.replace("index.m3u8", f"seg/{name}"))
        assert resp.status_code == 404
    assert tv.get(url.replace("index.m3u8", f"seg/{name}")).content == never.content


@pytest.fixture
def sign_in(app, templates_stub, monkeypatch):
    """Sign in from *client*'s browser; a client holding only the session it was given."""
    app.include_router(auth_router)
    app.state.templates = templates_stub
    # A weak password would have to be changed, and so would end every cast.
    monkeypatch.setattr(auth_routes, "is_strong", lambda password, username: True)

    def go(client, username):
        resp = client.post(
            "/login",
            data={"username": username, "password": "password1234"},
            follow_redirects=False,
        )
        assert resp.status_code == 302
        return TestClient(app, cookies={HOST_SESSION_COOKIE: resp.cookies[HOST_SESSION_COOKIE]})

    return go


def test_signing_in_again_keeps_the_persons_cast_until_they_sign_out(alice, tv, sign_in):
    url = _cast(alice)["url"]
    again = sign_in(alice, "alice")
    assert plex_stream.get_stream_manager().reap() == 0
    assert tv.get(url).status_code == 200
    assert again.post("/api/auth/logout").status_code == 200
    assert tv.get(url).status_code == 404


def test_signing_in_as_someone_else_ends_the_cast_of_who_was_signed_in(alice, tv, conn, sign_in):
    create_user(conn, "bob", "password1234", enforce_policy=False)
    url = _cast(alice)["url"]
    sign_in(alice, "bob")
    assert tv.get(url).status_code == 404


def test_a_ticket_is_no_session_and_its_stream_id_is_no_ticket(alice, tv):
    started = _cast(alice)
    ticket = _ticket(started["url"])
    assert tv.get(f"/api/cast/{started['stream_id']}/index.m3u8").status_code == 404
    assert tv.get(f"/api/watch/stream/{started['stream_id']}/index.m3u8").status_code == 401
    tv.cookies.set(HOST_SESSION_COOKIE, ticket)
    assert _start(tv).status_code == 401


def test_bogus_tickets_never_stop_a_tv_at_the_same_address(alice, tv, monkeypatch):
    url = _cast(alice)["url"]
    monkeypatch.setattr(cast._FAILURE_LIMITER, "_max_attempts", 2)
    bogus = f"/api/cast/{'x' * 43}/index.m3u8"
    assert [tv.get(bogus).status_code for _ in range(3)] == [404, 404, 429]
    assert tv.get(url).status_code == 200
    assert tv.get(_segment_url(url)).status_code == 200


def test_past_the_limit_on_failures_every_bad_request_is_refused_alike(
    alice, tv, conn, monkeypatch
):
    url = _cast(alice)["url"]
    destroy_session(conn, alice.cookies[HOST_SESSION_COOKIE])
    monkeypatch.setattr(cast._FAILURE_LIMITER, "_max_attempts", 1)
    now = time.monotonic()
    monkeypatch.setattr(limiters, "time", SimpleNamespace(monotonic=lambda: now))
    never = f"/api/cast/{'x' * 43}/index.m3u8"
    tv.get(never)
    ended, unknown = tv.get(url), tv.get(never)
    assert ended.status_code == unknown.status_code == 429
    assert (ended.content, ended.headers) == (unknown.content, unknown.headers)
    assert int(unknown.headers["retry-after"]) >= 1
    assert unknown.headers["access-control-allow-origin"] == "*"


def test_a_held_ticket_is_limited_by_its_own_stream_alone(alice, tv, monkeypatch):
    url, other = _cast(alice)["url"], _cast(alice, "102")["url"]
    monkeypatch.setattr(cast._STREAM_LIMITER, "_max_attempts", 2)
    assert [tv.get(url).status_code for _ in range(2)] == [200, 200]
    refused = tv.get(url)
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) >= 1
    assert refused.headers["access-control-allow-origin"] == "*"
    assert tv.get(other).status_code == 200


def test_a_tv_asking_again_for_a_segment_that_stalled_can_still_read_its_playlist(
    alice, tv, monkeypatch
):
    url = _cast(alice)["url"]
    monkeypatch.setattr(cast._STREAM_LIMITER, "_max_attempts", 3)
    segment = _segment_url(url)
    assert [tv.get(segment).status_code for _ in range(12)] == [200] * 12
    assert tv.get(url).status_code == 200


def test_the_segments_of_one_stream_are_limited_by_their_own_budget(alice, tv, monkeypatch):
    # Ten a second from a TV asking again covers its retries; more is what a leaked ticket could do.
    assert (cast._SEGMENT_LIMITER._max_attempts, cast._SEGMENT_LIMITER._window) == (600, 60)
    url = _cast(alice)["url"]
    monkeypatch.setattr(cast._SEGMENT_LIMITER, "_max_attempts", 2)
    segment = _segment_url(url)
    assert [tv.get(segment).status_code for _ in range(2)] == [200, 200]
    refused = tv.get(segment)
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) >= 1
    assert refused.headers["access-control-allow-origin"] == "*"
    assert tv.get(url).status_code == 200


def _fill(client) -> dict:
    started = [_cast(client, key) for key in ("101", "102", "103")]
    assert _start(client, "104").status_code == 429
    return started[0]


@pytest.mark.parametrize("end", [_must_change, _ran_out])
@pytest.mark.parametrize("notice", ["read", "reaper"])
def test_the_slot_comes_back_when_a_ticket_ends(alice, tv, conn, clock, end, notice):
    first = _fill(alice)
    tv.get(first["url"])
    end(alice, conn, clock, first)
    if notice == "read":
        assert tv.get(first["url"]).status_code == 404
    else:
        # Progress keeps the stream from being idle, so only its ticket's end can stop it.
        plex_stream.get_stream_manager().get(first["stream_id"], "alice")
        plex_stream.get_stream_manager().reap()
    set_must_change_password(conn, "alice", False)
    assert _start(alice, "104").status_code == 200


def test_a_place_saved_after_the_tv_was_refused_is_kept(alice, tv, conn, clock):
    started = _cast(alice)
    clock.now += TICKET_SECONDS
    assert tv.get(started["url"]).status_code == 404
    late = alice.post(
        "/api/watch/progress",
        json={"stream_id": started["stream_id"], "position_s": 1234, "played_s": 1234},
    )
    assert late.status_code == 410
    rows = conn.execute("SELECT username, position_s FROM watch_progress").fetchall()
    assert [tuple(r) for r in rows] == [("alice", 1234)]


@pytest.mark.parametrize("left", ["progress", "stop", "refused"])
@pytest.mark.parametrize(("position", "watched"), [(4990, 0), (5000, 1)])
def test_a_cast_left_in_the_final_credits_is_watched(
    alice, tv, conn, clock, left, position, watched
):
    started = _cast(alice)
    place = {"position_s": position, "played_s": 0}
    if left == "refused":
        clock.now += TICKET_SECONDS
        assert tv.get(started["url"]).status_code == 404
    if left == "stop":
        alice.post(f"/api/watch/stream/{started['stream_id']}/stop", json=place)
    else:
        alice.post("/api/watch/progress", json={"stream_id": started["stream_id"], **place})
    row = conn.execute("SELECT position_s, watched FROM watch_progress").fetchone()
    assert tuple(row) == (position, watched)


def test_the_session_ending_stops_the_stream_on_plex_without_a_read(alice, conn, plex):
    _cast(alice)
    session = plex.decision()["session"]
    destroy_session(conn, alice.cookies[HOST_SESSION_COOKIE])
    assert plex_stream.get_stream_manager().reap() == 1
    assert (f"{TRANSCODE}/stop", {"session": session}) in plex.calls


def test_a_session_that_cannot_be_checked_leaves_its_stream_and_the_others_reaped(
    alice, tv, clock, monkeypatch
):
    started = _cast(alice)
    tv.get(started["url"])
    idle = alice.post("/api/watch/stream", json={"rating_key": "102", "quality": "best"})
    clock.now += IDLE_TIMEOUT_SECONDS + 1

    def locked(conn, ticket):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr(cast, "_may_still_watch", locked)
        assert plex_stream.get_stream_manager().reap() == 1
    assert tv.get(started["url"]).status_code == 200
    assert alice.get(idle.json()["playlist"]).status_code == 410


@pytest.mark.parametrize("read", ["nothing", "head", "progress"])
def test_a_tv_that_never_reads_is_reaped_as_a_player_is(alice, tv, clock, read):
    started = _cast(alice)
    url = started["url"]
    if read == "head":
        tv.head(url)
    if read == "progress":
        plex_stream.get_stream_manager().get(started["stream_id"], "alice")
    clock.now += IDLE_TIMEOUT_SECONDS + 1
    assert plex_stream.get_stream_manager().reap() == 1
    assert tv.get(url).status_code == 404


@pytest.mark.parametrize("address", [str, _segment_url], ids=["playlist", "segment"])
def test_a_tvs_first_read_gives_it_the_longer_idle_time(alice, tv, clock, address):
    url = _cast(alice)["url"]
    assert tv.get(address(url)).status_code == 200
    clock.now += TV_IDLE_TIMEOUT_SECONDS - 1
    assert plex_stream.get_stream_manager().reap() == 0
    assert tv.get(url).status_code == 200


def test_a_sign_out_elsewhere_while_a_stream_starts_leaves_the_start(alice, tv, conn, plex):
    other = create_session(conn, "alice")
    plex.on_start = lambda: destroy_session(get_db(), other)
    assert tv.get(_cast(alice)["url"]).status_code == 200


def test_a_sign_out_elsewhere_while_a_player_stream_starts_leaves_the_start(alice, conn, plex):
    other = create_session(conn, "alice")
    plex.on_start = lambda: destroy_session(get_db(), other)
    started = alice.post("/api/watch/stream", json={"rating_key": "101", "quality": "best"})
    assert alice.get(started.json()["playlist"]).status_code == 200


def test_a_start_beaten_by_a_later_one_is_told_so(alice, plex):
    manager = plex_stream.get_stream_manager()
    later = iter([lambda: manager.start("alice", "101", "best", False, page="later-page")])
    plex.on_start = lambda: next(later, lambda: None)()
    resp = _start(alice)
    assert (resp.status_code, resp.json()["error"]) == (410, "replaced")
    assert "url" not in resp.json()


# Without a leveller, as here, a levelled stream is one that cannot be levelled.
@pytest.mark.parametrize(("on", "loud"), [(False, "off"), (True, "unavailable")])
def test_a_cast_says_whether_its_stream_reduces_loud_sounds(alice, conn, on, loud):
    track_choices.set_reduces_loud(conn, "alice", on)
    started = _cast(alice)
    stream = plex_stream.get_stream_manager().peek(started["stream_id"], "alice")
    assert (started["loud"], stream.loud) == (loud, loud)


def test_the_stream_is_asked_of_plex_in_a_form_any_tv_plays(alice, plex):
    _cast(alice)
    params = plex.decision()
    assert (params["directPlay"], params["directStream"], params["directStreamAudio"]) == (
        "0",
        "0",
        "0",
    )
    assert params["videoResolution"] == "1920x1080"
    assert params["audioChannelCount"] == "2"
    profile = params["X-Plex-Client-Profile-Extra"]
    assert "videoCodec=h264&audioCodec=aac" in profile
    assert "video.level&value=41" in profile
    assert params["subtitles"] == "none"
    # The session started is the one decided on.
    started = next(p for path, p in plex.calls if path == f"{TRANSCODE}/start.m3u8")
    assert started == params


def test_the_players_own_streams_are_asked_for_as_before(alice, plex):
    alice.post("/api/watch/stream", json={"rating_key": "101", "quality": "best"})
    assert plex.decision()["directStream"] == "1"
    assert "X-Plex-Client-Profile-Extra" not in plex.decision()


def test_the_chosen_tracks_are_played_and_listed(alice, plex):
    started = _cast(alice, audio="22", subtitle="32", quality="medium")
    params = plex.decision()
    assert (params["audioStreamID"], params["subtitleStreamID"]) == ("22", "32")
    assert (params["subtitles"], params["videoResolution"]) == ("burn", "1280x720")
    assert (started["audio"], started["subtitle"]) == ("22", "32")
    english = {
        "id": "21",
        "label": "English (AC3 5.1)",
        "selected": True,
        "language": "en",
        "language_name": "English",
        "title": None,
        "codec": "ac3",
        "channels": 6,
        "forced": False,
        "default": False,
        "hearing_impaired": False,
        "commentary": False,
        "external": False,
    }
    polish = {"id": "22", "label": "Polski (AAC Stereo)", "selected": False, "language": "pl"}
    assert started["audio_tracks"][0] == english
    assert started["audio_tracks"][1].items() >= polish.items()
    assert [t["id"] for t in started["subtitle_tracks"]] == ["31", "32"]


def test_a_start_answers_the_marks_the_player_draws_and_skips_by(alice):
    started = _cast(alice)
    assert started["markers"] == [
        {"kind": "credits", "start_s": 5000.0, "end_s": 6000.0, "final": True}
    ]
    assert [(c["title"], c["start_s"]) for c in started["chapters"]] == [
        ("The boat", 0.0),
        ("The shore", 3000.0),
    ]


@pytest.fixture
def episodes(monkeypatch):
    """Title 101 as an episode, whose episode before is 100 until Plex fails (`fails`)."""
    state = {"fails": False}

    def metadata(self, key, query=""):
        text = ITEM.replace('type="movie"', 'type="episode" index="4" parentIndex="1"').replace(
            'ratingKey="{key}"',
            'ratingKey="{key}" parentRatingKey="90" grandparentRatingKey="80"',
        )
        root = ET.fromstring(text.format(key=key, section="1"))
        return root, root[0]

    def previous_episode(self, key, current=None):
        if state["fails"]:
            raise PlexUnavailable("no")
        return PlexEpisode("100", 3, "Seeds", 2880, None, season_index=1)

    monkeypatch.setattr(PlexWatch, "_metadata", metadata)
    monkeypatch.setattr(PlexWatch, "previous_episode", previous_episode)
    return state


def test_a_start_of_an_episode_names_the_episode_before(alice, episodes):
    assert _cast(alice)["previous"] == {
        "rating_key": "100",
        "season": 1,
        "episode": 3,
        "title": "Seeds",
    }


def test_a_start_goes_on_without_the_episode_before_where_plex_cannot_say(alice, episodes):
    episodes["fails"] = True
    assert _cast(alice)["previous"] is None


def test_a_film_has_no_episode_before(alice, monkeypatch):
    monkeypatch.setattr(PlexWatch, "previous_episode", lambda self, key: pytest.fail("asked"))
    assert _cast(alice)["previous"] is None


def test_without_a_choice_the_tracks_selected_in_plex_play(alice):
    started = _cast(alice)
    assert (started["audio"], started["subtitle"]) == ("21", None)


def test_a_subtitle_plex_selected_by_itself_is_not_burned_in_for_a_tv(alice, plex, monkeypatch):
    # Plex selects a forced signs track on its own, in another language than the audio.
    forced = ITEM.replace(
        '<Stream id="32" streamType="3"', '<Stream id="32" streamType="3" selected="1" forced="1"'
    )
    monkeypatch.setitem(globals(), "ITEM", forced)
    started = _cast(alice)
    params = plex.decision()
    assert params["subtitles"] == "none" and "subtitleStreamID" not in params
    assert started["subtitle"] is None


def test_without_a_choice_a_tv_plays_the_persons_default_languages(alice, conn, plex):
    conn.execute("UPDATE admin_users SET audio_lang = 'pl', subtitle_lang = 'en'")
    conn.commit()
    started = _cast(alice)
    params = plex.decision()
    assert (params["audioStreamID"], params["subtitleStreamID"], params["subtitles"]) == (
        "22",
        "31",
        "burn",
    )
    assert (started["audio"], started["subtitle"]) == ("22", "31")


def test_default_tracks_plex_will_not_play_give_way_to_its_own_on_a_tv(alice, conn, plex):
    conn.execute("UPDATE admin_users SET audio_lang = 'pl', subtitle_lang = 'en'")
    conn.commit()
    plex.knows_tracks = False
    started = _cast(alice)
    asked = [p for path, p in plex.calls if path == f"{TRANSCODE}/decision"]
    assert [(p.get("audioStreamID"), p["subtitles"]) for p in asked] == [
        ("22", "burn"),
        (None, "none"),
    ]
    assert (started["audio"], started["subtitle"]) == ("21", None)


@pytest.mark.parametrize("choice", [{"audio": "31"}, {"subtitle": "999"}])
def test_a_track_the_title_does_not_have_is_refused_before_anything_starts(alice, plex, choice):
    resp = _start(alice, **choice)
    assert (resp.status_code, resp.json()["error"]) == (409, "track_unavailable")
    assert plex.calls == []


@pytest.mark.parametrize("choice", [{"audio": "31"}, {"subtitle": "999"}])
def test_a_track_the_title_does_not_have_is_refused_before_tracks_are_picked_or_read(
    alice, plex, monkeypatch, choice
):
    worked: list[str] = []
    monkeypatch.setattr(
        stream_api, "pick_tracks", lambda *a, **k: worked.append("pick") or Pick(None, None)
    )
    monkeypatch.setattr(subtitle_files, "sources", lambda *a: worked.append("read") or {})

    resp = _start(alice, text_tracks=True, **choice)

    assert (resp.status_code, worked) == (409, [])


@pytest.mark.parametrize("choice", [{"audio": "22"}, {"subtitle": "32"}])
def test_a_track_plex_would_not_play_is_refused_and_its_session_given_back(alice, plex, choice):
    plex.knows_tracks = False
    resp = _start(alice, **choice)
    assert (resp.status_code, resp.json()["error"]) == (409, "track_unavailable")
    assert plex.calls[-1] == (f"{TRANSCODE}/stop", {"session": plex.decision()["session"]})


def test_a_track_change_plex_refuses_leaves_the_cast_playing(alice, tv, plex):
    url = _cast(alice)["url"]
    session = plex.decision()["session"]
    plex.knows_tracks = False

    assert _start(alice, audio="22").status_code == 409

    assert tv.get(url).status_code == 200
    assert tv.get(_segment_url(url)).content == b"video bytes"
    assert (f"{TRANSCODE}/stop", {"session": session}) not in plex.calls


def test_a_subtitle_plex_would_send_beside_the_picture_is_refused(alice, plex):
    plex.subtitle_decision = "transcode"
    assert _start(alice, subtitle="32").status_code == 409


@pytest.mark.parametrize(
    "body",
    [{"quality": "4k"}, {"quality": "1080p-20000"}, {"audio": "x"}, {"subtitle": "../1"}],
)
def test_a_malformed_start_is_refused(alice, plex, body):
    assert _start(alice, **body).status_code == 422
    assert plex.calls == []


@pytest.mark.parametrize("rating_key", ["301", "999"])
def test_only_titles_of_the_scanned_libraries_start(alice, plex, rating_key):
    assert _start(alice, rating_key).status_code == 404
    assert plex.calls == []


def test_a_tvs_stream_counts_towards_the_persons_limit(alice):
    for key in ("101", "102"):
        _cast(alice, key)
    alice.post("/api/watch/stream", json={"rating_key": "103", "quality": "best"})
    resp = _start(alice, "104")
    assert (resp.status_code, resp.json()["error"]) == (429, "too_many_streams")


def test_a_paused_tv_outlives_the_players_idle_time_and_a_players_stream_does_not(alice, tv, clock):
    url = _cast(alice)["url"]
    tv.get(url)
    other = alice.post("/api/watch/stream", json={"rating_key": "102", "quality": "best"})
    clock.now += IDLE_TIMEOUT_SECONDS + 1
    plex_stream.get_stream_manager().reap()
    assert tv.get(url).status_code == 200
    assert alice.get(other.json()["playlist"]).status_code == 410


def test_saving_progress_keeps_a_paused_tvs_stream(alice, tv, clock):
    started = _cast(alice)
    tv.get(started["url"])
    for _ in range(3):
        clock.now += TV_IDLE_TIMEOUT_SECONDS - 60
        saved = alice.post(
            "/api/watch/progress",
            json={"stream_id": started["stream_id"], "position_s": 60, "played_s": 60},
        )
        assert saved.status_code == 200
        plex_stream.get_stream_manager().reap()
    assert tv.get(started["url"]).status_code == 200


@pytest.mark.parametrize("address", [str, _segment_url], ids=["playlist", "segment"])
def test_a_plex_failure_tells_the_tv_nothing_of_plex_or_the_ticket(
    alice, tv, plex, caplog, address
):
    url = _cast(alice)["url"]
    plex.reads_fail = True
    with caplog.at_level(logging.DEBUG, logger="mediaman"):
        resp = tv.get(address(url))
    assert (resp.status_code, resp.json()) == (502, {"ok": False, "error": "unreachable"})
    assert resp.headers["access-control-allow-origin"] == "*"
    for secret in (_ticket(url), TOKEN, "plex-lan"):
        assert secret not in resp.text + caplog.text


def test_the_ticket_is_nowhere_in_the_database(alice, conn):
    ticket = _ticket(_cast(alice)["url"])
    assert ticket not in "\n".join(conn.iterdump())


ORIGIN = {"Origin": "http://testserver"}
TV_AGENT = {"User-Agent": "a TV"}


@pytest.fixture
def whole(app, conn, secret_key, monkeypatch):
    """The whole app, and a phone signed in with a session bound to it."""
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "strict")
    whole_app = create_app()
    whole_app.state.config = Config(secret_key=secret_key)
    whole_app.state.db = conn
    create_user(conn, "alice", "password1234", enforce_policy=False, role="viewer")
    phone = TestClient(whole_app, headers={"User-Agent": "a phone", **ORIGIN})
    session = create_session(conn, "alice", user_agent="a phone", client_ip="testclient")
    phone.cookies.set(HOST_SESSION_COOKIE, session)
    return phone


def _with_cookie(phone, session: str) -> TestClient:
    client = TestClient(phone.app, headers=TV_AGENT, follow_redirects=False)
    client.cookies.set(HOST_SESSION_COOKIE, session)
    return client


def _sessions(conn, user: str) -> int:
    sql = "SELECT COUNT(*) FROM admin_sessions WHERE username = ?"
    return conn.execute(sql, (user,)).fetchone()[0]


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS"])
@pytest.mark.parametrize("address", [str, _segment_url], ids=["playlist", "segment"])
def test_a_tv_that_sends_the_phones_cookie_ends_neither_session_nor_ticket(
    whole, conn, method, address
):
    url = _cast(whole)["url"]
    tv = _with_cookie(whole, whole.cookies[HOST_SESSION_COOKIE])
    resp = tv.request(method, address(url))
    assert resp.status_code == (204 if method == "OPTIONS" else 200)
    assert _sessions(conn, "alice") == 1
    assert TestClient(whole.app).get(url).status_code == 200


@pytest.mark.parametrize("address", [str, _segment_url], ids=["playlist", "segment"])
def test_the_cookie_of_someone_who_must_change_their_password_does_not_hide_a_stream(
    whole, conn, address
):
    create_user(conn, "bob", "password1234", enforce_policy=False)
    bobs = create_session(conn, "bob")
    set_must_change_password(conn, "bob", True)
    url = _cast(whole)["url"]
    assert _with_cookie(whole, bobs).get(address(url)).status_code == 200


def test_a_made_up_ticket_with_the_phones_cookie_leaves_the_session(whole, conn):
    tv = _with_cookie(whole, whole.cookies[HOST_SESSION_COOKIE])
    made_up = f"/api/cast/{'x' * 43}/index.m3u8"
    assert tv.get(made_up).status_code == 404
    assert tv.get(_segment_url(made_up)).status_code == 404
    assert _sessions(conn, "alice") == 1


def test_starting_for_a_tv_still_checks_the_session(whole, conn):
    flagged = create_session(conn, "alice", user_agent="a phone", client_ip="testclient")
    set_must_change_password(conn, "alice", True)
    assert _start(whole).status_code == 403
    set_must_change_password(conn, "alice", False)
    assert _start(whole).status_code == 200
    stranger = _with_cookie(whole, flagged)
    stranger.headers.update(ORIGIN)
    assert _start(stranger).status_code == 401
    assert _sessions(conn, "alice") == 1


@pytest.mark.parametrize(
    "path",
    [
        "/api/cast/stream",
        "/api/cast/x/seg",
        "/api/cast/x/index.m3u8/",
        "/api/cast/x/../../watch/progress",
        "/api/cast/x/seg/../../../account/avatar",
        "/x/api/cast/x/index.m3u8",
    ],
)
def test_no_other_address_skips_the_check_of_the_cookie(whole, conn, path):
    _with_cookie(whole, whole.cookies[HOST_SESSION_COOKIE]).get(path)
    assert _sessions(conn, "alice") == 0


def test_another_method_on_a_ticket_route_does_not_skip_the_check_of_the_cookie(whole, conn):
    tv = _with_cookie(whole, whole.cookies[HOST_SESSION_COOKIE])
    tv.post(f"/api/cast/{'x' * 43}/index.m3u8", headers=ORIGIN)
    assert _sessions(conn, "alice") == 0


def test_an_ordinary_path_is_told_from_a_ticket_route_without_walking_the_routes(
    whole, monkeypatch
):
    def walked(routes):
        raise AssertionError("the routes were walked")

    monkeypatch.setattr(viewer_guard, "iter_route_contexts", walked)
    scope = {"type": "http", "method": "GET", "path": "/api/watch/search", "app": whole.app}
    assert not viewer_guard.is_ticket_route(Request(scope))


def test_a_ticket_route_is_known_by_its_decoded_path(whole, conn):
    url = _cast(whole)["url"]
    tv = _with_cookie(whole, whole.cookies[HOST_SESSION_COOKIE])
    assert tv.get(url.replace("cast", "c%61st")).status_code == 200
    assert _sessions(conn, "alice") == 1


def _watch(client, rating_key: str = "101", **body) -> dict:
    resp = client.post(
        "/api/watch/stream", json={"rating_key": rating_key, "quality": "best", **body}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_a_player_that_may_airplay_gets_its_own_stream_for_a_tv_with_no_session(alice, tv, plex):
    started = _watch(alice, airplay=True)
    url = started["airplay"]
    assert url.startswith("/api/cast/")
    playlist = tv.get(url)
    assert playlist.status_code == 200
    segment_url = urljoin(url, _first_uri(playlist.text))
    assert segment_url == _segment_url(url)
    assert tv.get(segment_url).content == b"video bytes"
    # The same stream as the player's, not a second one on Plex.
    assert alice.get(started["playlist"]).status_code == 200
    assert sum(path == f"{TRANSCODE}/start.m3u8" for path, _ in plex.calls) == 1


def test_a_player_that_does_not_airplay_gets_no_address_without_a_session(alice):
    assert _watch(alice)["airplay"] is None


@pytest.mark.parametrize("end", [_sign_out, _stop, _reaped, _ran_out])
def test_a_players_airplay_address_ends_with_its_stream_or_session(alice, tv, conn, clock, end):
    started = _watch(alice, airplay=True)
    url = started["airplay"]
    assert tv.get(url).status_code == 200
    end(alice, conn, clock, started)
    for path in (url, _segment_url(url)):
        assert tv.get(path).status_code == 404


def test_a_players_airplay_address_reads_its_own_stream_alone(alice, tv):
    first = _watch(alice, "101", airplay=True)
    second = _watch(alice, "102", airplay=True)
    alice.post(f"/api/watch/stream/{first['stream_id']}/stop")
    assert tv.get(first["airplay"]).status_code == 404
    assert tv.get(second["airplay"]).status_code == 200
    # The stream's id is no ticket.
    assert tv.get(f"/api/cast/{first['stream_id']}/index.m3u8").status_code == 404


def test_an_airplay_address_that_ran_out_is_refused_and_leaves_the_players_stream(alice, tv, clock):
    started = _watch(alice, airplay=True)
    url = started["airplay"]
    assert tv.get(url).status_code == 200
    clock.now += TICKET_SECONDS
    # Whoever still holds the old address reads nothing, and ends nothing.
    for path in (url, _segment_url(url), url):
        assert tv.get(path).status_code == 404
    assert alice.get(started["playlist"]).status_code == 200


@pytest.mark.parametrize("address", [str, _segment_url], ids=["playlist", "segment"])
def test_a_paused_airplay_tv_keeps_the_stream_as_long_as_a_cast(alice, tv, clock, address):
    started = _watch(alice, airplay=True)
    assert tv.get(address(started["airplay"])).status_code == 200
    # A paused TV reads nothing, and a paused phone saves nothing.
    clock.now += TV_IDLE_TIMEOUT_SECONDS - 1
    assert plex_stream.get_stream_manager().reap() == 0
    assert tv.get(started["airplay"]).status_code == 200


@pytest.mark.parametrize("kind", ["cast", "airplay"])
def test_a_paused_tv_keeps_its_stream_for_two_hours_and_no_longer(alice, tv, clock, kind):
    url = _cast(alice)["url"] if kind == "cast" else _watch(alice, airplay=True)["airplay"]
    assert tv.get(url).status_code == 200
    manager = plex_stream.get_stream_manager()
    clock.now += 2 * 3600 - 60
    assert manager.reap() == 0
    clock.now += 61
    assert manager.reap() == 1
    assert tv.get(url).status_code == 404


def test_a_player_that_may_airplay_but_reads_alone_is_reaped_as_any_player(alice, tv, clock):
    started = _watch(alice, airplay=True)
    playlist = alice.get(started["playlist"])
    segment = urljoin(started["playlist"], _first_uri(playlist.text))
    assert alice.get(segment).status_code == 200
    tv.head(started["airplay"])
    clock.now += IDLE_TIMEOUT_SECONDS + 1
    assert plex_stream.get_stream_manager().reap() == 1


@pytest.fixture
def kept(monkeypatch, clock):
    """Casts kept in the database, as mediaman keeps them."""
    monkeypatch.setattr(tickets, "_store", TicketStore(clock=clock, db=get_db))
    monkeypatch.setattr(cast, "_RETRY_AT", {})
    monkeypatch.setattr(cast, "_MISSING", set())
    monkeypatch.setattr(cast, "_REVIVING", set())


def _restart(monkeypatch, clock) -> FakePlex:
    """A new run of mediaman on the same database, as after a kill: nothing held in memory."""
    fake = FakePlex()
    manager = StreamManager(
        lambda: (PLEX_URL, TOKEN), session=fake, clock=clock, place_saver=save_tv_place
    )
    monkeypatch.setattr(plex_stream, "_manager", manager)
    monkeypatch.setattr(tickets, "_store", TicketStore(clock=clock, db=get_db))
    return fake


def _starts(fake: FakePlex) -> int:
    return sum(path == f"{TRANSCODE}/start.m3u8" for path, _ in fake.calls)


def test_a_cast_goes_on_after_a_restart_with_the_same_title_quality_and_tracks(
    alice, tv, conn, clock, kept, monkeypatch
):
    url = _cast(alice, audio="22", subtitle="32", quality="medium")["url"]
    assert tv.get(_segment_url(url)).status_code == 200
    again = _restart(monkeypatch, clock)
    for path in (_segment_url(url), url, _segment_url(url)):
        resp = tv.get(path)
        assert resp.status_code == 200, path
    assert resp.content == b"video bytes"
    assert _starts(again) == 1
    params = again.decision()
    assert params["path"] == "/library/metadata/101"
    assert (params["audioStreamID"], params["subtitleStreamID"]) == ("22", "32")
    assert (params["subtitles"], params["videoResolution"]) == ("burn", "1280x720")
    assert "X-Plex-Client-Profile-Extra" in params
    assert _ticket(url) not in "\n".join(conn.iterdump())


def test_an_airplay_tv_goes_on_after_a_restart_with_the_players_title_and_quality(
    alice, tv, clock, kept, monkeypatch
):
    url = _watch(alice, airplay=True, quality="medium")["airplay"]
    assert tv.get(_segment_url(url)).status_code == 200
    again = _restart(monkeypatch, clock)
    for path in (url, _segment_url(url)):
        assert tv.get(path).status_code == 200, path
    assert _starts(again) == 1
    params = again.decision()
    assert (params["path"], params["videoResolution"]) == ("/library/metadata/101", "1280x720")


def test_a_cast_that_goes_on_after_a_restart_reduces_loud_sounds_as_its_person_now_asks(
    alice, tv, conn, clock, kept, monkeypatch
):
    url = _cast(alice)["url"]
    track_choices.set_reduces_loud(conn, "alice", True)
    _restart(monkeypatch, clock)
    assert tv.get(_segment_url(url)).status_code == 200
    held = tickets.get_ticket_store().read(_ticket(url))
    assert plex_stream.get_stream_manager().peek(held.stream_id, "alice").loud == "unavailable"


def test_a_cast_goes_on_after_more_than_one_restart(alice, tv, clock, kept, monkeypatch):
    url = _cast(alice)["url"]
    for _ in range(2):
        again = _restart(monkeypatch, clock)
        assert tv.get(_segment_url(url)).status_code == 200
        assert _starts(again) == 1


@pytest.mark.parametrize("end", [_sign_out, _stop, _must_change, _ran_out, _delete_user])
def test_a_cast_that_ended_does_not_come_back_after_a_restart(
    alice, tv, conn, clock, kept, monkeypatch, end
):
    started = _cast(alice)
    end(alice, conn, clock, started)
    tv.get(started["url"])
    again = _restart(monkeypatch, clock)
    assert tv.get(_segment_url(started["url"])).status_code == 404
    assert _starts(again) == 0


def test_a_stopped_cast_does_not_come_back_from_a_restart_before_the_tv_reads(
    alice, tv, conn, clock, kept, monkeypatch
):
    started = _cast(alice)
    _stop(alice, conn, clock, started)
    assert conn.execute("SELECT COUNT(*) FROM cast_tickets").fetchone()[0] == 0
    again = _restart(monkeypatch, clock)
    assert tv.get(_segment_url(started["url"])).status_code == 404
    assert _starts(again) == 0


@pytest.mark.parametrize("end", [_sign_out, _must_change, _delete_user])
def test_a_cast_ended_while_mediaman_was_down_does_not_come_back(
    alice, tv, conn, clock, kept, monkeypatch, end
):
    started = _cast(alice)
    again = _restart(monkeypatch, clock)
    end(alice, conn, clock, started)
    assert tv.get(_segment_url(started["url"])).status_code == 404
    assert _starts(again) == 0
    assert conn.execute("SELECT COUNT(*) FROM cast_tickets").fetchone()[0] == 0


def test_a_cast_whose_session_ran_out_goes_on_after_a_restart(
    alice, tv, conn, clock, kept, monkeypatch
):
    url = _cast(alice)["url"]
    _session_over(alice, conn, clock, None)
    assert tv.get(url).status_code == 200
    _cleanup_expired_with_commit(conn, "2026-01-01T00:00:00+00:00")
    _restart(monkeypatch, clock)
    assert tv.get(_segment_url(url)).status_code == 200


def test_a_cast_whose_title_took_plex_too_long_to_find_after_a_restart_is_tried_again_later(
    alice, tv, clock, kept, monkeypatch
):
    url = _cast(alice)["url"]
    again = _restart(monkeypatch, clock)
    looked_up = PlexWatch._metadata

    def slow(self, key, query=""):
        clock.now += plex_stream.ASK_DEADLINE_SECONDS
        return looked_up(self, key, query)

    monkeypatch.setattr(PlexWatch, "_metadata", slow)
    failed = tv.get(_segment_url(url))
    assert failed.status_code == 503
    assert _starts(again) == 0


def test_a_cast_plex_cannot_start_again_is_tried_again_a_little_later(
    alice, tv, clock, kept, monkeypatch
):
    url = _cast(alice)["url"]
    again = _restart(monkeypatch, clock)
    again.reads_fail = True
    failed = tv.get(_segment_url(url))
    assert (failed.status_code, failed.headers["retry-after"]) == (503, "10")
    assert failed.headers["access-control-allow-origin"] == "*"
    again.reads_fail = False
    tried = _starts(again)
    assert tv.get(_segment_url(url)).status_code == 503
    assert _starts(again) == tried
    clock.now += 10
    assert tv.get(_segment_url(url)).status_code == 200


def test_a_paired_tvs_own_stream_is_not_started_again_by_a_restart(app, tv, conn, clock, kept):
    # The TV app starts its own play again after a restart; a second start would replace it.
    request = Request({"type": "http", "app": app, "headers": [], "method": "GET", "path": "/"})
    body = cast._CastRequest(rating_key="101")
    manager = plex_stream.get_stream_manager()
    cast._start(request, body, "alice", "tv-token-hash", manager, manager.now())
    assert conn.execute("SELECT COUNT(*) FROM cast_tickets").fetchone()[0] == 0


def test_a_kept_cast_that_was_stopped_is_not_started_again_without_a_restart(alice, tv, plex, kept):
    started = _cast(alice)
    _stop(alice, None, None, started)
    before = _starts(plex)
    for _ in range(2):
        assert tv.get(_segment_url(started["url"])).status_code == 404
    assert _starts(plex) == before


def _kept_rows(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM cast_tickets").fetchone()[0]


def test_a_cast_started_anew_after_a_restart_is_not_replaced_by_the_old_address(
    alice, tv, conn, clock, kept, monkeypatch
):
    old = _cast(alice)
    _restart(monkeypatch, clock)
    new = _cast(alice)
    assert tv.get(_segment_url(old["url"])).status_code == 404
    assert tv.get(_segment_url(new["url"])).status_code == 200
    assert _progress(alice, new["stream_id"]).status_code == 200


def test_an_old_address_after_a_restart_leaves_the_persons_own_stream_of_the_title(
    alice, tv, conn, clock, kept, monkeypatch
):
    old = _cast(alice)
    _restart(monkeypatch, clock)
    playing = _watch(alice)
    assert tv.get(_segment_url(old["url"])).status_code == 404
    assert _progress(alice, playing["stream_id"]).status_code == 200
    assert _kept_rows(conn) == 0


def _sign_out_everywhere(client, conn, clock, started):
    destroy_all_sessions_for(conn, "alice")


def _sign_out_from_elsewhere(client, conn, clock, started):
    casting = hash_token(client.cookies[HOST_SESSION_COOKIE])
    (public_id,) = conn.execute(
        "SELECT public_id FROM admin_sessions WHERE token_hash = ?", (casting,)
    ).fetchone()
    other = create_session(conn, "alice")
    assert end_other_session(conn, "alice", public_id, current_token=other) == "ended"


@pytest.mark.parametrize(
    "end", [_sign_out, _new_password, _sign_out_everywhere, _sign_out_from_elsewhere]
)
def test_ending_a_session_past_its_end_still_ends_its_cast(alice, tv, conn, clock, kept, end):
    started = _cast(alice)
    _session_over(alice, conn, clock, started)
    assert tv.get(started["url"]).status_code == 200
    end(alice, conn, clock, started)
    assert tv.get(_segment_url(started["url"])).status_code == 404
    assert _kept_rows(conn) == 0


def test_a_cast_the_reaper_ended_does_not_come_back_past_its_sessions_end(
    alice, tv, conn, clock, kept, monkeypatch
):
    started = _cast(alice)
    set_must_change_password(conn, "alice", True)
    assert plex_stream.get_stream_manager().reap() == 1
    set_must_change_password(conn, "alice", False)
    # The session is gone and its end passed: only the ending of the Cast tells it from one that
    # ran out.
    conn.execute("DELETE FROM admin_sessions")
    conn.execute("UPDATE cast_tickets SET session_ends = 1")
    conn.commit()
    again = _restart(monkeypatch, clock)
    assert tv.get(_segment_url(started["url"])).status_code == 404
    assert _starts(again) == 0


def test_stopping_a_cast_after_a_restart_ends_the_stream_started_again(
    alice, tv, conn, clock, kept, monkeypatch
):
    started = _cast(alice)
    _restart(monkeypatch, clock)
    assert tv.get(_segment_url(started["url"])).status_code == 200
    assert alice.post(f"/api/watch/stream/{started['stream_id']}/stop").status_code == 204
    assert not plex_stream.get_stream_manager().plays("alice", "101")
    assert tv.get(_segment_url(started["url"])).status_code == 404


def test_stopping_a_cast_after_a_restart_before_the_tv_reads_keeps_it_from_coming_back(
    alice, tv, conn, clock, kept, monkeypatch
):
    started = _cast(alice)
    again = _restart(monkeypatch, clock)
    _stop(alice, conn, clock, started)
    assert tv.get(_segment_url(started["url"])).status_code == 404
    assert _starts(again) == 0


def test_a_read_while_the_cast_starts_again_is_told_at_once_to_ask_again(
    alice, tv, clock, kept, monkeypatch
):
    url = _segment_url(_cast(alice)["url"])
    again = _restart(monkeypatch, clock)
    entered, release = threading.Event(), threading.Event()

    def slow() -> None:
        entered.set()
        release.wait(5)

    again.on_start = slow
    first: list[int] = []
    reader = threading.Thread(target=lambda: first.append(tv.get(url).status_code))
    reader.start()
    try:
        assert entered.wait(5)
        meanwhile = tv.get(url)
    finally:
        release.set()
        reader.join(10)
    assert (meanwhile.status_code, meanwhile.headers["retry-after"]) == (503, "1")
    assert first == [200]
    assert _starts(again) == 1


def test_a_cast_that_cannot_be_kept_is_stopped_rather_than_left_behind_an_error(
    alice, clock, monkeypatch
):
    broken = sqlite3.connect(":memory:", check_same_thread=False)
    broken.execute(tickets._TABLE.replace("stream_id TEXT", "stream_id TEXT CHECK (0)"))
    monkeypatch.setattr(tickets, "_store", TicketStore(clock=clock, db=lambda: broken))
    resp = _start(alice)
    assert resp.status_code == 503
    assert not plex_stream.get_stream_manager().plays("alice", "101")


def _while_the_cast_starts_again(read, hold, meanwhile) -> list[int]:
    """Run *meanwhile* while the TV's *read* is held where *hold* blocks it, once."""
    entered, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def once() -> None:
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            release.wait(5)

    hold(once)
    answers: list[int] = []
    reader = threading.Thread(target=lambda: answers.append(read()))
    reader.start()
    try:
        assert entered.wait(5)
        meanwhile()
    finally:
        release.set()
        reader.join(10)
    return answers


def _hold_in_plex_start(again):
    def hold(once):
        again.on_start = once

    return hold


def _hold_before_the_start(monkeypatch):
    def hold(once):
        real = cast.is_in_libraries

        def held(*args):
            once()
            return real(*args)

        monkeypatch.setattr(cast, "is_in_libraries", held)

    return hold


@pytest.mark.parametrize("where", ["before_the_start", "in_plex_start"])
def test_a_page_that_casts_again_while_the_old_cast_starts_again_keeps_its_cast(
    alice, tv, conn, clock, kept, monkeypatch, where
):
    old = _cast(alice)
    again = _restart(monkeypatch, clock)
    hold = (
        _hold_in_plex_start(again)
        if where == "in_plex_start"
        else _hold_before_the_start(monkeypatch)
    )
    reopened: list = []
    read = _while_the_cast_starts_again(
        lambda: tv.get(_segment_url(old["url"])).status_code,
        hold,
        lambda: reopened.append(_start(alice, page="page-one-1", asked_s=30)),
    )
    assert reopened[0].status_code == 200, reopened[0].text
    new = reopened[0].json()
    assert read == [404]
    assert _progress(alice, new["stream_id"]).status_code == 200
    assert tv.get(_segment_url(new["url"])).status_code == 200


def _failing_deletes(conn) -> None:
    conn.execute(
        "CREATE TRIGGER no_delete BEFORE DELETE ON cast_tickets"
        " BEGIN SELECT RAISE(ABORT, 'disk I/O error'); END"
    )
    conn.commit()


def test_a_cast_that_may_no_longer_play_is_reaped_while_the_database_fails(
    alice, conn, clock, kept
):
    _cast(alice)
    _failing_deletes(conn)
    set_must_change_password(conn, "alice", True)
    assert plex_stream.get_stream_manager().reap() == 1


def test_a_tv_whose_cast_may_no_longer_play_is_refused_while_the_database_fails(
    alice, tv, conn, clock, kept
):
    started = _cast(alice)
    _failing_deletes(conn)
    set_must_change_password(conn, "alice", True)
    assert tv.get(_segment_url(started["url"])).status_code == 404


def _not_in_plex(monkeypatch) -> None:
    def gone(self, key, query=""):
        raise PlexItemNotFound("Item not found in Plex")

    monkeypatch.setattr(PlexWatch, "_metadata", gone)


def test_a_cast_kept_with_a_quality_no_start_takes_is_refused_and_forgotten(
    alice, tv, conn, clock, kept, monkeypatch
):
    url = _cast(alice)["url"]
    _restart(monkeypatch, clock)
    conn.execute("UPDATE cast_tickets SET quality = 'bogus'")
    conn.commit()
    assert tv.get(_segment_url(url)).status_code == 404
    assert _kept_rows(conn) == 0


def test_a_title_plex_does_not_find_again_a_little_later_is_refused_and_forgotten(
    alice, tv, conn, clock, kept, monkeypatch
):
    url = _cast(alice)["url"]
    _restart(monkeypatch, clock)
    _not_in_plex(monkeypatch)
    assert tv.get(_segment_url(url)).status_code == 503
    assert _kept_rows(conn) == 1
    clock.now += 10
    assert tv.get(_segment_url(url)).status_code == 404
    assert _kept_rows(conn) == 0


def test_a_title_plex_does_not_find_while_it_starts_goes_on_once_found(
    alice, tv, conn, clock, kept, monkeypatch
):
    url = _cast(alice)["url"]
    _restart(monkeypatch, clock)
    with monkeypatch.context() as starting:
        _not_in_plex(starting)
        assert tv.get(_segment_url(url)).status_code == 503
    clock.now += 10
    assert tv.get(_segment_url(url)).status_code == 200


def test_stopping_a_cast_after_a_restart_saves_where_the_tv_got_to(
    alice, tv, conn, clock, kept, monkeypatch
):
    started = _cast(alice)
    _restart(monkeypatch, clock)
    assert tv.get(_segment_url(started["url"])).status_code == 200
    alice.post(
        f"/api/watch/stream/{started['stream_id']}/stop", json={"position_s": 1234, "played_s": 0}
    )
    rows = conn.execute("SELECT username, position_s FROM watch_progress").fetchall()
    assert [tuple(r) for r in rows] == [("alice", 1234)]


def _admin_reset(client, conn, clock, started):
    assert reset_password(conn, "alice", "another-long-pass-77", audit_actor="root")


@pytest.mark.parametrize("end", [_sign_out_everywhere, _admin_reset, _delete_user])
def test_ending_all_of_a_persons_sessions_forgets_their_kept_casts_at_once(
    alice, conn, clock, kept, end
):
    started = _cast(alice)
    end(alice, conn, clock, started)
    assert _kept_rows(conn) == 0


def test_a_stop_ends_the_cast_while_the_database_fails(alice, conn, clock, kept):
    started = _cast(alice)
    _failing_deletes(conn)
    assert alice.post(f"/api/watch/stream/{started['stream_id']}/stop").status_code == 204
    assert not plex_stream.get_stream_manager().plays("alice", "101")


def test_a_stop_ends_the_stream_when_its_place_cannot_be_saved(alice, conn, clock):
    started = _cast(alice)
    conn.execute(
        "CREATE TRIGGER no_progress BEFORE INSERT ON watch_progress"
        " BEGIN SELECT RAISE(ABORT, 'disk I/O error'); END"
    )
    conn.commit()
    stop = alice.post(
        f"/api/watch/stream/{started['stream_id']}/stop", json={"position_s": 1234, "played_s": 0}
    )
    assert stop.status_code == 204
    assert not plex_stream.get_stream_manager().plays("alice", "101")


def test_a_cast_that_cannot_be_held_again_is_ended_and_the_tv_told_to_ask_again(
    alice, tv, conn, clock, kept, monkeypatch
):
    url = _cast(alice)["url"]
    _restart(monkeypatch, clock)
    conn.execute(
        "CREATE TRIGGER no_update BEFORE UPDATE ON cast_tickets"
        " BEGIN SELECT RAISE(ABORT, 'disk I/O error'); END"
    )
    conn.commit()
    resp = tv.get(_segment_url(url))
    assert (resp.status_code, resp.headers.get("retry-after")) == (503, "10")
    assert not plex_stream.get_stream_manager().plays("alice", "101")


def _locked(*args, **kwargs):
    raise sqlite3.OperationalError("database is locked")


@pytest.mark.parametrize(
    ("restarted", "reads"), [(False, (cast, "_may_still_watch")), (True, (TicketStore, "kept"))]
)
def test_a_tv_read_the_database_cannot_answer_is_told_to_ask_again(
    alice, tv, conn, clock, kept, monkeypatch, restarted, reads
):
    url = _cast(alice)["url"]
    if restarted:
        _restart(monkeypatch, clock)
    monkeypatch.setattr(*reads, _locked)
    resp = tv.get(_segment_url(url))
    assert (resp.status_code, resp.headers.get("retry-after")) == (503, "10")
    assert resp.headers["access-control-allow-origin"] == "*"


def test_a_cast_that_lost_its_stream_as_it_started_again_is_forgotten(
    alice, tv, conn, clock, kept, monkeypatch
):
    url = _cast(alice)["url"]
    again = _restart(monkeypatch, clock)
    read = _while_the_cast_starts_again(
        lambda: tv.get(_segment_url(url)).status_code,
        _hold_in_plex_start(again),
        lambda: _watch(alice),
    )
    assert read == [404]
    assert _kept_rows(conn) == 0


@pytest.mark.parametrize("body", [{}, {"quality": "auto"}])
def test_an_automatic_cast_answers_automatic_and_says_what_plays(alice, plex, body):
    started = _cast(alice, **body)

    assert started["quality"] == "auto"
    assert started["played_quality"] == "best"


@pytest.fixture
def beside(monkeypatch):
    monkeypatch.setitem(globals(), "ITEM", ITEM.replace("</Part>", f"{BESIDE}</Part>"))


def test_a_cast_that_takes_text_tracks_has_a_subtitle_beside_the_video_left_out_of_the_picture(
    alice, plex, beside
):
    started = _cast(alice, subtitle="33", text_tracks=True)

    decided = plex.decision()
    assert decided["subtitles"] == "none" and "subtitleStreamID" not in decided
    assert (started["subtitle"], started["subtitle_burned"], started["text_subtitles"]) == (
        "33",
        False,
        ["33"],
    )
    assert started["subtitle_vtt"] == started["url"].replace("index.m3u8", "subtitles/33.vtt")


@pytest.mark.parametrize(("subtitle", "text_tracks"), [("31", True), ("33", False)])
def test_a_subtitle_inside_the_video_or_one_for_a_cast_without_text_tracks_is_burned_in(
    alice, plex, beside, subtitle, text_tracks
):
    started = _cast(alice, subtitle=subtitle, text_tracks=text_tracks)

    decided = plex.decision()
    assert (decided["subtitles"], decided["subtitleStreamID"]) == ("burn", subtitle)
    assert (started["subtitle_burned"], started["subtitle_vtt"]) == (True, None)


def test_the_chromecast_reads_the_whole_subtitle_with_its_ticket_from_any_origin(alice, tv, beside):
    vtt = _cast(alice, subtitle="33", text_tracks=True)["subtitle_vtt"]

    resp = tv.get(vtt)
    preflight = tv.options(vtt)

    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/vtt")
    assert "00:00:02.499 --> 00:00:06.416" in resp.text and TOKEN not in resp.text
    assert resp.headers["access-control-allow-origin"] == "*"
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == "*"


def test_a_cast_whose_subtitle_is_a_track_goes_on_after_a_restart_with_it_unburned_and_readable(
    alice, tv, clock, kept, monkeypatch, beside
):
    started = _cast(alice, subtitle="33", text_tracks=True)
    again = _restart(monkeypatch, clock)

    assert tv.get(started["url"]).status_code == 200
    decided = next(p for path, p in again.calls if path == f"{TRANSCODE}/decision")
    assert decided["subtitles"] == "none" and "subtitleStreamID" not in decided
    assert tv.get(started["subtitle_vtt"]).status_code == 200


@pytest.fixture
def inside(monkeypatch, tmp_path):
    """Subtitle 31 is text inside the video file, which is read here in windows."""
    video = tmp_path / "Film (2024).mkv"
    video.write_bytes(tiny_mkv([(2499, 6416, "Signs.")]))
    _fake(tmp_path, monkeypatch)
    monkeypatch.setattr(subtitle_files, "_unreadable", {})
    item = ITEM.replace('<Part id="7">', f'<Part id="7" file="{video}">').replace(
        '<Stream id="31" streamType="3"', '<Stream id="31" streamType="3" index="2" codec="srt"'
    )
    monkeypatch.setitem(globals(), "ITEM", item)


def _master(url: str) -> str:
    return url.replace("index.m3u8", "master.m3u8")


def test_a_cast_that_takes_text_tracks_has_a_subtitle_inside_the_video_left_out_of_the_picture(
    alice, plex, inside
):
    started = _cast(alice, subtitle="31", text_tracks=True)

    decided = plex.decision()
    assert decided["subtitles"] == "none" and "subtitleStreamID" not in decided
    assert (started["subtitle_burned"], started["text_subtitles_windowed"]) == (False, ["31"])
    assert started["master_url"] == _master(started["url"])


def test_the_master_playlist_offers_the_stream_with_its_text_subtitles_as_a_group(
    alice, tv, inside, beside
):
    started = _cast(alice, subtitle="31", text_tracks=True)

    master = tv.get(started["master_url"])

    assert master.status_code == 200
    assert master.headers["content-type"] == "application/vnd.apple.mpegurl"
    assert master.headers["access-control-allow-origin"] == "*"
    lines = master.text.splitlines()
    media = [line for line in lines if line.startswith("#EXT-X-MEDIA:TYPE=SUBTITLES")]
    assert [m.split('URI="')[1] for m in media] == ['subtitles/31.m3u8"', 'subtitles/33.m3u8"']
    assert len({m.split("NAME=")[1].split(",")[0] for m in media}) == 2
    variant = lines.index(next(line for line in lines if line.startswith("#EXT-X-STREAM-INF")))
    assert 'SUBTITLES="' in lines[variant] and lines[variant + 1] == "index.m3u8"
    assert TOKEN not in master.text and "plex-lan" not in master.text


def test_a_subtitle_inside_the_video_is_given_in_windows_the_tv_reads_with_its_ticket(
    alice, tv, inside
):
    started = _cast(alice, subtitle="31", text_tracks=True)
    playlist_url = urljoin(_master(started["url"]), "subtitles/31.m3u8")

    playlist = tv.get(playlist_url)
    uris = [line for line in playlist.text.splitlines() if line and not line.startswith("#")]
    durations = [
        float(line.split(":")[1].rstrip(","))
        for line in playlist.text.splitlines()
        if line.startswith("#EXTINF")
    ]
    window = tv.get(urljoin(playlist_url, uris[1]))

    assert playlist.status_code == 200 and "#EXT-X-ENDLIST" in playlist.text
    assert uris[:2] == ["31.vtt?from=0&ts=1", "31.vtt?from=300&ts=1"]
    assert sum(durations) == pytest.approx(6000)
    assert window.status_code == 200 and "In it." in window.text


def test_a_subtitle_window_of_a_stream_in_mpeg_ts_says_where_its_time_starts_in_the_segments(
    alice, tv, inside, beside
):
    started = _cast(alice, subtitle="31", text_tracks=True)
    base = urljoin(_master(started["url"]), "subtitles/")

    for window in (tv.get(base + "31.vtt?from=0&ts=1"), tv.get(base + "33.vtt?ts=1")):
        assert window.status_code == 200
        assert window.text.startswith(
            "WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:126000,LOCAL:00:00:00.000\n\n"
        )
        assert int(window.headers["content-length"]) == len(window.content)


@pytest.mark.parametrize(
    "head", [b"\xef\xbb\xbfWEBVTT\n", b"WEBVTT\r\n", b"\xef\xbb\xbfWEBVTT\r\n", b"WEBVTT - Kind\n"]
)
def test_a_subtitle_window_whose_header_line_differs_still_says_where_its_time_starts(
    alice, tv, inside, beside, monkeypatch, head
):
    made = cast.stream_subtitle

    def headed(*args, **kwargs):
        answer = made(*args, **kwargs)
        answer.body = head + bytes(answer.body).split(b"\n", 1)[1]
        answer.headers["content-length"] = str(len(answer.body))
        return answer

    monkeypatch.setattr(cast, "stream_subtitle", headed)
    started = _cast(alice, subtitle="31", text_tracks=True)
    window = tv.get(urljoin(_master(started["url"]), "subtitles/31.vtt?from=0&ts=1"))

    assert window.status_code == 200
    assert window.content.startswith(head + b"X-TIMESTAMP-MAP=MPEGTS:126000,LOCAL:00:00:00.000\n")
    assert window.content.count(b"X-TIMESTAMP-MAP") == 1
    assert int(window.headers["content-length"]) == len(window.content)


def test_the_whole_subtitle_a_chromecast_side_loads_has_no_timestamp_map(alice, tv, beside):
    vtt = _cast(alice, subtitle="33", text_tracks=True)["subtitle_vtt"]

    assert "X-TIMESTAMP-MAP" not in tv.get(vtt).text


def test_a_subtitle_of_a_stream_in_fragmented_mp4_has_no_timestamp_map(
    alice, tv, inside, monkeypatch
):
    started = _cast(alice, subtitle="31", text_tracks=True)
    manager = cast.get_stream_manager()
    real = manager.peek
    monkeypatch.setattr(
        type(manager),
        "peek",
        lambda self, *a: (
            lambda s: replace(s, quality="original", info={**s.info, "container": "mp4"})
        )(real(*a)),
    )

    window = tv.get(urljoin(_master(started["url"]), "subtitles/31.vtt?from=0&ts=1"))

    assert window.status_code == 200 and "X-TIMESTAMP-MAP" not in window.text


def _master_of(names: dict, tracks: list[str]) -> list[str]:
    stream = StreamInfo(
        rating_key="1",
        quality="best",
        info={"text_subtitles": dict.fromkeys(tracks, "x"), "subtitle_names": names},
    )
    return cast._master_playlist(stream).splitlines()


def test_a_master_playlist_label_cannot_break_out_of_its_quotes_or_line():
    lines = _master_of(
        {"1": ['En"glish\nINJECTED\x07\x7f', "en"], "2": ["Bad", "en\nX"], "3": ["Ok", "pt-BR"]},
        ["1", "2", "3"],
    )

    media = [line for line in lines if line.startswith("#EXT-X-MEDIA")]
    assert len(media) == 3 and not any(line.startswith("INJECTED") for line in lines)
    assert 'NAME="EnglishINJECTED"' in media[0]
    assert "LANGUAGE" not in media[1] and 'LANGUAGE="pt-BR"' in media[2]


def test_a_hundred_and_fifty_tracks_of_one_label_are_all_named_apart():
    tracks = [str(i) for i in range(1, 151)]

    lines = _master_of({t: ["English", "en"] for t in tracks}, tracks)

    names = [m.split('NAME="')[1].split('"')[0] for m in lines if m.startswith("#EXT-X-MEDIA")]
    assert len(names) == len(set(names)) == 150


def test_a_subtitle_beside_the_video_is_one_segment_of_the_whole_title(alice, tv, beside):
    started = _cast(alice, subtitle="33", text_tracks=True)

    playlist = tv.get(urljoin(_master(started["url"]), "subtitles/33.m3u8"))

    assert [line for line in playlist.text.splitlines() if not line.startswith("#")] == [
        "33.vtt?ts=1"
    ]
    assert "#EXTINF:6000.000," in playlist.text


def test_a_subtitle_the_stream_does_not_hold_has_no_playlist(alice, tv, inside):
    started = _cast(alice, text_tracks=True)

    assert tv.get(urljoin(_master(started["url"]), "subtitles/32.m3u8")).status_code == 404


def test_a_cast_whose_subtitle_inside_the_video_is_a_track_reads_it_after_a_restart(
    alice, tv, clock, kept, monkeypatch, inside
):
    started = _cast(alice, subtitle="31", text_tracks=True)
    _restart(monkeypatch, clock)

    playlist = tv.get(urljoin(_master(started["url"]), "subtitles/31.m3u8"))

    assert playlist.status_code == 200
    assert tv.get(started["url"].replace("index.m3u8", "subtitles/31.vtt")).status_code == 200


# --- a TV on Automatic or Original: the step it starts at, and HEVC ---

HEVC_PLAYLIST = (
    '#EXTM3U\n#EXT-X-TARGETDURATION:8\n#EXT-X-MAP:URI="header"\n#EXTINF:8.0,\n00000.ts\n'
    "#EXT-X-ENDLIST\n"
)


_PLAIN = plex_stream_decodes()


@pytest.fixture
def tv_id(conn) -> int:
    row = conn.execute(
        "INSERT INTO tvs (kind, name, address, created_at)"
        " VALUES ('older', 'Den', '192.0.2.7', '2026-01-01')"
    )
    conn.commit()
    return row.lastrowid


def _tv_play(app, conn, tv_id, quality="auto", *, decodes=_PLAIN, choice=None, ua="agent-1"):
    request = Request({"type": "http", "app": app, "headers": [], "method": "GET", "path": "/"})
    manager = plex_stream.get_stream_manager()
    answer = cast._start(
        request,
        cast._CastRequest(rating_key="101", quality=quality),
        "alice",
        "tv-token-hash",
        manager,
        manager.now(),
        decodes=decodes,
        choice=choice,
        tv_id=tv_id,
        agent=ua,
    )
    assert answer.status_code == 200, answer.body
    return json.loads(bytes(answer.body))


def _remember(conn, tv_id, step):
    conn.execute("UPDATE tvs SET adapt_quality = ? WHERE id = ?", (step, tv_id))
    conn.commit()


def test_a_tv_on_automatic_starts_at_the_step_remembered_for_it(app, conn, tv_id, plex):
    _remember(conn, tv_id, "medium")
    started = _tv_play(app, conn, tv_id)
    assert started["played_quality"] == "medium"
    adapt = started["adapt"]
    assert (adapt["from"], adapt["step"], adapt["original_ok"]) == ("auto", "medium", False)
    assert [rung["id"] for rung in adapt["ladder"]][:2] == ["best", "1080p-5000"]
    assert adapt["run"]


def test_a_tv_on_automatic_with_nothing_remembered_or_original_starts_at_best(
    app, conn, tv_id, plex
):
    assert _tv_play(app, conn, tv_id)["played_quality"] == "best"
    _remember(conn, tv_id, "original")
    assert _tv_play(app, conn, tv_id)["adapt"]["step"] == "best"


def test_an_original_remembered_as_a_step_is_converted_at_it_without_a_reason_given(
    app, conn, tv_id, plex
):
    _remember(conn, tv_id, "low")
    started = _tv_play(app, conn, tv_id, "original")
    assert started["played_quality"] == "low"
    assert started["adapt"]["from"] == "original"
    assert started["original_why"] is None


def test_a_step_restart_plays_its_step_and_keeps_its_run(app, conn, tv_id, plex):
    _remember(conn, tv_id, "best")
    choice = plex_players_choice(step="720p-2000", adapt_run="run-1")
    started = _tv_play(app, conn, tv_id, choice=choice)
    assert started["played_quality"] == "720p-2000"
    assert started["adapt"]["run"] == "run-1"


def test_a_quality_picked_by_hand_is_not_adapted(app, conn, tv_id, plex):
    _remember(conn, tv_id, "medium")
    started = _tv_play(app, conn, tv_id, "low")
    assert (started["played_quality"], started["adapt"]) == ("low", None)


def test_a_start_that_is_not_a_tvs_is_as_it_was(app, conn, tv_id, plex):
    _remember(conn, tv_id, "medium")
    started = _tv_play(app, conn, tv_id, decodes=None)
    assert (started["played_quality"], started["adapt"]) == ("best", None)
    assert "hevc" not in plex.decision().get("X-Plex-Client-Profile-Extra", "")


def test_a_tv_that_decodes_hevc_gets_it_where_plex_converts(
    app, conn, tv_id, plex, tv, monkeypatch
):
    monkeypatch.setattr(cast, "_may_still_watch", lambda conn, ticket: True)
    plex.video_decision = "transcode"
    plex.playlist = HEVC_PLAYLIST
    started = _tv_play(app, conn, tv_id, decodes=plex_stream_decodes(hevc_mp4=True))
    assert started["adapt"]["hevc"] is True
    # A fragment is MP4 whatever it is named, and the HEAD says so as the GET does.
    segment = _segment_url(started["url"])
    assert tv.head(segment).headers["content-type"] == "video/mp4"
    assert tv.get(segment).headers["content-type"] == "video/mp4"


def test_a_hand_picked_quality_says_in_the_payload_that_it_is_hevc(app, conn, tv_id, plex):
    plex.video_decision = "transcode"
    plex.playlist = HEVC_PLAYLIST
    started = _tv_play(app, conn, tv_id, "medium", decodes=plex_stream_decodes(hevc_mp4=True))
    assert (started["adapt"], started["hevc"]) == (None, True)
    assert _tv_play(app, conn, tv_id, "medium")["hevc"] is False


def test_a_tv_whose_plex_will_not_convert_to_hevc_gets_h264_and_is_marked(
    app, conn, tv_id, plex, tv, monkeypatch
):
    monkeypatch.setattr(cast, "_may_still_watch", lambda conn, ticket: True)
    decodes = plex_stream_decodes(hevc_mp4=True)
    started = _tv_play(app, conn, tv_id, decodes=decodes)
    assert started["adapt"]["hevc"] is False
    assert tv.head(_segment_url(started["url"])).headers["content-type"] == "video/mp2t"
    marked = conn.execute("SELECT hevc_off_ua FROM tvs WHERE id = ?", (tv_id,)).fetchone()[0]
    assert marked == "agent-1"
    asked = len(plex.calls)
    _tv_play(app, conn, tv_id, decodes=decodes)
    assert "hevc" not in str(plex.calls[asked:])


def test_a_tv_whose_hevc_output_cannot_be_served_gets_h264_and_is_marked(
    app, conn, tv_id, plex, tv, monkeypatch
):
    monkeypatch.setattr(cast, "_may_still_watch", lambda conn, ticket: True)
    plex.video_decision = "transcode"
    plex.playlist = HEVC_PLAYLIST.replace('URI="header"', 'URI="/etc/header"')
    started = _tv_play(app, conn, tv_id, decodes=plex_stream_decodes(hevc_mp4=True))
    assert started["adapt"]["hevc"] is False
    marked = conn.execute("SELECT hevc_off_ua FROM tvs WHERE id = ?", (tv_id,)).fetchone()[0]
    assert marked == "agent-1"


def test_a_play_told_h264_only_is_not_offered_hevc(app, conn, tv_id, plex):
    plex.video_decision = "transcode"
    plex.playlist = HEVC_PLAYLIST
    started = _tv_play(
        app,
        conn,
        tv_id,
        decodes=plex_stream_decodes(hevc_mp4=True),
        choice=plex_players_choice(h264_only=True),
    )
    assert started["adapt"]["hevc"] is False


def test_cues_of_an_hevc_conversion_are_timed_as_those_of_any_conversion(app, conn, tv_id, plex):
    plex.video_decision = "transcode"
    plex.playlist = HEVC_PLAYLIST
    started = _tv_play(app, conn, tv_id, decodes=plex_stream_decodes(hevc_mp4=True))
    answer = Response(b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHi\n")
    held = SimpleNamespace(stream_id=started["stream_id"], user="alice")
    cast._time_cues_as_segments_do(answer, held)
    assert b"X-TIMESTAMP-MAP" in bytes(answer.body)


@pytest.mark.parametrize("quality", ["1080p-5000", "720p-2000"])
def test_a_cast_refuses_the_steps_only_a_tv_has(alice, plex, quality):
    assert _start(alice, quality=quality).status_code == 422
    assert _starts(plex) == 0
