"""Tests for the read services over the title catalogue."""

from __future__ import annotations

import contextlib
import shutil
from datetime import UTC, datetime

import pytest
import requests

from mediaman.config import Config
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.library import browse
from mediaman.domain.library.catalog import gate
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage import disk_cache
from mediaman.web.routes.search import _enrichment, detail
from tests.helpers.factories import insert_media_item, insert_settings
from tests.helpers.fake_engine import FakeEngine


def _tmdb_movie_payload():
    return {
        "id": 438631,
        "title": "Dune",
        "release_date": "2021-10-22",
        "tagline": "Fear is the mind-killer.",
        "overview": "A noble family...",
        "poster_path": "/p.jpg",
        "backdrop_path": "/b.jpg",
        "runtime": 155,
        "genres": [{"name": "Sci-Fi"}, {"name": "Adventure"}],
        "vote_average": 8.0,
        "videos": {"results": [{"site": "YouTube", "type": "Trailer", "key": "abc123"}]},
        "credits": {
            "crew": [{"job": "Director", "name": "Denis Villeneuve"}],
            "cast": [{"name": "Timothée Chalamet", "character": "Paul", "profile_path": "/t.jpg"}],
        },
    }


def _tmdb_tv_payload():
    return {
        "id": 12345,
        "name": "Arcane",
        "first_air_date": "2021-11-06",
        "tagline": "Welcome to the Playground.",
        "overview": "Amid the stark discord...",
        "poster_path": "/a.jpg",
        "backdrop_path": "/ab.jpg",
        "episode_run_time": [42],
        "genres": [{"name": "Animation"}],
        "vote_average": 8.8,
        "created_by": [{"name": "Christian Linke"}],
        "videos": {"results": [{"site": "YouTube", "type": "Trailer", "key": "vid123"}]},
        "credits": {
            "cast": [{"name": "Hailee Steinfeld", "character": "Vi", "profile_path": "/h.jpg"}]
        },
        "seasons": [
            {"season_number": 0, "name": "Specials", "episode_count": 5, "air_date": "2021-11-01"},
            {"season_number": 1, "name": "Season 1", "episode_count": 9, "air_date": "2021-11-06"},
            {"season_number": 2, "name": "Season 2", "episode_count": 9, "air_date": "2024-11-09"},
        ],
    }


class FakeTmdb:
    token = "fake-token"

    def __init__(self, *, pages=None, details=None):
        self.pages = pages or {}
        self.details_answer = details
        self.asked = []

    def search_multi_paged(self, q, page):
        self.asked.append((q, page))
        return self.pages.get(page, [])

    def trending(self, page):
        return [{"id": 1, "media_type": "movie", "title": "Hot", "release_date": "2020-01-01"}]

    def popular_movies(self, page):
        return [{"id": 2, "title": "Pop Movie", "release_date": "2019-05-05"}]

    def popular_tv(self, page):
        return [{"id": 3, "name": "Pop Show", "first_air_date": "2018-03-03"}]

    def details(self, kind, tmdb_id):
        return self.details_answer


def _movie(tmdb_id, title, year):
    return {"id": tmdb_id, "media_type": "movie", "title": title, "release_date": f"{year}-01-01"}


@pytest.fixture(autouse=True)
def _fresh_limiter():
    _enrichment._QUERY_LIMITER.reset()
    yield
    _enrichment._QUERY_LIMITER.reset()


@pytest.fixture(autouse=True)
def _all_in_library(monkeypatch):
    # Not part of ``tmdb``, which the engine's browse tests take with the real states.
    monkeypatch.setattr(
        browse,
        "_download_states",
        lambda rows: [r.update(download_state="in_library") for r in rows],
    )


@pytest.fixture
def config(secret_key):
    return Config(secret_key=secret_key)


@pytest.fixture
def tmdb(monkeypatch):
    fake = FakeTmdb()
    monkeypatch.setattr(browse.TmdbClient, "from_db", lambda *_a, **_k: fake)
    monkeypatch.setattr(_enrichment, "stamp_omdb_ratings", lambda rows, *_a: None)
    monkeypatch.setattr(
        _enrichment,
        "_fetch_discover_shelf",
        lambda key, fetch, media, page, may: [
            {**item, "media_type": item.get("media_type", media)} for item in fetch(page)
        ],
    )
    return fake


