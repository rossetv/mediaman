"""Watch catalog: library dedupe of TMDB titles, the held Radarr/Sonarr state, TMDB
fetches through the cache, and the card and image shapes."""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from mediaman.domain.library import catalog as catalog
from mediaman.domain.library.catalog import _arr, _discover, _library
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage import disk_cache
from tests.helpers.factories import insert_media_item


class DictCache:
    """The disk cache's get_or_fetch over a dict: a failed fetch is not stored."""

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


@pytest.fixture(autouse=True)
def _fresh_memo(monkeypatch):
    catalog.invalidate()
    monkeypatch.setattr(_library, "_tvdb", {})
    monkeypatch.setattr(_library, "_held", {})
    monkeypatch.setattr(_library, "sync", True)
    yield
    catalog.invalidate()


@pytest.fixture
def cache(monkeypatch):
    fake = DictCache()
    monkeypatch.setattr(_discover, "_cache", lambda: fake)
    return fake


def _radarr(movies=(), queue=()):
    return SimpleNamespace(get_movies=lambda: list(movies), get_queue=lambda: list(queue))


def _sonarr(series=(), queue=()):
    return SimpleNamespace(get_series=lambda: list(series), get_queue=lambda: list(queue))


def _view(movies=None, series=None) -> catalog.ArrView:
    return catalog.ArrView(
        {
            "radarr_movies": movies or {},
            "radarr_queue_tmdb_ids": set(),
            "sonarr_series": series or {},
            "sonarr_queue_tmdb_ids": set(),
        }
    )


class TestArrMemo:
    def _count_builds(self, monkeypatch, radarr):
        builds = []

        def build(conn, secret_key):
            builds.append(1)
            return radarr()

        monkeypatch.setattr(_arr.arr_build, "build_radarr_from_db", build)
        monkeypatch.setattr(_arr.arr_build, "build_sonarr_from_db", lambda *_: None)
        return builds

    def test_state_is_held_for_thirty_seconds_then_asked_again(self, monkeypatch):
        builds = self._count_builds(monkeypatch, _radarr)
        clock = [1000.0]

        catalog.arr_view(None, "k", clock=lambda: clock[0])
        clock[0] += 29
        catalog.arr_view(None, "k", clock=lambda: clock[0])
        assert len(builds) == 1

        clock[0] += 2
        catalog.arr_view(None, "k", clock=lambda: clock[0])
        assert len(builds) == 2

    def test_invalidate_makes_the_next_answer_ask_again(self, monkeypatch):
        movies: list[dict] = []
        self._count_builds(monkeypatch, lambda: _radarr(movies))
        assert catalog.arr_view(None, "k").state("movie", 7) == (None, None)

        movies.append({"tmdbId": 7, "hasFile": False, "monitored": True})
        assert catalog.arr_view(None, "k").state("movie", 7) == (None, None)
        catalog.invalidate()

        assert catalog.arr_view(None, "k").state("movie", 7) == ("queued", 0)

    def test_the_view_last_built_is_still_held_after_invalidate_until_one_replaces_it(
        self, monkeypatch
    ):
        movies = [{"tmdbId": 7, "hasFile": False, "monitored": True}]
        self._count_builds(monkeypatch, lambda: _radarr(movies))
        catalog.arr_view(None, "k")

        catalog.invalidate()
        assert catalog.held_arr_view().state("movie", 7) == ("queued", 0)

        movies.clear()
        catalog.arr_view(None, "k")
        assert catalog.held_arr_view().state("movie", 7) == (None, None)

    def test_a_build_overtaken_by_invalidate_is_not_held(self, monkeypatch):
        def radarr():
            if len(builds) == 1:
                catalog.invalidate()  # a download lands while Radarr is being read
            return _radarr()

        builds = self._count_builds(monkeypatch, radarr)

        catalog.arr_view(None, "k")
        catalog.arr_view(None, "k")

        assert len(builds) == 2

    def _blocking_build(self, monkeypatch):
        started = threading.Event()
        release = threading.Event()

        def radarr():
            if len(builds) == 1:
                started.set()
                release.wait(5)
            return _radarr()

        builds = self._count_builds(monkeypatch, radarr)
        first = threading.Thread(target=lambda: catalog.arr_view(None, "k"), daemon=True)
        first.start()
        started.wait(5)
        return builds, first, release

    def test_callers_during_a_build_wait_for_it_instead_of_building_again(self, monkeypatch):
        builds, first, release = self._blocking_build(monkeypatch)
        waiters = [
            threading.Thread(target=lambda: catalog.arr_view(None, "k"), daemon=True)
            for _ in range(3)
        ]
        for waiter in waiters:
            waiter.start()

        release.set()
        for thread in (first, *waiters):
            thread.join(5)

        assert len(builds) == 1

    def test_a_caller_after_invalidate_does_not_wait_for_the_older_build(self, monkeypatch):
        builds, first, release = self._blocking_build(monkeypatch)
        catalog.invalidate()

        catalog.arr_view(None, "k")  # would hang on the blocked build if it waited

        assert len(builds) == 2
        release.set()
        first.join(5)

    def test_an_unreachable_radarr_leaves_sonarr_state_standing(self, monkeypatch):
        def down(*_):
            raise SafeHTTPError(status_code=503, body_snippet="", url="http://radarr.invalid")

        series = {"tmdbId": 9, "tvdbId": 90, "seasons": []}
        monkeypatch.setattr(
            _arr.arr_build,
            "build_radarr_from_db",
            lambda *_: SimpleNamespace(get_movies=down, get_queue=down),
        )
        monkeypatch.setattr(_arr.arr_build, "build_sonarr_from_db", lambda *_: _sonarr([series]))

        view = catalog.arr_view(None, "k")

        assert view.state("movie", 7) == (None, None)
        assert view.state("tv", 9) == ("queued", 0)

    def test_queue_progress_is_given_only_while_queued_or_downloading(self):
        view = catalog.ArrView(
            {
                "radarr_movies": {
                    1: {"tmdbId": 1, "hasFile": False, "monitored": True},
                    2: {"tmdbId": 2, "hasFile": True},
                },
                "radarr_queue_tmdb_ids": {1, 2},
                "radarr_queue_progress": {1: 42, 2: 100},
                "sonarr_series": {},
                "sonarr_queue_tmdb_ids": set(),
            }
        )

        assert view.state("movie", 1) == ("downloading", 42)
        assert view.state("movie", 2) == ("in_library", None)


