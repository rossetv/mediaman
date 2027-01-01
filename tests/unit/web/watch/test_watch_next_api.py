"""Watch next JSON: an endless mix of what the person may like, one cursor at a time."""

from __future__ import annotations

import itertools
import time
from collections import Counter
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.ai import client as openai_client
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.library import catalog as catalog
from mediaman.domain.library.catalog import _library
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.platform.crypto import generate_watch_next_cursor, validate_watch_next_cursor
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage import disk_cache
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository.watch_progress import save_progress
from mediaman.web.routes.watch import library_row_api, next_api, pages
from mediaman.web.routes.watch.next_mix import BLOOM_BYTES, MAX_SEEDS, Bloom, MixState
from tests.helpers.factories import (
    insert_admin_user,
    insert_download_notification,
    insert_media_item,
    insert_settings,
    insert_suggestion,
    insert_user_pick,
)

NEXT = "/api/watch/next"


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch, tmp_path):
    disk_cache.init(tmp_path)
    monkeypatch.setattr(disk_cache, "sync", True)
    monkeypatch.setattr(disk_cache, "_failed", {})
    monkeypatch.setattr(_library, "_tvdb", {})
    monkeypatch.setattr(_library, "_held", {})
    monkeypatch.setattr(_library, "sync", True)
    monkeypatch.setattr(next_api, "_held", {})


class _NoOpenAI:
    def post(self, *_a, **_k):
        raise AssertionError("Watch next asked the AI")


@pytest.fixture(autouse=True)
def _no_openai(monkeypatch):
    monkeypatch.setattr(openai_client, "_OPENAI_CLIENT", _NoOpenAI())


def _titles(base: int, kind: str = "movie", count: int = 20) -> list[dict[str, object]]:
    return [
        {"id": base + i, "title": f"T{base + i}", "media_type": kind, "poster_path": "/p.jpg"}
        for i in range(count)
    ]


@pytest.fixture
def tmdb(monkeypatch):
    """TMDB's answers by path: a base id, its pages a thousand ids apart; a list of results; an
    answer made of the asked page's params; or a status code, which fails."""
    answers: dict[str, object] = {
        "/trending/all/week": 1000,
        "/movie/popular": 500_000,
        "/tv/popular": 600_000,
    }
    asked: list[tuple[str, int]] = []
    answers["asked"] = asked

    def get(self, path, params=None):
        asked.append((path, (params or {}).get("page", 1)))
        answer = answers[path]
        if callable(answer):
            return answer(params or {})
        if isinstance(answer, int) and answer < 1000:
            raise SafeHTTPError(status_code=answer, body_snippet="", url="https://tmdb.invalid")
        if isinstance(answer, int):
            page = (params or {}).get("page", 1)
            kind = "tv" if path.startswith("/tv") else "movie"
            return {"results": _titles(answer + page * 1000, kind), "total_pages": 500}
        return {"results": answer, "total_pages": 1}

    monkeypatch.setattr(TmdbClient, "_get", get)
    monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: TmdbClient("token"))
    return answers


@pytest.fixture
def app(app_factory, conn):
    insert_settings(conn, plex_libraries='["1"]')
    return app_factory(next_api.router, conn=conn)


@pytest.fixture
def viewer(app, conn):
    insert_admin_user(conn, username="viewer", role="viewer")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "viewer"))
    return client


def _user_id(conn) -> int:
    return conn.execute("SELECT id FROM admin_users WHERE username = 'viewer'").fetchone()[0]


def _played(conn, *tmdb_ids: int, kind: str = "movie", hours_ago: int = 0) -> None:
    for n, tmdb_id in enumerate(tmdb_ids):
        at = (now_utc() - timedelta(hours=hours_ago + n)).isoformat()
        conn.execute(
            "INSERT INTO played_titles (username, media_type, title, tmdb_id, played_at)"
            " VALUES ('viewer', ?, ?, ?, ?)",
            (kind, f"Played {tmdb_id}", tmdb_id, at),
        )
    conn.commit()


def _searched(conn, phrase: str) -> None:
    conn.execute(
        "INSERT INTO user_searches (user_id, phrase_key, phrase, searched_at) VALUES (?, ?, ?, ?)",
        (_user_id(conn), phrase.casefold(), phrase, now_utc().isoformat()),
    )
    conn.commit()


