"""Tests for the read services over the title catalogue."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from mediaman.config import Config
from mediaman.domain.library import browse
from mediaman.web.routes.search import _enrichment, detail
from tests.helpers.factories import insert_media_item, insert_settings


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


@pytest.fixture
def config(secret_key):
    return Config(secret_key=secret_key)


@pytest.fixture
def tmdb(monkeypatch):
    fake = FakeTmdb()
    monkeypatch.setattr(browse.TmdbClient, "from_db", lambda *_a, **_k: fake)
    monkeypatch.setattr(
        browse,
        "annotate_download_states",
        lambda rows, *_a: [r.update(download_state="in_library") for r in rows],
    )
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


def test_browse_imports_first_in_a_fresh_interpreter():
    """The search routes import browse back, so importing browse first must still work."""
    result = subprocess.run(
        [sys.executable, "-c", "import mediaman.domain.library.browse"],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(Path(browse.__file__).parents[3])},
    )
    assert result.returncode == 0, result.stderr