class TestLibraryRefOfAnotherTitle:
    index = catalog.LibraryIndex.build(
        [("100", "The Glasshouse", 11)],
        [("500", "Glass Coast", None)],
        ids={"show-500": (5500, 2019)},
    )

    def test_a_show_of_another_tmdb_id_is_not_the_held_one_by_its_title(self):
        stats = {"episodeFileCount": 3, "episodeCount": 3, "totalEpisodeCount": 3}
        season = {"seasonNumber": 1, "monitored": True, "statistics": stats}
        held = _view(series={6600: {"tmdbId": 6600, "statistics": stats, "seasons": [season]}})

        assert self.index.library_ref("tv", 6600, "Glass Coast", held) is None

    def test_a_show_of_the_same_title_and_year_but_another_id_is_not_the_held_one(self):
        assert self.index.library_ref("tv", 6600, "Glass Coast", _view(), year=2019) is None

    def test_the_same_tmdb_id_still_matches(self):
        assert self.index.library_ref("tv", 5500, "Glass Coast", _view(), year=2019) == "show-500"


class TestLibraryRef:
    index = catalog.LibraryIndex.build(
        [("100", "The Glasshouse", 11)], [("500", "Glass Coast", 5500)]
    )

    def test_a_movie_matches_on_its_tmdb_id(self):
        assert self.index.library_ref("movie", 11, "Another Name", _view()) == "movie-100"

    def test_a_show_matches_through_sonarrs_tvdb_id(self):
        arr = _view(series={77: {"tmdbId": 77, "tvdbId": 5500, "seasons": []}})

        assert self.index.library_ref("tv", 77, "Renamed", arr) == "show-500"

    def test_a_title_alone_matches_only_when_arr_has_it_downloaded(self):
        held = _view(movies={12: {"tmdbId": 12, "hasFile": True}})

        assert self.index.library_ref("movie", 12, "the glasshouse!", held) == "movie-100"
        # A remake TMDB knows under the same title, which Radarr does not hold.
        assert self.index.library_ref("movie", 13, "The Glasshouse", _view()) is None

    def test_a_remake_downloaded_in_arr_is_not_the_older_title_it_shares_a_name_with(self):
        index = catalog.LibraryIndex.build(
            [("1", "The Thing", None)], [], ids={"movie-1": (None, 1982)}
        )
        held = _view(movies={13: {"tmdbId": 13, "hasFile": True}})

        assert index.library_ref("movie", 13, "The Thing", held, year=2011) is None
        assert index.library_ref("movie", 13, "The Thing", held, year=1984) is None
        # With no year on TMDB's side, the title and Arr still match.
        assert index.library_ref("movie", 13, "The Thing", held) == "movie-1"

    @pytest.mark.parametrize("year", [1981, 1983])
    def test_a_title_downloaded_in_arr_matches_when_its_years_are_one_apart(self, year):
        index = catalog.LibraryIndex.build(
            [("1", "The Thing", None)], [], ids={"movie-1": (None, 1982)}
        )
        held = _view(movies={13: {"tmdbId": 13, "hasFile": True}})

        assert index.library_ref("movie", 13, "The Thing", held, year=year) == "movie-1"