class TestSearch:
    def test_merges_two_pages_and_marks_state(self, conn, config, tmdb):
        tmdb.pages = {1: [_movie(10, "Dune", 2021)], 2: [_movie(11, "Dune Two", 2024)]}

        rows = browse.search(conn, config, "dune", user="amy")

        assert [(r["kind"], r["tmdb_id"], r["title"], r["year"]) for r in rows] == [
            ("movie", 10, "Dune", 2021),
            ("movie", 11, "Dune Two", 2024),
        ]
        assert {r["download_state"] for r in rows} == {"in_library"}

    def test_one_page_asks_only_that_page(self, conn, config, tmdb):
        tmdb.pages = {2: [_movie(11, "Dune Two", 2024)]}

        rows = browse.search(conn, config, "dune", user="amy", page=2)

        assert tmdb.asked == [("dune", 2)]
        assert [r["tmdb_id"] for r in rows] == [11]

    def test_a_short_query_asks_nothing(self, conn, config, tmdb):
        assert browse.search(conn, config, "d", user="amy") == []
        assert tmdb.asked == []

    def test_people_are_dropped(self, conn, config, tmdb):
        tmdb.pages = {
            1: [{"id": 5, "media_type": "person", "name": "Someone"}, _movie(1, "A", 2000)]
        }

        assert [r["tmdb_id"] for r in browse.search(conn, config, "ab", user="amy")] == [1]

    def test_both_pages_empty_is_a_failure(self, conn, config, tmdb):
        with pytest.raises(browse.BrowseError) as err:
            browse.search(conn, config, "dune", user="amy")
        assert err.value.code == "tmdb_request_failed"

    def test_no_tmdb_token(self, conn, config, monkeypatch):
        monkeypatch.setattr(browse.TmdbClient, "from_db", lambda *_a, **_k: None)
        with pytest.raises(browse.BrowseError) as err:
            browse.search(conn, config, "dune", user="amy")
        assert err.value.code == "tmdb_not_configured"

    def test_the_query_limit_refuses(self, conn, config, tmdb, monkeypatch):
        monkeypatch.setattr(_enrichment._QUERY_LIMITER, "check", lambda _u: False)
        with pytest.raises(browse.BrowseError) as err:
            browse.search(conn, config, "dune", user="amy")
        assert err.value.code == "too_many_requests"

    def test_a_page_below_one_is_refused(self, conn, config, tmdb):
        with pytest.raises(browse.BrowseError) as err:
            browse.search(conn, config, "dune", user="amy", page=0)
        assert err.value.code == "bad_request"


class TestDiscover:
    def test_no_tmdb_token(self, conn, config):
        with pytest.raises(browse.BrowseError) as err:
            browse.discover(conn, config, user="amy")
        assert err.value.code == "tmdb_not_configured"

    def test_three_shelves_of_rows_with_kind(self, conn, config, tmdb):
        shelves = browse.discover(conn, config, user="amy")

        assert set(shelves) == {"trending", "popular_movies", "popular_tv"}
        assert [(r["kind"], r["title"], r["year"]) for r in shelves["popular_tv"]] == [
            ("tv", "Pop Show", 2018)
        ] * 2
        assert all(r["download_state"] == "in_library" for r in shelves["trending"])

    def test_the_query_limit_refuses(self, conn, config, tmdb, monkeypatch):
        monkeypatch.setattr(_enrichment._QUERY_LIMITER, "check", lambda _u: False)
        with pytest.raises(browse.BrowseError) as err:
            browse.discover(conn, config, user="amy")
        assert err.value.code == "too_many_requests"


