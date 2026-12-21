"""Watch catalog JSON: TMDB search of titles not in the library, the discover rows, a
title's detail and a season's episodes, for viewers and admins alike."""

from __future__ import annotations

import sqlite3
import sys
import threading
import time
from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.library import catalog as catalog
from mediaman.domain.library.catalog import _arr, _discover, _library, _season
from mediaman.domain.library.metadata.plex_watch import PlexUnavailable
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.media_actions import requests as media_requests
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage import disk_cache
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository.watch_progress import MarkTarget, mark_watched
from mediaman.web.routes import search as search_routes
from mediaman.web.routes.recommended import api as recommended_api
from mediaman.web.routes.search import _enrichment
from mediaman.web.routes.search import download as search_download
from mediaman.web.routes.watch import catalog_api, pages, title_seasons
from tests.helpers.factories import (
    insert_admin_user,
    insert_download_notification,
    insert_kept_show,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
    insert_suggestion,
    insert_user_pick,
)
from tests.unit.web.watch.test_watch_pages import FakePlex

ADMIN_KEYS = {"size", "size_bytes", "deletion", "actions"}


class DictCache:
    def __init__(self) -> None:
        self.store: dict[str, object] = {}

    def get_or_fetch(
        self, key, fresh_s, stale_s, fetch, *, allow_fetch=None, brief=False, hold_s=None
    ):
        if key in self.store:
            return self.store[key]
        if allow_fetch is not None and not allow_fetch():
            raise disk_cache.Refused(key)
        self.store[key] = fetch()
        return self.store[key]

    def peek(self, key, fresh_s, stale_s, fetch, *, brief=False):
        return self.store.get(key)


class FakeTmdb:
    token = "t"

    def __init__(self) -> None:
        self.lists = {
            "trending": [
                {
                    "id": 11,
                    "media_type": "movie",
                    "title": "The Glasshouse",
                    "poster_path": "/g.jpg",
                },
                {"id": 12, "media_type": "movie", "title": "Brand New", "poster_path": "/p.jpg"},
                {"id": 3, "media_type": "person", "name": "Somebody"},
            ],
            "popular_movies": [{"id": 12, "title": "Brand New", "poster_path": "/p.jpg"}],
            "popular_tv": [{"id": 77, "name": "Glass Coast", "poster_path": "/c.jpg"}],
        }
        self.search_results = [
            {"id": 11, "media_type": "movie", "title": "The Glasshouse"},
            {"id": 12, "media_type": "movie", "title": "Glass Onion"},
        ]
        self.detail: dict[int, dict] = {
            12: {
                "id": 12,
                "title": "Glass Onion",
                "release_date": "2022-11-23",
                "overview": "A mystery.",
                "vote_average": 7.14,
                "credits": {"crew": [{"job": "Director", "name": "A. Director"}], "cast": []},
                "videos": {
                    "results": [{"site": "YouTube", "type": "Trailer", "key": "abcdefghijk"}]
                },
            },
            11: {"id": 11, "title": "The Glasshouse", "overview": "From TMDB."},
            77: {
                "id": 77,
                "name": "Far Shore",
                "created_by": [{"name": "A. Creator"}],
                "seasons": [
                    {"season_number": 0, "name": "Specials"},
                    {"season_number": 1, "episode_count": 8},
                    {"season_number": 2, "episode_count": 6},
                ],
            },
        }
        self.seasons: dict[tuple[int, int], object] = {}
        self.seasons_asked: list[tuple[int, int]] = []
        self.failing = False
        self.tvdb_to_tmdb: dict[int, int] = {}

    def _list(self, name):
        return [] if self.failing else list(self.lists[name])

    def trending(self, page=1):
        return self._list("trending")

    def popular_movies(self, page=1):
        return self._list("popular_movies")

    def popular_tv(self, page=1):
        return self._list("popular_tv")

    def _get(self, path, params):
        if self.failing:
            raise SafeHTTPError(status_code=500, body_snippet="", url="https://tmdb.invalid")
        return {"results": self.search_results}

    def details(self, media_type, tmdb_id):
        return None if self.failing else self.detail.get(tmdb_id)

    def details_or_raise(self, media_type, tmdb_id):
        if self.failing or tmdb_id not in self.detail:
            raise SafeHTTPError(
                status_code=500 if self.failing else 404,
                body_snippet="",
                url="https://tmdb.invalid",
            )
        return self.detail[tmdb_id]

    def season(self, tmdb_id, number):
        self.seasons_asked.append((tmdb_id, number))
        if self.failing or (tmdb_id, number) not in self.seasons:
            raise SafeHTTPError(
                status_code=500 if self.failing else 404,
                body_snippet="",
                url="https://tmdb.invalid",
            )
        return self.seasons[tmdb_id, number]

    def find_by_tvdb(self, tvdb_id):
        return self.tvdb_to_tmdb.get(tvdb_id)


class FakeArr:
    """Radarr and Sonarr as the state builders read them; *down* makes them unreachable."""

    def __init__(self) -> None:
        self.movies: list[dict] = []
        self.series: list[dict] = []
        self.queue: list[dict] = []
        self.down = False

    def _check(self):
        if self.down:
            raise SafeHTTPError(status_code=503, body_snippet="", url="http://arr.invalid")

    def get_movies(self):
        self._check()
        return list(self.movies)

    def get_series(self):
        self._check()
        return list(self.series)

    def get_series_by_tvdb(self, tvdb_id):
        self._check()
        return next((s for s in self.series if s.get("tvdbId") == tvdb_id), None)

    def get_queue(self):
        self._check()
        return list(self.queue)

    def get_movie_by_tmdb(self, tmdb_id):
        return None

    def add_movie(self, tmdb_id, title):
        self.movies.append({"tmdbId": tmdb_id, "title": title, "hasFile": False, "monitored": True})


@pytest.fixture(autouse=True)
def _fresh_memo(monkeypatch):
    catalog.invalidate()
    monkeypatch.setattr(_library, "_tvdb", {})
    monkeypatch.setattr(_library, "_held", {})
    monkeypatch.setattr(_library, "sync", True)
    # A slow runner can outlast the 1 s default; a test that means a short wait sets it.
    monkeypatch.setattr(title_seasons, "ARR_WAIT_S", 30)
    monkeypatch.setattr(catalog_api, "ARR_WAIT_S", 30)
    monkeypatch.setattr(_enrichment, "_paused_until", 0.0)
    monkeypatch.setattr(catalog_api, "_title_paused", {})
    monkeypatch.setattr(catalog_api, "_unanswered_streak", 0)
    monkeypatch.setattr(catalog_api, "_outage_until", 0.0)
    yield
    catalog.invalidate()


@pytest.fixture
def tmdb(monkeypatch, conn):
    insert_settings(conn, omdb_api_key="omdb-key")
    fake = FakeTmdb()
    monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: fake)
    monkeypatch.setattr(_discover, "_cache", lambda: DictCache())
    monkeypatch.setattr(catalog_api, "lookup_ratings", lambda *_a, **_k: {})
    return fake


@pytest.fixture
def no_tmdb(monkeypatch):
    monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: None)


@pytest.fixture
def arr(monkeypatch):
    fake = FakeArr()
    for module in (_arr.arr_build, media_requests):
        monkeypatch.setattr(module, "build_radarr_from_db", lambda *_a: fake)
        monkeypatch.setattr(module, "build_sonarr_from_db", lambda *_a: fake)
    return fake


@pytest.fixture
def plex(monkeypatch):
    fake = FakePlex()
    fake.add_movie("100", "The Glasshouse")
    fake.add_show("500", "Glass Coast", {1: ("501", ["511", "512"]), 2: ("502", ["521"])})
    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: fake)
    monkeypatch.setattr(pages, "_next_episode_cache", {})
    return fake


def _evict(
    conn, key, title, *, tmdb_id=None, tvdb_id=None, season=None, detail="for:Quiet Engines"
) -> None:
    audit_id = log_audit(conn, key, "evicted", detail, space_bytes=14 << 30)
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie" if season is None else "tv_season",
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        season_number=season,
        title=title,
    )
    conn.commit()


def _mark(conn, *keys: str, item: str, show: str | None = "500", user: str = "viewer") -> None:
    mark_watched(conn, user, [MarkTarget(k, item, show, 0) for k in keys], now_utc())


def _login(app_factory, conn, role):
    insert_admin_user(conn, username=role, role=role)
    app = app_factory(catalog_api.router, search_routes.router, recommended_api.router, conn=conn)
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, role))
    return client


@pytest.fixture
def library(conn):
    insert_settings(conn, plex_url="http://plex.invalid:32400", plex_token="tok")
    insert_settings(conn, plex_libraries='["1"]')
    insert_media_item(conn, id="100", plex_rating_key="100", title="The Glasshouse")
    for season, key in ((1, "501"), (2, "502")):
        insert_media_item(
            conn,
            id=key,
            plex_rating_key=key,
            title=f"Season {season}",
            show_title="Glass Coast",
            media_type="tv_season",
            season_number=season,
            show_rating_key="500",
        )
    insert_media_item(conn, id="900", plex_rating_key="900", title="Hidden", plex_library_id=9)
    conn.execute("UPDATE media_items SET tmdb_id = 11 WHERE id = '100'")
    conn.execute("UPDATE media_items SET tvdb_id = 5500 WHERE show_rating_key = '500'")
    conn.commit()
    return conn


@pytest.fixture
def viewer(app_factory, library):
    return _login(app_factory, library, "viewer")


@pytest.fixture
def admin(app_factory, library):
    return _login(app_factory, library, "admin")


class TestSearchTmdb:
    def test_without_tmdb_it_says_so_and_is_not_an_error(self, viewer, no_tmdb, arr):
        resp = viewer.get("/api/watch/search/tmdb", params={"q": "glass"})

        assert resp.status_code == 200
        assert resp.json() == {
            "ok": True,
            "tmdb_configured": False,
            "items": [],
            "held": [],
            "people": [],
        }

    def test_an_evicted_title_found_is_found_as_any_title_not_on_disk(
        self, viewer, library, tmdb, arr
    ):
        tmdb.search_results.append({"id": 88, "media_type": "tv", "name": "Glass Coast"})
        arr.series = [
            {"id": 4, "title": "Glass Coast", "tmdbId": 88, "tvdbId": 8800, "seasons": []}
        ]
        _evict(library, "120", "Glass Onion", tmdb_id=12)
        _evict(library, "130", "Glass Coast", tvdb_id=8800, season=2)

        items = viewer.get("/api/watch/search/tmdb", params={"q": "glass"}).json()["items"]

        assert [i["ref"] for i in items] == ["tmdb-movie-12", "tmdb-tv-88"]
        assert not any("evicted" in i for i in items)

    def test_titles_the_library_holds_are_left_out(self, viewer, tmdb, arr):
        items = viewer.get("/api/watch/search/tmdb", params={"q": "glass"}).json()["items"]

        assert [(i["ref"], i["title"], i["in_library"]) for i in items] == [
            ("tmdb-movie-12", "Glass Onion", False)
        ]

    def test_the_people_a_search_names_come_beside_the_titles(self, viewer, tmdb, arr):
        tmdb.search_results.append({"id": 4, "media_type": "person", "name": "Glass Marlowe"})

        body = viewer.get("/api/watch/search/tmdb", params={"q": "glass"}).json()

        assert [(p["person_id"], p["name"]) for p in body["people"]] == [(4, "Glass Marlowe")]
        assert [i["ref"] for i in body["items"]] == ["tmdb-movie-12"]

    def test_a_title_held_under_another_name_comes_back_as_its_library_card(
        self, viewer, library, tmdb, arr
    ):
        library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '501'")
        library.commit()
        tmdb.search_results = [
            {"id": 11, "media_type": "movie", "title": "La Serre"},
            {"id": 77, "media_type": "tv", "name": "La Serre: the coast"},
            {"id": 12, "media_type": "movie", "title": "La Serre 2"},
        ]

        body = viewer.get("/api/watch/search/tmdb", params={"q": "la serre"}).json()

        assert [(h["ref"], h["title"], h["href"]) for h in body["held"]] == [
            ("movie-100", "The Glasshouse", "/movie/the-glasshouse-2024-100"),
            ("show-500", "Glass Coast", "/show/glass-coast-500"),
        ]
        assert [i["ref"] for i in body["items"]] == ["tmdb-movie-12"]

    def test_a_held_title_the_library_search_finds_itself_is_not_told_twice(
        self, viewer, tmdb, arr
    ):
        assert viewer.get("/api/watch/search/tmdb", params={"q": "glass"}).json()["held"] == []

    def test_a_one_character_title_is_found(self, viewer, tmdb, arr):
        tmdb.search_results = [{"id": 12, "media_type": "movie", "title": "M"}]

        resp = viewer.get("/api/watch/search/tmdb", params={"q": "m"})

        assert [i["title"] for i in resp.json()["items"]] == ["M"]

    def test_a_blank_query_asks_tmdb_nothing(self, viewer, tmdb, arr):
        tmdb.failing = True

        resp = viewer.get("/api/watch/search/tmdb", params={"q": " "})

        assert resp.status_code == 200
        assert resp.json()["items"] == []

    def test_a_tmdb_failure_is_502(self, viewer, tmdb, arr):
        tmdb.failing = True

        resp = viewer.get("/api/watch/search/tmdb", params={"q": "glass"})

        assert resp.status_code == 502
        assert resp.json()["error"] == "tmdb_request_failed"

    def test_unreachable_arr_still_answers_without_download_state(self, viewer, tmdb, arr):
        arr.down = True

        resp = viewer.get("/api/watch/search/tmdb", params={"q": "glass"})

        assert resp.status_code == 200
        assert [i["download_state"] for i in resp.json()["items"]] == [None]

    def test_past_the_limit_only_a_search_tmdb_must_answer_is_refused(
        self, viewer, tmdb, arr, monkeypatch
    ):
        cache = DictCache()
        monkeypatch.setattr(_discover, "_cache", lambda: cache)
        monkeypatch.setattr(catalog_api, "_QUERY_LIMITER", RateLimiter(1, 60, key="actor"))

        codes = [
            viewer.get("/api/watch/search/tmdb", params={"q": q}).status_code
            for q in ("glass", "glass", "onion")
        ]

        assert codes == [200, 200, 429]


