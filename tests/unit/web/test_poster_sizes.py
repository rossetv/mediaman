"""The poster route serves Plex pictures at set widths, from a disk cache that refreshes and
keeps what is used, and answers a browser's revalidation with 304."""

from __future__ import annotations

import hashlib
import os
import time
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mediaman.services.infra import SafeHTTPError
from tests.helpers.factories import insert_settings

_SECRET = "0123456789abcdef" * 4
_DAY = 86400


@pytest.fixture(autouse=True)
def _fresh_state():
    from mediaman.services.rate_limit.instances import POSTER_PUBLIC_LIMITER, POSTER_SIGNED_LIMITER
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
    from mediaman.db import init_db, set_connection
    from mediaman.web.routes.poster import router

    conn = init_db(str(tmp_path / "mediaman.db"))
    set_connection(conn)
    insert_settings(conn, plex_url="https://localhost", plex_token="fake-token")
    app = FastAPI()
    app.state.config = load_config()
    app.include_router(router)
    return TestClient(app)


class _Plex:
    """Stands in for Plex: answers every picture asked, or fails them all."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.body = b"picture"
        self.fails = False
        self.stub = MagicMock()
        self.stub.get.side_effect = self._get

    def _get(self, url, **_kwargs):
        self.urls.append(url)
        if self.fails:
            raise SafeHTTPError(404, "not found", url)
        resp = MagicMock()
        resp.content = self.body
        resp.headers = {"Content-Type": "image/jpeg"}
        return resp

    def asked(self, index: int = -1) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(urlsplit(self.urls[index]).query).items()}


@pytest.fixture
def plex():
    fake = _Plex()
    with (
        patch("mediaman.web.routes.poster.fetch._POSTER_HTTP", fake.stub),
        patch(
            "mediaman.web.routes.poster.fetch.sanitise_plex_url",
            return_value="https://localhost",
        ),
        patch("mediaman.web.routes.poster._fetch_arr_poster", return_value=(None, None)),
    ):
        yield fake


def _get(client, query: str = "", headers: dict[str, str] | None = None, key: str = "12345"):
    from mediaman.web.routes.poster import sign_poster_url

    return client.get(sign_poster_url(key, _SECRET) + query, headers=headers or {})


def _cache_file(tmp_path, name: str):
    return tmp_path / "poster_cache" / f"{hashlib.sha256(name.encode()).hexdigest()}.jpg"


def _age(path, days: float) -> None:
    then = time.time() - days * _DAY
    os.utime(path, (then, then))


class TestWidths:
    @pytest.mark.parametrize(
        ("asked", "width"),
        [("&w=150", "200"), ("&w=200", "200"), ("&w=90", "100"), ("&w=5000", "600")],
    )
    def test_a_poster_is_asked_of_plex_at_the_listed_width_that_covers_the_ask(
        self, client, plex, asked, width
    ):
        assert _get(client, asked).status_code == 200
        assert plex.asked() | {"url": ""} == {
            "width": width,
            "height": str(int(width) * 3 // 2),
            "minSize": "1",
            "url": "",
        }

    @pytest.mark.parametrize("asked", ["", "&w=", "&w=wide", "&w=-3", "&w=0"])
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

    def test_the_card_sized_poster_keeps_the_cache_name_it_always_had(self, client, plex, tmp_path):
        _get(client)
        assert _cache_file(tmp_path, "12345").exists()

    @pytest.mark.parametrize(("asked", "width"), [("&w=600", "1280"), ("&w=1300", "1920")])
    def test_a_backdrop_is_asked_of_plex_at_1280_or_1920(self, client, plex, asked, width):
        assert _get(client, "&kind=art" + asked).status_code == 200
        assert plex.asked()["width"] == width
        assert plex.asked()["height"] == str(int(width) * 9 // 16)

    def test_a_backdrop_without_a_width_is_the_full_screen_one(self, client, plex, tmp_path):
        _get(client, "&kind=art")
        assert plex.asked()["width"] == "1920"
        assert _cache_file(tmp_path, "12345:art").exists()


class TestCacheAge:
    def test_a_poster_cached_over_a_month_ago_is_fetched_again(self, client, plex, tmp_path):
        plex.body = b"old"
        _get(client)
        _age(_cache_file(tmp_path, "12345"), 31)
        plex.body = b"new"

        assert _get(client).content == b"new"
        assert _get(client).content == b"new"
        assert len(plex.urls) == 2

    def test_a_poster_cached_this_month_is_not_fetched_again(self, client, plex, tmp_path):
        _get(client)
        _age(_cache_file(tmp_path, "12345"), 29)
        _get(client)
        assert len(plex.urls) == 1

    def test_an_old_poster_is_served_still_when_plex_has_none_now(self, client, plex, tmp_path):
        plex.body = b"old"
        _get(client)
        _age(_cache_file(tmp_path, "12345"), 31)
        plex.fails = True

        r = _get(client)

        assert (r.status_code, r.content) == (200, b"old")

    def test_an_old_backdrop_is_fetched_again(self, client, plex, tmp_path):
        plex.body = b"old"
        _get(client, "&kind=art")
        _age(_cache_file(tmp_path, "12345:art"), 31)
        plex.body = b"new"

        assert _get(client, "&kind=art").content == b"new"


class TestLeastRecentlyUsed:
    def test_the_sweep_keeps_a_poster_that_was_served_and_drops_one_that_was_not(
        self, client, plex, tmp_path, monkeypatch
    ):
        from mediaman.web.routes.poster import cache as cache_mod

        _get(client, key="111")
        _get(client, key="222")
        used, unused = _cache_file(tmp_path, "111"), _cache_file(tmp_path, "222")
        _age(used, 3)
        _age(unused, 2)
        _get(client, key="111")
        monkeypatch.setattr(cache_mod, "_CACHE_DIR_MAX_BYTES", 30)
        monkeypatch.setattr(cache_mod, "_CACHE_GC_RECHECK_EVERY", 1)

        cache_mod.maybe_sweep_cache(tmp_path / "poster_cache")

        assert used.exists()
        assert not unused.exists()

    def test_serving_a_cached_poster_leaves_its_fetch_time_alone(self, client, plex, tmp_path):
        _get(client)
        path = _cache_file(tmp_path, "12345")
        _age(path, 29)
        fetched = path.stat().st_mtime

        _get(client)

        assert path.stat().st_mtime == fetched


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

    def test_a_stale_etag_gets_the_picture(self, client, plex):
        _get(client)

        r = _get(client, "", {"If-None-Match": '"something-else"'})

        assert (r.status_code, r.content) == (200, b"picture")

    def test_a_poster_changed_since_the_date_given_is_sent_whole(self, client, plex):
        _get(client)

        r = _get(client, "", {"If-Modified-Since": "Mon, 01 Jan 2001 00:00:00 GMT"})

        assert (r.status_code, r.content) == (200, b"picture")