class TestTitleDetail:
    @pytest.fixture(autouse=True)
    def _no_omdb(self, monkeypatch):
        monkeypatch.setattr(detail, "fetch_ratings", lambda *_a, **_k: {"imdb": "8.0"})

    def _answer(self, **extra):
        return {
            "id": 7,
            "title": "Dune",
            "release_date": "2021-10-22",
            "overview": "A noble family",
            "genres": [{"name": "Sci-Fi"}],
            **extra,
        }

    def test_card_carries_the_title_and_ratings(self, conn, config, tmdb):
        tmdb.details_answer = self._answer()

        card = browse.title_detail(conn, config, "movie", 7, user="amy")

        assert (card["kind"], card["tmdb_id"], card["title"], card["year"]) == (
            "movie",
            7,
            "Dune",
            2021,
        )
        assert card["rating_imdb"] == "8.0"

    def test_an_unknown_kind_is_refused_before_tmdb(self, conn, config, tmdb):
        with pytest.raises(browse.BrowseError) as err:
            browse.title_detail(conn, config, "person", 7, user="amy")
        assert err.value.code == "bad_kind"

    def test_an_adult_title_is_not_found(self, conn, config, tmdb):
        tmdb.details_answer = self._answer(adult=True)
        with pytest.raises(browse.BrowseError) as err:
            browse.title_detail(conn, config, "movie", 7, user="amy")
        assert err.value.code == "not_found"

    def test_no_answer_is_a_failure(self, conn, config, tmdb):
        with pytest.raises(browse.BrowseError) as err:
            browse.title_detail(conn, config, "tv", 7, user="amy")
        assert err.value.code == "tmdb_request_failed"


def _item(tmdb_id, **fields):
    return {
        "id": tmdb_id,
        "poster_path": "/p.jpg",
        "release_date": "2024-01-01",
        "vote_average": 8.0,
        "popularity": 100.0,
        **fields,
    }


@pytest.fixture
def token(conn):
    """A TMDB token, so that the real client asks ``fake_http``."""
    insert_settings(conn, tmdb_read_token="test-token")


@pytest.fixture
def cache(tmp_path, monkeypatch):
    """A disk cache in a fresh data dir, as a running app has; refreshes run inline."""
    monkeypatch.setattr(disk_cache, "_root", None)
    monkeypatch.setattr(disk_cache, "_failed", {})
    monkeypatch.setattr(disk_cache, "_inflight", {})
    monkeypatch.setattr(disk_cache, "sync", True)
    disk_cache.init(tmp_path)


def _page(kwargs):
    return kwargs.get("params", {}).get("page", 1)


@pytest.mark.usefixtures("token")
class TestSearchFromTmdb:
    def test_asks_pages_one_and_two_without_adult_titles(
        self, conn, config, fake_http, fake_response
    ):
        pages = {
            1: [_item(1, media_type="movie", title="Dune", poster_path="/d.jpg")],
            2: [_item(10, media_type="tv", name="Dune: Prophecy", poster_path="/dp.jpg")],
        }
        fake_http.handler(
            lambda method, url, **kw: fake_response(json_data={"results": pages[_page(kw)]})
        )

        rows = browse.search(conn, config, "dune", user="amy")

        assert {r["title"] for r in rows} == {"Dune", "Dune: Prophecy"}
        assert {r["poster_url"] for r in rows} == {
            "/api/watch/img/tmdb/w342/d.jpg",
            "/api/watch/img/tmdb/w342/dp.jpg",
        }
        sent = [kw["params"] for _, url, kw in fake_http.calls if "search/multi" in url]
        assert sorted(p["page"] for p in sent) == [1, 2]
        assert (sent[0]["query"], sent[0]["include_adult"]) == ("dune", "false")

    def test_one_page_failing_leaves_the_other(self, conn, config, fake_http, fake_response):
        def handler(method, url, **kw):
            if _page(kw) == 2:
                raise requests.ConnectionError("page 2 timeout")
            return fake_response(
                json_data={"results": [_item(1, media_type="movie", title="Dune")]}
            )

        fake_http.handler(handler)

        assert [r["title"] for r in browse.search(conn, config, "dune", user="amy")] == ["Dune"]

    def test_tmdb_down_is_a_failure(self, conn, config, fake_http):
        def handler(method, url, **kw):
            raise requests.ConnectionError("down")

        fake_http.handler(handler)

        with pytest.raises(browse.BrowseError) as err:
            browse.search(conn, config, "dune", user="amy")
        assert err.value.code == "tmdb_request_failed"

    def test_a_long_query_is_cut_to_100_characters(self, conn, config, fake_http, fake_response):
        fake_http.default(
            fake_response(json_data={"results": [_item(1, media_type="movie", title="Dune")]})
        )

        browse.search(conn, config, "a" * 200, user="amy")

        assert {kw["params"]["query"] for _, _, kw in fake_http.calls} == {"a" * 100}