class TestLibraryRefWithoutSonarr:
    def test_a_show_matches_on_the_tmdb_id_its_library_rows_carry(self):
        index = catalog.LibraryIndex.build(
            [], [("500", "Glass Coast", None)], ids={"show-500": (77, None)}
        )

        assert index.library_ref("tv", 77, "Renamed", _view()) == "show-500"

    def test_a_show_matches_through_the_tmdb_id_tmdb_maps_its_tvdb_id_to(self):
        index = catalog.LibraryIndex.build(
            [], [("500", "Glass Coast", 5500)], tmdb_for_tvdb={5500: 77}
        )

        assert index.library_ref("tv", 77, "Renamed", _view()) == "show-500"

    def test_a_show_matches_on_the_tvdb_id_tmdb_gives_it(self):
        index = catalog.LibraryIndex.build([], [("500", "Glass Coast", 5500)])

        assert index.library_ref("tv", 77, "Renamed", _view(), tvdb_id=5500) == "show-500"

    @pytest.mark.parametrize(
        ("title", "ids"),
        [("Glass Coast", {"show-500": (None, 2020)}), ("Glass Coast (2020)", {})],
    )
    def test_a_show_matches_on_title_and_year_but_not_one_of_another_year(self, title, ids):
        index = catalog.LibraryIndex.build([], [("500", title, None)], ids=ids)

        assert index.library_ref("tv", 77, "Glass Coast", _view(), year=2020) == "show-500"
        assert index.library_ref("tv", 78, "Glass Coast", _view(), year=1990) is None
        assert index.library_ref("tv", 79, "Glass Coast", _view()) is None

    def test_a_movie_matches_on_title_and_year_but_not_one_of_another_year(self):
        index = catalog.LibraryIndex.build(
            [("100", "The Glasshouse", None)], [], ids={"movie-100": (None, 2019)}
        )

        assert index.library_ref("movie", 11, "The Glasshouse", _view(), year=2019) == "movie-100"
        assert index.library_ref("movie", 12, "The Glasshouse", _view(), year=1971) is None


class TestDetails:
    RAW = {
        "title": "Glasshouse",
        "release_date": "2019-03-01",
        "credits": {
            "cast": [{"name": "Actor"}],
            "crew": [{"job": "Director", "name": "A. Director"}]
            + [{"job": "Grip", "name": f"Crew {n}"} for n in range(200)],
        },
        "release_dates": {"results": [{"iso_3166_1": f"C{n}"} for n in range(100)]},
    }

    def test_only_the_fields_the_title_view_uses_are_cached(self, cache):
        client = SimpleNamespace(token="t", details_or_raise=lambda media_type, tmdb_id: self.RAW)

        answered = catalog.details(client, "movie", 5)

        (stored,) = cache.store.values()
        assert stored == answered == catalog.tmdb_fields(self.RAW, "movie")
        assert answered["director"] == "A. Director"

    def test_a_whole_payload_cached_before_is_not_read_as_the_fields(self, cache):
        cache.store["tmdb:details:movie:5"] = self.RAW
        client = SimpleNamespace(token="t", details_or_raise=lambda media_type, tmdb_id: self.RAW)

        assert catalog.details(client, "movie", 5) == catalog.tmdb_fields(self.RAW, "movie")

    def test_one_tmdb_marks_adult_is_never_answered_not_even_once_cached(self, cache):
        client = SimpleNamespace(token="t", details_or_raise=lambda *_: {**self.RAW, "adult": True})

        for _ in range(2):
            with pytest.raises(catalog.TitleNotFound):
                catalog.details(client, "movie", 5)

    @pytest.mark.parametrize("gone", [False, True], ids=["adult", "removed"])
    def test_one_cached_before_tmdb_marked_or_removed_it_is_not_served_once_refreshed(
        self, tmp_path, monkeypatch, gone
    ):
        disk_cache.init(tmp_path)
        monkeypatch.setattr(disk_cache, "sync", True)
        raw = dict(self.RAW)

        def answer(*_):
            if gone and raw.get("adult"):
                raise SafeHTTPError(status_code=404, body_snippet="", url="https://tmdb.invalid")
            return raw

        client = SimpleNamespace(token="t", details_or_raise=answer)
        assert catalog.details(client, "movie", 5)["title"] == "Glasshouse"
        raw["adult"] = True

        later = disk_cache.time.time() + 8 * 86400
        monkeypatch.setattr(disk_cache.time, "time", lambda: later)
        catalog.details(client, "movie", 5)  # old: served, and refreshed behind it

        with pytest.raises(catalog.TitleNotFound):
            catalog.details(client, "movie", 5)

    def test_a_title_tmdb_does_not_have_is_asked_for_again_after_a_day(self, tmp_path, monkeypatch):
        disk_cache.init(tmp_path)
        monkeypatch.setattr(disk_cache, "sync", True)
        asked, has_it = [], [False]

        def answer(*_):
            asked.append(1)
            if not has_it[0]:
                raise SafeHTTPError(status_code=404, body_snippet="", url="https://tmdb.invalid")
            return dict(self.RAW)

        client = SimpleNamespace(token="t", details_or_raise=answer)
        with pytest.raises(catalog.TitleNotFound):
            catalog.details(client, "movie", 5)

        now = disk_cache.time.time()
        has_it[0] = True
        monkeypatch.setattr(disk_cache.time, "time", lambda: now + 3600)
        with pytest.raises(catalog.TitleNotFound):
            catalog.details(client, "movie", 5)
        assert len(asked) == 1

        monkeypatch.setattr(disk_cache.time, "time", lambda: now + 86400 + 60)
        assert catalog.details(client, "movie", 5)["title"] == "Glasshouse"

    def test_waiting_too_long_on_another_call_is_a_failure(self, monkeypatch):
        def wait(*_args, **_kwargs):
            raise TimeoutError

        monkeypatch.setattr(_discover, "_cache", lambda: SimpleNamespace(get_or_fetch=wait))

        with pytest.raises(catalog.TmdbUnavailable):
            catalog.details(SimpleNamespace(token="t"), "movie", 5, brief=True)

    @pytest.mark.parametrize(
        ("status", "raised"),
        [
            (404, catalog.TitleNotFound),
            (429, catalog.TmdbBusy),
            (500, catalog.TmdbDown),
        ],
    )
    def test_no_such_title_and_a_failure_are_told_apart(self, cache, status, raised):
        def fail(*_):
            raise SafeHTTPError(status_code=status, body_snippet="", url="https://tmdb.invalid")

        with pytest.raises(catalog.TmdbUnavailable) as caught:
            catalog.details(SimpleNamespace(token="t", details_or_raise=fail), "movie", 5)

        assert caught.type is raised
        # That there is none is an answer, and kept as one.
        assert bool(cache.store) == (status == 404)

    def test_a_fault_in_reading_an_answer_is_a_failure_and_not_cached(self, cache, monkeypatch):
        def fault(*_):
            raise TypeError("unhashable")

        monkeypatch.setattr(_discover, "tmdb_fields", fault)
        client = SimpleNamespace(token="t", details_or_raise=lambda *_: self.RAW)

        with pytest.raises(catalog.TmdbUnavailable):
            catalog.details(client, "movie", 5)
        assert cache.store == {}


