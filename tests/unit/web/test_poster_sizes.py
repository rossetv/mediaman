"""The poster route serves Plex pictures at set widths, from a disk cache that refreshes and
keeps what is used, and answers a browser's revalidation with 304."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mediaman.platform.http import SafeHTTPError
from tests.helpers.factories import insert_settings

_SECRET = "0123456789abcdef" * 4
_DAY = 86400


@pytest.fixture(autouse=True)
def _fresh_state():
    from mediaman.platform.rate_limit.instances import POSTER_PUBLIC_LIMITER, POSTER_SIGNED_LIMITER
    from mediaman.web.routes.poster import cache as cache_mod
    from mediaman.web.routes.poster import fetch as fetch_mod

    def reset() -> None:
        cache_mod._cache_dir = None
        cache_mod._cache_gc_counter = 0
        POSTER_PUBLIC_LIMITER.reset()
        POSTER_SIGNED_LIMITER.reset()
        fetch_mod._MISSING_POSTERS.clear()

    reset()
    yield
    reset()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_SECRET_KEY", _SECRET)
    monkeypatch.setenv("MEDIAMAN_DATA_DIR", str(tmp_path))
    from mediaman.config import load_config
    from mediaman.platform.db import init_db, set_connection
    from mediaman.web.routes.poster import router

    conn = init_db(str(tmp_path / "mediaman.db"))
    set_connection(conn)
    insert_settings(conn, plex_url="https://localhost", plex_token="fake-token")
    app = FastAPI()
    app.state.config = load_config()
    app.include_router(router)
    return TestClient(app)


class _Plex:
    """Stands in for Plex and the picture CDNs: answers every picture asked, says Plex has
    none, cannot be reached, or hangs until let go."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.body = b"picture"
        self.type = "image/jpeg"
        self.fails = False
        self.down = False
        # What Plex's resizer alone does: an HTTP status to refuse with, or a type to answer.
        self.resizer_refuses = 0
        self.resizer_type = ""
        # Why Plex will not give an original, when it will not.
        self.original_refuses = 0
        self.original_says = "refused"
        self.original_type = ""
        self.hangs = threading.Event()
        self.hangs.set()
        self.stub = MagicMock()
        self.stub.get.side_effect = self._get

    def _get(self, url, **_kwargs):
        self.urls.append(url)
        self.hangs.wait(3)
        plex = url.startswith("https://localhost")
        if self.down and plex:
            raise SafeHTTPError(0, "transport error: ConnectionError", url)
        if self.fails and plex:
            raise SafeHTTPError(404, "not found", url)
        resp = MagicMock()
        resp.content = self.body
        resp.headers = {"Content-Type": self.type}
        if plex and "/photo/:/transcode" in url:
            if self.resizer_refuses:
                raise SafeHTTPError(self.resizer_refuses, "refused", url)
            if self.resizer_type:
                resp.content = b"oops"
                resp.headers = {"Content-Type": self.resizer_type}
        elif plex:
            if self.original_refuses:
                raise SafeHTTPError(self.original_refuses, self.original_says, url)
            if self.resizer_refuses or self.resizer_type:
                resp.content = b"full-size"
            if self.original_type:
                resp.headers = {"Content-Type": self.original_type}
        return resp

    def asked(self, index: int = -1) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(urlsplit(self.urls[index]).query).items()}


@pytest.fixture
def plex(monkeypatch):
    from mediaman.web.routes import poster as poster_mod

    fake = _Plex()
    monkeypatch.setattr(poster_mod, "_REFRESHES", ThreadPoolExecutor(max_workers=2))
    with (
        patch("mediaman.web.routes.poster.fetch._make_poster_client", return_value=fake.stub),
        patch(
            "mediaman.web.routes.poster.fetch.sanitise_plex_url",
            return_value="https://localhost",
        ),
    ):
        yield fake
        fake.hangs.set()
        _refreshed()


def _refreshed() -> None:
    """Wait for the background refreshes begun so far."""
    from mediaman.web.routes import poster as poster_mod

    poster_mod._REFRESHES.shutdown(wait=True)
    poster_mod._REFRESHES = ThreadPoolExecutor(max_workers=2)


def _get(client, query: str = "", headers: dict[str, str] | None = None, key: str = "12345"):
    from mediaman.web.routes.poster import sign_poster_url

    return client.get(sign_poster_url(key, _SECRET) + query, headers=headers or {})


def _cache_file(tmp_path, name: str):
    return tmp_path / "poster_cache" / f"{hashlib.sha256(name.encode()).hexdigest()}.jpg"


def _sidecar(path):
    return path.with_suffix(".jpg.mime")


