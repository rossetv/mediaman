"""Plex thumbnails are served at the width they are drawn, and revalidated with 304."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import APIRouter, Request
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.library.metadata.plex_watch import PlexItemNotFound, PlexUnavailable
from mediaman.platform.storage import disk_cache
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import browse_api, pages
from tests.helpers.factories import insert_admin_user, insert_settings

THUMB = "/library/metadata/511/thumb/1"


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_cache, "_root", None)
    monkeypatch.setattr(disk_cache, "_failed", {})
    monkeypatch.setattr(disk_cache, "_inflight", {})
    monkeypatch.setattr(disk_cache, "sync", True)
    disk_cache.init(tmp_path)


@pytest.fixture
def asked(monkeypatch) -> list[str]:
    """The Plex picture paths asked for; each answer differs from the last."""
    paths: list[str] = []

    def fetch_image(path):
        paths.append(path)
        return f"jpeg-{len(paths)}".encode(), "image/jpeg"

    def get_item(key):
        return SimpleNamespace(rating_key=key, library_section_id="1", thumb=THUMB)

    fake = SimpleNamespace(get_item=get_item, fetch_image=fetch_image)
    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: fake)
    return paths


@pytest.fixture
def client(app_factory, conn):
    insert_settings(conn, plex_url="http://plex.invalid:32400", plex_token="tok")
    insert_settings(conn, plex_libraries='["1"]')
    insert_admin_user(conn, username="aoife", role="viewer")
    full_screen = APIRouter()

    @full_screen.get("/full-screen/{rating_key}")
    def art(request: Request, rating_key: str):
        return browse_api.thumb_response(request, rating_key, "aoife", 1920)

    app = app_factory(browse_api.router, full_screen, conn=conn)
    test_client = TestClient(app)
    test_client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "aoife"))
    return test_client


def _width(path: str) -> str:
    parts = urlsplit(path)
    assert parts.path == "/photo/:/transcode"
    query = parse_qs(parts.query)
    assert query["url"] == [THUMB]
    return query["width"][0]


def test_a_thumbnail_asked_with_no_width_is_the_original(client, asked):
    assert client.get("/api/watch/thumb/511").status_code == 200
    assert asked == [THUMB]


@pytest.mark.parametrize(
    ("w", "width"),
    [
        ("80", "100"),
        ("300", "300"),
        ("601", "640"),
        ("641", "960"),
        ("961", "1280"),
        ("9999", "1920"),
    ],
)
def test_a_thumbnail_comes_at_the_listed_width_that_covers_the_ask(client, asked, w, width):
    assert client.get(f"/api/watch/thumb/511?w={w}").status_code == 200
    assert [_width(p) for p in asked] == [width]


@pytest.mark.parametrize("w", ["big", "²", "-3", "0"])
def test_a_width_that_is_no_number_is_taken_as_none(client, asked, w):
    assert client.get(f"/api/watch/thumb/511?w={w}").status_code == 200
    assert asked == [THUMB]


def test_each_width_of_a_thumbnail_is_cached_on_its_own(client, asked):
    small = client.get("/api/watch/thumb/511?w=100").content
    card = client.get("/api/watch/thumb/511").content

    assert small != card
    assert client.get("/api/watch/thumb/511?w=100").content == small
    assert len(asked) == 2


def test_a_thumbnail_given_a_width_by_its_caller_comes_at_that_width(client, asked):
    assert client.get("/full-screen/511").status_code == 200
    assert [_width(p) for p in asked] == ["1920"]


def test_a_thumbnail_cached_without_an_etag_is_served_with_one(client, asked):
    disk_cache.img().get_or_fetch(
        "img:plexthumb:511", 60, 60, lambda: (b"older", {"mime": "image/jpeg", "section": "1"})
    )

    r = client.get("/api/watch/thumb/511")

    assert (r.status_code, r.content, asked) == (200, b"older", [])
    assert (
        client.get("/api/watch/thumb/511", headers={"If-None-Match": r.headers["etag"]}).status_code
        == 304
    )


def test_a_thumbnail_the_browser_holds_is_answered_304(client, asked):
    first = client.get("/api/watch/thumb/511")
    etag = first.headers["etag"]

    again = client.get("/api/watch/thumb/511", headers={"If-None-Match": etag})

    assert (again.status_code, again.content) == (304, b"")
    assert again.headers["etag"] == etag
    assert again.headers["cache-control"] == first.headers["cache-control"]


def test_a_thumbnail_with_another_etag_is_sent_whole(client, asked):
    client.get("/api/watch/thumb/511")

    again = client.get("/api/watch/thumb/511", headers={"If-None-Match": '"other"'})

    assert (again.status_code, again.content) == (200, b"jpeg-1")


def test_a_thumbnail_asked_while_plex_is_down_says_when_to_ask_again(client, monkeypatch):
    def down(_key):
        raise PlexUnavailable("Plex could not be reached")

    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: SimpleNamespace(get_item=down))

    r = client.get("/api/watch/thumb/511")

    assert r.status_code == 503
    assert int(r.headers["retry-after"]) > 0
    assert r.headers["cache-control"] == "no-store"


def test_a_thumbnail_asked_while_plex_was_down_shows_once_it_is_back(client, asked, monkeypatch):
    working = pages.PlexWatch()
    down = [True]

    def get_item(key):
        if down[0]:
            raise PlexUnavailable("Plex could not be reached")
        return working.get_item(key)

    plex = SimpleNamespace(get_item=get_item, fetch_image=working.fetch_image)
    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: plex)
    now = [1000.0]
    monkeypatch.setattr(disk_cache.time, "monotonic", lambda: now[0])
    assert client.get("/api/watch/thumb/511").status_code == 503
    down[0] = False
    now[0] += 9
    assert client.get("/api/watch/thumb/511").status_code == 503
    now[0] += 2

    assert client.get("/api/watch/thumb/511").status_code == 200


def test_a_thumbnail_asked_again_just_after_plex_was_unreachable_does_not_wait_on_plex(
    client, monkeypatch
):
    asks = []

    def down(key):
        asks.append(key)
        raise PlexUnavailable("Plex could not be reached")

    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: SimpleNamespace(get_item=down))

    answers = [client.get("/api/watch/thumb/511").status_code for _ in range(2)]

    assert (answers, len(asks)) == ([503, 503], 1)


def test_a_thumbnail_plex_does_not_have_is_asked_of_plex_again(client, monkeypatch):
    asks = []

    def gone(key):
        asks.append(key)
        raise PlexItemNotFound("gone")

    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: SimpleNamespace(get_item=gone))

    answers = [client.get("/api/watch/thumb/511").status_code for _ in range(2)]

    assert (answers, len(asks)) == ([404, 404], 2)


def test_a_season_of_cold_stills_all_load_while_plex_takes_few_reads_at_once(client, monkeypatch):
    # Plex times out once more than a few reads arrive together.
    busy = [0]
    lock = threading.Lock()

    def read(value):
        with lock:
            busy[0] += 1
            crowded = busy[0] > 4
        try:
            time.sleep(0.02)
            if crowded:
                raise PlexUnavailable("Plex could not be reached")
            return value
        finally:
            with lock:
                busy[0] -= 1

    plex = SimpleNamespace(
        get_item=lambda key: read(
            SimpleNamespace(rating_key=key, library_section_id="1", thumb=THUMB)
        ),
        fetch_image=lambda path: read((b"jpeg", "image/jpeg")),
    )
    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: plex)
    keys = range(600, 626)

    with ThreadPoolExecutor(len(keys)) as pool:
        codes = list(
            pool.map(lambda k: client.get(f"/api/watch/thumb/{k}?w=360").status_code, keys)
        )

    assert codes == [200] * len(keys)


def test_a_still_waiting_too_long_for_a_free_plex_read_is_asked_again_later(
    client, asked, monkeypatch
):
    full = threading.BoundedSemaphore(1)
    full.acquire()
    monkeypatch.setattr(browse_api, "_PLEX_READS", full)
    monkeypatch.setattr(browse_api, "_PLEX_READ_WAIT_S", 0.01)

    r = client.get("/api/watch/thumb/511?w=360")

    assert r.status_code == 503
    assert int(r.headers["retry-after"]) > 0
    assert asked == []


def test_a_still_asked_while_plex_reads_stall_with_many_queued_is_answered_without_waiting(
    client, asked, monkeypatch
):
    waited = []

    def acquire(blocking=True, timeout=-1):
        if blocking:
            waited.append(timeout)
        return False

    stalled = SimpleNamespace(acquire=acquire, release=lambda: None)
    monkeypatch.setattr(browse_api, "_PLEX_READS", stalled)
    monkeypatch.setattr(browse_api, "_PLEX_QUEUE_MAX", 2, raising=False)
    monkeypatch.setattr(browse_api, "_plex_waiting", 2, raising=False)
    monkeypatch.setattr(browse_api, "_plex_moved", time.monotonic() - 60, raising=False)

    r = client.get("/api/watch/thumb/511?w=360")

    assert (r.status_code, waited, asked) == (503, [], [])


def test_a_still_waiting_too_long_on_the_same_still_already_asked_is_asked_again_later(
    client, monkeypatch
):
    reading = threading.Event()
    answer = threading.Event()

    def fetch_image(path):
        reading.set()
        answer.wait(5)
        return b"jpeg", "image/jpeg"

    plex = SimpleNamespace(
        get_item=lambda key: SimpleNamespace(rating_key=key, library_section_id="1", thumb=THUMB),
        fetch_image=fetch_image,
    )
    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: plex)
    monkeypatch.setattr(disk_cache, "WAIT_S", 0.01)

    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(client.get, "/api/watch/thumb/511?w=360")
        assert reading.wait(5)
        second = client.get("/api/watch/thumb/511?w=360")
        answer.set()
        assert first.result().status_code == 200

    assert second.status_code == 503
    assert int(second.headers["retry-after"]) > 0


def test_a_still_cached_at_another_width_is_served_before_plex_sizes_it(client, asked):
    original = client.get("/api/watch/thumb/511").content

    assert client.get("/api/watch/thumb/511?w=360").content == original


def test_a_still_served_from_another_width_is_then_fetched_at_its_own_without_an_item_read(
    client, asked, monkeypatch
):
    items: list[str] = []
    plex = pages.PlexWatch()
    get_item = plex.get_item
    plex.get_item = lambda key: items.append(key) or get_item(key)
    original = client.get("/api/watch/thumb/511").content

    first = client.get("/api/watch/thumb/511?w=360").content
    second = client.get("/api/watch/thumb/511?w=360").content

    assert (first == original, second != original) == (True, True)
    assert [_width(p) for p in asked[1:]] == ["360"]
    assert items == ["511"]


def test_a_still_sized_from_a_copy_whose_library_is_no_longer_scanned_is_refused(asked):
    plex = pages.PlexWatch()
    plex.get_item = lambda key: SimpleNamespace(rating_key=key, library_section_id="2", thumb=THUMB)
    fetch = browse_api._thumb_fetch(plex, "511", 360, {"1"}, (THUMB, "2"))

    with pytest.raises(PlexItemNotFound):
        fetch()
    assert asked == []


def test_a_stale_wider_copy_served_for_a_still_is_not_fetched_again_for_it(
    client, asked, monkeypatch
):
    original = client.get("/api/watch/thumb/511").content
    later = time.time() + browse_api._THUMB_FRESH_S + 60
    monkeypatch.setattr(disk_cache.time, "time", lambda: later)

    assert client.get("/api/watch/thumb/511?w=360").content == original
    assert asked.count(THUMB) == 1


def test_a_still_cached_at_another_width_is_still_served_while_plex_is_down(client, asked):
    original = client.get("/api/watch/thumb/511").content

    def down(_path):
        raise PlexUnavailable("Plex could not be reached")

    pages.PlexWatch().fetch_image = down

    answers = [client.get("/api/watch/thumb/511?w=360") for _ in range(2)]

    assert [(r.status_code, r.content) for r in answers] == [(200, original)] * 2


def test_a_wider_copy_served_for_a_width_is_not_kept_in_place_of_the_sized_one(client, asked):
    client.get("/api/watch/thumb/511")

    stand_in = client.get("/api/watch/thumb/511?w=360")
    sized = client.get("/api/watch/thumb/511?w=360")

    assert "no-cache" in stand_in.headers["cache-control"]
    assert "no-cache" not in sized.headers["cache-control"]


def test_the_widest_narrower_copy_stands_in_only_until_plex_is_back(client, asked, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(disk_cache.time, "monotonic", lambda: now[0])
    client.get("/api/watch/thumb/511?w=100")
    card = client.get("/api/watch/thumb/511?w=300").content
    working = pages.PlexWatch()
    fetch_image = working.fetch_image

    def down(_path):
        raise PlexUnavailable("Plex could not be reached")

    working.fetch_image = down

    away = client.get("/api/watch/thumb/511?w=600")
    working.fetch_image = fetch_image
    now[0] += browse_api._THUMB_OUTAGE_HOLD_S + 1
    back = client.get("/api/watch/thumb/511?w=600")

    assert (away.status_code, away.content) == (200, card)
    assert "no-cache" in away.headers["cache-control"]
    assert back.content != card
    assert _width(asked[-1]) == "600"


def test_a_narrower_copy_does_not_stand_in_while_plex_is_only_busy(client, asked, monkeypatch):
    client.get("/api/watch/thumb/511?w=100")
    full = threading.BoundedSemaphore(1)
    full.acquire()
    monkeypatch.setattr(browse_api, "_PLEX_READS", full)
    monkeypatch.setattr(browse_api, "_PLEX_READ_WAIT_S", 0.01)

    assert client.get("/api/watch/thumb/511?w=600").status_code == 503