@pytest.mark.usefixtures("token", "cache")
class TestDiscoverFromTmdb:
    def test_each_shelf_is_its_own_list_with_its_media_type(
        self, conn, config, fake_http, fake_response
    ):
        shelves = {
            "/trending/": [
                _item(1, media_type="movie", title="Trending Movie"),
                _item(2, media_type="tv", name="Trending Show"),
            ],
            "/movie/popular": [_item(10, title="Popular Movie")],
            "/tv/popular": [_item(20, name="Popular Show", poster_path="/s.jpg")],
        }

        def handler(method, url, **kw):
            rows = next(rows for part, rows in shelves.items() if part in url)
            return fake_response(json_data={"results": rows if _page(kw) == 1 else []})

        fake_http.handler(handler)

        data = browse.discover(conn, config, user="amy")

        assert [r["title"] for r in data["trending"]] == ["Trending Movie", "Trending Show"]
        assert [(r["title"], r["media_type"]) for r in data["popular_movies"]] == [
            ("Popular Movie", "movie")
        ]
        assert [(r["title"], r["media_type"]) for r in data["popular_tv"]] == [
            ("Popular Show", "tv")
        ]
        assert [r["poster_url"] for r in data["popular_tv"]] == ["/api/watch/img/tmdb/w342/s.jpg"]

    def test_one_shelf_failing_leaves_the_others(self, conn, config, fake_http, fake_response):
        def handler(method, url, **kw):
            if "/tv/popular" in url:
                raise requests.ConnectionError("down")
            rows = [_item(1, media_type="movie", title="Good")] if _page(kw) == 1 else []
            return fake_response(json_data={"results": rows})

        fake_http.handler(handler)

        data = browse.discover(conn, config, user="amy")

        assert data["popular_tv"] == []
        assert data["trending"] and data["popular_movies"]

    def test_a_shelf_holds_21_titles_and_no_people(self, conn, config, fake_http, fake_response):
        rows = [_item(9000, media_type="person", name="Someone")] + [
            _item(i, media_type="movie", title=f"M{i}") for i in range(1, 40)
        ]
        fake_http.handler(
            lambda method, url, **kw: fake_response(
                json_data={"results": rows if _page(kw) == 1 else []}
            )
        )

        trending = browse.discover(conn, config, user="amy")["trending"]

        assert [r["title"] for r in trending] == [f"M{i}" for i in range(1, 22)]