def _count_asks(monkeypatch) -> list[int]:
    """The page's real TMDB asks, as many as reach the rate limit."""
    asks = [0]
    limiter = RateLimiter(max_attempts=60, window_seconds=60, max_per_day=1500, key="actor")

    def check(username: str) -> bool:
        asks[0] += 1
        return limiter.check(username)

    monkeypatch.setattr(next_api._PAGE_LIMITER, "check", check)
    return asks


def _ids(body) -> list[str]:
    return [i["tmdb_ref"] or i["ref"] for i in body["items"]]


def _reasons(body) -> list[str]:
    return [i["reason"]["kind"] for i in body["items"]]


class TestNewPerson:
    def test_someone_with_no_history_gets_trending_and_popular_in_turn(self, viewer, tmdb):
        body = viewer.get(NEXT).json()

        assert body["personal"] is False
        assert len(body["items"]) == 24
        assert _reasons(body)[:4] == ["trending", "popular", "trending", "popular"]


class TestCursor:
    def test_the_next_page_gives_no_title_the_first_gave_though_a_list_gives_it_again(
        self, viewer, tmdb
    ):
        def again(params):
            first_page = params.get("page", 1) == 1
            return {"results": _titles(2000 if first_page else 3000), "total_pages": 9}

        tmdb["/trending/all/week"] = again
        first = viewer.get(NEXT).json()
        second = viewer.get(NEXT, params={"cursor": first["cursor"]}).json()

        assert len(second["items"]) == 24
        assert "trending" in _reasons(second)
        assert not set(_ids(first)) & set(_ids(second))

    @pytest.mark.parametrize(
        "spoil",
        [
            lambda c: c[:-2] + ("AA" if not c.endswith("AA") else "BB"),
            lambda c: "garbage",
            lambda c: c * 4,
            lambda c: "",
        ],
    )
    def test_a_cursor_not_as_issued_starts_again_from_the_head(self, viewer, tmdb, spoil):
        first = viewer.get(NEXT).json()

        again = viewer.get(NEXT, params={"cursor": spoil(first["cursor"])})

        assert again.status_code == 200
        assert _ids(again.json()) == _ids(first)
        assert first["restarted"] is False
        assert again.json()["restarted"] is bool(spoil(first["cursor"]))

    def test_a_cursor_as_issued_goes_on_and_is_not_said_to_restart(self, viewer, tmdb):
        first = viewer.get(NEXT).json()

        second = viewer.get(NEXT, params={"cursor": first["cursor"]}).json()

        assert second["restarted"] is False
        assert not set(_ids(first)) & set(_ids(second))

    def test_a_cursor_of_another_filter_starts_that_filter_from_its_head(self, viewer, tmdb):
        films = viewer.get(NEXT, params={"type": "movie"}).json()

        shows = viewer.get(NEXT, params={"type": "tv", "cursor": films["cursor"]}).json()

        assert shows["items"] and {i["kind"] for i in shows["items"]} == {"show"}
        assert _ids(shows) == _ids(viewer.get(NEXT, params={"type": "tv"}).json())

    def test_a_signed_cursor_of_another_person_starts_again(self, viewer, tmdb, secret_key):
        first = viewer.get(NEXT).json()
        payload = validate_watch_next_cursor(first["cursor"], secret_key)
        assert payload is not None
        theirs = generate_watch_next_cursor(
            state={**payload["st"], "u": "someone-else"}, ttl_s=60, secret_key=secret_key
        )

        body = viewer.get(NEXT, params={"cursor": theirs}).json()

        assert _ids(body) == _ids(first)
        assert body["restarted"] is True

    def test_the_fullest_cursor_still_fits_the_signed_token(self, secret_key):
        places = {
            k: (MAX_SEEDS - 1, [[501, 1000]] * MAX_SEEDS, "__" * MAX_SEEDS)
            for k in next_api.WEIGHTS
        }
        state = MixState(dict.fromkeys(next_api.WEIGHTS, -100), "popular", places)
        bloom = Bloom(bytes([0xFF]) * BLOOM_BYTES)
        cursor = generate_watch_next_cursor(
            state={
                "v": next_api._CURSOR_V,
                "u": "f" * 16,
                "t": "movie",
                "m": state.as_json(),
                "b": bloom.text(),
            },
            ttl_s=60,
            secret_key=secret_key,
        )

        read, _, restarted = next_api._read_cursor(cursor, secret_key, "f" * 16, "movie")

        assert read.last == "popular" and restarted is False

    def test_an_unknown_filter_is_refused(self, viewer, tmdb):
        assert viewer.get(NEXT, params={"type": "anime"}).status_code == 400

    def test_pages_asked_too_fast_are_refused(self, viewer, tmdb, monkeypatch):
        monkeypatch.setattr(
            next_api, "_LIMITER", RateLimiter(max_attempts=1, window_seconds=60, key="actor")
        )

        assert viewer.get(NEXT).status_code == 200
        assert viewer.get(NEXT).status_code == 429