class TestDiscoverShelves:
    def _client(self, trending, movies, tv):
        return SimpleNamespace(
            token="t",
            trending=lambda page: trending(),
            popular_movies=lambda page: movies(),
            popular_tv=lambda page: tv(),
        )

    def test_a_failed_row_is_left_out_and_not_cached(self, cache):
        calls = []

        def trending():
            calls.append(1)
            return []  # the client's answer to a failure

        client = self._client(trending, lambda: [{"id": 1}], lambda: [{"id": 2}])

        rows = catalog.discover_shelves(client)
        catalog.discover_shelves(client)

        assert [r[0] for r in rows] == ["popular_movies", "popular_tv"]
        assert rows[0][2] == [{"id": 1, "media_type": "movie"}]
        assert len(calls) == 2

    def test_an_adult_title_already_cached_is_left_out(self, cache):
        cache.store["tmdb:discover:trending:1"] = [{"id": 1, "adult": True}, {"id": 2}]
        client = self._client(list, list, list)

        assert catalog.discover_shelves(client)[0][2] == [{"id": 2}]

    def test_an_adult_title_of_a_later_page_is_left_out_and_does_not_end_the_row(self, cache):
        payload = {"results": [{"id": 1, "adult": True}], "total_pages": 9}
        client = SimpleNamespace(token="t", _get=lambda path, params: payload)

        assert catalog.discover_page(client, "trending", 2) == ([], 3)

    def test_no_row_answered_is_tmdb_unavailable(self, cache):
        client = self._client(list, list, list)

        with pytest.raises(catalog.TmdbUnavailable):
            catalog.discover_shelves(client)


class TestSimilar:
    def test_only_what_a_card_shows_is_cached_and_a_list_of_whole_items_is_not_read(self, cache):
        big = {"id": 7, "title": "T", "overview": "x" * 500, "genre_ids": [1], "popularity": 3.0}

        def get(path, params):
            return {"results": [big]}

        found = catalog.similar(SimpleNamespace(token="t", _get=get), "movie", 7)

        assert found == [{"media_type": "movie", "id": 7, "title": "T"}]
        assert "overview" not in str(cache.store)

    def test_an_adult_title_is_kept_out_of_what_is_shown(self, cache):
        items = [{"id": 1, "adult": True, "title": "A"}, {"id": 2, "title": "B"}]

        def get(path, params):
            return {"results": items}

        found = catalog.similar(SimpleNamespace(token="t", _get=get), "tv", 7)

        assert [r["id"] for r in found] == [2]