class TestDiscover:
    def test_without_tmdb_there_are_no_rows_and_no_error(self, viewer, no_tmdb, arr):
        resp = viewer.get("/api/watch/discover")

        assert resp.status_code == 200
        assert resp.json()["tmdb_configured"] is False
        assert resp.json()["rows"] == []

    def test_rows_mark_what_the_library_holds(self, viewer, tmdb, arr):
        arr.series = [{"tmdbId": 77, "tvdbId": 5500, "seasons": []}]

        rows = {r["id"]: r for r in viewer.get("/api/watch/discover").json()["rows"]}

        assert list(rows) == ["trending", "popular_movies", "popular_tv"]
        trending = rows["trending"]["items"]
        assert [(c["ref"], c["library_ref"], c["href"]) for c in trending] == [
            ("tmdb-movie-11", "movie-100", "/movie/the-glasshouse-100"),
            ("tmdb-movie-12", None, "/movie/brand-new-tmdb12"),
        ]
        assert rows["popular_movies"]["items"][0]["poster_url"] == "/api/watch/img/tmdb/w342/p.jpg"
        assert rows["popular_tv"]["items"][0]["library_ref"] == "show-500"

    def test_a_card_the_library_holds_carries_the_viewers_own_mark(
        self, viewer, library, tmdb, arr
    ):
        _mark(library, "100", item="100", show=None)

        rows = {r["id"]: r for r in viewer.get("/api/watch/discover").json()["rows"]}

        held, other = rows["trending"]["items"]
        assert (held["watched"], held["mark_kind"], held["mark_key"]) == (True, "movie", "100")
        assert (other["watched"], other["mark_kind"], other["mark_key"]) == (False, None, None)

    def test_a_movie_scanned_since_shows_once_the_held_library_is_out_of_date(
        self, viewer, library, tmdb, arr, monkeypatch
    ):
        now = [1000.0]
        monkeypatch.setattr(_library, "_clock", lambda: now[0])

        def brand_new_ref():
            rows = viewer.get("/api/watch/discover").json()["rows"]
            return rows[1]["items"][0]["library_ref"]

        assert brand_new_ref() is None
        insert_media_item(library, id="120", plex_rating_key="120", title="Brand New")
        library.execute("UPDATE media_items SET tmdb_id = 12 WHERE id = '120'")
        library.commit()
        now[0] += _library.INDEX_TTL_S - 1
        assert brand_new_ref() is None

        now[0] += 2
        assert brand_new_ref() == "movie-120"

    def test_unreachable_arr_still_answers_without_download_state(self, viewer, tmdb, arr):
        arr.down = True

        resp = viewer.get("/api/watch/discover")

        assert resp.status_code == 200
        assert {c["download_state"] for r in resp.json()["rows"] for c in r["items"]} == {None}

    def test_tmdb_failing_with_nothing_cached_is_502(self, viewer, tmdb, arr):
        tmdb.failing = True

        assert viewer.get("/api/watch/discover").status_code == 502

    def test_a_title_without_a_poster_is_left_out_of_its_row(self, viewer, tmdb, arr):
        tmdb.lists["trending"].append({"id": 15, "media_type": "movie", "title": "Bare"})

        rows = {r["id"]: r for r in viewer.get("/api/watch/discover").json()["rows"]}

        assert [c["ref"] for c in rows["trending"]["items"]] == ["tmdb-movie-11", "tmdb-movie-12"]


class TestDiscoverPages:
    @pytest.fixture(autouse=True)
    def _limiter(self, monkeypatch):
        monkeypatch.setattr(catalog_api, "_PAGE_LIMITER", RateLimiter(60, 60, key="actor"))

    @pytest.fixture
    def pages(self, tmdb, monkeypatch):
        """TMDB's answer to a list page, by path; a status code fails."""
        answers: dict[str, object] = {}
        asked: list[tuple[str, int]] = []
        cache = DictCache()
        monkeypatch.setattr(_discover, "_cache", lambda: cache)

        def get(path, params):
            asked.append((path, params["page"]))
            answer = answers[path]
            if isinstance(answer, int):
                raise SafeHTTPError(status_code=answer, body_snippet="", url="https://tmdb.invalid")
            return answer

        tmdb._get = get
        tmdb.asked = asked
        return answers

    def _page(self, client, row="popular_movies", page=2):
        return client.get("/api/watch/discover", params={"row": row, "page": page})

    @pytest.mark.parametrize(
        ("row", "path", "item", "ref"),
        [
            ("trending", "/trending/all/week", {"id": 5, "media_type": "tv"}, "tmdb-tv-5"),
            ("popular_movies", "/movie/popular", {"id": 5}, "tmdb-movie-5"),
            ("popular_tv", "/tv/popular", {"id": 5}, "tmdb-tv-5"),
        ],
    )
    def test_a_later_page_of_each_row_has_its_cards_and_the_page_after_it(
        self, viewer, tmdb, pages, arr, row, path, item, ref
    ):
        shown = {**item, "poster_path": "/p.jpg"}
        pages[path] = {"results": [shown, {"id": 3, "media_type": "person"}], "total_pages": 9}

        body = self._page(viewer, row).json()

        assert body["items"][0]["ref"] == ref
        assert body["next_page"] == 3
        assert tmdb.asked == [(path, 2)]

    def test_a_later_page_leaves_out_a_title_without_a_poster(self, viewer, tmdb, pages, arr):
        bare, shown = {"id": 5}, {"id": 6, "poster_path": "/p.jpg"}
        pages["/movie/popular"] = {"results": [bare, shown], "total_pages": 9}

        body = self._page(viewer).json()

        assert [c["ref"] for c in body["items"]] == ["tmdb-movie-6"]
        assert body["next_page"] == 3

    def test_a_first_load_names_the_page_to_go_on_with(self, viewer, tmdb, arr):
        rows = viewer.get("/api/watch/discover").json()["rows"]

        assert [r["next_page"] for r in rows] == [2, 2, 2]

    @pytest.mark.parametrize(
        ("page", "answer"),
        [
            (9, {"results": [{"id": 5}], "total_pages": 9}),
            (500, {"results": [{"id": 5}], "total_pages": 40000}),
            (2, {"results": [], "total_pages": 9}),
        ],
    )
    def test_the_last_page_tmdb_gives_is_the_end(self, viewer, pages, arr, page, answer):
        pages["/movie/popular"] = answer

        assert self._page(viewer, page=page).json()["next_page"] is None

    def test_a_page_held_by_the_library_is_marked(self, viewer, pages, arr):
        pages["/movie/popular"] = {
            "results": [{"id": 11, "title": "The Glasshouse", "poster_path": "/g.jpg"}]
        }

        assert self._page(viewer).json()["items"][0]["library_ref"] == "movie-100"

    @pytest.mark.parametrize(("row", "page", "status"), [("x", 2, 404), ("trending", 501, 422)])
    def test_an_unknown_row_or_a_page_past_tmdbs_last_is_refused(
        self, viewer, pages, arr, row, page, status
    ):
        assert self._page(viewer, row, page).status_code == status

    @pytest.mark.parametrize(("failure", "status"), [(500, 502), (429, 429)])
    def test_a_tmdb_failure_is_an_error_not_the_end_of_the_row(
        self, viewer, pages, arr, failure, status
    ):
        pages["/movie/popular"] = failure

        assert self._page(viewer).status_code == status

    def test_past_the_limit_only_a_page_tmdb_must_answer_is_refused_and_search_is_not(
        self, viewer, pages, arr, monkeypatch
    ):
        monkeypatch.setattr(catalog_api, "_PAGE_LIMITER", RateLimiter(1, 60, key="actor"))
        pages["/movie/popular"] = {"results": [{"id": 5}], "total_pages": 9}
        pages["/search/multi"] = {"results": []}

        codes = [self._page(viewer, page=n).status_code for n in (2, 2, 3)]
        search = viewer.get("/api/watch/search/tmdb", params={"q": "glass"})

        assert (codes, search.status_code) == ([200, 200, 429], 200)

    def test_only_what_a_card_shows_is_cached(self, viewer, pages, arr):
        pages["/movie/popular"] = {
            "results": [{"id": 5, "title": "T", "overview": "x" * 900}],
            "total_pages": 9,
        }
        self._page(viewer)

        (held,) = _discover._cache().store.values()
        assert held["items"] == [{"id": 5, "title": "T", "media_type": "movie"}]


class TestTitleRefs:
    @pytest.mark.parametrize(
        "ref",
        ["movie-abc", "movie-", "tmdb-person-1", "rec-1x", "show-1-2", "movie-1234567890123456789"],
    )
    def test_a_malformed_ref_is_404(self, viewer, tmdb, arr, ref):
        assert viewer.get(f"/api/watch/title/{ref}").status_code == 404

    def test_a_library_title_outside_the_scanned_libraries_is_404(self, viewer, tmdb, arr, plex):
        assert viewer.get("/api/watch/title/movie-900").status_code == 404

    @pytest.mark.parametrize("dropped", [False, True])
    def test_a_film_evicted_since_points_to_its_tmdb_title(
        self, viewer, no_tmdb, arr, plex, conn, dropped
    ):
        _evict(conn, "100", "The Glasshouse", tmdb_id=4242)
        if dropped:
            conn.execute("DELETE FROM media_items WHERE id = '100'")
            conn.commit()

        resp = viewer.get("/api/watch/title/movie-100")

        assert resp.status_code == 200
        assert resp.json()["library_ref"] == "tmdb-movie-4242"

    def test_a_film_gone_and_deleted_after_its_eviction_is_404(
        self, viewer, no_tmdb, arr, plex, conn
    ):
        _evict(conn, "100", "The Glasshouse", tmdb_id=4242)
        log_audit(conn, "100", "deleted", "Deleted")
        conn.execute("DELETE FROM media_items WHERE id = '100'")
        conn.commit()

        assert viewer.get("/api/watch/title/movie-100").status_code == 404

    @pytest.mark.parametrize("ref", ["movie-100", "show-500"])
    def test_a_title_plex_places_outside_the_scanned_libraries_is_404(
        self, viewer, no_tmdb, arr, plex, ref
    ):
        plex.items["100"] = replace(plex.items["100"], library_section_id="9")
        plex.shows["500"] = replace(plex.shows["500"], library_section_id="9")

        assert viewer.get(f"/api/watch/title/{ref}").status_code == 404

    def test_a_missing_recommendation_is_404(self, viewer, tmdb, arr):
        assert viewer.get("/api/watch/title/rec-999").status_code == 404

    @pytest.mark.parametrize("path", ["tmdb-movie-12", "tmdb-movie-12/ratings", "rec-1/ratings"])
    def test_a_tmdb_title_without_tmdb_set_up_is_503(self, viewer, no_tmdb, arr, path):
        resp = viewer.get(f"/api/watch/title/{path}")

        assert resp.status_code == 503
        assert resp.json()["error"] == "tmdb_not_configured"

    @pytest.mark.parametrize(
        ("ref", "library_ref"), [("tmdb-movie-11", "movie-100"), ("tmdb-tv-77", "show-500")]
    )
    @pytest.mark.parametrize("why", ["down", "busy", "not_set_up"])
    def test_a_title_the_library_holds_opens_without_tmdb(
        self, request, viewer, library, arr, plex, monkeypatch, ref, library_ref, why
    ):
        if why == "not_set_up":
            request.getfixturevalue("no_tmdb")
        else:
            request.getfixturevalue("tmdb").failing = True
        library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '502'")
        library.commit()
        if why == "busy":
            busy = MagicMock(side_effect=catalog.TmdbBusy("busy"))
            monkeypatch.setattr(catalog, "details", busy)

        body = viewer.get(f"/api/watch/title/{ref}").json()

        assert (body["in_library"], body["library_ref"]) == (True, library_ref)

    def test_a_held_copy_outside_the_scanned_libraries_is_not_opened_for_want_of_tmdb(
        self, viewer, library, no_tmdb, arr, plex
    ):
        library.execute("UPDATE media_items SET tmdb_id = 12 WHERE id = '900'")
        library.commit()
        plex.items["100"] = replace(plex.items["100"], library_section_id="9")

        answers = {
            ref: viewer.get(f"/api/watch/title/{ref}").status_code
            for ref in ("tmdb-movie-11", "tmdb-movie-12")
        }

        assert answers == {"tmdb-movie-11": 503, "tmdb-movie-12": 503}