class TestFailed:
    def test_a_page_left_short_by_tmdb_failing_says_it_failed(self, viewer, tmdb):
        for path in ("/trending/all/week", "/movie/popular", "/tv/popular"):
            tmdb[path] = 500

        body = viewer.get(NEXT).json()

        assert body["items"] == [] and body["failed"] is True

    def test_a_page_left_short_by_sources_with_no_more_did_not_fail(self, viewer, tmdb):
        for path in ("/trending/all/week", "/movie/popular", "/tv/popular"):
            tmdb[path] = _titles(1000, count=3)

        body = viewer.get(NEXT).json()

        assert len(body["items"]) < 24 and body["failed"] is False

    def test_a_full_page_did_not_fail_though_a_source_did(self, viewer, conn, tmdb):
        _played(conn, 77)
        tmdb["/movie/77/recommendations"] = 500

        body = viewer.get(NEXT).json()

        assert len(body["items"]) == 24 and body["failed"] is False


class TestPoster:
    def test_a_title_without_a_poster_is_not_suggested_in_any_row(self, viewer, conn, tmdb):
        _played(conn, 77)
        _searched(conn, "quiet anime")
        bare = {"id": 4242, "title": "Bare", "media_type": "movie", "poster_path": None}
        tmdb["/trending/all/week"] = [bare, *_titles(1000, count=3)]
        tmdb["/movie/77/recommendations"] = [{**bare, "id": 4243}, *_titles(70_000, count=3)]
        tmdb["/movie/77/similar"] = []
        tmdb["/search/multi"] = [{**bare, "id": 4244}, *_titles(80_000, count=3)]
        insert_suggestion(conn, title="Shown", tmdb_id=90_001, batch_id="2099-01-02")
        insert_user_pick(conn, "viewer", title="Own", tmdb_id=90_002, batch_id="2099-01-02")
        # Too old for the Recommended row's pool, so Watch next may give them.
        insert_user_pick(conn, "viewer", title="Bare pick", tmdb_id=4245, batch_id="2020-01-01")
        for n in range(10):
            insert_user_pick(
                conn, "viewer", title=f"Pick {n}", tmdb_id=91_000 + n, batch_id="2020-01-01",
                poster_url="/q.jpg",
            )  # fmt: skip

        body = viewer.get(NEXT).json()

        assert body["items"]
        assert all(i["poster_url"] for i in body["items"])
        assert not {f"tmdb-movie-{n}" for n in range(4242, 4246)} & set(_ids(body))
        assert "ai" in _reasons(body)
        assert {"ai", "watched", "search", "trending"} <= set(_reasons(body))

    def test_a_row_still_fills_when_some_of_its_titles_have_no_poster(self, viewer, tmdb):
        mixed = _titles(1000, count=30)
        for title in mixed[::2]:
            title["poster_path"] = None
        tmdb["/trending/all/week"] = mixed

        body = viewer.get(NEXT).json()

        assert len(body["items"]) >= 15
        assert all(i["poster_url"] for i in body["items"])

    def test_a_search_hit_few_people_rated_is_skipped_and_a_well_rated_one_kept(
        self, viewer, conn, tmdb, monkeypatch
    ):
        _played(conn, 77)
        _searched(conn, "har")
        hits = [
            {**_titles(80_000, count=1)[0], "vote_count": 3},
            {**_titles(81_000, count=1)[0], "vote_count": 200},
        ]
        monkeypatch.setattr(catalog, "search", lambda *_a, **_k: hits)
        tmdb["/movie/77/recommendations"] = []

        body = viewer.get(NEXT).json()

        found = [i["tmdb_ref"] for i in body["items"] if i["reason"]["kind"] == "search"]
        assert found == ["tmdb-movie-81000"]

    def test_a_search_hit_out_in_the_last_year_is_kept_however_few_rated_it(
        self, viewer, conn, tmdb
    ):
        _played(conn, 77)
        _searched(conn, "har")
        today = now_utc().date()
        recent, old = str(today - timedelta(days=60)), str(today - timedelta(days=1100))
        tmdb["/search/multi"] = [
            {**_titles(80_000, count=1)[0], "vote_count": 2, "release_date": recent},
            {**_titles(81_000, "tv", 1)[0], "vote_count": 0, "first_air_date": recent},
            {**_titles(82_000, count=1)[0], "vote_count": 3, "release_date": old},
            {**_titles(83_000, count=1)[0], "vote_count": 3, "release_date": ""},
        ]
        tmdb["/movie/77/recommendations"] = []
        tmdb["/movie/77/similar"] = []

        body = viewer.get(NEXT).json()

        found = {i["tmdb_ref"] for i in body["items"] if i["reason"]["kind"] == "search"}
        assert found == {"tmdb-movie-80000", "tmdb-tv-81000"}

    def test_the_real_search_keeps_vote_counts_so_a_niche_hit_is_dropped(self, viewer, conn, tmdb):
        _played(conn, 77)
        _searched(conn, "har")
        tmdb["/search/multi"] = [
            {**_titles(80_000, count=1)[0], "vote_count": 3},
            {**_titles(81_000, count=1)[0], "vote_count": 200},
        ]
        tmdb["/movie/77/recommendations"] = []
        tmdb["/movie/77/similar"] = []

        body = viewer.get(NEXT).json()

        found = [i["tmdb_ref"] for i in body["items"] if i["reason"]["kind"] == "search"]
        assert found == ["tmdb-movie-81000"]