class TestPostersOfAList:
    """A list item TMDB sends without a poster gets the one its details have, on first view."""

    @pytest.fixture(autouse=True)
    def _own_limit(self, monkeypatch):
        monkeypatch.setattr(_discover, "_POSTER_LIMITER", RateLimiter(100, 60, key="actor"))

    @staticmethod
    def _client(items, details):
        return SimpleNamespace(
            token="t",
            _get=lambda path, params: {"results": items},
            details_or_raise=details,
        )

    def test_a_recommendation_without_a_poster_shows_the_one_its_details_have(self, cache):
        asked = []

        def details(media_type, tmdb_id):
            asked.append(tmdb_id)
            return {"id": tmdb_id, "title": "T", "poster_path": "/found.jpg"}

        client = self._client([{"id": 8, "title": "T", "poster_path": None}], details)
        for _ in range(2):
            [item] = catalog.similar(client, "movie", 7)
            card = catalog.tmdb_card(item, catalog.LibraryIndex(), _view())
            assert card["poster_url"] == "/api/watch/img/tmdb/w342/found.jpg"
        assert asked == [8]

    def test_a_discover_row_item_without_a_poster_shows_the_one_its_details_have(self, cache):
        client = SimpleNamespace(
            token="t",
            trending=lambda page: [{"id": 8, "media_type": "movie", "title": "T"}],
            popular_movies=lambda page: [{"id": 9, "title": "M", "poster_path": "/m.jpg"}],
            popular_tv=lambda page: [{"id": 10, "name": "S", "poster_path": "/s.jpg"}],
            details_or_raise=lambda media_type, tmdb_id: {
                "id": tmdb_id,
                "title": "T",
                "poster_path": "/row.jpg",
            },
        )

        [(_, _, [item]), *_] = catalog.discover_shelves(client)

        card = catalog.tmdb_card(item, catalog.LibraryIndex(), _view())
        assert card["poster_url"] == "/api/watch/img/tmdb/w342/row.jpg"

    def test_slow_tmdb_costs_a_discover_page_one_wait_and_not_one_a_row(self, cache, monkeypatch):
        monkeypatch.setattr(_discover, "_POSTER_WAIT_S", 0.3)
        release = threading.Event()

        def slow(media_type, tmdb_id):
            release.wait(5)
            return {"id": tmdb_id, "title": "T", "poster_path": "/p.jpg"}

        client = SimpleNamespace(
            token="t",
            trending=lambda page: [{"id": 1, "media_type": "movie", "title": "A"}],
            popular_movies=lambda page: [{"id": 2, "title": "B"}],
            popular_tv=lambda page: [{"id": 3, "name": "C"}],
            details_or_raise=slow,
        )
        began = time.monotonic()
        try:
            rows = catalog.discover_shelves(client)
            waited = time.monotonic() - began
        finally:
            release.set()

        assert len(rows) == 3
        assert waited < 0.6

    def test_titles_tmdb_dropped_or_marked_adult_take_no_lookup_slot(self, cache):
        # Four held as gone or adult, which no lookup will change: the fifth still gets its turn.
        for n in range(1, 5):
            entry = {"gone": True, "at": time.time()} if n % 2 else {"adult": True}
            cache.store[f"tmdb:details:v5:movie:{n}"] = entry
        items = [{"id": n, "media_type": "movie", "title": "T"} for n in range(1, 6)]
        client = self._client(
            items,
            lambda media_type, tmdb_id: {"id": tmdb_id, "title": "T", "poster_path": "/five.jpg"},
        )

        found = catalog.search(client, "t")

        last = catalog.tmdb_card(found[4], catalog.LibraryIndex(), _view())
        assert last["poster_url"] == "/api/watch/img/tmdb/w342/five.jpg"

    def test_a_search_hit_without_a_poster_shows_the_one_its_details_have(self, cache):
        hit = {"id": 8, "media_type": "tv", "name": "S"}
        client = self._client(
            [hit], lambda media_type, tmdb_id: {"id": 8, "name": "S", "poster_path": "/s.jpg"}
        )

        [item] = catalog.search(client, "s")

        card = catalog.tmdb_card(item, catalog.LibraryIndex(), _view())
        assert card["poster_url"] == "/api/watch/img/tmdb/w342/s.jpg"

    def test_only_a_few_posterless_titles_are_looked_up_and_those_together(self, cache):
        items = [{"id": n, "title": "T"} for n in range(1, 10)]
        # Each lookup waits for the others: one at a time, none would find its poster.
        together = threading.Barrier(_discover._POSTER_LOOKUPS, timeout=1)
        asked = []

        def details(media_type, tmdb_id):
            asked.append(tmdb_id)
            together.wait()
            return {"id": tmdb_id, "title": "T", "poster_path": f"/{tmdb_id}.jpg"}

        found = catalog.similar(self._client(items, details), "movie", 7)

        posters = [catalog.tmdb_card(i, catalog.LibraryIndex(), _view()) for i in found]
        assert sorted(asked) == [1, 2, 3, 4]
        assert [c["poster_url"] is not None for c in posters] == [True] * 4 + [False] * 5

    def test_a_slow_lookup_does_not_hold_the_list_up(self, cache, monkeypatch):
        monkeypatch.setattr(_discover, "_POSTER_WAIT_S", 0.05)
        answer = threading.Event()

        def details(media_type, tmdb_id):
            answer.wait(5)
            return {"id": tmdb_id, "title": "T", "poster_path": "/late.jpg"}

        try:
            [item] = catalog.similar(self._client([{"id": 8, "title": "T"}], details), "movie", 7)
            card = catalog.tmdb_card(item, catalog.LibraryIndex(), _view())
            assert card["poster_url"] is None
        finally:
            answer.set()

    def test_poster_lookups_neither_ask_nor_spend_the_callers_allowance(self, cache):
        asked = []
        spent = []

        def details(media_type, tmdb_id):
            asked.append(tmdb_id)
            return {"id": tmdb_id, "title": "T", "poster_path": "/p.jpg"}

        def allow():
            spent.append(1)
            return False

        client = self._client([{"id": 8, "title": "T"}], details)
        cache.store["tmdb:similar:v2:movie:7"] = [{"media_type": "movie", "id": 8, "title": "T"}]
        found = catalog.similar(client, "movie", 7, allow_fetch=allow)

        assert [i["id"] for i in found] == [8]
        assert asked == [8]
        assert spent == []

    def test_lookups_past_their_own_limit_are_left_without_a_poster(self, cache, monkeypatch):
        monkeypatch.setattr(_discover, "_POSTER_LIMITER", RateLimiter(1, 60, key="actor"))
        items = [{"id": n, "title": "T"} for n in (1, 2)]
        asked = []

        def details(media_type, tmdb_id):
            asked.append(tmdb_id)
            return {"id": tmdb_id, "title": "T", "poster_path": "/p.jpg"}

        catalog.similar(self._client(items, details), "movie", 7)

        assert len(asked) == 1

    def test_a_full_queue_skips_the_lookups_and_gives_its_places_back(self, cache, monkeypatch):
        monkeypatch.setattr(_discover, "_POSTER_QUEUE", threading.BoundedSemaphore(1))
        gate = threading.Event()
        asked = []

        def details(media_type, tmdb_id):
            asked.append(tmdb_id)
            gate.wait(5)
            return {"id": tmdb_id, "title": "T", "poster_path": "/p.jpg"}

        monkeypatch.setattr(_discover, "_POSTER_WAIT_S", 0.05)
        items = [{"id": n, "title": "T"} for n in (1, 2, 3)]
        try:
            catalog.similar(self._client(items, details), "movie", 7)
            assert asked == [1]
        finally:
            gate.set()
        assert _discover._POSTER_QUEUE.acquire(timeout=2)