@pytest.mark.usefixtures("token")
class TestCardFromTmdb:
    @pytest.fixture
    def card(self, conn, config, fake_http, fake_response, monkeypatch):
        def read(payload, kind="movie", ratings=None):
            monkeypatch.setattr(detail, "fetch_ratings", lambda *_a, **_k: ratings or {})
            fake_http.default(fake_response(json_data=payload))
            return browse.title_detail(conn, config, kind, payload["id"], user="amy")

        return read

    def test_a_movie_card(self, card):
        data = card(_tmdb_movie_payload(), ratings={"imdb": "8.0", "rt": "83%", "metascore": "74"})

        assert (data["media_type"], data["title"], data["year"]) == ("movie", "Dune", 2021)
        assert (data["runtime"], data["director"]) == (155, "Denis Villeneuve")
        assert data["trailer_key"] == "abc123"
        assert (data["rating_imdb"], data["rating_rt"], data["rating_metascore"]) == (
            "8.0",
            "83%",
            "74",
        )
        assert "seasons" not in data
        assert data["cast"][0]["profile_url"] == "/api/watch/img/tmdb/w185/t.jpg"  # type: ignore[index]
        assert data["poster_url"] == "/api/watch/img/tmdb/w342/p.jpg"
        assert data["backdrop_url"] == "/api/watch/img/tmdb/w780/b.jpg"

    @pytest.mark.parametrize("date", ["²⁰¹⁹-01-01", 2019, ["2019"], "20-1-1"])
    @pytest.mark.parametrize("kind", ["movie", "tv"])
    def test_an_odd_date_is_no_year(self, card, kind, date):
        payload = _tmdb_tv_payload() if kind == "tv" else _tmdb_movie_payload()
        payload |= {"release_date": date, "first_air_date": date, "vote_average": float("nan")}
        for season in payload.get("seasons", []):
            season["air_date"] = date

        data = card(payload, kind)

        assert (data["year"], data["rating_tmdb"]) == (None, None)
        assert [s["year"] for s in data.get("seasons", [])] == (
            [None, None] if kind == "tv" else []
        )

    def test_a_picture_path_that_is_not_a_tmdb_file_is_no_picture(self, card):
        payload = _tmdb_movie_payload() | {
            "poster_path": "https://evil.example/p.jpg",
            "backdrop_path": "/../x",
        }
        payload["credits"]["cast"][0]["profile_path"] = "//evil.example/t.jpg"

        data = card(payload)

        assert (data["poster_url"], data["backdrop_url"]) == (None, None)
        assert data["cast"][0]["profile_url"] is None  # type: ignore[index]

    def test_a_series_leaves_out_season_zero(self, card):
        data = card(_tmdb_tv_payload(), "tv")

        assert data["runtime"] == 42
        assert [s["season_number"] for s in data["seasons"]] == [1, 2]  # type: ignore[attr-defined]
        assert data["show_tracked"] is False

    def test_a_series_marks_the_seasons_the_engine_has_files_of(self, card, monkeypatch):
        show = TitleKey("tv", 12345)
        engine = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
        engine.know_show(show.tmdb_id, "Salt Road", tvdb_id=9, seasons={1: [None], 2: [None]})
        engine.add_title(show, frozenset({1}))
        release = Release(
            key=show,
            guid="s1",
            indexer_id=1,
            indexer="Indexer A",
            name="Salt.Road.S01E01.1080p.WEB-DL-s1",
            quality="WEBDL-1080p",
            size_bytes=1_000,
            age_days=2,
            episodes=(EpisodeRef(1, 1),),
        )
        engine.offer(release)
        engine.finish(engine.grab(release))
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        monkeypatch.setattr(current, "_published", [engine])
        monkeypatch.setattr(detail, "fetch_ratings", lambda *_a, **_k: {})

        data = card(_tmdb_tv_payload(), "tv")

        assert data["show_tracked"] is True
        assert [s["in_library"] for s in data["seasons"]] == [True, False]  # type: ignore[attr-defined]

    def test_a_director_without_a_name_is_none(self, card):
        payload = _tmdb_movie_payload()
        payload["credits"]["crew"] = [{"job": "Director"}]

        assert card(payload)["director"] is None


@pytest.mark.usefixtures("token")
class TestHungTmdb:
    """A TMDB that gives no answer holds few worker threads, each once and briefly."""

    @pytest.mark.parametrize(
        "ask",
        [
            lambda conn, config: browse.search(conn, config, "dune", user="amy"),
            lambda conn, config: browse.title_detail(conn, config, "movie", 5, user="amy"),
        ],
    )
    def test_one_more_than_may_wait_is_told_to_try_again(self, conn, config, monkeypatch, ask):
        monkeypatch.setattr(gate, "_free", 0)

        with pytest.raises(browse.BrowseError) as err:
            ask(conn, config)
        assert err.value.code == "too_many_requests"

    def test_a_title_tmdb_is_too_busy_for_says_so(self, conn, config, monkeypatch):
        monkeypatch.setattr(gate, "_free", 0)

        with pytest.raises(browse.BrowseError) as err:
            browse.title_detail(conn, config, "movie", 1, user="amy")
        assert err.value.message == "TMDB is busy. Try again in a minute."

    @pytest.mark.usefixtures("cache")
    @pytest.mark.parametrize(
        "ask",
        [
            lambda conn, config: browse.search(conn, config, "dune", user="amy"),
            lambda conn, config: browse.title_detail(conn, config, "movie", 5, user="amy"),
            lambda conn, config: browse.discover(conn, config, user="amy"),
        ],
    )
    def test_the_wait_is_short_and_not_repeated(
        self, conn, config, monkeypatch, fake_http, fake_response, ask
    ):
        monkeypatch.setattr("time.sleep", lambda s: pytest.fail("waited to try again"))
        fake_http.default(fake_response(status=503))

        with contextlib.suppress(browse.BrowseError):
            ask(conn, config)

        assert {sum(sent["timeout"]) for _, _, sent in fake_http.calls} == {6.0}
        assert len(fake_http.calls) == len({str((url, sent)) for _, url, sent in fake_http.calls})

    @pytest.mark.usefixtures("cache")
    def test_while_enough_wait_the_shelves_come_from_the_cache_alone(
        self, conn, config, monkeypatch, fake_http, fake_response
    ):
        film = {"id": 1, "media_type": "movie", "title": "Dune"}
        fake_http.default(fake_response(json_data={"results": [film]}))
        browse.discover(conn, config, user="amy")
        fake_http.calls.clear()
        monkeypatch.setattr(gate, "_free", 0)

        body = browse.discover(conn, config, user="amy")

        assert (bool(body["trending"]), fake_http.calls) == (True, [])
        shutil.rmtree(disk_cache._root / "meta")
        assert browse.discover(conn, config, user="amy")["trending"] == []
        assert fake_http.calls == []