def _age(path, days: float) -> None:
    """Make the picture at *path* fetched and last served *days* ago."""
    then = time.time() - days * _DAY
    os.utime(path, (then, then))
    os.utime(_sidecar(path), (then, then))


def _later(path, seconds: float) -> None:
    """Make *seconds* pass for the picture at *path*: its fetch and use times move back."""
    for held in (path, _sidecar(path)):
        then = held.stat().st_mtime - seconds
        os.utime(held, (then, then))


class TestWidths:
    @pytest.mark.parametrize(
        ("asked", "width"),
        [
            ("&w=150", "200"),
            ("&w=200", "200"),
            ("&w=90", "100"),
            ("&w=480", "480"),
            ("&w=400", "480"),
            ("&w=5000", "600"),
        ],
    )
    def test_a_poster_is_asked_of_plex_at_the_listed_width_that_covers_the_ask(
        self, client, plex, asked, width
    ):
        assert _get(client, asked).status_code == 200
        assert plex.asked() | {"url": ""} == {
            "width": width,
            "height": str(int(width) * 3 // 2),
            "minSize": "1",
            "upscale": "0",
            "url": "",
        }

    @pytest.mark.parametrize("asked", ["", "&w=", "&w=wide", "&w=-3", "&w=0", "&w=²"])
    def test_without_a_usable_width_the_poster_is_the_card_size_it_always_was(
        self, client, plex, asked
    ):
        assert _get(client, asked).status_code == 200
        assert plex.asked()["width"] == "600"

    def test_each_width_is_cached_on_its_own(self, client, plex):
        plex.body = b"small"
        _get(client, "&w=100")
        plex.body = b"card"
        assert _get(client).content == b"card"
        assert _get(client, "&w=100").content == b"small"
        assert len(plex.urls) == 2

    @pytest.mark.parametrize("trouble", ["down", "fails"])
    def test_an_original_still_shows_when_no_source_has_a_poster(
        self, client, plex, tmp_path, trouble
    ):
        bare = _cache_file(tmp_path, "12345")
        bare.parent.mkdir()
        bare.write_bytes(b"original")
        setattr(plex, trouble, True)

        r = _get(client)

        assert (r.status_code, r.content) == (200, b"original")

    @pytest.mark.parametrize(
        ("asked", "width"),
        [
            ("&w=300", "640"),
            ("&w=640", "640"),
            ("&w=641", "960"),
            ("&w=961", "1280"),
            ("&w=1300", "1920"),
        ],
    )
    def test_a_backdrop_is_asked_of_plex_at_640_960_1280_or_1920(self, client, plex, asked, width):
        assert _get(client, "&kind=art" + asked).status_code == 200
        assert plex.asked()["width"] == width
        assert plex.asked()["height"] == str(int(width) * 9 // 16)

    def test_the_thumbnail_backdrop_is_cached_apart_from_the_wider_ones(self, client, plex):
        plex.body = b"thumb"
        _get(client, "&kind=art&w=640")
        plex.body = b"full"
        assert _get(client, "&kind=art").content == b"full"
        assert _get(client, "&kind=art&w=1280").content == b"full"
        assert _get(client, "&kind=art&w=640").content == b"thumb"

    def test_a_backdrop_without_a_width_is_the_full_screen_one(self, client, plex, tmp_path):
        _get(client, "&kind=art")
        assert plex.asked()["width"] == "1920"
        assert _cache_file(tmp_path, "12345:art").exists()


def _bare(tmp_path, body: bytes = b"original"):
    """A poster kept under the bare rating key alone, as an older cache left it."""
    bare = _cache_file(tmp_path, "12345")
    bare.parent.mkdir()
    bare.write_bytes(body)
    return bare


class TestBareOriginal:
    def test_it_is_answered_at_once_while_plex_hangs(self, client, plex, tmp_path):
        _bare(tmp_path)
        plex.hangs.clear()

        answers = [_get(client) for _ in range(2)]

        assert [(r.status_code, r.content) for r in answers] == [(200, b"original")] * 2
        assert answers[0].headers["cache-control"] == "public, max-age=300"
        plex.hangs.set()
        _refreshed()
        assert len(plex.urls) == 1

    def test_the_next_view_gets_the_600_px_copy_and_the_original_is_gone(
        self, client, plex, tmp_path
    ):
        bare = _bare(tmp_path)
        plex.body = b"card"

        _get(client)
        _refreshed()

        assert _get(client).content == b"card"
        assert plex.asked()["width"] == "600"
        assert not bare.exists()

    def test_it_is_kept_when_the_600_px_copy_cannot_be_written(
        self, client, plex, tmp_path, monkeypatch
    ):
        from mediaman.web.routes.poster import cache as cache_mod

        bare = _bare(tmp_path)

        def full(**_kwargs):
            raise OSError(errno.ENOSPC, "no space left")

        monkeypatch.setattr(cache_mod.tempfile, "NamedTemporaryFile", full)

        _get(client)
        _refreshed()

        assert bare.read_bytes() == b"original"

    @pytest.mark.parametrize("size", ["w780", "original"])
    def test_it_is_kept_when_tmdb_stands_in_for_plex(
        self, client, plex, fallback_poster, tmp_path, size
    ):
        if size == "original":
            fallback_poster[0] = "https://elsewhere.example/abc.jpg"
        bare = _bare(tmp_path)

        _get(client)
        _refreshed()

        assert _get(client).content == b"picture"
        assert bare.exists()

    def test_an_answer_that_is_no_picture_is_not_kept_in_its_place(self, client, plex, tmp_path):
        bare = _bare(tmp_path)
        plex.type = "text/html; charset=utf-8"

        _get(client)
        _refreshed()

        assert _get(client).content == b"original"
        assert bare.exists()


@pytest.mark.parametrize("damage", [b"", bytes(64)], ids=["empty", "zeros"])
def test_a_held_file_that_is_no_picture_is_fetched_again(client, plex, tmp_path, damage):
    _get(client)
    _cache_file(tmp_path, "12345:w600").write_bytes(damage)

    assert _get(client).content == b"picture"
    assert _cache_file(tmp_path, "12345:w600").read_bytes() == b"picture"


def test_an_empty_answer_from_plex_is_neither_served_nor_kept(client, plex, tmp_path):
    plex.body = b""

    assert _get(client).status_code == 503
    assert not _cache_file(tmp_path, "12345:w600").exists()


@pytest.mark.parametrize("suffix", [".tmp", ".mime.tmp"], ids=["picture", "sidecar"])
def test_a_write_that_fails_on_a_full_disk_leaves_no_temp_file(
    client, plex, tmp_path, monkeypatch, suffix
):
    real = tempfile.NamedTemporaryFile

    def full(*args, **kwargs):
        made = real(*args, **kwargs)
        if kwargs.get("suffix") == suffix:
            made.write = MagicMock(side_effect=OSError(errno.ENOSPC, "No space left"))
        return made

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", full)

    assert _get(client).status_code == 200
    assert not list((tmp_path / "poster_cache").glob("*.tmp"))


_NOT_RESIZED = [
    pytest.param("resizer_refuses", 500, id="500"),
    pytest.param("resizer_refuses", 400, id="400"),
    pytest.param("resizer_type", "text/html", id="text"),
]


class TestNoPicture:
    def test_a_picture_declared_as_plain_bytes_is_served(self, client, plex):
        plex.type = "application/octet-stream"

        answer = _get(client)

        assert answer.content == b"picture"
        assert answer.headers["content-type"] == "image/jpeg"

    @pytest.mark.parametrize(
        "declared", ["text/html", "application/json; charset=utf-8", "application/xml"]
    )
    def test_text_from_plex_is_answered_as_plex_being_away(self, client, plex, declared):
        plex.type = declared

        assert _get(client).status_code == 503

    @pytest.mark.parametrize(
        ("how", "what"),
        [
            pytest.param("resizer_refuses", 500, id="500"),
            pytest.param("resizer_type", "text/html", id="text"),
        ],
    )
    def test_tmdb_does_not_replace_a_held_poster_when_the_resizer_fails(
        self, client, plex, fallback_poster, tmp_path, how, what
    ):
        plex.fails = False
        _get(client)
        _age(_cache_file(tmp_path, "12345:w600"), 31)
        setattr(plex, how, what)
        plex.original_refuses = 200
        plex.body = b"tmdb"

        _get(client)
        _refreshed()

        assert _get(client).content == b"picture"

    @pytest.mark.parametrize(("how", "what"), _NOT_RESIZED)
    def test_an_original_got_for_want_of_a_resized_copy_is_kept_only_for_minutes(
        self, client, plex, tmp_path, how, what
    ):
        setattr(plex, how, what)

        answer = _get(client)

        assert answer.content == b"full-size"
        assert answer.headers["cache-control"] == "public, max-age=300"
        assert not _cache_file(tmp_path, "12345:w600").exists()
        setattr(plex, how, type(what)())
        _later(_cache_file(tmp_path, "12345:original"), 301)
        _get(client)
        _refreshed()
        assert _get(client).content == b"picture"
        assert not _cache_file(tmp_path, "12345:original").exists()

    @pytest.mark.parametrize("query", ["", "&kind=art"])
    @pytest.mark.parametrize(("how", "what"), _NOT_RESIZED)
    def test_an_original_does_not_replace_a_held_resized_copy(
        self, client, plex, tmp_path, query, how, what
    ):
        _get(client, query)
        _age(_cache_file(tmp_path, "12345:art" if query else "12345:w600"), 31)
        setattr(plex, how, what)

        _get(client, query)
        _refreshed()

        assert _get(client, query).content == b"picture"

    def test_an_original_backdrop_got_for_want_of_a_resized_one_is_kept_for_minutes(
        self, client, plex
    ):
        plex.resizer_refuses = 500

        answer = _get(client, "&kind=art")

        assert answer.content == b"full-size"
        assert answer.headers["cache-control"] == "public, max-age=300"


class TestFullDisk:
    @pytest.mark.parametrize("query", ["", "&kind=art"])
    def test_an_old_picture_that_cannot_be_rewritten_is_left_alone_with_one_line(
        self, client, plex, tmp_path, monkeypatch, caplog, query
    ):
        from mediaman.web.routes.poster import cache as cache_mod

        _get(client, query)
        _age(_cache_file(tmp_path, "12345:art" if query else "12345:w600"), 31)

        def full(**_kwargs):
            raise OSError(errno.ENOSPC, "no space left")

        monkeypatch.setattr(cache_mod.tempfile, "NamedTemporaryFile", full)
        asked = len(plex.urls)

        for _ in range(3):
            assert _get(client, query).content == b"picture"
            _refreshed()

        assert len(plex.urls) == asked + 1
        lines = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(lines) == 1
        assert lines[0].exc_info is None


def test_a_refresh_hanging_on_plex_does_not_hold_the_exit_and_the_queue_is_dropped() -> None:
    script = (
        "import time\n"
        "from mediaman.web.routes import poster\n"
        "poster._REFRESHES._exit_wait = 0.1\n"
        "poster._REFRESHES.submit(time.sleep, 60)\n"
        "poster._REFRESHES.submit(time.sleep, 60)\n"
        "poster._REFRESHES.submit(print, 'begun after all')\n"
        "print('leaving')\n"
    )
    ran = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=30, check=True
    )
    assert ran.stdout == "leaving\n"


class TestPlexOutage:
    @pytest.mark.parametrize("query", ["", "&kind=art"])
    def test_a_picture_asked_while_plex_is_down_is_answered_503_with_a_retry_time(
        self, client, plex, query
    ):
        plex.down = True
        r = _get(client, query)
        assert r.status_code == 503
        assert int(r.headers["Retry-After"]) > 0

    @pytest.mark.parametrize("query", ["", "&kind=art"])
    def test_a_picture_asked_while_plex_was_down_shows_once_it_is_back(self, client, plex, query):
        plex.down = True
        _get(client, query)
        plex.down = False
        r = _get(client, query)
        assert (r.status_code, r.content) == (200, b"picture")

    @pytest.mark.parametrize("query", ["", "&kind=art"])
    def test_a_picture_plex_has_none_of_is_not_asked_again_at_once(self, client, plex, query):
        plex.fails = True
        assert _get(client, query).status_code == 404
        plex.fails = False
        assert _get(client, query).status_code == 404

    def test_an_old_poster_is_refreshed_once_plex_is_back_from_an_outage(
        self, client, plex, tmp_path
    ):
        plex.body = b"old"
        _get(client)
        _age(_cache_file(tmp_path, "12345:w600"), 31)
        plex.down = True
        _get(client)
        _refreshed()
        plex.down = False
        plex.body = b"new"

        _get(client)
        _refreshed()
        assert _get(client).content == b"new"


@pytest.fixture
def fallback_poster(plex, monkeypatch):
    """Plex has no poster, and TMDB gives the one whose address is set on the returned list."""
    from mediaman.web.routes.poster import fetch as fetch_mod

    plex.fails = True
    told = ["https://image.tmdb.org/t/p/original/abc.jpg"]
    monkeypatch.setattr(fetch_mod, "fetch_poster_ids", lambda _conn, _key: object())
    monkeypatch.setattr(fetch_mod, "_resolve_tmdb_poster_url", lambda _conn, _row, _config: told[0])
    monkeypatch.setattr(fetch_mod, "is_allowed_poster_host", lambda _url, **_kw: True)
    return told


class TestFallbackWidths:
    @pytest.mark.parametrize(
        ("asked", "size"),
        [
            ("&w=100", "w154"),
            ("&w=300", "w342"),
            ("&w=360", "w500"),
            ("&w=480", "w500"),
            ("", "w780"),
        ],
    )
    def test_a_tmdb_poster_is_asked_at_the_size_that_covers_the_width(
        self, client, plex, fallback_poster, asked, size
    ):
        assert _get(client, asked).status_code == 200
        assert plex.urls[-1] == f"https://image.tmdb.org/t/p/{size}/abc.jpg"

    def test_a_poster_from_elsewhere_is_not_kept_as_a_small_one(
        self, client, plex, fallback_poster, tmp_path
    ):
        fallback_poster[0] = "https://m.media-amazon.com/images/abc.jpg"

        r = _get(client, "&w=100")

        assert (r.status_code, r.content) == (200, b"picture")
        assert plex.urls[-1] == fallback_poster[0]
        assert not _cache_file(tmp_path, "12345:w100").exists()
        assert _cache_file(tmp_path, "12345:original").exists()

    @pytest.mark.parametrize("asked", ["&w=100", "&w=300", ""])
    def test_a_poster_from_elsewhere_is_served_from_the_cache_at_any_width(
        self, client, plex, fallback_poster, asked
    ):
        fallback_poster[0] = "https://m.media-amazon.com/images/abc.jpg"
        _get(client)
        fetched = len(plex.urls)

        r = _get(client, asked)

        assert (r.status_code, r.content) == (200, b"picture")
        assert len(plex.urls) == fetched

    def test_an_old_poster_from_elsewhere_is_refreshed_once_not_on_every_hit(
        self, client, plex, fallback_poster, tmp_path
    ):
        fallback_poster[0] = "https://m.media-amazon.com/images/abc.jpg"
        _get(client, "&w=100")
        _age(_cache_file(tmp_path, "12345:original"), 31)
        _get(client, "&w=100")
        _refreshed()
        tried = len(plex.urls)

        for _ in range(2):
            assert _get(client, "&w=100").status_code == 200
            _refreshed()

        assert len(plex.urls) == tried

    def test_an_old_plex_poster_plex_no_longer_has_is_kept_over_one_from_elsewhere(
        self, client, plex, fallback_poster, tmp_path
    ):
        fallback_poster[0] = "https://m.media-amazon.com/images/abc.jpg"
        plex.fails = False
        plex.body = b"plex"
        _get(client, "&w=100")
        _age(_cache_file(tmp_path, "12345:w100"), 31)
        plex.fails = True
        plex.body = b"elsewhere"
        _get(client, "&w=100")
        _refreshed()
        tried = len(plex.urls)

        answers = []
        for _ in range(2):
            answers.append(_get(client, "&w=100").content)
            _refreshed()

        assert answers == [b"plex"] * 2
        assert len(plex.urls) == tried

    @pytest.mark.parametrize(
        ("told", "name"),
        [
            ("https://m.media-amazon.com/images/abc.jpg", "12345:original"),
            ("https://image.tmdb.org/t/p/original/abc.jpg", "12345:w100"),
        ],
    )
    def test_a_poster_from_elsewhere_got_while_plex_was_down_gives_way_minutes_later(
        self, client, plex, fallback_poster, tmp_path, told, name
    ):
        fallback_poster[0] = told
        plex.fails, plex.down, plex.body = False, True, b"elsewhere"
        _get(client, "&w=100")
        _later(_cache_file(tmp_path, name), 10 * 60)
        plex.down, plex.body = False, b"plex"

        assert _get(client, "&w=100").content == b"elsewhere"
        _refreshed()
        assert _get(client, "&w=100").content == b"plex"

    def test_a_poster_from_elsewhere_got_while_plex_was_down_is_kept_by_the_browser_minutes(
        self, client, plex, fallback_poster
    ):
        fallback_poster[0] = "https://m.media-amazon.com/images/abc.jpg"
        plex.fails, plex.down = False, True

        answers = [_get(client, "&w=100"), _get(client, "&w=300")]

        assert [r.headers["cache-control"] for r in answers] == ["public, max-age=300"] * 2

    def test_plex_s_poster_once_back_replaces_the_outage_one_at_every_width(
        self, client, plex, fallback_poster, tmp_path
    ):
        fallback_poster[0] = "https://m.media-amazon.com/images/abc.jpg"
        plex.fails, plex.down, plex.body = False, True, b"elsewhere"
        _get(client, "&w=100")
        _later(_cache_file(tmp_path, "12345:original"), 10 * 60)
        plex.down, plex.body = False, b"plex"
        _get(client, "&w=100")
        _refreshed()

        r = _get(client, "&w=300")

        assert (r.content, r.headers["cache-control"]) == (b"plex", "public, max-age=604800")

    def test_a_poster_from_elsewhere_got_while_plex_was_down_is_not_fetched_again_at_once(
        self, client, plex, fallback_poster
    ):
        plex.fails, plex.down = False, True
        _get(client, "&w=100")
        fetched = len(plex.urls)
        plex.down = False

        _get(client, "&w=100")
        _refreshed()

        assert len(plex.urls) == fetched

    def test_an_old_plex_poster_is_kept_while_plex_is_down_and_tmdb_has_one(
        self, client, plex, fallback_poster, tmp_path
    ):
        plex.fails = False
        plex.body = b"plex"
        _get(client)
        _age(_cache_file(tmp_path, "12345:w600"), 31)
        plex.down = True
        plex.body = b"tmdb"

        _get(client)
        _refreshed()

        assert _get(client).content == b"plex"


@pytest.mark.parametrize(
    "told",
    ["https://m.media-amazon.com/images/abc.jpg", "https://image.tmdb.org/t/p/original/abc.jpg"],
    ids=["unsized", "sized"],
)
def test_plex_s_original_replaces_a_held_stand_in_that_is_not_plex_s(
    client, plex, fallback_poster, tmp_path, told
):
    fallback_poster[0] = told
    plex.fails, plex.down, plex.body = False, True, b"elsewhere"
    _get(client)
    name = "12345:original" if "amazon" in told else "12345:w600"
    _later(_cache_file(tmp_path, name), 10 * 60)
    plex.down, plex.resizer_refuses = False, 500

    assert _get(client).content == b"elsewhere"
    _refreshed()
    r = _get(client)

    assert (r.content, r.headers["content-type"]) == (b"full-size", "image/jpeg")
    assert r.headers["cache-control"] == "public, max-age=300"


@pytest.mark.parametrize("query", ["", "&kind=art"])
@pytest.mark.parametrize(
    "refusal",
    [
        {"original_refuses": 200, "original_says": "response body exceeded cap of 9 bytes"},
        {"original_refuses": 403},
        {"original_type": "text/html"},
    ],
    ids=["too-large", "4xx", "text"],
)
def test_an_original_refused_after_the_resizer_broke_is_a_missing_picture(
    client, plex, query, refusal
):
    plex.resizer_refuses = 500
    for name, value in refusal.items():
        setattr(plex, name, value)

    assert _get(client, query).status_code == 404
    asked = len(plex.urls)
    assert _get(client, query).status_code == 404
    assert len(plex.urls) == asked


@pytest.mark.parametrize(
    ("status", "said"),
    [(500, "broke"), (429, "slow down"), (0, "transport error: ReadTimeout"), (200, "cut off")],
)
def test_an_original_that_got_no_answer_after_the_resizer_broke_is_plex_away(
    client, plex, status, said
):
    plex.resizer_refuses = 500
    if status:
        plex.original_refuses, plex.original_says = status, said
    else:
        answer = plex.stub.get.side_effect

        def get(url, **kwargs):
            if "/photo/:/transcode" not in url:
                raise SafeHTTPError(0, said, url)
            return answer(url, **kwargs)

        plex.stub.get.side_effect = get

    assert _get(client).status_code == 503


_REFUSED_ORIGINAL = [
    pytest.param(403, "refused", id="403"),
    pytest.param(200, "response body exceeded cap of 9 bytes", id="too-large"),
]


@pytest.mark.parametrize(
    ("status", "said"), [*_REFUSED_ORIGINAL, pytest.param(404, "not found", id="404")]
)
def test_a_held_plex_poster_is_not_replaced_when_plex_gives_no_new_one(
    client, plex, fallback_poster, tmp_path, status, said
):
    plex.fails = False
    _get(client)
    _age(_cache_file(tmp_path, "12345:w600"), 31)
    plex.resizer_refuses, plex.body = 500, b"tmdb"
    plex.original_refuses, plex.original_says = status, said

    _get(client)
    _refreshed()

    assert _get(client).content == b"picture"


@pytest.mark.parametrize(("status", "said"), _REFUSED_ORIGINAL)
def test_a_stand_in_taken_as_the_resizer_broke_is_kept_only_for_minutes(
    client, plex, fallback_poster, status, said
):
    plex.fails, plex.resizer_refuses = False, 500
    plex.original_refuses, plex.original_says = status, said

    answer = _get(client)

    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "public, max-age=300"


class TestCacheAge:
    def test_an_old_poster_due_for_refresh_is_kept_by_the_browser_minutes(
        self, client, plex, tmp_path
    ):
        _get(client)
        _age(_cache_file(tmp_path, "12345:w600"), 31)

        assert _get(client).headers["cache-control"] == "public, max-age=300"

    @pytest.mark.parametrize(("query", "name"), [("", "12345:w600"), ("&kind=art", "12345:art")])
    def test_an_old_picture_keeps_its_own_age_when_the_refresh_lands_first(
        self, client, plex, tmp_path, monkeypatch, query, name
    ):
        from mediaman.web.routes import poster as poster_mod

        plex.body = b"old"
        _get(client, query)
        _age(_cache_file(tmp_path, name), 31)
        plex.body = b"new"
        monkeypatch.setattr(poster_mod._REFRESHES, "submit", lambda run: run())

        r = _get(client, query)

        assert (r.content, r.headers["cache-control"]) == (b"old", "public, max-age=300")

    def test_a_poster_cached_over_a_month_ago_is_fetched_again(self, client, plex, tmp_path):
        plex.body = b"old"
        _get(client)
        _age(_cache_file(tmp_path, "12345:w600"), 31)
        plex.body = b"new"

        assert _get(client).content == b"old"
        _refreshed()
        assert _get(client).content == b"new"
        assert len(plex.urls) == 2

    @pytest.mark.parametrize(("query", "name"), [("", "12345:w600"), ("&kind=art", "12345:art")])
    def test_an_old_picture_is_answered_at_once_while_plex_hangs(
        self, client, plex, tmp_path, query, name
    ):
        plex.body = b"old"
        _get(client, query)
        _age(_cache_file(tmp_path, name), 31)
        plex.hangs.clear()

        answers = [_get(client, query) for _ in range(3)]

        assert not plex.hangs.is_set()
        assert [(r.status_code, r.content) for r in answers] == [(200, b"old")] * 3
        plex.body = b"new"
        plex.hangs.set()
        _refreshed()
        assert len(plex.urls) == 2
        assert _get(client, query).content == b"new"

    def test_a_poster_cached_before_its_fetch_time_was_kept_is_served_and_refreshed(
        self, client, plex, tmp_path
    ):
        plex.body = b"old"
        _get(client)
        path = _cache_file(tmp_path, "12345:w600")
        _sidecar(path).unlink()
        plex.body = b"new"

        assert _get(client).content == b"old"
        _refreshed()
        assert _get(client).content == b"new"

    def test_a_poster_cached_this_month_is_not_fetched_again(self, client, plex, tmp_path):
        _get(client)
        _age(_cache_file(tmp_path, "12345:w600"), 29)
        _get(client)
        assert len(plex.urls) == 1

    def test_an_old_poster_is_served_still_when_plex_has_none_now(self, client, plex, tmp_path):
        plex.body = b"old"
        _get(client)
        _age(_cache_file(tmp_path, "12345:w600"), 31)
        plex.fails = True

        _get(client)
        _refreshed()
        r = _get(client)

        assert (r.status_code, r.content) == (200, b"old")

    def test_an_old_backdrop_is_fetched_again(self, client, plex, tmp_path):
        plex.body = b"old"
        _get(client, "&kind=art")
        _age(_cache_file(tmp_path, "12345:art"), 31)
        plex.body = b"new"

        _get(client, "&kind=art")
        _refreshed()
        assert _get(client, "&kind=art").content == b"new"

    def test_a_refresh_that_fails_is_not_tried_again_on_every_hit(self, client, plex, tmp_path):
        _get(client)
        _age(_cache_file(tmp_path, "12345:w600"), 31)
        plex.fails = True
        fetched = len(plex.urls)
        _get(client)
        _refreshed()
        tried = len(plex.urls)

        for _ in range(2):
            assert _get(client).status_code == 200
            _refreshed()

        assert tried > fetched
        assert len(plex.urls) == tried

    def test_a_refresh_failure_from_over_a_day_ago_is_forgotten_when_another_fails(
        self, client, plex, tmp_path
    ):
        from mediaman.web.routes import poster as poster_mod

        gone = tmp_path / "gone.jpg"
        poster_mod._refresh_failed[gone] = time.time() - 2 * _DAY
        _get(client)
        _age(_cache_file(tmp_path, "12345:w600"), 31)
        plex.fails = True

        _get(client)
        _refreshed()

        assert gone not in poster_mod._refresh_failed
        assert _cache_file(tmp_path, "12345:w600") in poster_mod._refresh_failed


def _sent(response) -> bytes:
    """The body *response* sends once the route has returned it."""
    parts: list[bytes] = []

    async def receive():
        await asyncio.Event().wait()

    async def send(message):
        if message["type"] == "http.response.body":
            parts.append(message.get("body", b""))

    asyncio.run(response({"type": "http", "method": "GET", "headers": []}, receive, send))
    return b"".join(parts)


class TestServedWhole:
    @pytest.mark.parametrize("change", ["swept", "replaced"])
    def test_a_cached_picture_is_sent_as_it_was_when_the_file_goes_meanwhile(
        self, client, plex, tmp_path, change
    ):
        from mediaman.web.routes import poster as poster_mod

        _get(client)
        path = _cache_file(tmp_path, "12345:w600")
        response = poster_mod._serve_poster(client.app.state.config, "12345", "public")
        if change == "swept":
            path.unlink()
        else:
            path.write_bytes(b"a far longer picture")

        assert _sent(response) == b"picture"


class TestLeastRecentlyUsed:
    def test_the_sweep_keeps_a_poster_that_was_served_and_drops_one_that_was_not(
        self, client, plex, tmp_path, monkeypatch
    ):
        from mediaman.web.routes.poster import cache as cache_mod

        _get(client, key="111")
        _get(client, key="222")
        used, unused = _cache_file(tmp_path, "111:w600"), _cache_file(tmp_path, "222:w600")
        _age(used, 3)
        _age(unused, 2)
        _get(client, key="111")
        monkeypatch.setattr(cache_mod, "_CACHE_DIR_MAX_BYTES", 30)
        monkeypatch.setattr(cache_mod, "_CACHE_GC_RECHECK_EVERY", 1)

        cache_mod.maybe_sweep_cache(tmp_path / "poster_cache")

        assert used.exists() and _sidecar(used).exists()
        assert not unused.exists() and not _sidecar(unused).exists()

    def test_a_poster_read_by_something_else_is_not_kept_for_it(
        self, client, plex, tmp_path, monkeypatch
    ):
        from mediaman.web.routes.poster import cache as cache_mod

        _get(client, key="111")
        _get(client, key="222")
        used, unused = _cache_file(tmp_path, "111:w600"), _cache_file(tmp_path, "222:w600")
        _age(used, 3)
        _age(unused, 2)
        _get(client, key="111")
        # A backup reading the file moves its access time on a relatime or strictatime mount.
        os.utime(unused, (time.time(), unused.stat().st_mtime))
        monkeypatch.setattr(cache_mod, "_CACHE_DIR_MAX_BYTES", 30)
        monkeypatch.setattr(cache_mod, "_CACHE_GC_RECHECK_EVERY", 1)

        cache_mod.maybe_sweep_cache(tmp_path / "poster_cache")

        assert used.exists()
        assert not unused.exists()

    def test_serving_a_cached_poster_leaves_its_fetch_time_alone(self, client, plex, tmp_path):
        _get(client)
        path = _cache_file(tmp_path, "12345:w600")
        _age(path, 29)
        fetched = _sidecar(path).stat().st_mtime

        _get(client)

        assert _sidecar(path).stat().st_mtime == fetched
        assert path.stat().st_mtime > fetched

    def test_a_poster_marked_as_served_keeps_its_etag(self, client, plex, tmp_path):
        _get(client)
        etag = _get(client).headers["etag"]
        path = _cache_file(tmp_path, "12345:w600")
        then = time.time() - 2 * 3600
        os.utime(path, (then, then))

        _get(client)

        assert _get(client).headers["etag"] == etag


class TestRevalidation:
    def test_a_cached_poster_carries_validators(self, client, plex):
        _get(client)
        r = _get(client)
        assert r.headers["etag"]
        assert r.headers["last-modified"]
        assert r.headers["cache-control"] == "public, max-age=604800"

    @pytest.mark.parametrize("query", ["", "&kind=art"])
    def test_a_matching_etag_is_answered_304_with_no_body(self, client, plex, query):
        _get(client, query)
        etag = _get(client, query).headers["etag"]

        r = _get(client, query, {"If-None-Match": etag})

        assert (r.status_code, r.content) == (304, b"")
        assert r.headers["etag"] == etag
        assert r.headers["cache-control"] == "public, max-age=604800"

    def test_an_unchanged_poster_since_the_date_given_is_answered_304(self, client, plex):
        _get(client)
        last_modified = _get(client).headers["last-modified"]

        assert _get(client, "", {"If-Modified-Since": last_modified}).status_code == 304

    @pytest.mark.parametrize("query", ["", "&kind=art"])
    def test_a_picture_fetched_on_a_miss_carries_the_validators_a_hit_does(
        self, client, plex, query
    ):
        first = _get(client, query)
        again = _get(client, query)

        assert first.headers["etag"] == again.headers["etag"]
        assert first.headers["last-modified"] == again.headers["last-modified"]

    def test_a_picture_replaced_before_its_fetch_time_is_kept_is_not_answered_304(
        self, client, plex, tmp_path
    ):
        _get(client)
        etag = _get(client).headers["etag"]
        # Same size, same fetch time: the moment between the picture's write and its sidecar's.
        _cache_file(tmp_path, "12345:w600").write_bytes(b"pictur2")

        r = _get(client, "", {"If-None-Match": etag})

        assert (r.status_code, r.content) == (200, b"pictur2")

    def test_a_stale_etag_gets_the_picture(self, client, plex):
        _get(client)

        r = _get(client, "", {"If-None-Match": '"something-else"'})

        assert (r.status_code, r.content) == (200, b"picture")

    def test_a_poster_changed_since_the_date_given_is_sent_whole(self, client, plex):
        _get(client)

        r = _get(client, "", {"If-Modified-Since": "Mon, 01 Jan 2001 00:00:00 GMT"})

        assert (r.status_code, r.content) == (200, b"picture")