class TestLibraryTitle:
    def test_a_movie_is_built_from_plex_alone_without_tmdb(self, viewer, no_tmdb, arr, plex):
        body = viewer.get("/api/watch/title/movie-100").json()

        assert body["tmdb_configured"] is False
        assert (body["title"], body["year"], body["overview"]) == (
            "The Glasshouse",
            2019,
            "A film.",
        )
        assert body["play"]["href"].startswith("/watch/play/100")
        assert body["cast"] == []
        assert body["download"] is None

    @staticmethod
    def _set_aside(conn, user: str, position_s: float, *, tmdb_id: int = 11, watched: int = 0):
        conn.execute(
            "INSERT INTO pruned_progress (username, rating_key, media_item_id, position_s,"
            " duration_s, watched, updated_at, file_path, pruned_at, tmdb_id)"
            " VALUES (?, '9100', 'evicted-1', ?, 6000, ?, '2026-11-21T20:00:00', '/f.mkv',"
            " '2026-12-11T03:00:00', ?)",
            (user, position_s, watched, tmdb_id),
        )
        conn.commit()

    def test_a_film_back_before_the_scan_gives_the_place_back_says_where_they_left_it(
        self, viewer, library, no_tmdb, arr, plex
    ):
        self._set_aside(library, "viewer", 2460.4)
        insert_admin_user(library, username="cian", role="viewer")
        self._set_aside(library, "cian", 600)

        assert viewer.get("/api/watch/title/movie-100").json()["kept_place"] == 2460

    @pytest.mark.parametrize("how", ["another film", "watched", "progress given back"])
    def test_a_film_with_no_place_to_go_back_to_says_none(
        self, viewer, library, no_tmdb, arr, plex, how
    ):
        if how == "another film":
            self._set_aside(library, "viewer", 2460, tmdb_id=12)
        elif how == "watched":
            self._set_aside(library, "viewer", 5990, watched=1)
        else:
            self._set_aside(library, "viewer", 2460)
            _mark(library, "100", item="100", show=None)

        assert viewer.get("/api/watch/title/movie-100").json().get("kept_place") is None

    @staticmethod
    def _episode_aside(conn, season: int, episode: int, position_s: float, *, watched: int = 0):
        conn.execute(
            "INSERT INTO pruned_progress (username, rating_key, media_item_id, show_rating_key,"
            " position_s, duration_s, watched, updated_at, file_path, season_number,"
            " episode_path, episode_number, pruned_at, tvdb_id) VALUES ('viewer', ?, 'old-1',"
            " 'old-show', ?, 2700, ?, ?, '/tv/Glass Coast', ?, '/e.mkv', ?,"
            " '2026-12-11T03:00:00', 5500)",
            (
                f"old-{season}-{episode}",
                position_s,
                watched,
                f"2026-11-21T20:{episode:02d}:00",
                season,
                episode,
            ),
        )
        conn.commit()

    def test_episodes_back_before_the_scan_gives_the_place_back_carry_where_it_was_left(
        self, viewer, library, no_tmdb, arr, plex
    ):
        self._episode_aside(library, 1, 1, 2700, watched=1)
        self._episode_aside(library, 1, 2, 900.7)

        show = viewer.get("/api/watch/title/show-500").json()
        season = viewer.get("/api/watch/title/show-500/season/1").json()

        # "Continue" offers the episode begun, at its place, and the one before it counts as seen.
        assert show["play"]["label"].startswith("Resume") and show["play"]["href"].startswith(
            "/watch/play/512"
        )
        assert show["play"]["kept_place"] == 900
        for rows in (show["episodes"], season["episodes"]):
            first, second = rows
            assert (first["watched"], first.get("kept_place")) == (True, None)
            assert (second["state"], second["kept_place"]) == ("in_progress", 900)

    def test_a_place_set_aside_for_another_episode_or_given_back_is_not_offered(
        self, viewer, library, no_tmdb, arr, plex
    ):
        self._episode_aside(library, 2, 7, 900)
        _mark(library, "511", item="501")

        show = viewer.get("/api/watch/title/show-500").json()

        assert not any("kept_place" in e for e in show["episodes"])
        assert "kept_place" not in show["play"]

    def test_a_title_asked_for_before_it_is_opened_is_refused_past_its_limit_and_an_open_is_not(
        self, viewer, no_tmdb, arr, plex, monkeypatch
    ):
        monkeypatch.setattr(catalog_api, "_AHEAD_LIMITER", RateLimiter(1, 60, key="actor"))

        codes = [viewer.get("/api/watch/title/movie-100?ahead=1").status_code for _ in range(2)]

        assert codes == [200, 429]
        assert viewer.get("/api/watch/title/movie-100").status_code == 200

    def test_a_show_lists_its_seasons_and_episodes_from_plex(self, viewer, no_tmdb, arr, plex):
        body = viewer.get("/api/watch/title/show-500").json()

        assert [(s["number"], s["selected"]) for s in body["seasons"]] == [(1, True), (2, False)]
        assert [e["number"] for e in body["episodes"]] == [1, 2]
        assert body["play"]["label"].startswith("Play")

    def test_a_viewer_gets_no_admin_facts_and_no_keep_on_a_title_not_leaving(
        self, viewer, tmdb, arr, plex
    ):
        body = viewer.get("/api/watch/title/movie-100").json()

        assert not (ADMIN_KEYS | {"keep_allowed"}) & body.keys()

    @pytest.mark.parametrize(
        ("ref", "keep", "kept"),
        [
            ("movie-100", None, False),
            ("movie-100", "forever", True),
            ("movie-100", "snoozed", True),
            ("movie-100", "snooze over", False),
            ("show-500", None, False),
            ("show-500", "show", True),
            ("show-500", "one season", False),
        ],
    )
    def test_an_admin_is_told_ahead_whether_a_keep_holds_the_title(
        self, admin, library, tmdb, arr, plex, ref, keep, kept
    ):
        later = (now_utc() + timedelta(days=20)).isoformat()
        earlier = (now_utc() - timedelta(days=1)).isoformat()
        if keep == "forever":
            insert_scheduled_action(library, media_item_id="100", action="protected_forever")
        elif keep in ("snoozed", "snooze over"):
            at = later if keep == "snoozed" else earlier
            insert_scheduled_action(library, media_item_id="100", action="snoozed", execute_at=at)
        elif keep == "show":
            insert_kept_show(
                library, show_rating_key="500", show_title="Glass Coast", action="protected_forever"
            )
        elif keep == "one season":
            insert_scheduled_action(library, media_item_id="501", action="protected_forever")

        assert admin.get(f"/api/watch/title/{ref}").json()["facts_ahead"]["kept"] is kept

    def test_an_admin_who_watched_a_film_last_is_told_so_ahead(
        self, admin, library, tmdb, arr, plex
    ):
        before = admin.get("/api/watch/title/movie-100").json()["facts_ahead"]
        library.execute(
            "INSERT INTO watch_progress (username, rating_key, media_item_id, position_s,"
            " duration_s, updated_at) VALUES ('admin', '100', '100', 600, 6000, ?)",
            (now_utc().isoformat(),),
        )
        library.commit()
        after = admin.get("/api/watch/title/movie-100").json()["facts_ahead"]

        assert (before["watched_by_you"], after["watched_by_you"]) == (False, True)

    def test_a_viewer_is_told_nothing_ahead_of_facts_they_are_not_shown(
        self, viewer, library, tmdb, arr, plex
    ):
        insert_scheduled_action(library, media_item_id="100", action="protected_forever")

        assert "facts_ahead" not in viewer.get("/api/watch/title/movie-100").json()
        assert "facts_ahead" not in viewer.get("/api/watch/title/show-500").json()

    def test_facts_that_fail_to_be_read_ahead_leave_the_title_whole(
        self, admin, library, tmdb, arr, plex, monkeypatch
    ):
        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(catalog_api, "_admin_facts", broken)

        resp = admin.get("/api/watch/title/movie-100")

        assert resp.status_code == 200
        assert resp.json()["title"] == "The Glasshouse"
        assert "facts_ahead" not in resp.json()

    def test_a_show_says_which_of_its_seasons_were_evicted_and_none_leaves(
        self, viewer, library, no_tmdb, arr, plex
    ):
        insert_scheduled_action(library, media_item_id="502", token="token-502")
        _evict(library, "503", "Glass Coast", tvdb_id=5500, season=3)

        body = viewer.get("/api/watch/title/show-500").json()

        assert "leaving" not in body and "leaving_seasons" not in body
        assert [(s["season"], s["step"], s["for"]) for s in body["evicted_seasons"]] == [
            (3, "evicted", "To make room for Quiet Engines")
        ]

    def test_a_viewer_may_keep_nothing_though_a_deletion_is_on_its_row(
        self, viewer, library, tmdb, arr, plex
    ):
        insert_scheduled_action(library, media_item_id="100")

        body = viewer.get("/api/watch/title/movie-100").json()

        assert not {"leaving", "keep_allowed"} & body.keys()

    def test_an_admin_may_keep_any_library_title_and_gets_no_admin_facts_here(
        self, admin, tmdb, arr, plex
    ):
        body = admin.get("/api/watch/title/show-500").json()

        assert not (ADMIN_KEYS | {"keep_allowed"}) & body.keys()

    def test_a_movie_says_it_was_seen_even_with_plex_down(
        self, viewer, library, no_tmdb, arr, plex
    ):
        _mark(library, "100", item="100", show=None)
        insert_admin_user(library, username="cian", role="viewer")
        _mark(library, "511", "512", "521", item="501", user="cian")
        plex.error = PlexUnavailable("down")

        movie = viewer.get("/api/watch/title/movie-100").json()
        show = viewer.get("/api/watch/title/show-500").json()

        assert (movie["watched"], movie["mark_kind"], movie["mark_key"]) == (True, "movie", "100")
        assert (show["watched"], show["mark_kind"], show["mark_key"]) == (False, "show", "500")

    def test_a_show_says_which_seasons_and_episodes_were_seen(
        self, viewer, library, no_tmdb, arr, plex
    ):
        _mark(library, "521", item="502")
        _mark(library, "511", item="501")
        library.execute("UPDATE media_items SET episode_count = 1 WHERE id = '502'")
        library.commit()

        body = viewer.get("/api/watch/title/show-500").json()
        season = viewer.get("/api/watch/title/show-500/season/2").json()

        assert body["play"]["label"] == "Play S1 · E2"
        assert [(s["key"], s["watched"]) for s in body["seasons"]] == [
            ("501", False),
            ("502", True),
        ]
        assert [(e["key"], e["watched"]) for e in body["episodes"]] == [
            ("511", True),
            ("512", False),
        ]
        assert body["watched"] is False
        assert (season["key"], season["watched"]) == ("502", True)

    def test_a_show_is_seen_once_every_season_is(self, viewer, library, no_tmdb, arr, plex):
        _mark(library, "511", "512", item="501")
        _mark(library, "521", item="502")
        library.execute("UPDATE media_items SET episode_count = 1 WHERE id = '502'")
        library.commit()

        assert viewer.get("/api/watch/title/show-500").json()["watched"] is True

    def test_a_show_seen_to_the_end_is_read_without_every_seasons_list(
        self, viewer, library, no_tmdb, arr, plex, monkeypatch
    ):
        plex.add_show("500", "Glass Coast", {n: (f"50{n}", [f"5{n}1"]) for n in range(1, 4)})
        _mark(library, "511", item="501")
        _mark(library, "521", item="502")
        _mark(library, "531", item="503")
        library.execute("UPDATE media_items SET episode_count = 1 WHERE show_rating_key = '500'")
        library.commit()
        read: list[str] = []
        real = plex.get_season_episodes
        monkeypatch.setattr(plex, "get_season_episodes", lambda k: read.append(k) or real(k))

        viewer.get("/api/watch/title/show-500")

        assert "502" not in read

    def test_a_season_answers_its_own_episodes(self, viewer, no_tmdb, arr, plex):
        resp = viewer.get("/api/watch/title/show-500/season/2")

        assert resp.status_code == 200
        assert [e["title"] for e in resp.json()["episodes"]] == ["Episode 521"]

    def test_a_seasons_episode_plays_with_a_way_back_to_that_season(
        self, viewer, no_tmdb, arr, plex
    ):
        href = viewer.get("/api/watch/title/show-500/season/2").json()["episodes"][0]["href"]

        assert href == "/watch/play/521?from=%2Fshow%2Fglass-coast-500%2Fseason-2"

    @pytest.mark.parametrize(
        "path", ["/api/watch/title/movie-100/season/1", "/api/watch/title/show-500/season/9"]
    )
    def test_a_season_of_a_movie_or_a_missing_season_is_404(self, viewer, no_tmdb, arr, plex, path):
        assert viewer.get(path).status_code == 404