class TestFilter:
    def test_tv_gives_shows_alone_and_movie_films_alone(self, viewer, tmdb):
        tv = viewer.get(NEXT, params={"type": "tv"}).json()["items"]
        films = viewer.get(NEXT, params={"type": "movie"}).json()["items"]

        assert {i["kind"] for i in tv} == {"show"}
        assert {i["kind"] for i in films} == {"movie"}


class TestPersonal:
    def test_the_mix_takes_in_every_source_with_something_to_give(self, viewer, conn, tmdb):
        _played(conn, 77)
        _searched(conn, "quiet anime")
        tmdb["/movie/77/recommendations"] = _titles(70_000)
        tmdb["/search/multi"] = _titles(80_000)
        insert_suggestion(conn, title="Shown", tmdb_id=90_001, batch_id="2099-01-02")
        insert_user_pick(conn, "viewer", title="Own", tmdb_id=90_002, batch_id="2099-01-02")
        for n in range(10):
            insert_user_pick(
                conn,
                "viewer",
                title=f"Older {n}",
                tmdb_id=91_000 + n,
                # Too old for the Recommended row's pool, so Watch next may give them.
                batch_id="2020-01-01",
                reason="Yes.",
                poster_url="/p.jpg",
            )

        body = viewer.get(NEXT).json()

        kinds = _reasons(body)
        assert body["personal"] is True
        assert {"ai", "watched", "search", "trending"} <= set(kinds)
        assert all(a != b for a, b in itertools.pairwise(kinds))
        ai = [i for i in body["items"] if i["reason"]["kind"] == "ai"]
        assert ai[0]["reason"]["why"] == "Yes."
        # Picked for everyone, not for them.
        assert "tmdb-movie-90001" not in _ids(body)
        watched = next(i for i in body["items"] if i["reason"]["kind"] == "watched")
        assert watched["reason"]["text"] == "Because you watched Played 77"
        searched = next(i for i in body["items"] if i["reason"]["kind"] == "search")
        assert searched["reason"]["text"] == "Because you searched “quiet anime”"
        assert searched["tmdb_ref"].startswith("tmdb-movie-8")

    def test_picks_made_for_everyone_are_not_given_as_the_person_s_own(self, viewer, conn, tmdb):
        _played(conn, 77)
        tmdb["/movie/77/recommendations"] = _titles(70_000)
        insert_suggestion(conn, title="Shown", tmdb_id=90_001, batch_id="2099-01-02")
        for n in range(10):
            insert_suggestion(conn, title=f"Shared {n}", tmdb_id=91_000 + n, batch_id="2099-01-01")

        body = viewer.get(NEXT).json()

        assert body["personal"] is True and body["items"]
        assert "ai" not in _reasons(body)

    def test_a_filter_of_shows_has_the_shows_played_though_films_were_played_since(
        self, viewer, conn, tmdb
    ):
        _played(conn, *range(71, 71 + MAX_SEEDS))
        _played(conn, 55, kind="tv", hours_ago=100)
        tmdb["/tv/55/recommendations"] = _titles(55_000, kind="tv")

        body = viewer.get(NEXT, params={"type": "tv"}).json()

        assert "watched" in _reasons(body)

    def test_searches_are_left_out_when_the_person_keeps_no_history(self, viewer, conn, tmdb):
        _searched(conn, "quiet anime")
        tmdb["/search/multi"] = _titles(80_000)
        conn.execute("UPDATE admin_users SET ai_history = 0 WHERE username = 'viewer'")
        conn.commit()

        body = viewer.get(NEXT).json()

        assert "search" not in _reasons(body)
        assert body["personal"] is False

    def test_a_search_that_named_a_library_title_is_not_taken_for_a_taste(self, viewer, conn, tmdb):
        insert_media_item(conn, id="100", plex_rating_key="100", title="Paper Cranes")
        _searched(conn, "paper cranes")
        tmdb["/search/multi"] = _titles(80_000)

        body = viewer.get(NEXT).json()

        assert body["personal"] is True
        assert "search" not in _reasons(body)

    def test_a_source_that_always_fails_leaves_the_others_their_asks(
        self, viewer, conn, tmdb, monkeypatch
    ):
        asks = _count_asks(monkeypatch)
        _played(conn, *range(71, 71 + MAX_SEEDS))
        for tmdb_id in range(71, 71 + MAX_SEEDS):
            tmdb[f"/movie/{tmdb_id}/recommendations"] = 500

        body = viewer.get(NEXT).json()

        assert len(body["items"]) == 24
        assert "trending" in _reasons(body) and "watched" not in _reasons(body)
        assert 0 < asks[0] <= next_api._ASKS

    def test_a_source_that_always_fails_spends_one_ask_a_page(
        self, viewer, conn, tmdb, monkeypatch
    ):
        _played(conn, *range(71, 71 + MAX_SEEDS))

        def slow_failure(_params):
            time.sleep(0.05)  # long enough for reads started alongside to have asked
            raise SafeHTTPError(status_code=500, body_snippet="", url="https://tmdb.invalid")

        for tmdb_id in range(71, 71 + MAX_SEEDS):
            tmdb[f"/movie/{tmdb_id}/recommendations"] = slow_failure
        spent: Counter[str] = Counter()
        of = next_api._Asks.of

        def counted(self, kind):
            ask = of(self, kind)

            def asking():
                given = ask()
                spent[kind] += given
                return given

            return asking

        monkeypatch.setattr(next_api._Asks, "of", counted)

        viewer.get(NEXT)

        assert spent["watched"] == 1

    def test_a_source_that_failed_is_asked_again_on_a_later_page(self, viewer, conn, tmdb):
        _played(conn, 77)
        tmdb["/movie/77/recommendations"] = 500
        first = viewer.get(NEXT).json()
        tmdb["/movie/77/recommendations"] = _titles(70_000)
        disk_cache._failed.clear()  # the failure's hold has run out

        second = viewer.get(NEXT, params={"cursor": first["cursor"]}).json()

        assert "watched" not in _reasons(first)
        assert "watched" in _reasons(second)

    def test_a_failing_source_is_skipped_and_the_page_still_fills(self, viewer, conn, tmdb):
        _played(conn, 77)
        tmdb["/movie/77/recommendations"] = 500

        response = viewer.get(NEXT)

        assert response.status_code == 200
        assert len(response.json()["items"]) == 24
        assert "watched" not in _reasons(response.json())


