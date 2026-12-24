"""Tests for the Search page backend."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from mediaman.main import create_app
from mediaman.platform.db import init_db, set_connection
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.storage import disk_cache
from mediaman.web.cookies import HOST_SESSION_COOKIE

# NOTE: this file deliberately keeps its own ``app`` / ``authed_client``
# fixtures rather than adopting the shared ``app_factory`` / ``authed_client``
# in tests/unit/web/conftest.py. Search routes depend on the full
# ``create_app()`` lifespan: templates for ``/search``, security
# middleware (Origin header check), and the lifespan-built static
# mounts. The router-level shared fixture omits all of that.


@pytest.fixture
def app(db_path, secret_key):
    conn = init_db(str(db_path))
    set_connection(conn)
    # TMDB token required for any search call.
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) VALUES ('tmdb_read_token', 'test-token', 0, datetime('now'))"
    )
    conn.commit()
    application = create_app()
    application.state.config = MagicMock(secret_key=secret_key, data_dir=str(db_path.parent))
    application.state.db = conn
    yield application
    conn.close()


@pytest.fixture
def authed_client(app):
    from mediaman.domain.auth.password_hash import create_user
    from mediaman.domain.auth.session_store import create_session

    create_user(app.state.db, "admin", "password123", enforce_policy=False)
    token = create_session(app.state.db, "admin")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, token)
    client.headers.update({"Origin": "http://testserver"})
    return client


@pytest.fixture
def discover_disk_cache(tmp_path, monkeypatch):
    """A disk cache in a fresh data dir, as a running app has; refreshes run inline."""

    monkeypatch.setattr(disk_cache, "_root", None)
    monkeypatch.setattr(disk_cache, "_failed", {})
    monkeypatch.setattr(disk_cache, "_inflight", {})
    monkeypatch.setattr(disk_cache, "sync", True)
    disk_cache.init(tmp_path)
    return tmp_path


@pytest.fixture(autouse=True)
def _reset_search_limiter():
    """Drop the shared search-query limiter state between tests.

    The limiter is module-level (200/day per actor) — without this
    reset, a long test run accumulates "admin" hits across cases and
    the day-cap eventually fires inside a test that knows nothing
    about it.
    """
    from mediaman.web.routes.search import _QUERY_LIMITER

    _QUERY_LIMITER.reset()
    yield
    _QUERY_LIMITER.reset()


class TestFetchDiscoverShelf:
    """``_fetch_discover_shelf`` (called by ``browse.discover``) keeps each shelf
    page in the disk cache: hit/miss, the ``media_type`` stamp on a fetched page, stale
    pages served then refreshed, failures left uncached and a restart keeping the cache."""

    @pytest.fixture(autouse=True)
    def _disk_cache(self, discover_disk_cache):
        return discover_disk_cache

    def test_cache_miss_fetches_and_caches(self):
        from mediaman.web.routes.search._enrichment import _fetch_discover_shelf

        calls = []

        def fetch_fn(page):
            calls.append(page)
            return [{"id": 1, "title": "X"}]

        result = _fetch_discover_shelf("trending", fetch_fn, None, 1)
        assert result == [{"id": 1, "title": "X"}]
        assert calls == [1]
        # The page is now cached under the shelf+page key Watch's discover rows also use.
        never = MagicMock(side_effect=AssertionError("fetched"))
        assert disk_cache.meta().get_or_fetch("tmdb:discover:trending:1", 60, 60, never) == result

    def test_cache_hit_within_ttl_skips_fetch(self):
        from mediaman.web.routes.search._enrichment import _fetch_discover_shelf

        calls = []

        def fetch_fn(page):
            calls.append(page)
            return [{"id": 99}]

        first = _fetch_discover_shelf("popular_tv", fetch_fn, "tv", 2)
        second = _fetch_discover_shelf("popular_tv", fetch_fn, "tv", 2)
        # Second call served from cache - fetch_fn invoked exactly once.
        assert calls == [2]
        assert first == second

    def test_pages_of_one_shelf_are_cached_apart(self):
        from mediaman.web.routes.search._enrichment import _fetch_discover_shelf

        calls = []

        def fetch_fn(page):
            calls.append(page)
            return [{"id": page}]

        assert _fetch_discover_shelf("trending", fetch_fn, None, 1) == [{"id": 1}]
        assert _fetch_discover_shelf("trending", fetch_fn, None, 2) == [{"id": 2}]
        assert calls == [1, 2]

    def test_injects_media_type_on_miss(self):
        from mediaman.web.routes.search._enrichment import _fetch_discover_shelf

        def fetch_fn(page):
            return [{"id": 1}, {"id": 2}]

        # The popular-movies/TV TMDB endpoints omit media_type; the helper
        # stamps it onto every item on a cache miss.
        result = _fetch_discover_shelf("popular_movies", fetch_fn, "movie", 1)
        assert all(item["media_type"] == "movie" for item in result)

    def test_no_media_type_injection_when_none(self):
        from mediaman.web.routes.search._enrichment import _fetch_discover_shelf

        def fetch_fn(page):
            return [{"id": 1}]

        # trending results already carry media_type - None means "leave alone".
        result = _fetch_discover_shelf("trending", fetch_fn, None, 1)
        assert "media_type" not in result[0]

    def test_stale_page_is_served_then_refreshed(self, monkeypatch):
        from mediaman.web.routes.search import _enrichment
        from mediaman.web.routes.search._enrichment import _fetch_discover_shelf

        answers = iter([[{"id": 1}], [{"id": 2}]])
        fetch_fn = MagicMock(side_effect=lambda page: next(answers))
        _fetch_discover_shelf("trending", fetch_fn, None, 1)

        monkeypatch.setattr(_enrichment, "_DISCOVER_FRESH_S", 0)
        served = _fetch_discover_shelf("trending", fetch_fn, None, 1)
        monkeypatch.setattr(_enrichment, "_DISCOVER_FRESH_S", 3600)
        after = _fetch_discover_shelf("trending", fetch_fn, None, 1)

        assert served == [{"id": 1}]
        assert after == [{"id": 2}]
        assert fetch_fn.call_count == 2

    def test_empty_answer_is_not_cached_and_backs_off(self, discover_disk_cache):
        from mediaman.web.routes.search._enrichment import _fetch_discover_shelf

        fetch_fn = MagicMock(return_value=[])
        assert _fetch_discover_shelf("trending", fetch_fn, None, 1) == []
        assert _fetch_discover_shelf("trending", fetch_fn, None, 1) == []

        # Nothing was written, and the second call did not ask TMDB again (60 s back-off).
        assert fetch_fn.call_count == 1
        assert not list((discover_disk_cache / "watch_cache" / "meta").iterdir())

    def test_page_survives_a_restart(self, discover_disk_cache, monkeypatch):
        from mediaman.web.routes.search._enrichment import _fetch_discover_shelf

        _fetch_discover_shelf("trending", lambda page: [{"id": 7}], None, 1)

        # A new process: no root, no in-flight or failure memory, same data dir.
        monkeypatch.setattr(disk_cache, "_root", None)
        monkeypatch.setattr(disk_cache, "_failed", {})
        monkeypatch.setattr(disk_cache, "_inflight", {})
        disk_cache.init(discover_disk_cache)

        never = MagicMock(side_effect=AssertionError("fetched"))
        assert _fetch_discover_shelf("trending", never, None, 1) == [{"id": 7}]


class TestEnrichRatingsHelpers:
    """Coverage for the helpers behind ``_stamp_omdb_ratings``: the cache
    hit/miss partition, the per-group OMDb
    fetch, and the budgeted ``as_completed`` drain. These exercise the
    subtle bits — the TTL cutoff, the
    "a bad fetch must not abort the fan-out" degradation, and the
    "drop incomplete, still keep the completed misses" timeout path."""

    @pytest.fixture(autouse=True)
    def _no_pause(self, monkeypatch):
        from mediaman.web.routes.search import _enrichment

        monkeypatch.setattr(_enrichment, "_paused_until", 0.0)

    @staticmethod
    def _done(tmdb_id, data):
        from concurrent.futures import Future

        fut: Future = Future()
        fut.set_result(((tmdb_id, "movie"), [{"tmdb_id": tmdb_id}], data))
        return fut

    @staticmethod
    def _pending(tmdb_id):
        from concurrent.futures import Future

        return Future()

    @staticmethod
    def _drain(futures, *, overrun=False):
        from mediaman.web.routes.search import _enrichment

        def fake_as_completed(fs, timeout=None):
            yield from (f for f in fs if f.done())
            if overrun:
                raise TimeoutError

        with patch.object(_enrichment, "as_completed", fake_as_completed):
            _enrichment._drain_futures(futures, now_iso="2026-05-14T00:00:00")
        return _enrichment._paused_until

    def test_one_bad_title_among_answers_does_not_pause(self):
        futs = [self._done(1, {"imdb": "8.0"}), self._done(2, None), self._done(3, None)]
        assert self._drain(futs) == 0.0

    def test_every_lookup_raising_pauses(self):
        from concurrent.futures import Future

        futs: list[Future] = []
        for _ in range(3):
            fut: Future = Future()
            fut.set_exception(SafeHTTPError(status_code=500, body_snippet="x", url="http://omdb"))
            futs.append(fut)

        assert self._drain(futs) > 0.0

    def test_a_budget_overrun_with_some_answers_does_not_pause(self):
        futs = [self._done(1, {"imdb": "8.0"}), self._pending(2), self._pending(3)]
        assert self._drain(futs, overrun=True) == 0.0

    def test_a_budget_overrun_with_no_answer_pauses(self):
        assert self._drain([self._pending(i) for i in range(3)], overrun=True) > 0.0

    def test_fewer_than_three_misses_without_an_answer_do_not_pause(self):
        assert self._drain([self._done(1, None), self._done(2, None)]) == 0.0
        assert self._drain([self._pending(1)], overrun=True) == 0.0

    def test_every_lookup_giving_no_answer_pauses(self):
        assert self._drain([self._done(i, None) for i in range(3)]) > 0.0

    def _row(self, tmdb_id, media_type, *, fetched_at, rt="80%", imdb="7.5"):
        from mediaman.web.repository.search import RatingsCacheRow

        return RatingsCacheRow(
            tmdb_id=tmdb_id,
            media_type=media_type,
            imdb_rating=imdb,
            rt_rating=rt,
            metascore="74",
            fetched_at=fetched_at,
        )

    def test_partition_applies_fresh_cache_hit_in_place(self):
        from mediaman.web.routes.search._enrichment import _partition_cached

        item = {"tmdb_id": 1, "media_type": "movie", "title": "Dune"}
        by_key = {(1, "movie"): [item]}
        rows = [self._row(1, "movie", fetched_at="2026-05-01T00:00:00")]

        misses = _partition_cached(by_key, rows, cutoff="2026-04-01T00:00:00")

        # Fresh hit — applied in place, not returned as a miss.
        assert misses == []
        assert item["rt_rating"] == "80%"
        assert item["imdb_rating"] == "7.5"

    def test_partition_queues_a_stale_row_as_a_miss_and_still_shows_its_ratings(self):
        from mediaman.web.routes.search._enrichment import _partition_cached

        item = {"tmdb_id": 2, "media_type": "tv", "title": "Arcane"}
        by_key = {(2, "tv"): [item]}
        # Row predates the cutoff — a miss to ask OMDb about again, yet what it holds shows.
        rows = [self._row(2, "tv", fetched_at="2026-01-01T00:00:00")]

        misses = _partition_cached(by_key, rows, cutoff="2026-04-01T00:00:00")

        assert misses == [((2, "tv"), [item])]
        assert item["rt_rating"] == "80%"
        assert item["imdb_rating"] == "7.5"

    def test_partition_treats_absent_row_as_miss(self):
        from mediaman.web.routes.search._enrichment import _partition_cached

        item = {"tmdb_id": 3, "media_type": "movie", "title": "Solaris"}
        by_key = {(3, "movie"): [item]}

        misses = _partition_cached(by_key, rows=[], cutoff="2026-04-01T00:00:00")

        assert misses == [((3, "movie"), [item])]

    def test_fetch_for_group_returns_omdb_data(self):
        from mediaman.web.routes.search import _enrichment
        from mediaman.web.routes.search._enrichment import _fetch_ratings_for_group

        group = [{"tmdb_id": 1, "media_type": "movie", "title": "Dune", "year": 2021}]
        with patch.object(
            _enrichment, "lookup_ratings", return_value={"rt": "83%", "imdb": "8.0"}
        ) as mock_fetch:
            key, returned_group, data = _fetch_ratings_for_group(
                ((1, "movie"), group), omdb_key="k"
            )

        assert key == (1, "movie")
        assert returned_group is group
        assert data == {"rt": "83%", "imdb": "8.0"}
        # The OMDb key is threaded through explicitly, not closed over.
        assert mock_fetch.call_args.kwargs["omdb_key"] == "k"

    def test_fetch_for_group_degrades_to_no_answer_on_failure(self):
        from mediaman.web.routes.search import _enrichment
        from mediaman.web.routes.search._enrichment import _fetch_ratings_for_group

        group = [{"tmdb_id": 9, "media_type": "movie", "title": "Boom", "year": 2000}]
        with patch.object(
            _enrichment,
            "lookup_ratings",
            side_effect=SafeHTTPError(status_code=500, body_snippet="x", url="http://omdb"),
        ):
            key, returned_group, data = _fetch_ratings_for_group(
                ((9, "movie"), group), omdb_key="k"
            )

        # A single bad lookup must not raise; it is no answer, which is not "no ratings".
        assert key == (9, "movie")
        assert data is None

    def _stale_search(self, conn, monkeypatch, lookup):
        from datetime import timedelta
        from unittest.mock import MagicMock

        from mediaman.shared.time import now_utc
        from mediaman.web.routes.search import _enrichment

        monkeypatch.setattr(_enrichment, "_paused_until", 0.0)
        monkeypatch.setattr(_enrichment, "get_db", lambda: conn)
        monkeypatch.setattr(_enrichment, "get_omdb_key", lambda *_a: "k")
        monkeypatch.setattr(_enrichment, "lookup_ratings", lookup)
        conn.executemany(
            "INSERT INTO ratings_cache (tmdb_id, media_type, imdb_rating, rt_rating, metascore,"
            " fetched_at) VALUES (?, 'movie', '7.5', '80%', '74', ?)",
            [(i, (now_utc() - timedelta(days=90)).isoformat()) for i in (1, 2, 3)],
        )
        conn.commit()
        request = MagicMock()
        request.app.state.config.secret_key = "s"

        def search():
            items = [
                {"tmdb_id": i, "media_type": "movie", "title": "Dune", "year": 2021}
                for i in (1, 2, 3)
            ]
            _enrichment._stamp_omdb_ratings(items, request)
            return items[0]

        return search

    def test_search_shows_a_stale_row_when_omdb_gives_no_answer(self, conn, monkeypatch):
        search = self._stale_search(conn, monkeypatch, lambda *_a, **_k: None)

        item = search()

        assert item["rt_rating"] == "80%"
        assert item["imdb_rating"] == "7.5"

    def test_search_shows_a_stale_row_when_there_is_no_omdb_key(self, conn, monkeypatch):
        from mediaman.web.routes.search import _enrichment

        search = self._stale_search(conn, monkeypatch, lambda *_a, **_k: {"imdb": "1.0"})
        monkeypatch.setattr(_enrichment, "get_omdb_key", lambda *_a: None)

        assert search()["imdb_rating"] == "7.5"

    def test_after_no_answer_a_search_does_not_ask_omdb_again_for_a_while(self, conn, monkeypatch):
        asked = []
        search = self._stale_search(conn, monkeypatch, lambda *_a, **_k: asked.append(1) or None)

        search()
        second = search()

        assert len(asked) == 3
        assert second["imdb_rating"] == "7.5"

    def test_the_pause_after_no_answer_ends(self, conn, monkeypatch):
        from mediaman.web.routes.search import _enrichment

        asked = []
        search = self._stale_search(conn, monkeypatch, lambda *_a, **_k: asked.append(1) or None)
        search()
        monkeypatch.setattr(_enrichment, "_paused_until", 0.0)
        search()

        assert len(asked) == 6

    def test_drain_futures_writes_nothing_for_a_lookup_that_got_no_answer(self):
        from concurrent.futures import Future

        from mediaman.web.routes.search._enrichment import _drain_futures

        group = [{"tmdb_id": 1, "media_type": "movie", "title": "Dune"}]
        fut: Future = Future()
        fut.set_result(((1, "movie"), group, None))

        assert _drain_futures([fut], now_iso="2026-05-14T00:00:00") == []

    def test_drain_futures_applies_results_and_returns_writes(self):
        from concurrent.futures import Future

        from mediaman.web.routes.search._enrichment import _drain_futures

        group = [{"tmdb_id": 1, "media_type": "movie", "title": "Dune"}]
        fut: Future = Future()
        fut.set_result(((1, "movie"), group, {"rt": "83%", "imdb": "8.0", "metascore": "74"}))

        writes = _drain_futures([fut], now_iso="2026-05-14T00:00:00")

        # Ratings applied to the group in place...
        assert group[0]["rt_rating"] == "83%"
        assert group[0]["imdb_rating"] == "8.0"
        # ...and the cache-write tuple is returned for the batch upsert.
        assert writes == [(1, "movie", "8.0", "83%", "74", "2026-05-14T00:00:00")]

    def test_drain_futures_keeps_completed_when_budget_exhausted(self):
        """The subtle degradation path: when ``as_completed`` raises
        ``TimeoutError`` mid-iteration, futures already drained still land
        in ``pending_writes`` so the completed misses are written and warm
        for the next call — only the incomplete ones are dropped."""
        from concurrent.futures import Future

        from mediaman.web.routes.search import _enrichment
        from mediaman.web.routes.search._enrichment import _drain_futures

        done_group = [{"tmdb_id": 1, "media_type": "movie", "title": "Done"}]
        done_fut: Future = Future()
        done_fut.set_result(((1, "movie"), done_group, {"rt": "90%", "imdb": "9.0"}))
        stuck_fut: Future = Future()  # never resolves

        def fake_as_completed(futures, timeout=None):
            # Yield the finished future, then blow the budget — exactly
            # what the real as_completed does when a future is still pending.
            yield done_fut
            raise TimeoutError

        with patch.object(_enrichment, "as_completed", fake_as_completed):
            writes = _drain_futures([done_fut, stuck_fut], now_iso="2026-05-14T00:00:00")

        # The completed miss is still written despite the timeout.
        assert writes == [(1, "movie", "9.0", "90%", None, "2026-05-14T00:00:00")]
        assert done_group[0]["rt_rating"] == "90%"


class TestSearchPage:
    def test_authed_renders_200(self, authed_client):
        resp = authed_client.get("/search")
        assert resp.status_code == 200
        assert "Search" in resp.text

    def test_unauthed_redirects_to_login(self, app):
        client = TestClient(app)
        resp = client.get("/search", follow_redirects=False)
        assert resp.status_code == 302
        assert resp.headers["location"] == "/login?next=%2Fsearch"


class TestDiscoverSharedWithWatch:
    """Watch's discover rows and the search shelves share disk-cache keys, and the cache
    re-raises a stored failure to the next caller of the key."""

    @pytest.fixture(autouse=True)
    def _disk_cache(self, discover_disk_cache):
        return discover_disk_cache

    def test_a_watch_row_that_failed_leaves_the_search_shelf_empty(self):
        from types import SimpleNamespace

        from mediaman.domain.library import catalog as watch_catalog
        from mediaman.web.routes.search._enrichment import _fetch_discover_shelf

        client = SimpleNamespace(
            token="t",
            trending=lambda page: [],
            popular_movies=lambda page: [{"id": 1}],
            popular_tv=lambda page: [{"id": 2}],
        )
        watch_catalog.discover_shelves(client)

        assert _fetch_discover_shelf("trending", lambda page: [{"id": 9}], None, 1) == []

    def test_an_empty_search_shelf_leaves_the_watch_row_out_not_failed(self):
        from types import SimpleNamespace

        from mediaman.domain.library import catalog as watch_catalog
        from mediaman.web.routes.search._enrichment import _fetch_discover_shelf

        assert _fetch_discover_shelf("trending", lambda page: [], None, 1) == []
        client = SimpleNamespace(
            token="t",
            trending=lambda page: [{"id": 9}],
            popular_movies=lambda page: [{"id": 1}],
            popular_tv=lambda page: [{"id": 2}],
        )

        rows = watch_catalog.discover_shelves(client)

        assert [r[0] for r in rows] == ["popular_movies", "popular_tv"]