class TestSeasonDescriptions:
    @pytest.fixture
    def held(self, library, tmdb, plex, monkeypatch):
        """The show as TMDB's 77, and what TMDB says of its two seasons."""
        cache = DictCache()
        monkeypatch.setattr(_discover, "_cache", lambda: cache)
        library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '502'")
        library.commit()
        for number in (1, 2):
            tmdb.seasons[77, number] = {
                "overview": f" TMDB on season {number}. ",
                "air_date": f"202{number}-01-05",
                "episodes": [
                    {
                        "episode_number": 1,
                        "name": f"Episode 5{number}1",
                        "overview": "TMDB on one.",
                        "air_date": "2021-02-03",
                    },
                    {"episode_number": 2, "overview": "", "air_date": "soon"},
                ],
            }
        return tmdb

    @staticmethod
    def _describe(plex, **fields):
        """Every episode of both seasons, and the seasons themselves, as Plex describes them."""
        for key, episodes in plex.episodes.items():
            plex.episodes[key] = [replace(e, **fields) for e in episodes]
        show = plex.shows["500"]
        plex.shows["500"] = replace(
            show, seasons=[replace(s, summary="Plex on it.") for s in show.seasons]
        )

    def test_what_plex_says_comes_first_and_tmdb_is_not_asked(self, viewer, held, arr, plex):
        self._describe(plex, summary="Plex on this.", aired="2019-10-04")

        body = viewer.get("/api/watch/title/show-500").json()
        season = viewer.get("/api/watch/title/show-500/season/2").json()

        assert [(s["summary"], s["year"]) for s in body["seasons"]] == [
            ("Plex on it.", 2019),
            ("Plex on it.", None),
        ]
        assert [(e["summary"], e["aired"]) for e in body["episodes"]] == [
            ("Plex on this.", "2019-10-04")
        ] * 2
        assert (season["summary"], season["year"], season["episode_count"]) == (
            "Plex on it.",
            2019,
            1,
        )
        assert [(e["summary"], e["aired"]) for e in season["episodes"]] == [
            ("Plex on this.", "2019-10-04")
        ]
        assert held.seasons_asked == []
        assert "words_pending" not in body
        assert season["words_pending"] is False

    def test_a_season_does_not_wait_for_tmdb_whose_words_come_apart(self, viewer, held, arr, plex):
        title = viewer.get("/api/watch/title/show-500").json()
        season = viewer.get("/api/watch/title/show-500/season/1").json()

        assert (title["words_pending"], season["words_pending"]) == (True, True)
        assert [e["summary"] for e in season["episodes"]] == ["", ""]
        assert held.seasons_asked == []

        words = viewer.get("/api/watch/title/show-500/season/1?words=1").json()
        title = viewer.get("/api/watch/title/show-500").json()
        season = viewer.get("/api/watch/title/show-500/season/1").json()

        assert held.seasons_asked == [(77, 1)]
        assert season == words
        assert season["words_pending"] is False
        assert "words_pending" not in title
        assert [e["summary"] for e in title["episodes"]] == ["TMDB on one.", ""]

    def test_a_season_of_a_show_known_by_its_tvdb_id_alone_waits_for_nobody(
        self, viewer, library, tmdb, arr, plex, monkeypatch
    ):
        monkeypatch.setattr(catalog_api, "_arr", lambda *_a: pytest.fail("Sonarr waited for"))
        monkeypatch.setattr(tmdb, "find_by_tvdb", lambda *_a: pytest.fail("TMDB waited for"))

        season = viewer.get("/api/watch/title/show-500/season/1").json()

        assert (len(season["episodes"]), season["words_pending"]) == (2, True)

    @pytest.mark.parametrize(
        ("plex_says", "tmdb_says", "same"),
        [
            (("The Quay", None), ("the quay!", "2021-02-03"), True),
            (("The Quay", "2021-02-03"), ("Le Quai", "2021-02-03"), True),
            (("The Quay", "2021-02-03"), ("The Quay", "2021-02-04"), True),
            (("The Quay", "2021-02-03"), ("The Lock", "2021-02-10"), False),
            (("The Quay", None), ("The Lock", "2021-02-03"), False),
            (("", None), ("", None), False),
            (("Episode 1", None), ("Episode 1", "2021-02-03"), True),
            (("Episode 1", "2021-02-03"), ("Episode 1", "2021-02-10"), False),
            (("Part 1", "2021-02-03"), ("Part 1", "2022-02-03"), False),
            (("Chapter Two", "2021-02-03"), ("Chapter Two", "2022-02-03"), False),
            (("Part Twenty-One", "2021-02-03"), ("Part Twenty-One", "2022-02-03"), False),
            (("Part III", "2021-02-03"), ("Part III", "2022-02-03"), False),
            (("Folge 4", "2021-02-03"), ("Folge 4", "2022-02-03"), False),
            (("Folge 4", None), ("Folge 4", "2022-02-03"), True),
            (("Apollo Thirteenth", "2021-02-03"), ("Apollo Thirteenth", "2022-02-03"), True),
        ],
    )
    def test_tmdb_is_taken_at_its_word_only_of_the_same_episode(
        self, viewer, held, arr, plex, plex_says, tmdb_says, same
    ):
        title, aired = plex_says
        plex.episodes["501"] = [replace(plex.episodes["501"][0], title=title, aired=aired)]
        held.seasons[77, 1]["episodes"] = [
            {
                "episode_number": 1,
                "name": tmdb_says[0],
                "overview": "TMDB on one.",
                "air_date": tmdb_says[1],
            }
        ]

        season = viewer.get("/api/watch/title/show-500/season/1?words=1").json()

        [episode] = season["episodes"]
        assert episode["summary"] == ("TMDB on one." if same else "")
        assert episode["aired"] == (aired or (tmdb_says[1] if same else None))
        assert season["summary"] == ("TMDB on season 1." if same else "")

    @pytest.mark.parametrize(
        ("plex_says", "tmdb_says", "same", "season_told"),
        [
            # All out on one day, in two orders.
            (
                [("Three Robots", "2019-03-15"), ("Sonnie's Edge", "2019-03-15")],
                [("Sonnie's Edge", "2019-03-15"), ("Three Robots", "2019-03-15")],
                [False, False],
                False,
            ),
            # The date is shared in one of the lists alone.
            (
                [("Aa", "2021-02-03"), ("Bb", "2021-02-03")],
                [("Cc", "2021-02-03"), ("Dd", "2021-02-10")],
                [False, False],
                False,
            ),
            (
                [("Aa", "2021-02-03"), ("Bb", "2021-02-10")],
                [("Cc", "2021-02-03"), ("Dd", "2021-02-03")],
                [False, False],
                False,
            ),
            # All out on one day, in one order.
            (
                [("Episode 1", "2021-02-03"), ("Episode 2", "2021-02-03")],
                [("Episode 1", "2021-02-03"), ("Episode 2", "2021-02-03")],
                [True, True],
                True,
            ),
            # One in its place by chance.
            (
                [("Aa", "2021-02-03"), ("Bb", "2021-02-10")],
                [("Aa", "2021-02-03"), ("Cc", "2021-02-17")],
                [True, False],
                False,
            ),
            # Most of them in their place.
            (
                [("Aa", "2021-02-03"), ("Bb", "2021-02-10"), ("Cc", "2021-02-17")],
                [("Aa", "2021-02-03"), ("Bb", "2021-02-10"), ("Dd", "2021-02-24")],
                [True, True, False],
                True,
            ),
        ],
    )
    def test_a_season_in_another_order_is_not_taken_for_the_same(
        self, viewer, held, arr, plex, plex_says, tmdb_says, same, season_told
    ):
        first = plex.episodes["501"][0]
        plex.episodes["501"] = [
            replace(first, rating_key=f"51{n}", index=n, title=title, aired=aired)
            for n, (title, aired) in enumerate(plex_says, start=1)
        ]
        held.seasons[77, 1]["episodes"] = [
            {"episode_number": n, "name": name, "overview": "Told.", "air_date": aired}
            for n, (name, aired) in enumerate(tmdb_says, start=1)
        ]

        season = viewer.get("/api/watch/title/show-500/season/1?words=1").json()

        assert [bool(e["summary"]) for e in season["episodes"]] == same
        assert bool(season["summary"]) is season_told

    def test_a_mark_made_while_tmdb_is_waited_for_is_in_the_answer(
        self, viewer, held, arr, plex, monkeypatch
    ):
        ask = held.season

        def season(*asked):
            _mark(get_db(), "511", item="501")
            return ask(*asked)

        monkeypatch.setattr(held, "season", season)

        body = viewer.get("/api/watch/title/show-500/season/1?words=1").json()

        assert [e["watched"] for e in body["episodes"]] == [True, False]

    def test_tmdb_fills_in_what_plex_has_none_of_by_one_ask_of_the_season(
        self, viewer, held, arr, plex
    ):
        season = viewer.get("/api/watch/title/show-500/season/1?words=1").json()

        assert (season["summary"], season["year"]) == ("TMDB on season 1.", 2021)
        assert [(e["summary"], e["aired"]) for e in season["episodes"]] == [
            ("TMDB on one.", "2021-02-03"),
            ("", None),
        ]
        assert held.seasons_asked == [(77, 1)]

    def test_a_show_says_the_words_of_the_season_it_opens_on(self, viewer, held, arr, plex):
        for number in (1, 2):
            viewer.get(f"/api/watch/title/show-500/season/{number}?words=1")
        body = viewer.get("/api/watch/title/show-500").json()

        assert [s["summary"] for s in body["seasons"]] == ["TMDB on season 1.", ""]
        assert body["episodes"][0]["summary"] == "TMDB on one."

    def test_plex_keeps_its_own_word_beside_what_tmdb_fills_in(self, viewer, held, arr, plex):
        plex.episodes["501"][0] = replace(plex.episodes["501"][0], summary="Plex on one.")

        first = viewer.get("/api/watch/title/show-500/season/1?words=1").json()["episodes"][0]

        assert (first["summary"], first["aired"]) == ("Plex on one.", "2021-02-03")

    @pytest.mark.parametrize(
        "answer",
        [
            [],
            {"episodes": "none"},
            {"overview": 5, "air_date": 7, "episodes": [None, {"episode_number": "x"}]},
            {"overview": None, "episodes": [{"episode_number": 1, "overview": {}, "air_date": 1}]},
        ],
    )
    def test_an_answer_of_tmdb_that_cannot_be_read_leaves_the_episodes_bare(
        self, viewer, held, arr, plex, answer
    ):
        held.seasons[77, 1] = answer

        resp = viewer.get("/api/watch/title/show-500/season/1?words=1")

        assert resp.status_code == 200
        assert resp.json()["summary"] == ""
        assert [(e["summary"], e["aired"]) for e in resp.json()["episodes"]] == [("", None)] * 2

    @pytest.mark.parametrize("how", ["down", "gone"])
    def test_the_season_comes_without_tmdb(self, viewer, held, arr, plex, how):
        if how == "down":
            held.failing = True
        else:
            held.seasons.clear()

        title = viewer.get("/api/watch/title/show-500")
        season = viewer.get("/api/watch/title/show-500/season/1?words=1")

        assert (title.status_code, season.status_code) == (200, 200)
        assert len(title.json()["episodes"]) == len(season.json()["episodes"]) == 2
        assert season.json()["summary"] == ""

    def test_a_season_tmdb_lacks_is_asked_for_again_the_next_day_and_not_before(
        self, viewer, held, arr, plex, monkeypatch, tmp_path
    ):
        disk_cache.init(tmp_path)
        monkeypatch.setattr(_discover, "_cache", disk_cache.meta)
        now = [1_000_000.0]
        monkeypatch.setattr(_season, "_wall", lambda: now[0])
        told = held.seasons.pop((77, 1))

        asked = []
        for later in (0, 86_000, 1_000):
            now[0] += later
            season = viewer.get("/api/watch/title/show-500/season/1?words=1").json()
            asked.append(len(held.seasons_asked))
            held.seasons[77, 1] = told

        assert asked == [1, 1, 2]
        assert season["summary"] == "TMDB on season 1."

    def test_without_tmdb_plex_is_all_there_is(self, viewer, no_tmdb, arr, plex):
        season = viewer.get("/api/watch/title/show-500/season/1").json()

        assert (season["summary"], season["year"]) == ("", None)
        assert len(season["episodes"]) == 2

    def test_a_season_not_read_is_counted_as_plex_counts_it(self, viewer, held, arr, plex):
        show = plex.shows["500"]
        plex.shows["500"] = replace(
            show, seasons=[replace(s, episode_count=4) for s in show.seasons]
        )

        seasons = viewer.get("/api/watch/title/show-500").json()["seasons"]

        assert [s["episode_count"] for s in seasons] == [2, 4]