class TestSearch:
    def test_a_tmdb_failure_is_not_taken_for_no_results(self, cache):
        def fail(path, params):
            raise SafeHTTPError(status_code=500, body_snippet="", url="https://tmdb.invalid")

        with pytest.raises(catalog.TmdbUnavailable):
            catalog.search(SimpleNamespace(token="t", _get=fail), "glass")
        assert cache.store == {}

    def test_a_person_keeps_what_the_people_list_reads_and_no_more(self, cache):
        person = {
            "id": 9,
            "media_type": "person",
            "name": "Ann",
            "known_for_department": "Acting",
            "profile_path": "/p.jpg",
            "popularity": 5,
            "known_for": [{"title": "T", "overview": "x" * 300, "adult": False}],
        }

        def get(path, params):
            return {"results": [person]}

        [found] = catalog.search(SimpleNamespace(token="t", _get=get), "ann")

        assert found["known_for"] == [{"title": "T", "adult": False}]
        assert "popularity" not in found
        assert catalog.people([found])[0]["known_for"] == ["T"]

    def test_a_title_keeps_its_vote_count_for_the_caller_to_judge_it_by(self, cache):
        hit = {"id": 1, "media_type": "movie", "vote_count": 3, "overview": "x"}

        [found] = catalog.search(
            SimpleNamespace(token="t", _get=lambda p, q: {"results": [hit]}), "a"
        )

        assert found == {"id": 1, "media_type": "movie", "vote_count": 3}

    def test_the_same_query_in_another_case_is_served_from_the_cache(self, cache):
        calls = []

        def get(path, params):
            calls.append(params["query"])
            return {"results": [{"id": 1, "media_type": "movie"}]}

        client = SimpleNamespace(token="t", _get=get)
        catalog.search(client, "Glass")
        assert catalog.search(client, "GLASS") == [{"id": 1, "media_type": "movie"}]
        assert calls == ["Glass"]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(_library, "_clock", fake)
    return fake


class Finder:
    """TMDB's /find by TVDB id: *answers* in turn, an exception raised."""

    token = "t"

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.asked: list[int] = []

    def find_by_tvdb(self, tvdb_id):
        self.asked.append(tvdb_id)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _down():
    return SafeHTTPError(status_code=503, body_snippet="", url="https://tmdb.invalid")


class TestTvdbLookup:
    def test_no_match_is_held_and_asked_again_only_after_its_expiry(self, clock):
        finder = Finder(None)

        assert catalog.tmdb_id_for_tvdb(finder, 5500) is None
        clock.now += _library.NO_MATCH_TTL_S - 1
        assert catalog.tmdb_id_for_tvdb(finder, 5500) is None
        assert finder.asked == [5500]

        clock.now += 2
        catalog.tmdb_id_for_tvdb(finder, 5500)
        assert finder.asked == [5500, 5500]

    def test_a_failure_is_not_held_as_no_match(self, clock):
        finder = Finder(_down(), 77)

        assert catalog.tmdb_id_for_tvdb(finder, 5500) is None
        clock.now += _library.RETRY_S + 1

        assert catalog.tmdb_id_for_tvdb(finder, 5500) == 77


