"""Chapter pictures: the owner's live stream only, paths never leave the server, limited."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from mediaman.domain.library.metadata import plex_stream
from mediaman.domain.library.metadata.plex_stream import StreamManager, _Stream
from mediaman.domain.library.metadata.plex_watch import (
    PlexItem,
    PlexMedia,
    PlexUnavailable,
    PlexWatch,
    sized_image_path,
)
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage import disk_cache
from mediaman.web.middleware.viewer_guard import ViewerGuardMiddleware
from mediaman.web.routes.watch import chapter_api

TOKEN = "tok-Zq81-only-in-tests"
PLEX_URL = "http://plex-lan.example.test:32400"
JPEG = b"\xff\xd8\xff\xe0chapter"
THUMBS = ("/library/media/7/chapterImages/1", "", "/library/media/7/chapterImages/3")


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_cache, "_root", None)
    monkeypatch.setattr(disk_cache, "_failed", {})
    monkeypatch.setattr(disk_cache, "_inflight", {})
    disk_cache.init(tmp_path)
    monkeypatch.setattr(chapter_api, "_LIMITER", RateLimiter(120, 60, key="actor"))
    monkeypatch.setattr(chapter_api, "_FETCH_SLOTS", threading.BoundedSemaphore(4))


class FakePlex:
    def __init__(self) -> None:
        self.images: list[str] = []
        self.items = 0
        self.item = _ITEM
        self.delay_s = 0.0


_ITEM = PlexItem(
    type="movie",
    rating_key="101",
    title="t",
    summary="",
    year=None,
    duration_s=100,
    library_section_id="1",
    thumb=None,
    subtitle_selected=False,
    chapter_thumbs=THUMBS,
    media=PlexMedia(part_id="7", part_size="1000"),
)


@pytest.fixture
def plex(monkeypatch) -> FakePlex:
    fake = FakePlex()

    def get_item(self, rating_key, *, marks=False):
        fake.items += 1
        time.sleep(fake.delay_s)
        return fake.item

    def fetch_image(self, path):
        fake.images.append(path)
        time.sleep(fake.delay_s)
        return JPEG, "image/jpeg"

    monkeypatch.setattr(PlexWatch, "get_item", get_item)
    monkeypatch.setattr(PlexWatch, "fetch_image", fetch_image)
    return fake


@pytest.fixture
def manager(monkeypatch) -> StreamManager:
    manager = StreamManager(lambda: (PLEX_URL, TOKEN), clock=lambda: 1100.0)
    manager._streams["s1"] = _Stream("alice", "101", "best", "sid", "/x", 1000.0, 1000.0, {})
    monkeypatch.setattr(plex_stream, "_manager", manager)
    return manager


@pytest.fixture
def plex_settings(conn):
    conn.executemany(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, 'now')",
        [("plex_url", PLEX_URL), ("plex_token", TOKEN)],
    )
    conn.commit()


@pytest.fixture
def alice(app_factory, conn, authed_client, plex, manager, plex_settings):
    app = app_factory(chapter_api.router, conn=conn)
    client = authed_client(app, conn, username="alice")
    client.app_ref = (app, conn)
    return client


def _get(client, n: object, stream_id: str = "s1"):
    return client.get(f"/api/watch/stream/{stream_id}/chapter/{n}.jpg")


def test_the_owner_gets_the_chapter_picture_privately_cached(alice, plex):
    resp = _get(alice, 2)

    assert (resp.status_code, resp.content) == (200, JPEG)
    assert resp.headers["content-type"] == "image/jpeg"
    assert resp.headers["cache-control"] == "private, max-age=86400"
    assert plex.images == [sized_image_path(THUMBS[2], 320)]


def test_a_picture_is_fetched_from_plex_once(alice, plex):
    _get(alice, 0)
    _get(alice, 0)
    assert (plex.items, len(plex.images)) == (1, 1)


@pytest.mark.parametrize("n", ["1", "3", "99", "-1", "x", "9" * 500])
def test_a_chapter_without_a_picture_is_404_and_never_asks_for_one(alice, plex, n):
    assert _get(alice, n).status_code == 404
    assert plex.images == []


def test_someone_elses_stream_is_gone_exactly_like_an_unknown_one(
    app_factory, conn, authed_client, alice, plex
):
    app, _ = alice.app_ref
    bob = authed_client(app, conn, username="bob")

    theirs, unknown = _get(bob, 0), _get(bob, 0, "nope")

    assert theirs.status_code == unknown.status_code == 410
    assert theirs.content == unknown.content
    assert plex.items == 0


def test_a_viewer_gets_their_own_streams_picture_and_never_anothers(
    app_factory, conn, viewer_client, plex, manager, plex_settings
):
    app = app_factory(chapter_api.router, conn=conn)
    app.add_middleware(ViewerGuardMiddleware)
    owner, other = viewer_client(app, conn, username="alice"), viewer_client(app, conn)

    mine, theirs = _get(owner, 0), _get(other, 0)

    assert (mine.status_code, mine.content) == (200, JPEG)
    assert theirs.status_code == 410


@pytest.mark.parametrize("call", ["get_item", "fetch_image"])
def test_a_picture_plex_cannot_give_now_is_asked_again_shortly_as_the_library_s_are(
    alice, monkeypatch, call
):
    def down(self, *args, **kwargs):
        raise PlexUnavailable("bad answer")

    monkeypatch.setattr(PlexWatch, call, down)
    monkeypatch.setattr(disk_cache, "BACKOFF_S", 0.0)
    resp = _get(alice, 0)
    assert resp.status_code == 503
    assert resp.headers["retry-after"] and resp.headers["cache-control"] == "no-store"


def test_new_pictures_are_limited_per_person_and_cached_ones_are_not(alice, monkeypatch):
    monkeypatch.setattr(chapter_api, "_LIMITER", RateLimiter(1, 60, key="actor"))

    assert _get(alice, 0).status_code == 200
    refused = _get(alice, 2)
    assert (refused.status_code, refused.json()["error"]) == (429, "rate_limited")
    assert _get(alice, 0).status_code == 200


def test_a_replaced_file_has_its_own_pictures(alice, plex, monkeypatch):
    monkeypatch.setattr(chapter_api, "_ITEM_FRESH_S", 0.0)
    _get(alice, 0)
    plex.item = replace(_ITEM, media=PlexMedia(part_id="8", part_size="2000"))
    _get(alice, 0)
    assert len(plex.images) == 2


def test_a_menu_opened_on_a_cold_cache_gets_every_picture_from_one_read_of_the_title(alice, plex):
    plex.item = replace(_ITEM, chapter_thumbs=tuple(f"/library/media/7/c/{n}" for n in range(6)))
    plex.delay_s = 0.05
    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(lambda n: _get(alice, n), range(6)))
    assert [a.status_code for a in answers] == [200] * 6
    assert plex.items == 1


def test_a_picture_waits_a_moment_for_a_busy_slot_then_is_refused(alice, plex, monkeypatch):
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    monkeypatch.setattr(chapter_api, "_FETCH_SLOTS", slots)
    monkeypatch.setattr(chapter_api, "_SLOT_WAIT_S", 0.05)
    refused = _get(alice, 0)
    assert (refused.status_code, refused.json()["error"]) == (429, "rate_limited")