class TestTmdbTitle:
    def test_an_evicted_film_says_so_in_a_line_and_anyone_s_press_downloads_it_again(
        self, viewer, admin, library, tmdb, arr
    ):
        _evict(library, "120", "Glass Onion", tmdb_id=12)

        body = viewer.get("/api/watch/title/tmdb-movie-12").json()

        # Its size then is an admin's to know alone.
        assert (body["evicted"]["step"], body["evicted"]["size"]) == ("evicted", None)
        assert admin.get("/api/watch/title/tmdb-movie-12").json()["evicted"]["size"] == "14 GB"
        assert body["evicted_note"].startswith("Evicted today to ")
        assert body["download_again"] is True
        assert body["download"]["request"] == {
            "url": "/api/media/redownload",
            "body": {"title": "Glass Onion", "tmdb_id": 12},
        }

    def test_only_an_admin_is_told_ahead_of_an_evicted_film_s_facts_through_tmdb(
        self, viewer, admin, library, tmdb, arr
    ):
        _evict(library, "120", "Glass Onion", tmdb_id=12)

        assert "facts_ahead" in admin.get("/api/watch/title/tmdb-movie-12").json()
        assert "facts_ahead" not in viewer.get("/api/watch/title/tmdb-movie-12").json()

    def test_an_evicted_film_asked_for_again_is_queued(self, viewer, library, tmdb, arr):
        _evict(library, "120", "Glass Onion", tmdb_id=12)
        log_audit(library, "tmdb:12", "re_downloaded", "Re-downloaded 'Glass Onion'")
        library.commit()

        body = viewer.get("/api/watch/title/tmdb-movie-12").json()

        assert body["evicted"]["step"] == "queued"

    def test_an_evicted_film_waiting_in_radarr_s_queue_is_queued_not_downloading(
        self, viewer, library, tmdb, arr
    ):
        _evict(library, "120", "Glass Onion", tmdb_id=12)
        arr.add_movie(12, "Glass Onion")
        arr.queue.append(
            {
                "status": "queued",
                "trackedDownloadState": "downloading",
                "trackedDownloadStatus": "ok",
                "size": 1000,
                "sizeleft": 1000,
                "movie": {"tmdbId": 12},
            }
        )

        body = viewer.get("/api/watch/title/tmdb-movie-12").json()

        assert body["evicted"]["step"] == "queued"
        assert (body["download"]["state"], body["download"]["pct"]) == ("queued", 0)

    def test_an_evicted_season_waiting_in_sonarr_s_queue_is_queued_not_downloading(
        self, viewer, library, tmdb, arr
    ):
        _evict(library, "520", "Far Shore", tmdb_id=77, tvdb_id=7700, season=2)
        arr.series = [
            {
                "id": 9,
                "tmdbId": 77,
                "tvdbId": 7700,
                "monitored": True,
                "seasons": [
                    {
                        "seasonNumber": 2,
                        "monitored": True,
                        "statistics": {"totalEpisodeCount": 8, "episodeCount": 8},
                    }
                ],
            }
        ]
        arr.queue.append(
            {
                "status": "queued",
                "trackedDownloadState": "downloading",
                "trackedDownloadStatus": "ok",
                "size": 1000,
                "sizeleft": 1000,
                "series": {"id": 9, "tmdbId": 77},
                "episode": {"seasonNumber": 2},
            }
        )

        body = viewer.get("/api/watch/title/tmdb-tv-77").json()

        assert [(s["season"], s["step"]) for s in body["evicted_seasons"]] == [(2, "queued")]
        assert (body["download"]["state"], body["download"]["pct"]) == ("queued", 0)

    def test_an_evicted_season_with_one_episode_downloading_is_downloading(
        self, viewer, library, tmdb, arr
    ):
        _evict(library, "520", "Far Shore", tmdb_id=77, tvdb_id=7700, season=2)
        arr.series = [{"id": 9, "tmdbId": 77, "tvdbId": 7700, "monitored": True, "seasons": []}]
        for status, left in (("queued", 1000), ("downloading", 500)):
            arr.queue.append(
                {
                    "status": status,
                    "trackedDownloadState": "downloading",
                    "trackedDownloadStatus": "ok",
                    "size": 1000,
                    "sizeleft": left,
                    "series": {"id": 9, "tmdbId": 77},
                    "episode": {"seasonNumber": 2},
                }
            )

        body = viewer.get("/api/watch/title/tmdb-tv-77").json()

        assert body["download"]["state"] == "downloading"

    def test_the_genres_and_cast_name_what_they_lead_to(self, viewer, tmdb, arr):
        tmdb.detail[12]["genres"] = [{"id": 27, "name": "Horror"}]
        tmdb.detail[12]["credits"] = {"cast": [{"id": 4, "name": "Glass Marlowe"}]}

        body = viewer.get("/api/watch/title/tmdb-movie-12").json()

        assert body["genre_refs"] == [{"name": "Horror", "genre": "horror"}]
        assert [c["person_id"] for c in body["cast"]] == [4]

    def test_the_director_comes_with_their_person_id(self, viewer, tmdb, arr):
        tmdb.detail[12]["credits"] = {"crew": [{"job": "Director", "id": 9, "name": "A. Director"}]}

        assert viewer.get("/api/watch/title/tmdb-movie-12").json()["director_id"] == 9
        assert viewer.get("/api/watch/title/tmdb-movie-11").json()["director_id"] is None

    def test_detail_carries_director_held_ratings_and_a_checked_trailer(
        self, viewer, conn, tmdb, arr
    ):
        self._hold_ratings(conn, now_utc().isoformat())

        body = viewer.get("/api/watch/title/tmdb-movie-12").json()

        assert body["director"] == "A. Director"
        assert body["ratings"] == {"imdb": "7.1", "rt": "92%", "tmdb": 7.1, "metascore": "81"}
        assert body["ratings_pending"] is False
        assert body["trailer_key"] == "abcdefghijk"
        assert body["download"]["request"]["url"] == "/api/search/download"

    def test_a_trailer_key_that_is_not_a_youtube_id_is_dropped(self, viewer, tmdb, arr):
        tmdb.detail[12]["videos"]["results"][0]["key"] = "javascript:x"

        assert viewer.get("/api/watch/title/tmdb-movie-12").json()["trailer_key"] is None

    def test_a_title_the_library_holds_names_its_library_ref(self, viewer, tmdb, arr):
        body = viewer.get("/api/watch/title/tmdb-movie-11").json()

        assert (body["in_library"], body["library_ref"], body["download"]) == (
            True,
            "movie-100",
            None,
        )
        assert (body["watched"], body["mark_key"]) == (False, "100")

    def test_a_show_sonarr_already_tracks_says_so(self, viewer, tmdb, arr):
        arr.series = [
            {
                "tmdbId": 77,
                "tvdbId": 1,
                "seasons": [{"seasonNumber": 1, "statistics": {"episodeFileCount": 3}}],
            }
        ]

        body = viewer.get("/api/watch/title/tmdb-tv-77").json()

        assert body["sonarr_tracked"] is True
        assert body["director"] == "A. Creator"
        assert [(s["number"], s["in_library"]) for s in body["seasons"]] == [(1, True), (2, False)]

    UNMONITORED_SHOW = {
        "tmdbId": 77,
        "tvdbId": 1,
        "monitored": False,
        "seasons": [
            {
                "seasonNumber": 1,
                "monitored": False,
                "statistics": {"episodeCount": 8, "episodeFileCount": 0},
            }
        ],
    }

    def test_a_show_sonarr_holds_unmonitored_is_tracked_and_not_queued(self, viewer, tmdb, arr):
        arr.series = [self.UNMONITORED_SHOW]

        body = viewer.get("/api/watch/title/tmdb-tv-77").json()

        assert body["sonarr_tracked"] is True
        assert (body["download"]["state"], body["download"]["answered"]) == (None, True)

    def test_a_pick_sonarr_holds_unmonitored_is_tracked_and_not_queued(
        self, viewer, library, tmdb, arr
    ):
        arr.series = [self.UNMONITORED_SHOW]
        rec_id = insert_suggestion(library, title="Far Shore", tmdb_id=77, media_type="tv")

        body = viewer.get(f"/api/watch/title/rec-{rec_id}").json()

        assert body["sonarr_tracked"] is True
        assert body["download"]["state"] is None

    def test_unreachable_arr_still_answers_without_download_state(self, viewer, tmdb, arr):
        arr.down = True

        resp = viewer.get("/api/watch/title/tmdb-movie-12")

        assert resp.status_code == 200
        assert resp.json()["download"]["state"] is None

    def test_an_adult_title_and_one_tmdb_has_not_are_not_found(self, viewer, conn, tmdb, arr):
        tmdb.detail[12]["adult"] = True
        rec = insert_suggestion(conn, title="Glass Onion", tmdb_id=12)

        refs = ("tmdb-movie-12", "tmdb-movie-404", f"rec-{rec}")

        assert [viewer.get(f"/api/watch/title/{r}").status_code for r in refs] == [404] * 3

    def test_a_tmdb_failure_is_502(self, viewer, tmdb, arr):
        tmdb.failing = True

        assert viewer.get("/api/watch/title/tmdb-movie-12").status_code == 502

    def test_an_own_pick_downloads_through_its_own_route(self, viewer, library, tmdb, arr):
        pick = insert_user_pick(
            library, "viewer", title="Glass Onion", tmdb_id=12, reason="Because."
        )

        body = viewer.get(f"/api/watch/title/pick-{pick}").json()

        assert (body["reason"], body["ai_pick"]) == ("Because.", True)
        assert body["download"]["request"] == {"url": f"/api/watch/picks/{pick}/download"}

    def test_an_old_address_of_a_shared_pick_downloads_as_the_plain_title(
        self, viewer, library, tmdb, arr
    ):
        rec_id = insert_suggestion(library, title="Glass Onion", tmdb_id=12, reason="Because.")

        body = viewer.get(f"/api/watch/title/rec-{rec_id}").json()

        assert (body["reason"], body["why"], body["ai_pick"]) == (None, None, False)
        assert body["download"]["request"]["url"] == "/api/search/download"

    def test_a_pick_without_a_tmdb_id_answers_its_own_text_as_it_was_stored(
        self, viewer, library, tmdb, arr
    ):
        title, description = "<!--<script>", "Fish & chips</script><b>bold</b>"
        rec_id = insert_suggestion(library, title=title, description=description, tmdb_id=None)

        body = viewer.get(f"/api/watch/title/rec-{rec_id}").json()

        assert (body["title"], body["overview"]) == (title, description)

    def test_a_pick_stored_cut_mid_sentence_ends_at_its_last_full_one(
        self, viewer, library, tmdb, arr
    ):
        whole = "A lighthouse keeper finds a door in the sea wall. "
        cut = (whole + "She goes through it " * 20)[:250]
        rec_id = insert_suggestion(library, title="Door", description=cut, tmdb_id=None)

        assert viewer.get(f"/api/watch/title/rec-{rec_id}").json()["overview"] == whole.strip()

    def test_past_the_limit_only_a_title_tmdb_must_answer_is_refused(
        self, viewer, tmdb, arr, monkeypatch
    ):
        cache = DictCache()
        monkeypatch.setattr(_discover, "_cache", lambda: cache)
        monkeypatch.setattr(catalog_api, "_QUERY_LIMITER", RateLimiter(1, 60, key="actor"))

        codes = [
            viewer.get(f"/api/watch/title/{ref}").status_code
            for ref in ("tmdb-movie-12", "tmdb-movie-12", "tmdb-movie-13")
        ]

        assert codes == [200, 200, 429]

    def test_a_title_asked_for_ahead_spends_none_of_the_query_limit(
        self, viewer, tmdb, arr, monkeypatch
    ):
        monkeypatch.setattr(_discover, "_cache", lambda: DictCache())
        monkeypatch.setattr(catalog_api, "_QUERY_LIMITER", RateLimiter(1, 60, key="actor"))

        ahead = viewer.get("/api/watch/title/tmdb-movie-12?ahead=1").status_code
        opened = viewer.get("/api/watch/title/tmdb-movie-11").status_code

        assert (ahead, opened) == (200, 200)

    def test_titles_asked_for_ahead_share_the_days_title_lookups_with_opens(
        self, viewer, tmdb, arr, monkeypatch
    ):
        cache = DictCache()
        monkeypatch.setattr(_discover, "_cache", lambda: cache)
        monkeypatch.setattr(catalog_api, "_TITLE_DAY_LIMITER", RateLimiter(1, 60, key="actor"))

        ahead = viewer.get("/api/watch/title/tmdb-movie-12?ahead=1").status_code
        opened = viewer.get("/api/watch/title/tmdb-movie-13").status_code
        held = viewer.get("/api/watch/title/tmdb-movie-12").status_code

        assert (ahead, opened, held) == (200, 429, 200)

    def test_an_open_the_query_limit_refuses_spends_none_of_the_days_title_lookups(
        self, viewer, tmdb, arr, monkeypatch
    ):
        monkeypatch.setattr(_discover, "_cache", lambda: DictCache())
        monkeypatch.setattr(catalog_api, "_QUERY_LIMITER", RateLimiter(0, 60, key="actor"))
        monkeypatch.setattr(catalog_api, "_TITLE_DAY_LIMITER", RateLimiter(1, 60, key="actor"))

        opened = viewer.get("/api/watch/title/tmdb-movie-13").status_code
        ahead = viewer.get("/api/watch/title/tmdb-movie-12?ahead=1").status_code

        assert (opened, ahead) == (429, 200)

    def test_the_ahead_limit_counts_the_person_whatever_address_they_give(
        self, viewer, tmdb, arr, monkeypatch
    ):
        monkeypatch.setattr(catalog_api, "_AHEAD_LIMITER", RateLimiter(1, 60, key="actor"))

        codes = [
            viewer.get(
                "/api/watch/title/tmdb-movie-12?ahead=1", headers={"X-Forwarded-For": address}
            ).status_code
            for address in ("10.0.0.1", "10.0.0.2")
        ]

        assert codes == [200, 429]

    @pytest.mark.parametrize("ref", ["tmdb-movie-12", "tmdb-tv-77", "movie-100", "show-500"])
    def test_a_title_never_waits_for_omdb_and_says_its_ratings_are_to_come(
        self, viewer, library, tmdb, arr, plex, monkeypatch, ref
    ):
        library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '501'")
        library.commit()
        asked = []
        monkeypatch.setattr(
            catalog_api,
            "lookup_ratings",
            lambda *a, **_k: asked.append(a) or {"imdb": "7.1", "rt": "92%", "metascore": "81"},
        )

        body = viewer.get(f"/api/watch/title/{ref}").json()

        assert asked == []
        assert body["ratings"]["imdb"] is None
        assert body["ratings_pending"] is True

        later = viewer.get(f"/api/watch/title/{ref}/ratings").json()

        assert len(asked) == 1
        assert later["ratings"] == {
            **body["ratings"],
            "imdb": "7.1",
            "rt": "92%",
            "metascore": "81",
        }
        again = viewer.get(f"/api/watch/title/{ref}").json()
        assert (again["ratings"], again["ratings_pending"]) == (later["ratings"], False)

    def test_old_ratings_are_shown_while_newer_ones_are_to_come(self, viewer, conn, tmdb, arr):
        self._hold_ratings(conn, (now_utc() - timedelta(days=40)).isoformat())

        body = viewer.get("/api/watch/title/tmdb-movie-12").json()

        assert body["ratings"]["imdb"] == "7.1"
        assert body["ratings_pending"] is True

    def test_no_ratings_are_to_come_while_omdb_cannot_be_asked(
        self, viewer, tmdb, arr, monkeypatch
    ):
        monkeypatch.setattr(catalog_api, "is_key_refused", lambda _key: True)

        assert viewer.get("/api/watch/title/tmdb-movie-12").json()["ratings_pending"] is False

    def test_the_ratings_of_a_title_that_is_not_there_are_not_found(
        self, viewer, conn, tmdb, arr, plex
    ):
        insert_admin_user(conn, username="other", role="viewer")
        pick = conn.execute(
            "INSERT INTO user_picks (username, title, media_type, tmdb_id, batch_id, created_at)"
            " VALUES ('other', 'Glass Onion', 'movie', 12, '2026-11-20', ?)",
            (now_utc().isoformat(),),
        ).lastrowid
        conn.commit()
        refs = ("movie-900", "movie-404", "show-404", "rec-404", f"pick-{pick}", "nonsense")

        codes = {viewer.get(f"/api/watch/title/{ref}/ratings").status_code for ref in refs}

        assert codes == {404}
        viewer.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "other"))
        assert viewer.get(f"/api/watch/title/pick-{pick}/ratings").status_code == 200

    @pytest.mark.parametrize("ref", ["movie-100", "show-500"])
    def test_the_ratings_of_a_title_plex_places_outside_the_scanned_libraries_are_not_found(
        self, viewer, library, tmdb, arr, plex, ref
    ):
        library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '501'")
        library.commit()
        assert viewer.get(f"/api/watch/title/{ref}/ratings").status_code == 200
        plex.items["100"] = replace(plex.items["100"], library_section_id="9")
        plex.shows["500"] = replace(plex.shows["500"], library_section_id="9")

        assert viewer.get(f"/api/watch/title/{ref}/ratings").status_code == 404

    def test_the_ratings_of_a_title_tmdb_must_answer_are_refused_past_their_limit(
        self, viewer, tmdb, arr, monkeypatch
    ):
        monkeypatch.setattr(catalog_api, "_RATINGS_LIMITER", RateLimiter(1, 60, key="actor"))

        codes = [viewer.get("/api/watch/title/tmdb-movie-12/ratings").status_code for _ in range(2)]

        assert codes == [200, 429]

    def test_the_ratings_need_a_session(self, viewer, tmdb, arr):
        viewer.cookies.clear()

        assert viewer.get("/api/watch/title/tmdb-movie-12/ratings").status_code == 401

    @pytest.mark.parametrize("tmdb_is", ["down", "busy", "not set up"])
    def test_a_pick_shows_what_was_stored_while_tmdb_gives_no_answer(
        self, viewer, library, tmdb, arr, monkeypatch, tmdb_is
    ):
        pick = insert_user_pick(
            library,
            "viewer",
            title="Glass Onion",
            tmdb_id=12,
            year=2022,
            description="A mystery.",
            reason="Because.",
            rating=7.4,
            rt_rating="92%",
        )
        if tmdb_is == "not set up":
            monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: None)
        else:
            error = SafeHTTPError(
                status_code=500 if tmdb_is == "down" else 429, body_snippet="", url="https://t"
            )
            monkeypatch.setattr(tmdb, "details_or_raise", MagicMock(side_effect=error))

        resp = viewer.get(f"/api/watch/title/pick-{pick}")

        assert resp.status_code == 200
        body = resp.json()
        assert (body["title"], body["year"], body["overview"], body["reason"]) == (
            "Glass Onion",
            2022,
            "A mystery.",
            "Because.",
        )
        assert (body["ratings"]["tmdb"], body["ratings"]["rt"]) == (7.4, "92%")
        assert body["download"]["request"] == {"url": f"/api/watch/picks/{pick}/download"}
        assert body["ratings_pending"] is False

    def test_a_stored_recommendation_the_library_holds_says_so(self, viewer, library, tmdb, arr):
        tmdb.failing = True
        rec_id = insert_suggestion(library, title="The Glasshouse", tmdb_id=11)

        body = viewer.get(f"/api/watch/title/rec-{rec_id}").json()

        assert (body["library_ref"], body["download"]) == ("movie-100", None)

    def test_past_the_limit_omdb_is_not_asked_again_for_a_cached_title(
        self, viewer, tmdb, arr, monkeypatch
    ):
        cache = DictCache()
        monkeypatch.setattr(_discover, "_cache", lambda: cache)
        monkeypatch.setattr(catalog_api, "_RATINGS_LIMITER", RateLimiter(1, 60, key="actor"))
        # Nothing is remembered of OMDb's answers, so only the limit can refuse the second ask.
        monkeypatch.setattr(catalog_api, "upsert_ratings_cache", lambda *_a, **_k: None)
        asked = []
        monkeypatch.setattr(catalog_api, "lookup_ratings", lambda *_a, **_k: asked.append(1) or {})

        for _ in range(2):
            assert viewer.get("/api/watch/title/tmdb-movie-12/ratings").status_code == 200

        assert len(asked) == 1

    def test_an_omdb_answer_with_no_ratings_is_remembered_for_a_day(
        self, viewer, tmdb, arr, conn, monkeypatch
    ):
        asked = []
        monkeypatch.setattr(catalog_api, "lookup_ratings", lambda *_a, **_k: asked.append(1) or {})

        for _ in range(3):
            assert viewer.get("/api/watch/title/tmdb-movie-12/ratings").status_code == 200
        assert len(asked) == 1

        stale = (now_utc() - timedelta(days=1, minutes=1)).isoformat()
        conn.execute("UPDATE ratings_cache SET fetched_at = ?", (stale,))
        conn.commit()
        viewer.get("/api/watch/title/tmdb-movie-12/ratings")

        assert len(asked) == 2

    def _hold_ratings(self, conn, fetched_at):
        conn.execute(
            "INSERT INTO ratings_cache (tmdb_id, media_type, imdb_rating, rt_rating, metascore,"
            " fetched_at) VALUES (12, 'movie', '7.1', '92%', '81', ?)",
            (fetched_at,),
        )
        conn.commit()

    def test_an_omdb_that_gives_no_answer_keeps_the_ratings_held_and_caches_nothing_new(
        self, viewer, tmdb, arr, conn, monkeypatch
    ):
        old = (now_utc() - timedelta(days=40)).isoformat()
        self._hold_ratings(conn, old)
        monkeypatch.setattr(catalog_api, "lookup_ratings", lambda *_a, **_k: None)

        body = viewer.get("/api/watch/title/tmdb-movie-12/ratings").json()

        row = conn.execute(
            "SELECT imdb_rating, rt_rating, fetched_at FROM ratings_cache"
        ).fetchone()
        assert (row["imdb_rating"], row["rt_rating"], row["fetched_at"]) == ("7.1", "92%", old)
        assert body["ratings"]["imdb"] == "7.1"

    def test_an_omdb_answer_of_no_ratings_does_not_wipe_the_ratings_held(
        self, viewer, tmdb, arr, conn, monkeypatch
    ):
        self._hold_ratings(conn, (now_utc() - timedelta(days=40)).isoformat())
        monkeypatch.setattr(catalog_api, "lookup_ratings", lambda *_a, **_k: {})

        body = viewer.get("/api/watch/title/tmdb-movie-12/ratings").json()

        row = conn.execute("SELECT imdb_rating, rt_rating, metascore FROM ratings_cache").fetchone()
        assert (row["imdb_rating"], row["rt_rating"], row["metascore"]) == ("7.1", "92%", "81")
        assert body["ratings"]["imdb"] == "7.1"
        assert body["ratings"]["rt"] == "92%"
        assert body["ratings"]["metascore"] == "81"

    def test_an_omdb_answer_with_some_ratings_adds_to_the_ratings_held(
        self, viewer, tmdb, arr, conn, monkeypatch
    ):
        self._hold_ratings(conn, (now_utc() - timedelta(days=40)).isoformat())
        monkeypatch.setattr(catalog_api, "lookup_ratings", lambda *_a, **_k: {"imdb": "8.0"})

        body = viewer.get("/api/watch/title/tmdb-movie-12/ratings").json()

        assert body["ratings"]["imdb"] == "8.0"
        assert body["ratings"]["rt"] == "92%"

    def test_a_refused_allowance_shows_the_ratings_held_and_does_not_ask_omdb(
        self, viewer, tmdb, arr, conn, monkeypatch
    ):
        cache = DictCache()
        monkeypatch.setattr(_discover, "_cache", lambda: cache)
        viewer.get("/api/watch/title/tmdb-movie-12/ratings")  # TMDB is now cached
        conn.execute("DELETE FROM ratings_cache")
        self._hold_ratings(conn, (now_utc() - timedelta(days=40)).isoformat())
        monkeypatch.setattr(
            catalog_api, "_RATINGS_LIMITER", MagicMock(check=lambda *_a, **_k: False)
        )
        asked = []
        monkeypatch.setattr(catalog_api, "lookup_ratings", lambda *_a, **_k: asked.append(1) or {})

        body = viewer.get("/api/watch/title/tmdb-movie-12/ratings").json()

        assert asked == []
        assert body["ratings"]["imdb"] == "7.1"

    def test_after_no_answer_a_second_open_asks_nothing_and_is_not_counted(
        self, viewer, tmdb, arr, monkeypatch
    ):
        cache = DictCache()
        monkeypatch.setattr(_discover, "_cache", lambda: cache)
        limiter = MagicMock(check=MagicMock(return_value=True))
        monkeypatch.setattr(catalog_api, "_RATINGS_LIMITER", limiter)
        asked = []
        monkeypatch.setattr(
            catalog_api, "lookup_ratings", lambda *_a, **_k: asked.append(1) or None
        )

        for _ in range(2):
            assert viewer.get("/api/watch/title/tmdb-movie-12/ratings").status_code == 200

        assert len(asked) == 1
        assert limiter.check.call_count == 1

    def test_one_title_without_an_answer_does_not_pause_the_ratings_of_another(
        self, viewer, tmdb, arr, monkeypatch
    ):
        monkeypatch.setattr(
            catalog_api,
            "lookup_ratings",
            lambda title, *_a, **_k: None if title == "The Glasshouse" else {"imdb": "6.5"},
        )

        viewer.get("/api/watch/title/tmdb-movie-11/ratings")
        body = viewer.get("/api/watch/title/tmdb-movie-12/ratings").json()

        assert body["ratings"]["imdb"] == "6.5"
        assert _enrichment._paused_until == 0.0

    def test_three_titles_in_a_row_without_an_answer_pause_omdb_for_all(self, monkeypatch):
        for tmdb_id in range(3):
            catalog_api._pause_title((tmdb_id, "movie"))

        assert catalog_api._title_is_paused((99, "movie"))

    def test_an_answer_resets_the_run_of_titles_without_one(self):
        for tmdb_id in range(2):
            catalog_api._pause_title((tmdb_id, "movie"))
        catalog_api._note_answer()
        catalog_api._pause_title((5, "movie"))

        assert not catalog_api._title_is_paused((99, "movie"))

    def test_one_title_opened_three_times_at_once_does_not_pause_the_others(self):
        for _ in range(3):
            catalog_api._pause_title((1, "movie"))

        assert catalog_api._title_is_paused((1, "movie"))
        assert not catalog_api._title_is_paused((99, "movie"))

    def test_ratings_resets_the_run_of_titles_without_an_answer_when_omdb_answers(
        self, conn, monkeypatch
    ):
        asked = []

        def lookup(title, *_a, **_k):
            asked.append(title)
            return {"imdb": "7.0"} if title == "answered" else None

        monkeypatch.setattr(catalog_api, "get_omdb_key", lambda *_a: "omdb-key")
        monkeypatch.setattr(catalog_api, "is_key_refused", lambda _key: False)
        monkeypatch.setattr(catalog_api, "lookup_ratings", lookup)

        for tmdb_id, title in enumerate(["a", "b", "answered", "c", "new"], start=1):
            catalog_api._ratings(conn, "secret", "movie", tmdb_id, title, None, lambda: True)

        assert asked[-1] == "new"

    def test_the_title_pause_map_holds_up_under_threads_when_full(self):
        from concurrent.futures import ThreadPoolExecutor

        for i in range(catalog_api._TITLE_PAUSE_MAX):
            catalog_api._title_paused[(i, "movie")] = time.monotonic() + 900

        def work(n):
            for i in range(300):
                catalog_api._pause_title((n * 1000 + i, "tv"))
                catalog_api._title_is_paused((i, "movie"))

        switch = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        try:
            with ThreadPoolExecutor(8) as pool:
                list(pool.map(work, range(8)))
        finally:
            sys.setswitchinterval(switch)

        assert len(catalog_api._title_paused) <= catalog_api._TITLE_PAUSE_MAX

    def test_a_title_is_not_asked_of_omdb_while_search_has_paused_it(
        self, viewer, tmdb, arr, conn, monkeypatch
    ):
        self._hold_ratings(conn, (now_utc() - timedelta(days=40)).isoformat())
        monkeypatch.setattr(_enrichment, "_paused_until", time.monotonic() + 60)
        asked = []
        monkeypatch.setattr(catalog_api, "lookup_ratings", lambda *_a, **_k: asked.append(1) or {})

        body = viewer.get("/api/watch/title/tmdb-movie-12/ratings").json()

        assert asked == []
        assert body["ratings"]["imdb"] == "7.1"

    def test_a_title_is_not_counted_while_omdb_refuses_the_key(
        self, viewer, tmdb, arr, monkeypatch
    ):
        cache = DictCache()
        monkeypatch.setattr(_discover, "_cache", lambda: cache)
        viewer.get("/api/watch/title/tmdb-movie-11/ratings")  # TMDB is now cached
        monkeypatch.setattr(catalog_api, "is_key_refused", lambda _key: True)
        limiter = MagicMock(check=MagicMock(return_value=True))
        monkeypatch.setattr(catalog_api, "_RATINGS_LIMITER", limiter)
        monkeypatch.setattr(catalog_api, "fetch_ratings_cache", lambda *_a: [])

        assert viewer.get("/api/watch/title/tmdb-movie-11/ratings").status_code == 200

        limiter.check.assert_not_called()

    def test_an_omdb_that_gives_no_answer_is_not_remembered_as_no_ratings(
        self, viewer, tmdb, arr, conn, monkeypatch
    ):
        monkeypatch.setattr(catalog_api, "lookup_ratings", lambda *_a, **_k: None)

        viewer.get("/api/watch/title/tmdb-movie-12/ratings")

        assert conn.execute("SELECT COUNT(*) FROM ratings_cache").fetchone()[0] == 0