class TestLibraryIndex:
    """The held index, built from a library of one show without a TMDB id of its own."""

    @pytest.fixture
    def library(self, conn):
        self.movies: list[SimpleNamespace] = []
        self.shows = [SimpleNamespace(key="500", title="Glass Coast", tvdb_id=5500)]
        self.reads = 0
        return conn

    def _movies(self, conn, libraries):
        self.reads += 1
        return list(self.movies)

    def _shows(self, conn, libraries):
        return list(self.shows)

    def _index(self, conn, client):
        return catalog.library_index(conn, client, ["1"], self._movies, self._shows)

    def test_it_is_built_once_within_its_window_and_afresh_after_it(self, library, clock):
        self._index(library, None)
        self.movies.append(SimpleNamespace(key="100", title="Brand New", tmdb_id=12))
        clock.now += _library.INDEX_TTL_S - 1

        assert self._index(library, None).movies_by_tmdb == {}
        assert self.reads == 1

        clock.now += 2
        assert self._index(library, None).movies_by_tmdb == {12: "movie-100"}

    def test_a_tvdb_id_tmdb_cannot_match_is_not_asked_again_within_its_expiry(self, library, clock):
        finder = Finder(None)

        for _ in range(3):
            self._index(library, finder)
            clock.now += _library.INDEX_TTL_S + 1

        assert finder.asked == [5500]

    def test_a_match_learnt_in_the_background_is_in_the_next_index(self, library, clock):
        finder = Finder(77)

        assert self._index(library, finder).shows_by_tmdb == {}
        assert self._index(library, finder).shows_by_tmdb == {77: "show-500"}
        assert finder.asked == [5500]

    def test_clearing_it_builds_the_next_one_afresh_within_its_window(self, library, clock):
        self._index(library, None)
        self.movies.append(SimpleNamespace(key="100", title="Brand New", tmdb_id=12))

        catalog.clear_library_index()

        assert self._index(library, None).movies_by_tmdb == {12: "movie-100"}

    def test_clearing_it_while_one_is_being_built_leaves_that_one_out_of_date(self, library, clock):
        def clear_during_the_read(conn, libraries):
            catalog.clear_library_index()
            return []

        catalog.library_index(library, None, ["1"], clear_during_the_read, self._shows)
        self.movies.append(SimpleNamespace(key="100", title="Brand New", tmdb_id=12))

        assert self._index(library, None).movies_by_tmdb == {12: "movie-100"}

    @pytest.mark.parametrize(
        ("answer", "expected"),
        [(88, {88: "show-500"}), (None, {}), (_down(), {77: "show-500"})],
        ids=["replaced by the new match", "replaced by no match", "kept when the ask fails"],
    )
    def test_a_match_past_its_time_is_used_until_the_new_answer_replaces_it(
        self, library, clock, answer, expected
    ):
        self._index(library, Finder(77))
        assert self._index(library, None).shows_by_tmdb == {77: "show-500"}
        clock.now += _library.MATCH_TTL_S + 1

        assert self._index(library, Finder(answer)).shows_by_tmdb == {77: "show-500"}
        assert self._index(library, None).shows_by_tmdb == expected

    def test_a_batch_of_asks_makes_the_next_caller_build_once_not_once_per_match(
        self, library, clock
    ):
        self.shows = [
            SimpleNamespace(key=str(n), title=f"Show {n}", tvdb_id=5000 + n) for n in range(3)
        ]

        class Busy(Finder):
            """A request arrives while each ask is out."""

            def find_by_tvdb(inner, tvdb_id):
                self._index(library, None)
                return super().find_by_tvdb(tvdb_id)

        self._index(library, Busy(71, 72, 73))
        assert self.reads == 1

        assert len(self._index(library, None).shows_by_tmdb) == 3
        assert self.reads == 2

    def test_a_show_with_a_tmdb_id_of_its_own_is_not_asked_about(self, library, clock):
        insert_media_item(
            library, id="501", media_type="tv_season", show_rating_key="500", title="Season 1"
        )
        library.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = '501'")
        library.commit()
        finder = Finder(78)

        assert self._index(library, finder).shows_by_tmdb == {77: "show-500"}
        assert finder.asked == []

    def test_a_down_tmdb_is_not_asked_about_every_unknown_show(self, library, clock):
        self.shows = [
            SimpleNamespace(key=str(n), title=f"Show {n}", tvdb_id=5000 + n) for n in range(5)
        ]
        finder = Finder(_down())

        self._index(library, finder)

        assert finder.asked == [5000, 5001]
        catalog.clear_library_index()
        self._index(library, finder)
        assert finder.asked == [5000, 5001]

    def test_no_background_lookup_asks_tmdb_while_it_is_paused(self, library, clock):
        from mediaman.domain.library.catalog import TmdbDown, gate

        with gate.asking("t"):
            pass
        gate.note("t", TmdbDown("x"))
        gate.note("t", TmdbDown("x"))
        finder = Finder(77)

        self._index(library, finder)

        assert finder.asked == []