@pytest.fixture
def home(app_factory, conn, templates_stub, tmdb):
    """The home page, New in the library's later pages and Watch next, for the viewer."""
    insert_settings(conn, plex_libraries='["1"]')
    insert_admin_user(conn, username="viewer", role="viewer")
    insert_admin_user(conn, username="other", role="viewer")
    app = app_factory(
        pages.router,
        library_row_api.router,
        next_api.router,
        conn=conn,
        state_extras={"templates": templates_stub},
    )
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "viewer"))
    return client


def _library_film(conn, key: str, title: str, tmdb_id: int, days: int = 1, library: int = 1):
    at = (now_utc() - timedelta(days=days)).isoformat()
    insert_media_item(
        conn, id=key, plex_rating_key=key, title=title, added_at=at, plex_library_id=library
    )
    conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (tmdb_id, key))
    conn.commit()


def _watching(conn, key: str, user: str = "viewer") -> None:
    save_progress(
        conn,
        username=user,
        rating_key=key,
        media_item_id=key,
        show_rating_key=None,
        position_s=1200,
        duration_s=6000,
        played_s=1200,
        now=now_utc(),
    )


def _wished(conn, title: str, tmdb_id: int, user: str = "viewer") -> None:
    insert_download_notification(
        conn, title=title, tmdb_id=tmdb_id, username=user, email=f"{user}@example.com"
    )
    conn.commit()