class TestSeasonStatus:
    @staticmethod
    def _series(arr, *seasons, tvdb_id=5500):
        ids = {"id": 9, "tmdbId": 77, "tvdbId": tvdb_id}
        arr.series = [{**ids, "monitored": True, "seasons": list(seasons)}]

    @staticmethod
    def _season(number, monitored=False):
        return {
            "seasonNumber": number,
            "monitored": monitored,
            "statistics": {
                "totalEpisodeCount": 8,
                # Sonarr gives no airing dates of what is not monitored.
                **({"previousAiring": "2020-01-01T00:00:00Z"} if monitored else {}),
            },
        }

    def test_a_library_show_lists_the_seasons_it_lacks_apart_and_what_asks_for_them(
        self, viewer, library, tmdb, plex, arr, monkeypatch
    ):
        monkeypatch.setattr(title_seasons, "ARR_WAIT_S", 30)
        monkeypatch.setattr(catalog_api, "ARR_WAIT_S", 30)
        tmdb.tvdb_to_tmdb = {5500: 77}
        tmdb.detail[77]["seasons"] += [
            {"season_number": 3, "episode_count": 8, "air_date": "2020-01-01"},
            {"season_number": 4, "episode_count": 8, "air_date": "2099-01-01"},
        ]
        self._series(arr, *(self._season(n) for n in (1, 2, 3, 4)))

        body = viewer.get("/api/watch/title/show-500").json()

        assert [(s["number"], s["key"], s["status"]) for s in body["seasons"]] == [
            (1, "501", "held"),
            (2, "502", "held"),
        ]
        assert [(s["number"], s["status"], s["askable"]) for s in body["more_seasons"]] == [
            (3, "not_asked", True),
            (4, "not_out", True),
        ]
        assert body["seasons_request"]["body"]["tmdb_id"] == 77
        assert body["download"] is None
        assert [e["number"] for e in body["episodes"]] == [1, 2]

    def test_where_sonarr_is_not_set_up_there_is_no_way_to_ask(
        self, viewer, library, tmdb, plex, arr, monkeypatch
    ):
        monkeypatch.setattr(title_seasons, "ARR_WAIT_S", 30)
        monkeypatch.setattr(catalog_api, "ARR_WAIT_S", 30)
        library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '501'")
        library.commit()
        monkeypatch.setattr(arr, "get_series", MagicMock(side_effect=SafeHTTPError(503, "", "")))
        down = viewer.get("/api/watch/title/show-500").json()
        assert down["seasons_request"] is not None

        catalog.invalidate()
        monkeypatch.setattr(_arr.arr_build, "build_sonarr_from_db", lambda *_a: None)
        off = viewer.get("/api/watch/title/show-500").json()

        assert (off["seasons_request"], off["seasons_pending"]) == (None, False)

    def test_a_library_show_does_not_wait_for_a_slow_sonarr(
        self, viewer, library, tmdb, plex, arr, monkeypatch
    ):
        library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '501'")
        library.commit()
        page_came, waited_for = threading.Event(), []

        def get_series():
            if not page_came.wait(3):
                waited_for.append("sonarr")
            return []

        monkeypatch.setattr(title_seasons, "ARR_WAIT_S", 0.01)
        monkeypatch.setattr(catalog_api, "ARR_WAIT_S", 0.01)
        monkeypatch.setattr(arr, "get_series", get_series)
        body = viewer.get("/api/watch/title/show-500").json()
        page_came.set()
        for thread in threading.enumerate():
            if thread.name == "watch-arr":
                thread.join(5)

        assert waited_for == []
        assert [(s["status"], s["askable"]) for s in body["seasons"]] == [("held", False)] * 2
        assert body["seasons_pending"] is True

    def test_a_queued_show_still_lists_its_seasons(self, viewer, conn, tmdb, arr):
        rec = insert_user_pick(conn, "viewer", title="Far Shore", tmdb_id=77, media_type="tv")
        self._series(arr, self._season(1, monitored=True), self._season(2), tvdb_id=5501)

        body = viewer.get(f"/api/watch/title/pick-{rec}").json()

        assert body["download"]["state"] == "queued"
        assert [(s["status"], s["asked"], s["askable"]) for s in body["seasons"]] == [
            ("asked", True, False),
            ("not_asked", False, True),
        ]
        assert body["seasons_request"] == {"url": f"/api/watch/picks/{rec}/download", "body": {}}

    def test_a_movie_has_nothing_that_asks_for_seasons(self, viewer, tmdb, arr):
        assert viewer.get("/api/watch/title/tmdb-movie-12").json()["seasons_request"] is None