@pytest.mark.parametrize(
    "ask",
    [
        lambda conn, config: browse.search(conn, config, "salt", user="amy"),
        lambda conn, config: browse.discover(conn, config, user="amy"),
        lambda conn, config: browse.title_detail(conn, config, "movie", 1, user="amy"),
    ],
)
def test_a_lookup_over_its_limit_says_how_long_to_wait(conn, config, monkeypatch, ask):
    limiter = RateLimiter(max_attempts=1, window_seconds=60, key="actor")
    limiter.check("amy")
    monkeypatch.setattr(_enrichment, "_QUERY_LIMITER", limiter)

    with pytest.raises(browse.BrowseError) as err:
        ask(conn, config)
    assert err.value.message == "That’s a lot at once. Wait a minute, then try again."


class TestWatchLibrary:
    @pytest.fixture(autouse=True)
    def _library(self, conn):
        insert_settings(conn, plex_libraries='["1"]')
        insert_media_item(conn, id="m1", title="Alpha", media_type="movie", plex_library_id=1)
        insert_media_item(conn, id="m2", title="Bravo", media_type="movie", plex_library_id=1)
        insert_media_item(
            conn,
            id="e1",
            title="Pilot",
            media_type="tv",
            show_title="Charlie",
            show_rating_key="s1",
            season_number=1,
            plex_library_id=1,
        )
        insert_media_item(conn, id="x1", title="Elsewhere", media_type="movie", plex_library_id=9)
        conn.commit()

    def test_lists_only_scanned_titles_with_library_keys(self, conn, config):
        out = browse.watch_library(conn, config, user="amy")

        assert out["total"] == 3
        keys = {(r["kind"], r["library_item"], r["title"]) for r in out["items"]}  # type: ignore[attr-defined]
        assert keys == {
            ("movie", "m1", "Alpha"),
            ("movie", "m2", "Bravo"),
            ("show", "s1", "Charlie"),
        }

    def test_query_and_kind_narrow(self, conn, config):
        by_name = browse.watch_library(conn, config, user="amy", q="alph")
        shows = browse.watch_library(conn, config, user="amy", kind="show")

        assert [r["title"] for r in by_name["items"]] == ["Alpha"]  # type: ignore[attr-defined]
        assert [r["title"] for r in shows["items"]] == ["Charlie"]  # type: ignore[attr-defined]

    def test_pages_past_the_end_are_empty(self, conn, config):
        out = browse.watch_library(conn, config, user="amy", page=2)

        assert (out["items"], out["total"]) == ([], 3)

    def test_rows_hold_no_secrets(self, conn, config):
        out = browse.watch_library(conn, config, user="amy")

        text = repr(out).lower()
        assert "token" not in text and "http" not in text

    def test_a_bad_kind_is_refused(self, conn, config):
        with pytest.raises(browse.BrowseError) as err:
            browse.watch_library(conn, config, user="amy", kind="song")
        assert err.value.code == "bad_kind"