class TestShapes:
    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("/abc_D-1.jpg", "/api/watch/img/tmdb/w342/abc_D-1.jpg"),
            ("https://image.tmdb.org/t/p/w500/abc.png", "/api/watch/img/tmdb/w342/abc.png"),
            ("/../../etc/passwd.jpg", None),
            ("/abc.svg", None),
            ("https://evil.invalid/t/p/w500/abc.jpg", None),
            (None, None),
        ],
    )
    def test_only_plain_tmdb_image_names_reach_the_proxy(self, path, expected):
        assert catalog.tmdb_image_url(path, "w342") == expected

    def test_a_card_held_by_the_library_links_to_its_page(self):
        card = catalog.discover_card(
            ref="tmdb-tv-77",
            kind="show",
            title="Glass Coast",
            year=2020,
            poster_url=None,
            rating=None,
            library_ref="show-500",
            download_state="in_library",
            download_pct=100,
        )

        assert card["in_library"] is True
        assert card["href"] == "/show/glass-coast-500"
        assert card["download_pct"] is None

    def test_a_card_outside_the_library_links_to_its_tmdb_path(self):
        card = catalog.discover_card(
            ref="tmdb-movie-77",
            kind="movie",
            title="Glass Coast",
            year=2020,
            poster_url=None,
            rating=None,
            library_ref=None,
            download_state=None,
            download_pct=None,
        )

        assert card["href"] == "/movie/glass-coast-2020-tmdb77"

    def test_an_item_without_a_poster_takes_the_one_the_title_s_page_holds(self, cache):
        cache.store[_discover._details_key("tv", 5)] = catalog.tmdb_fields(
            {"id": 5, "name": "Show", "poster_path": "/full.jpg"}, "tv"
        )
        item = {"id": 5, "media_type": "tv", "name": "Show", "poster_path": None}

        card = catalog.tmdb_card(item, catalog.LibraryIndex(), _view())

        assert card["poster_url"] == "/api/watch/img/tmdb/w342/full.jpg"

    def test_an_item_without_a_poster_and_no_page_held_has_none(self, cache):
        item = {"id": 5, "media_type": "tv", "name": "Show"}

        card = catalog.tmdb_card(item, catalog.LibraryIndex(), _view())

        assert card["poster_url"] is None

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("vote_average", float("nan")),
            ("vote_average", float("inf")),
            pytest.param("vote_average", 10**400, id="huge"),
            ("release_date", "²⁰¹⁹-01-01"),
            ("release_date", 2019),
            ("release_date", "20-1-1"),
            ("id", 10**30),
        ],
    )
    def test_a_card_is_made_without_a_value_no_title_has(self, field, value):
        item = {"id": 5, "media_type": "movie", "title": "T"} | {field: value}

        card = catalog.tmdb_card(item, catalog.LibraryIndex(), _view())

        assert card is None or (card["rating"], card["year"]) == (None, None)
        assert field != "id" or card is None

    @pytest.mark.parametrize(
        "odd", [float("nan"), "text", 7, ["x"], [None], {"results": "x"}, {"results": [None, 7]}]
    )
    @pytest.mark.parametrize("kind", ["movie", "tv"])
    def test_the_fields_are_made_of_wrong_shaped_parts_and_can_be_sent(self, kind, odd):
        names = [
            "release_dates",
            "content_ratings",
            "release_date",
            "last_air_date",
            "genres",
            "credits",
            "created_by",
            "videos",
            "seasons",
            "number_of_seasons",
            "external_ids",
            "tagline",
            "runtime",
            "episode_run_time",
            "last_episode_to_air",
            "vote_average",
            "poster_path",
        ]
        details = {"title": "T", **dict.fromkeys(names, odd)}
        nested = {"iso_3166_1": "US", "release_dates": odd, "rating": odd}

        for payload in (
            details,
            {
                "title": "T",
                "release_dates": {
                    "results": [nested, nested | {"release_dates": [{"certification": odd}]}]
                },
                "content_ratings": {"results": [nested]},
            },
        ):
            fields = catalog.tmdb_fields(payload, kind)
            assert fields["title"] == "T"
            json.dumps(fields, allow_nan=False)

    def test_a_show_without_an_episode_run_time_runs_as_its_latest_episode(self):
        show = {"name": "S", "episode_run_time": [], "last_episode_to_air": {"runtime": 44}}
        assert catalog.tmdb_fields(show, "tv")["runtime_min"] == 44
        assert catalog.tmdb_fields({**show, "episode_run_time": [30]}, "tv")["runtime_min"] == 30

    def test_tmdb_fields_prefer_a_trailer_and_cap_the_cast(self):
        details = {
            "title": "Glasshouse",
            "videos": {
                "results": [
                    {"site": "YouTube", "type": "Teaser", "key": "teaser00001"},
                    {"site": "Vimeo", "type": "Trailer", "key": "vimeo"},
                    {"site": "YouTube", "type": "Trailer", "key": "trailer0001"},
                ]
            },
            "credits": {"cast": [{"name": f"Actor {n}"} for n in range(20)]},
        }

        fields = catalog.tmdb_fields(details, "movie")

        assert fields["trailer_key"] == "trailer0001"
        assert len(fields["cast"]) == 12