def _rows_of(client) -> tuple[dict, list[str]]:
    """The page's context, and the titles of its New in the library row."""
    page = client.get("/").json()
    rows = [r for r in page["rows"] if r["id"] == "recent"]
    return page, [c["title"] for r in rows for c in r["items"]]


def _later(client, **params) -> list[str]:
    body = client.get("/api/watch/library/recent/row", params=params).json()
    assert body["total"] == len(body["items"])
    return [c["title"] for c in body["items"]]


def _lose_episodes(monkeypatch) -> None:
    """Plex answers, and no longer has any episode the person was part way through."""
    monkeypatch.setattr(pages, "plex_is_configured", lambda _conn: True)
    monkeypatch.setattr(pages._OptionalPlex, "read_items", lambda self, keys: None)
    monkeypatch.setattr(pages._OptionalPlex, "item", lambda self, key: None)
    monkeypatch.setattr(pages._OptionalPlex, "check_reachable", lambda self: None)


def _shown_by(page: dict) -> dict:
    """What the page's script says of its top with an ask for more."""
    if page["page_data"]["just_added"]:
        return {"arrived": page["page_data"]["up_next"]}
    return {"up_next": [lead["dismiss_ref"] for lead in page["dock"]]}


class TestNoTitleTwice:
    @pytest.fixture
    def caught_up(self, conn, home, monkeypatch):
        """Twelve new films, and an older new show whose episode in progress Plex has lost."""
        for n in range(12):
            _library_film(conn, str(100 + n), f"Film {n:02}", 2000 + n)
        at = (now_utc() - timedelta(days=5)).isoformat()
        insert_media_item(
            conn, id="501", plex_rating_key="501", title="The Long Coast", media_type="tv_season",
            show_title="The Long Coast", show_rating_key="500", season_number=1, added_at=at,
        )  # fmt: skip
        save_progress(
            conn, username="viewer", rating_key="511", media_item_id="501",
            show_rating_key="500", position_s=600, duration_s=3000, played_s=600, now=now_utc(),
        )  # fmt: skip
        _lose_episodes(monkeypatch)
        return home

    def test_later_pages_go_by_the_page_that_shows_just_added(self, caught_up):
        page, recent = _rows_of(caught_up)

        assert page["page_data"]["just_added"]
        assert "The Long Coast" in recent
        assert _later(caught_up, home=1, **_shown_by(page)) == recent
        # What stands under Just added is new, so Watch next names it whatever the database says.
        ids = _ids(caught_up.get(NEXT).json())
        assert not {f"tmdb-movie-{2000 + n}" for n in range(12)} & set(ids)

    def test_later_pages_go_by_the_page_s_up_next(self, conn, caught_up):
        _watching(conn, "100")

        page, recent = _rows_of(caught_up)

        assert page["page_data"]["up_next"] == ["movie-100"]
        assert "The Long Coast" in recent
        assert _later(caught_up, home=1, **_shown_by(page)) == recent

    def test_an_ask_naming_all_up_next_can_hold_is_answered(self, home):
        # As many as are read for Up next, and one more.
        row = home.get(
            "/api/watch/library/recent/row", params={"home": 1, "up_next": ["movie-1"] * 201}
        )

        assert row.status_code == 200

    @pytest.mark.parametrize("said", [["show-x"], ["movie-1"] * 501, ["movie-" + "1" * 19]])
    def test_an_ask_that_names_the_top_badly_is_refused(self, home, said):
        row = home.get("/api/watch/library/recent/row", params={"home": 1, "up_next": said})

        assert row.status_code == 400
        assert home.get(NEXT, params={"lead": said}).status_code == 400

    @pytest.mark.parametrize("held", [True, False], ids=["in-the-library", "not-held"])
    def test_watch_next_leaves_out_the_pick_in_the_lead(self, conn, home, held):
        if held:
            # Older than what counts as new, so no row holds it, in either of its two copies.
            _library_film(conn, "100", "Old Pick", 2005, days=100)
            _library_film(conn, "101", "Old Pick, again", 2005, days=101)
        insert_user_pick(
            conn, "viewer", title="Old Pick", tmdb_id=2005, batch_id="2099-01-02",
            poster_url="/p.jpg",
        )  # fmt: skip
        conn.execute(
            "INSERT INTO recommended_visits (username, visited_at, spotlight)"
            " VALUES ('viewer', ?, 'movie:2005')",
            (now_utc().isoformat(),),
        )
        conn.commit()
        page, _recent = _rows_of(home)
        assert page["banner"]["why"]["kind"] == "pick"

        lead = page["banner"].get("next_ref") or page["banner"]["ref"]
        ids = _ids(home.get(NEXT, params={"lead": lead}).json())

        assert "tmdb-movie-2005" not in ids
        assert "tmdb-movie-2004" in ids

    def test_what_one_ask_says_of_the_top_is_not_kept_for_the_next(self, home):
        first = home.get(NEXT, params={"lead": "tmdb-movie-2000"}).json()
        assert "tmdb-movie-2000" not in _ids(first)

        assert "tmdb-movie-2000" in _ids(home.get(NEXT, params={"cursor": ""}).json())

    @pytest.fixture
    def shared(self, conn, home):
        """One title for each row, each also standing for every row below it: all are new,
        trending and picked; one is asked for too, and one also in progress."""
        for n, title in enumerate(("Playing", "Wished", "Fresh")):
            _library_film(conn, str(100 + n), title, 2000 + n)
            insert_user_pick(
                conn, "viewer", title=title, tmdb_id=2000 + n, batch_id="2099-01-02",
                poster_url="/p.jpg",
            )  # fmt: skip
        _watching(conn, "100")
        _wished(conn, "Playing", 2000)
        _wished(conn, "Wished", 2001)
        return home

    def test_the_upper_row_keeps_a_title(self, shared):
        page, recent = _rows_of(shared)

        assert [d["ref"] for d in page["dock"]] == ["movie-100"]
        assert page["page_data"]["up_next"] == ["movie-100"]
        assert recent == ["Fresh"]
        # See all opens everything new, so the row counts what it leaves out too.
        assert next(r for r in page["rows"] if r["id"] == "recent")["total"] == 3

    def test_later_pages_of_the_home_s_row_leave_out_what_stands_above(self, shared):
        assert _later(shared, home=1) == ["Fresh"]
        assert sorted(_later(shared)) == ["Fresh", "Playing", "Wished"]

    def test_watch_next_has_none_of_them_though_trending_and_picked(self, shared):
        ids = _ids(shared.get(NEXT).json())

        assert not {"tmdb-movie-2000", "tmdb-movie-2001", "tmdb-movie-2002"} & set(ids)
        assert "tmdb-movie-2003" in ids

    def test_with_nothing_in_progress_just_added_keeps_its_ten(self, conn, home):
        for n in range(12):
            _library_film(conn, str(100 + n), f"Film {n:02}", 2000 + n, days=n + 1)

        page, recent = _rows_of(home)

        assert len(page["page_data"]["up_next"]) == 10
        assert recent == _later(home, home=1) == ["Film 10", "Film 11"]
        ids = _ids(home.get(NEXT).json())
        assert not {f"tmdb-movie-{2000 + n}" for n in range(12)} & set(ids)

    def test_a_title_asked_for_since_the_last_page_is_left_out_of_a_reload(self, conn, home):
        assert "tmdb-movie-2000" in _ids(home.get(NEXT).json())

        _wished(conn, "Just asked", 2000)

        assert "tmdb-movie-2000" not in _ids(home.get(NEXT).json())

    def test_another_person_s_plays_wishes_and_picks_change_nothing(self, conn, home):
        _library_film(conn, "100", "Theirs", 2000)
        _library_film(conn, "101", "Wanted", 2001)
        for n in range(10):
            _library_film(conn, str(200 + n), f"Newer {n}", 3500 + n, days=0)
        _watching(conn, "100", user="other")
        _wished(conn, "Wanted", 2001, user="other")
        insert_user_pick(
            conn, "other", title="Their pick", tmdb_id=90_000, batch_id="2099-01-02",
            poster_url="/p.jpg",
        )  # fmt: skip

        page, recent = _rows_of(home)

        assert "movie-100" not in page["page_data"]["up_next"]
        assert sorted(recent) == ["Theirs", "Wanted"]
        assert sorted(_later(home, home=1)) == ["Theirs", "Wanted"]
        assert "tmdb-movie-90000" not in _ids(home.get(NEXT).json())

    def test_a_title_outside_the_scanned_libraries_is_in_no_answer_to_a_viewer(self, conn, home):
        _library_film(conn, "900", "Admin only", 2000, library=9)
        _watching(conn, "900")
        _wished(conn, "Admin only", 2000)
        # Neither in progress nor asked for, so only the library it is in keeps it out.
        _library_film(conn, "901", "Admin only new", 2001, library=9)

        page, recent = _rows_of(home)

        assert page["page_data"]["up_next"] == [] and page["dock"] == []
        answered = recent + _later(home, home=1) + _later(home)
        assert not {"Admin only", "Admin only new"} & set(answered)
        assert "Admin only" not in str(page)