class TestShowsSonarrDoesNotTrack:
    """The library show "Glass Coast" (TVDB 5500) with Sonarr holding nothing."""

    def test_search_leaves_out_a_show_by_the_tmdb_id_its_rows_carry(
        self, viewer, library, tmdb, arr
    ):
        library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '501'")
        library.commit()
        tmdb.search_results = [{"id": 77, "media_type": "tv", "name": "Renamed"}]

        assert viewer.get("/api/watch/search/tmdb", params={"q": "glass"}).json()["items"] == []

    def test_discover_marks_a_show_once_tmdb_has_mapped_its_tvdb_id(self, viewer, tmdb, arr):
        tmdb.tvdb_to_tmdb = {5500: 77}

        viewer.get("/api/watch/discover")
        rows = {r["id"]: r for r in viewer.get("/api/watch/discover").json()["rows"]}

        assert rows["popular_tv"]["items"][0]["library_ref"] == "show-500"

    def test_title_detail_matches_a_show_by_the_tvdb_id_tmdb_gives_it(self, viewer, tmdb, arr):
        tmdb.detail[77]["external_ids"] = {"tvdb_id": 5500}

        body = viewer.get("/api/watch/title/tmdb-tv-77").json()

        assert (body["in_library"], body["library_ref"], body["download"]) == (
            True,
            "show-500",
            None,
        )

    def test_the_library_title_of_a_show_takes_tmdb_details_by_its_own_tmdb_id(
        self, viewer, library, tmdb, arr, plex
    ):
        library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '502'")
        library.commit()

        assert viewer.get("/api/watch/title/show-500").json()["director"] == "A. Creator"

    def test_search_matches_a_show_on_title_and_folder_year_and_not_one_of_another_year(
        self, viewer, library, tmdb, arr
    ):
        library.execute(
            "UPDATE media_items SET file_path = '/tv/Glass Coast (2020)/Season 01'"
            " WHERE show_rating_key = '500'"
        )
        library.commit()
        tmdb.search_results = [
            {"id": 78, "media_type": "tv", "name": "Glass Coast", "first_air_date": "2020-05-01"},
            {"id": 79, "media_type": "tv", "name": "Glass Coast", "first_air_date": "1990-05-01"},
        ]

        items = viewer.get("/api/watch/search/tmdb", params={"q": "glass"}).json()["items"]

        assert [i["ref"] for i in items] == ["tmdb-tv-79"]


class TestTitleDownload:
    def test_a_download_in_progress_carries_its_percent(self, viewer, tmdb, arr):
        arr.movies = [{"tmdbId": 12, "hasFile": False, "monitored": True}]
        arr.queue = [{"movie": {"tmdbId": 12}, "size": 100, "sizeleft": 58}]

        download = viewer.get("/api/watch/title/tmdb-movie-12").json()["download"]

        assert (download["state"], download["pct"], download["answered"]) == (
            "downloading",
            42,
            True,
        )

    def test_a_title_radarr_does_not_hold_is_answered_with_no_state(self, viewer, tmdb, arr):
        download = viewer.get("/api/watch/title/tmdb-movie-12").json()["download"]

        assert (download["state"], download["pct"], download["answered"]) == (None, None, True)

    def test_a_film_opens_at_once_while_radarr_hangs_and_a_later_open_has_its_state(
        self, viewer, tmdb, arr, monkeypatch
    ):
        arr.movies = [{"tmdbId": 12, "hasFile": False, "monitored": True}]
        released = threading.Event()
        real = arr.get_movies
        monkeypatch.setattr(arr, "get_movies", lambda: (released.wait(10), real())[1])
        monkeypatch.setattr(title_seasons, "ARR_WAIT_S", 0.05)
        monkeypatch.setattr(catalog_api, "ARR_WAIT_S", 0.05)
        try:
            started = time.monotonic()
            first = viewer.get("/api/watch/title/tmdb-movie-12").json()
            took = time.monotonic() - started
        finally:
            released.set()
            for thread in threading.enumerate():
                if thread.name == "watch-arr":
                    thread.join(5)

        assert took < 5
        assert first["title"] == "Glass Onion"
        assert (first["download"]["state"], first["download"]["answered"]) == (None, False)
        later = viewer.get("/api/watch/title/tmdb-movie-12").json()["download"]
        assert (later["state"], later["answered"]) == ("queued", True)

    def test_radarr_is_asked_while_tmdb_is(self, viewer, tmdb, arr, monkeypatch):
        radarr_asked = threading.Event()
        real_movies, real_details = arr.get_movies, tmdb.details_or_raise
        overlapped: list[bool] = []
        monkeypatch.setattr(arr, "get_movies", lambda: (radarr_asked.set(), real_movies())[1])

        def details_or_raise(media_type, tmdb_id):
            overlapped.append(radarr_asked.wait(2))
            return real_details(media_type, tmdb_id)

        monkeypatch.setattr(tmdb, "details_or_raise", details_or_raise)
        download = viewer.get("/api/watch/title/tmdb-movie-12").json()["download"]

        assert overlapped == [True]
        assert download["answered"] is True

    @pytest.mark.parametrize(
        ("ref", "unset"),
        [("tmdb-movie-12", "build_radarr_from_db"), ("tmdb-tv-77", "build_sonarr_from_db")],
    )
    def test_no_download_is_offered_where_what_would_fetch_it_is_not_set_up(
        self, viewer, tmdb, arr, monkeypatch, ref, unset
    ):
        monkeypatch.setattr(_arr.arr_build, unset, lambda *_a: None)

        assert viewer.get(f"/api/watch/title/{ref}").json()["download"] is None

    def test_a_film_is_offered_its_download_without_sonarr(self, viewer, tmdb, arr, monkeypatch):
        monkeypatch.setattr(_arr.arr_build, "build_sonarr_from_db", lambda *_a: None)

        download = viewer.get("/api/watch/title/tmdb-movie-12").json()["download"]

        assert download["request"]["url"] == "/api/search/download"

    def test_an_unreachable_arr_is_not_answered(self, viewer, tmdb, arr):
        arr.down = True

        resp = viewer.get("/api/watch/title/tmdb-tv-77")

        assert resp.status_code == 200
        download = resp.json()["download"]
        assert (download["state"], download["pct"], download["answered"]) == (None, None, False)


class TestTitleDownloadNotify:
    """Whether this person, and only this person, is still owed an email for the title."""

    OWN = "viewer@example.com"

    @pytest.fixture(autouse=True)
    def mail_set_up(self, monkeypatch):
        """The server can send mail unless a test turns it off."""
        state = {"on": True}
        monkeypatch.setattr(
            catalog_api, "load_mailer", lambda conn, key: object() if state["on"] else None
        )
        return state

    @pytest.fixture
    def emailed(self, viewer, library, tmdb, arr):
        library.execute("UPDATE admin_users SET email = ? WHERE username = 'viewer'", (self.OWN,))
        library.commit()
        return viewer

    def _notify(self, client, ref):
        return client.get(f"/api/watch/title/{ref}").json()["download"]["notify"]

    def _mail(self, client):
        return client.get("/api/watch/title/tmdb-movie-12").json()["download"]["mail"]

    def test_mail_is_on_with_an_address_and_ready_emails_on(self, emailed):
        assert self._mail(emailed) == "on"

    def test_mail_is_off_when_ready_emails_are_turned_off(self, emailed, library):
        library.execute("UPDATE admin_users SET notify_ready = 0 WHERE username = 'viewer'")
        library.commit()

        assert self._mail(emailed) == "off"

    def test_mail_is_none_without_an_address(self, viewer, library, tmdb, arr):
        assert self._mail(viewer) == "none"

    def test_mail_says_nothing_where_the_server_cannot_send_mail(self, emailed, mail_set_up):
        mail_set_up["on"] = False

        assert self._mail(emailed) is None

    def test_an_own_unsent_notification_of_a_movie(self, emailed, library):
        insert_download_notification(library, email=self.OWN.upper(), tmdb_id=12)

        assert self._notify(emailed, "tmdb-movie-12") is True

    def test_an_own_unsent_notification_of_a_pick(self, emailed, library):
        rec_id = insert_suggestion(library, title="Glass Onion", tmdb_id=12)
        insert_download_notification(library, email=self.OWN, tmdb_id=12)

        assert self._notify(emailed, f"rec-{rec_id}") is True

    def test_one_being_sent_is_still_unsent(self, emailed, library):
        insert_download_notification(library, email=self.OWN, tmdb_id=12, notified=2)

        assert self._notify(emailed, "tmdb-movie-12") is True

    def test_a_show_recorded_by_its_tvdb_id_alone(self, emailed, library, arr):
        arr.series = [{"tmdbId": 77, "tvdbId": 7700, "seasons": []}]
        insert_download_notification(
            library, email=self.OWN, media_type="tv", service="sonarr", tmdb_id=None, tvdb_id=7700
        )

        assert self._notify(emailed, "tmdb-tv-77") is True

    def test_another_persons_is_not_told(self, emailed, library):
        insert_download_notification(library, email="other@example.com", tmdb_id=12)

        assert self._notify(emailed, "tmdb-movie-12") is False

    def test_one_already_sent_is_not_owed(self, emailed, library):
        insert_download_notification(library, email=self.OWN, tmdb_id=12, notified=1)

        assert self._notify(emailed, "tmdb-movie-12") is False

    def test_a_show_is_not_the_movie_of_the_same_tmdb_id(self, emailed, library):
        insert_download_notification(
            library, email=self.OWN, media_type="tv", service="sonarr", tmdb_id=12
        )

        assert self._notify(emailed, "tmdb-movie-12") is False

    def test_another_persons_request_to_the_same_address_is_not_told(self, emailed, library):
        insert_download_notification(library, email=self.OWN, username="casey", tmdb_id=12)

        assert self._notify(emailed, "tmdb-movie-12") is False

    def test_an_own_request_is_still_owed_after_the_address_changed(self, emailed, library):
        insert_download_notification(
            library, email="old@example.com", username="viewer", tmdb_id=12
        )

        assert self._notify(emailed, "tmdb-movie-12") is True

    def test_one_that_names_nobody_is_not_told_while_two_people_hold_the_address(
        self, emailed, library
    ):
        insert_download_notification(library, email=self.OWN, tmdb_id=12)
        library.execute(
            "INSERT INTO admin_users (username, password_hash, created_at, email)"
            " VALUES ('casey', 'unused', '2026', ?)",
            (self.OWN.upper(),),
        )
        library.commit()

        assert self._notify(emailed, "tmdb-movie-12") is False

    def test_a_person_with_no_email_is_not_looked_up(self, viewer, tmdb, arr, monkeypatch):
        def looked_up(*_a, **_k):
            raise AssertionError("looked up")

        monkeypatch.setattr(catalog_api, "has_unsent_notification", looked_up)

        assert self._notify(viewer, "tmdb-movie-12") is False

    def test_a_refused_download_owes_nothing_and_an_accepted_one_does(self, emailed, library, arr):
        body = {"media_type": "movie", "tmdb_id": 12, "title": "Glass Onion"}
        arr.get_movie_by_tmdb = lambda _id: {"id": 1, "monitored": True}
        assert emailed.post("/api/search/download", json=body).status_code == 409
        assert self._notify(emailed, "tmdb-movie-12") is False

        arr.get_movie_by_tmdb = lambda _id: None
        assert emailed.post("/api/search/download", json=body).status_code == 200
        assert self._notify(emailed, "tmdb-movie-12") is True
        row = library.execute("SELECT username FROM download_notifications").fetchone()
        assert row["username"] == "viewer"


class TestDownloadForgetsHeldArrState:
    @staticmethod
    def _arr_built(conn, client) -> None:
        """Wait until any Arr view being built is done, then until the current one is: what the
        title says is then what the Arr holds, however long a busy machine takes to read it."""
        with _arr._lock:
            pending = [future for future, _ in _arr._building.values()] + list(_arr._background)
        for future in pending:
            future.exception()
        catalog.arr_view(conn, client.app.state.config.secret_key)

    def _state(self, conn, client, ref):
        self._arr_built(conn, client)
        return client.get(f"/api/watch/title/{ref}").json()["download"]["state"]

    def test_a_search_download_shows_queued_at_once(self, admin, library, tmdb, arr):
        assert self._state(library, admin, "tmdb-movie-12") is None
        self._arr_built(library, admin)

        resp = admin.post(
            "/api/search/download",
            json={"media_type": "movie", "tmdb_id": 12, "title": "Glass Onion"},
        )
        assert resp.status_code == 200

        assert self._state(library, admin, "tmdb-movie-12") == "queued"

    def test_a_recommendation_download_shows_queued_at_once(self, admin, library, tmdb, arr):
        rec_id = insert_suggestion(library, title="Glass Onion", tmdb_id=12)
        ref = f"rec-{rec_id}"
        assert self._state(library, admin, ref) is None
        self._arr_built(library, admin)

        assert admin.post(f"/api/recommended/{rec_id}/download").json()["ok"] is True

        assert self._state(library, admin, ref) == "queued"

    def test_a_search_409_shows_what_the_arr_holds_at_once(self, admin, library, tmdb, arr):
        search_download._download_dedup.clear()
        assert self._state(library, admin, "tmdb-movie-12") is None
        arr.movies = [{"tmdbId": 12, "hasFile": False, "monitored": True}]
        arr.get_movie_by_tmdb = lambda _id: {"id": 1, "monitored": True}
        self._arr_built(library, admin)

        resp = admin.post(
            "/api/search/download",
            json={"media_type": "movie", "tmdb_id": 12, "title": "Glass Onion"},
        )
        assert resp.status_code == 409

        assert self._state(library, admin, "tmdb-movie-12") == "queued"

    def test_a_search_409_for_a_show_shows_what_sonarr_holds_at_once(
        self, admin, library, tmdb, arr
    ):
        search_download._download_dedup.clear()
        assert self._state(library, admin, "tmdb-tv-77") is None
        arr.series = [{"tmdbId": 77, "tvdbId": 7700, "seasons": []}]
        arr.lookup_by_tmdb_id = lambda _id, **_k: [{"tmdbId": 77, "tvdbId": 7700}]
        self._arr_built(library, admin)

        resp = admin.post(
            "/api/search/download",
            json={"media_type": "tv", "tmdb_id": 77, "title": "Far Shore"},
        )
        assert resp.status_code == 409

        assert self._state(library, admin, "tmdb-tv-77") == "queued"


class TestEvictedTitleWithoutTmdb:
    @pytest.fixture(params=["not_set_up", "down"])
    def no_answer(self, request):
        if request.param == "not_set_up":
            request.getfixturevalue("no_tmdb")
        else:
            request.getfixturevalue("tmdb").failing = True

    def test_an_evicted_film_opens_from_what_mediaman_holds(self, viewer, no_answer, arr, conn):
        insert_media_item(conn, id="901", plex_rating_key="901", title="Lantern", year=2019)
        _evict(conn, "901", "Lantern", tmdb_id=4242)
        conn.commit()

        resp = viewer.get("/api/watch/title/tmdb-movie-4242")

        body = resp.json()
        assert resp.status_code == 200
        assert (body["title"], body["kind"], body["in_library"]) == ("Lantern", "movie", False)
        assert (body["evicted"]["step"], body["download_again"]) == ("evicted", True)
        assert body["poster_url"] == "/api/poster/901"

    def test_an_evicted_season_opens_its_show_from_what_mediaman_holds(
        self, viewer, no_answer, arr, conn
    ):
        _evict(conn, "950", "Far Shore", tmdb_id=88, tvdb_id=5500, season=3)

        body = viewer.get("/api/watch/title/tmdb-tv-88").json()

        assert (body["title"], body["kind"]) == ("Far Shore", "show")
        assert [s["season"] for s in body["evicted_seasons"]] == [3]
        assert [s["number"] for s in body["seasons"]] == [3]

    def test_a_viewer_is_told_nothing_ahead_of_an_evicted_film_s_facts(
        self, viewer, no_answer, arr, conn
    ):
        _evict(conn, "901", "Lantern", tmdb_id=4242)

        assert "facts_ahead" not in viewer.get("/api/watch/title/tmdb-movie-4242").json()

    def test_an_admin_is_told_ahead_of_an_evicted_film_s_facts_that_nothing_keeps_it(
        self, admin, no_answer, arr, conn
    ):
        _evict(conn, "901", "Lantern", tmdb_id=4242, detail="for:Quiet Engines")

        ahead = admin.get("/api/watch/title/tmdb-movie-4242").json()["facts_ahead"]

        assert (ahead["kept"], ahead["watched_by_you"]) == (False, False)

    def test_a_title_never_evicted_is_still_503_without_tmdb(self, viewer, no_tmdb, arr):
        assert viewer.get("/api/watch/title/tmdb-movie-4242").status_code == 503