class TestFirstPage:
    def test_it_has_the_newest_picks_best_first_and_trending_s_first_page(self, viewer, conn, tmdb):
        _played(conn, 77)
        tmdb["/movie/77/recommendations"] = []
        for tmdb_id, score in ((90_001, 2), (90_002, 9)):
            insert_user_pick(
                conn, "viewer", title=f"P{tmdb_id}", tmdb_id=tmdb_id, batch_id="2099-01-02",
                poster_url="/p.jpg", fit_score=score,
            )  # fmt: skip

        body = viewer.get(NEXT).json()

        picks = [i["tmdb_ref"] for i in body["items"] if i["reason"]["kind"] == "ai"]
        assert picks == ["tmdb-movie-90002", "tmdb-movie-90001"]
        assert "tmdb-movie-2000" in _ids(body)

    def test_picks_reach_someone_who_has_played_nothing(self, viewer, conn, tmdb):
        insert_user_pick(
            conn, "viewer", title="Own", tmdb_id=90_001, batch_id="2099-01-02", poster_url="/p.jpg"
        )

        body = viewer.get(NEXT).json()

        assert "tmdb-movie-90001" in _ids(body)
        # No line saying these are what is popular stands over their own picks, and the mix
        # beside them is still a new person's.
        assert body["personal"] is True
        assert "popular" in _reasons(body)


class TestLeftOut:
    def test_titles_marked_watched_or_rated_down_are_left_out(self, viewer, conn, tmdb):
        user = _user_id(conn)
        conn.execute(
            "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, updated_at)"
            " VALUES (?, 'movie', 2000, -1, ?)",
            (user, now_utc().isoformat()),
        )
        conn.execute(
            "INSERT INTO user_seen_titles (user_id, media_type, tmdb_id, seen_at)"
            " VALUES (?, 'movie', 2001, ?)",
            (user, now_utc().isoformat()),
        )
        conn.commit()

        ids = _ids(viewer.get(NEXT).json())

        assert "tmdb-movie-2000" not in ids and "tmdb-movie-2001" not in ids
        assert "tmdb-movie-2002" in ids
