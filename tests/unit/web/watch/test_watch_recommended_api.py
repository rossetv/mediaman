"""The Watch "Recommended for you" JSON: the person's own picks alone, every batch reachable,
picks marked with their library or download state, and a 200 whatever state Radarr and Sonarr
are in."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.library import catalog as catalog
from mediaman.domain.library.catalog import _arr, _discover, _library
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository import watch_library
from mediaman.web.repository.watch_progress import MarkTarget, mark_watched
from mediaman.web.routes.watch import catalog_api, recommended_api
from tests.helpers import factories
from tests.helpers.factories import (
    insert_admin_user,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)
from tests.unit.web.watch.test_watch_catalog_api import DictCache, FakeArr, FakeTmdb


# A pick without a poster is left out of the row, so a pick here has one unless a test says not.
def insert_user_pick(conn, username: str, **fields) -> int:
    return factories.insert_user_pick(conn, username, **{"poster_url": "/p.jpg", **fields})


def insert_pick(conn, **fields) -> int:
    """A pick of the viewer's own."""
    return insert_user_pick(conn, "viewer", **fields)


@pytest.fixture(autouse=True)
def _fresh_memo(monkeypatch):
    catalog.invalidate()
    monkeypatch.setattr(_library, "_tvdb", {})
    monkeypatch.setattr(_library, "_held", {})
    monkeypatch.setattr(_library, "sync", True)
    yield
    catalog.invalidate()


@pytest.fixture
def arr(monkeypatch):
    fake = FakeArr()
    monkeypatch.setattr(_arr.arr_build, "build_radarr_from_db", lambda *_a: fake)
    monkeypatch.setattr(_arr.arr_build, "build_sonarr_from_db", lambda *_a: fake)
    return fake


def _client(app_factory, conn, role: str) -> TestClient:
    insert_settings(conn, plex_libraries='["1"]')
    insert_admin_user(conn, username=role, role=role)
    client = TestClient(app_factory(recommended_api.router, conn=conn))
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, role))
    return client


@pytest.fixture
def viewer(app_factory, conn, arr):
    return _client(app_factory, conn, "viewer")


@pytest.fixture
def admin(app_factory, conn, arr):
    return _client(app_factory, conn, "admin")


def _held(conn, client) -> list[dict]:
    """The picks of batch 2020-01-01 read as an older batch: the person's newest picks leave
    out what the library holds, and these are about how a held title shows."""
    insert_pick(conn, title="Newer", tmdb_id=999, batch_id="2020-02-01")
    conn.commit()
    return _get(client, batch="2020-01-01")["items"]


def _get(client, **params) -> dict:
    resp = client.get("/api/watch/recommended", params=params)
    assert resp.status_code == 200
    return resp.json()


class TestBatches:
    def test_the_latest_batch_is_shown_and_no_stored_shared_pick_is_among_it(self, viewer, conn):
        factories.insert_suggestion(
            conn, title="Trend", category="trending", poster_url="/p.jpg", batch_id="2020-01-02"
        )
        insert_pick(conn, title="Mine", batch_id="2020-01-02")
        insert_pick(conn, title="Old", batch_id="2019-12-01")
        conn.commit()

        body = _get(viewer)

        assert body["enabled"] is True
        assert body["batch"] == "2020-01-02"
        assert [i["title"] for i in body["items"]] == ["Mine"]
        # A batch is named by its id alone: the row shows the picks as one list.
        assert body["batches"][0] == {"id": "2020-01-02"}

    def test_every_batch_is_listed_and_reachable_not_just_the_newest_four(self, viewer, conn):
        for day in range(1, 8):
            insert_pick(conn, title=f"Pick {day}", batch_id=f"2020-01-0{day}")
        conn.commit()

        body = _get(viewer, batch="2020-01-01")

        assert len(body["batches"]) == 7
        assert body["batch"] == "2020-01-01"
        assert [i["title"] for i in body["items"]] == ["Pick 1"]
        assert body["batches"][-1]["id"] == "2020-01-01"

    def test_an_unknown_batch_is_a_404(self, viewer, conn):
        insert_pick(conn, batch_id="2020-01-01")
        conn.commit()

        assert viewer.get("/api/watch/recommended", params={"batch": "nope"}).status_code == 404

    def test_no_picks_yet_is_an_empty_row(self, viewer):
        body = _get(viewer)

        assert (body["enabled"], body["batch"], body["batches"], body["items"]) == (
            True,
            None,
            [],
            [],
        )

    def test_when_recommendations_are_off_nothing_is_returned(self, viewer, conn):
        insert_pick(conn, title="Hidden", batch_id="2020-01-01")
        insert_settings(conn, suggestions_enabled="false")
        conn.commit()

        body = _get(viewer)

        assert body["enabled"] is False
        assert body["items"] == []
        assert body["batches"] == []


def _add_repeating_batches(conn) -> None:
    """Five batches whose titles come again, by id or by name, in the older ones."""

    def add(batch, *picks):
        for tmdb_id, title, extra in picks:
            insert_pick(
                conn, batch_id=batch, tmdb_id=tmdb_id, title=title, **{"year": 2020, **extra}
            )

    add("2020-01-05", (1, "A", {}), (2, "B", {}))
    add("2020-01-04", (1, "A renamed", {}), (2, "B", {"media_type": "tv"}), (3, "C", {}))
    add("2020-01-03", (1, "A", {}), (3, "C", {}))
    add("2020-01-02", (None, "c", {"year": 2021}), (None, "D", {}), (4, "B", {}))
    add("2020-01-01", (9, "D", {}), (1, "A", {}))
    conn.commit()


class TestOlderBatches:
    """Walking from a batch to the older ones, as the row does on scrolling."""

    def _walk(self, client, start: str) -> list[list[str]]:
        body = _get(client, batch=start)
        shown = [[i["title"] for i in body["items"]]]
        while body["next_batch"]:
            body = _get(client, batch=body["next_batch"], start=start)
            shown.append([i["title"] for i in body["items"]])
        return shown

    @pytest.fixture
    def picks(self, conn):
        _add_repeating_batches(conn)

    def test_no_title_comes_twice_and_a_batch_of_repeats_is_passed_over(self, viewer, picks):
        # A title with no id is the one of its name (years at most one apart); two ids, or a
        # film and a show, are two titles. The latest come in the order of the day.
        latest, *older = self._walk(viewer, "2020-01-05")
        assert [sorted(latest), *older] == [["A", "B"], ["B", "C"], ["D", "B"]]

    def test_the_walk_starts_at_the_batch_chosen_and_leaves_newer_ones_out_of_it(
        self, viewer, picks
    ):
        assert self._walk(viewer, "2020-01-03") == [["A", "C"], ["D", "B"]]

    def test_the_oldest_batch_has_none_to_go_on_with(self, viewer, picks):
        assert _get(viewer, batch="2020-01-01")["next_batch"] is None

    def test_an_unknown_start_is_a_404(self, viewer, picks):
        resp = viewer.get("/api/watch/recommended", params={"batch": "2020-01-01", "start": "nope"})

        assert resp.status_code == 404

    def test_a_viewer_learns_no_more_of_an_older_pick_than_of_one_in_its_own_batch(
        self, viewer, picks
    ):
        older = _get(viewer, batch="2020-01-04", start="2020-01-05")

        assert set(older) == set(_get(viewer))
        assert set(older["items"][0]) == set(_get(viewer)["items"][0])
        assert "refresh" not in older


class TestEveryPick:
    """All the picks at once, as the page of every pick asks for them: one list, newest first."""

    def test_every_batch_comes_in_one_list_each_title_once_where_it_is_newest(self, viewer, conn):
        _add_repeating_batches(conn)

        body = _get(viewer, flat=True)

        titles = [i["title"] for i in body["items"]]
        assert (sorted(titles[:2]), titles[2:]) == (["A", "B"], ["B", "C", "D", "B"])
        assert body["next_batch"] is None

    def test_no_more_than_the_newest_hundred_are_listed(self, viewer, conn):
        for day in range(1, 4):
            for n in range(40):
                insert_pick(
                    conn, title=f"D{day} N{n}", tmdb_id=day * 100 + n, batch_id=f"2020-01-0{day}"
                )
        conn.commit()

        titles = [i["title"] for i in _get(viewer, flat=True)["items"]]

        assert len(titles) == 100
        assert titles[0].startswith("D3") and titles[-1].startswith("D1")
        assert {t for t in titles if t.startswith("D1")} == {f"D1 N{n}" for n in range(20)}

    def test_the_spotlight_comes_with_the_list_and_the_older_picks_after_the_latest(
        self, viewer, conn
    ):
        insert_pick(conn, title="Today", tmdb_id=1, batch_id="2020-01-02")
        insert_pick(conn, title="Before", tmdb_id=2, batch_id="2020-01-01")
        conn.commit()
        _get(viewer, visit=True)

        body = _get(viewer, flat=True)

        assert body["spotlight"] is not None and body["spotlight"] == _get(viewer)["spotlight"]
        assert [i["title"] for i in body["items"]] == ["Today", "Before"]

    def test_an_own_pick_the_library_now_holds_is_left_out_whatever_its_day(self, viewer, conn):
        insert_media_item(conn, id="100", plex_rating_key="100", title="Held")
        conn.execute("UPDATE media_items SET tmdb_id = 100 WHERE id = '100'")
        insert_user_pick(conn, "viewer", title="Fresh", tmdb_id=7, batch_id="2020-01-02")
        insert_user_pick(conn, "viewer", title="Held", tmdb_id=100, batch_id="2020-01-01")
        conn.commit()

        titles = [i["title"] for i in _get(viewer, flat=True)["items"]]

        assert titles == ["Fresh"]


class TestOwnMarks:
    @pytest.fixture
    def rows(self, conn, viewer):
        insert_pick(conn, title="Mine", tmdb_id=5, batch_id="2020-01-02")
        insert_pick(conn, title="Other", tmdb_id=6, batch_id="2020-01-02")
        insert_admin_user(conn, username="cian", role="viewer")
        conn.commit()

    @staticmethod
    def _user(conn, name):
        return conn.execute("SELECT id FROM admin_users WHERE username = ?", (name,)).fetchone()[0]

    def _mark(self, conn, tmdb_id, name="viewer"):
        conn.execute(
            "INSERT INTO user_seen_titles (user_id, media_type, tmdb_id, seen_at)"
            " VALUES (?, 'movie', ?, '2026')",
            (self._user(conn, name), tmdb_id),
        )
        conn.commit()

    @pytest.mark.parametrize(("tmdb_id", "left"), [(5, ["Other"]), (6, ["Mine"])])
    def test_a_pick_marked_watched_is_gone_the_next_time(self, viewer, conn, rows, tmdb_id, left):
        self._mark(conn, tmdb_id)

        assert [i["title"] for i in _get(viewer)["items"]] == left

    def test_anothers_mark_and_rating_change_nothing(self, viewer, conn, rows):
        self._mark(conn, 5, "cian")
        conn.execute(
            "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, updated_at)"
            " VALUES (?, 'movie', 6, -2, '2026')",
            (self._user(conn, "cian"),),
        )
        conn.commit()

        cards = [(i["title"], i["level"], i["watched"]) for i in _get(viewer)["items"]]
        assert sorted(cards) == [("Mine", None, False), ("Other", None, False)]

    def test_a_pick_rated_is_gone(self, viewer, conn, rows):
        for tmdb_id in (5,):
            conn.execute(
                "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, updated_at)"
                " VALUES (?, 'movie', ?, 1, '2026')",
                (self._user(conn, "viewer"), tmdb_id),
            )
        conn.commit()

        assert [i["title"] for i in _get(viewer)["items"]] == ["Other"]


class TestCards:
    def test_a_pick_carries_its_ref_reason_and_proxied_poster(self, viewer, conn):
        rec_id = insert_pick(
            conn,
            title="Arrival",
            year=2016,
            tmdb_id=100,
            reason="Because you like quiet sci-fi",
            poster_url="https://image.tmdb.org/t/p/w500/abc.jpg",
            batch_id="2020-01-01",
        )
        conn.commit()

        (item,) = _get(viewer)["items"]

        assert item["rec_id"] is None
        assert item["ref"] == f"pick-{rec_id}"
        assert item["reason"] == "Because you like quiet sci-fi"
        assert item["kind"] == "movie"
        assert item["tmdb_id"] == 100
        assert item["year"] == 2016
        assert item["poster_url"] == "/api/watch/img/tmdb/w342/abc.jpg"
        assert item["in_library"] is False
        assert item["download_state"] is None

    def test_a_pick_without_a_poster_is_left_out_of_the_row(self, viewer, conn):
        insert_pick(conn, title="Bare", tmdb_id=200, poster_url=None, batch_id="2020-01-01")
        insert_pick(conn, title="Shown", tmdb_id=201, poster_url="/s.jpg", batch_id="2020-01-01")
        conn.commit()

        assert [i["title"] for i in _get(viewer)["items"]] == ["Shown"]

    def test_a_pick_stored_without_a_poster_takes_the_one_its_title_page_holds(
        self, viewer, conn, monkeypatch
    ):
        cache = DictCache()
        cache.store[_discover._details_key("movie", 202)] = {"poster_url": "/held.jpg"}
        monkeypatch.setattr(_discover, "_cache", lambda: cache)
        insert_pick(conn, title="Held", tmdb_id=202, poster_url=None, batch_id="2020-01-01")
        conn.commit()

        (item,) = _get(viewer)["items"]

        assert item["poster_url"] == "/api/watch/img/tmdb/w342/held.jpg"

    def test_a_pick_title_with_markup_comes_back_as_it_was_stored(self, viewer, conn):
        insert_pick(conn, title="<!--<script>", tmdb_id=101, batch_id="2020-01-01")
        conn.commit()

        (item,) = _get(viewer)["items"]

        assert item["title"] == "<!--<script>"

    def test_a_pick_the_library_holds_uses_the_library_ref(self, viewer, conn):
        insert_media_item(conn, id="100", plex_rating_key="100", title="Arrival")
        conn.execute("UPDATE media_items SET tmdb_id = 100 WHERE id = '100'")
        insert_pick(conn, title="Arrival", tmdb_id=100, batch_id="2020-01-01")
        conn.commit()

        (item,) = _held(conn, viewer)

        assert (item["ref"], item["in_library"], item["library_ref"]) == (
            "movie-100",
            True,
            "movie-100",
        )
        assert item["href"] == "/movie/arrival-100"

    def test_a_pick_the_library_holds_carries_the_viewers_own_mark(self, viewer, conn):
        for key, tmdb_id in (("42", 11), ("43", 12)):
            insert_media_item(conn, id=key, plex_rating_key=key, title=f"Film {key}")
            conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (tmdb_id, key))
            insert_pick(conn, title=f"Film {key}", tmdb_id=tmdb_id, batch_id="2020-01-01")
        insert_pick(conn, title="Elsewhere", tmdb_id=13, batch_id="2020-01-01")
        conn.commit()
        mark_watched(conn, "viewer", [MarkTarget("42", "42", None, 0)], now_utc())

        items = {i["title"]: i for i in _held(conn, viewer)}

        assert {t: (i["watched"], i["mark_key"]) for t, i in items.items()} == {
            "Film 42": (True, "42"),
            "Film 43": (False, "43"),
            "Elsewhere": (False, None),
        }

    def test_a_pick_the_library_holds_says_nothing_of_leaving(self, viewer, conn):
        for key in ("42", "43"):
            insert_media_item(conn, id=key, plex_rating_key=key, title=f"Film {key}")
            conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (int(key), key))
            insert_pick(conn, title=f"Film {key}", tmdb_id=int(key), batch_id="2020-01-01")
        execute_at = (now_utc() + timedelta(days=3)).isoformat()
        insert_scheduled_action(conn, media_item_id="42", execute_at=execute_at)

        items = {i["title"]: i for i in _held(conn, viewer)}

        assert set(items) == {"Film 42", "Film 43"}
        assert not any({"leaving_days", "keep_id"} & i.keys() for i in items.values())

    def test_a_remake_pick_is_not_the_older_library_title_it_shares_a_name_with(
        self, viewer, conn, arr
    ):
        insert_media_item(
            conn, id="1", plex_rating_key="1", title="The Thing", file_path="/m/The Thing (1982)/f"
        )
        arr.movies.append({"tmdbId": 60935, "title": "The Thing", "hasFile": True})
        insert_pick(conn, title="The Thing", year=2011, tmdb_id=60935, batch_id="2020-01-01")
        conn.commit()

        (item,) = _get(viewer)["items"]

        assert (item["in_library"], item["library_ref"]) == (False, None)

    def test_a_tv_pick_the_library_holds_but_sonarr_does_not_track_is_in_library(
        self, viewer, conn
    ):
        insert_media_item(
            conn,
            id="55",
            plex_rating_key="55",
            title="Severance S1",
            show_title="Severance",
            media_type="season",
            season_number=1,
            show_rating_key="9",
        )
        conn.execute("UPDATE media_items SET tmdb_id = 95396 WHERE id = '55'")
        insert_pick(conn, title="Severance", media_type="tv", tmdb_id=95396, batch_id="2020-01-01")
        conn.commit()

        (item,) = _held(conn, viewer)  # no TMDB token is set: still a 200

        assert (item["in_library"], item["library_ref"]) == (True, "show-9")

    def test_the_row_shares_the_library_the_discover_rows_just_read(
        self, app_factory, conn, arr, monkeypatch
    ):
        tmdb = FakeTmdb()
        monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: tmdb)
        monkeypatch.setattr(_discover, "_cache", lambda: DictCache())
        reads = []

        def library_movies(conn, libraries):
            reads.append(libraries)
            return []

        monkeypatch.setattr(watch_library, "library_movies", library_movies)
        insert_settings(conn, plex_libraries='["1"]')
        insert_admin_user(conn, username="viewer", role="viewer")
        insert_pick(conn, title="Pick", tmdb_id=100, batch_id="2020-01-01")
        conn.commit()
        client = TestClient(app_factory(recommended_api.router, catalog_api.router, conn=conn))
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "viewer"))

        assert client.get("/api/watch/discover").status_code == 200
        assert client.get("/api/watch/recommended").status_code == 200

        assert reads == [["1"]]

    def test_a_pick_without_a_tmdb_id_still_gets_a_card(self, viewer, conn):
        insert_pick(conn, title="No Id", tmdb_id=None, batch_id="2020-01-01")
        conn.commit()

        (item,) = _get(viewer)["items"]

        assert (item["title"], item["tmdb_id"]) == ("No Id", None)
        assert item["ref"].startswith("pick-")

    def test_a_pick_radarr_is_fetching_shows_its_state(self, viewer, conn, arr):
        arr.add_movie(100, "Arrival")
        insert_pick(conn, title="Arrival", tmdb_id=100, batch_id="2020-01-01")
        conn.commit()

        (item,) = _get(viewer)["items"]

        assert item["download_state"] == "queued"

    @pytest.mark.parametrize("media_type", ["movie", "tv"])
    def test_a_down_arr_stack_still_answers_200_without_badges(self, viewer, conn, arr, media_type):
        arr.down = True
        insert_pick(conn, title="Pick", media_type=media_type, tmdb_id=200, batch_id="2020-01-01")
        conn.commit()

        (item,) = _get(viewer)["items"]

        assert item["title"] == "Pick"
        assert item["download_state"] is None

    def test_radarr_and_sonarr_are_read_once_for_every_pick_of_a_request(
        self, viewer, conn, arr, monkeypatch
    ):
        reads = []
        monkeypatch.setattr(
            _arr.arr_build, "build_radarr_from_db", lambda *_a: reads.append("radarr") or arr
        )
        monkeypatch.setattr(
            _arr.arr_build, "build_sonarr_from_db", lambda *_a: reads.append("sonarr") or arr
        )
        arr.add_movie(100, "Arrival")
        insert_pick(conn, title="Arrival", tmdb_id=100, batch_id="2020-01-01")
        insert_pick(conn, title="Show", media_type="tv", tmdb_id=200, batch_id="2020-01-01")
        conn.commit()

        items = _get(viewer)["items"]

        assert sorted(reads) == ["radarr", "sonarr"]
        # The picks come in the order of the day's draw, so each is found by its title.
        states = sorted((i["title"], i["download_state"]) for i in items)
        assert states == [("Arrival", "queued"), ("Show", None)]

    def test_a_pick_sent_for_download_that_radarr_no_longer_tracks_loses_the_mark(
        self, viewer, conn, arr
    ):
        rec_id = insert_pick(
            conn, title="Gone", tmdb_id=300, downloaded_at="2020-01-01", batch_id="2020-01-01"
        )
        conn.commit()

        (item,) = _get(viewer)["items"]

        assert item["download_state"] is None
        row = conn.execute("SELECT downloaded_at FROM user_picks WHERE id = ?", (rec_id,))
        assert row.fetchone()[0] is None

    def test_a_view_outdated_by_an_invalidate_does_not_clear_the_mark(
        self, viewer, conn, arr, monkeypatch
    ):
        rec_id = insert_pick(
            conn, title="Sent", tmdb_id=300, downloaded_at="2020-01-01", batch_id="2020-01-01"
        )
        conn.commit()
        real = catalog.arr_view

        def built_then_invalidated(*args, **kwargs):
            view = real(*args, **kwargs)
            catalog.invalidate()
            return view

        monkeypatch.setattr(catalog, "arr_view", built_then_invalidated)

        (item,) = _get(viewer)["items"]

        assert item["download_state"] == "queued"
        row = conn.execute("SELECT downloaded_at FROM user_picks WHERE id = ?", (rec_id,))
        assert row.fetchone()[0] == "2020-01-01"

    def test_with_radarr_down_a_pick_sent_for_download_still_shows_queued(self, viewer, conn, arr):
        arr.down = True
        rec_id = insert_pick(
            conn, title="Sent", tmdb_id=300, downloaded_at="2020-01-01", batch_id="2020-01-01"
        )
        conn.commit()

        (item,) = _get(viewer)["items"]

        assert item["download_state"] == "queued"
        row = conn.execute("SELECT downloaded_at FROM user_picks WHERE id = ?", (rec_id,))
        assert row.fetchone()[0] == "2020-01-01"


class TestNoSharedRefresh:
    @pytest.mark.parametrize("on", ["true", "false"])
    def test_an_admin_is_told_of_no_refresh_of_shared_picks(self, admin, conn, on):
        insert_settings(conn, suggestions_enabled=on)
        conn.commit()

        assert "refresh" not in _get(admin)


def _portrait_run(conn, username: str, *, finished: bool = False, minutes_ago: int = 1) -> None:
    conn.execute(
        "INSERT INTO taste_portrait_runs (user_id, requested_by, started_at, finished_at)"
        " SELECT id, 'person', ?, ? FROM admin_users WHERE username = ?",
        (
            (now_utc() - timedelta(minutes=minutes_ago)).isoformat(),
            now_utc().isoformat() if finished else None,
            username,
        ),
    )
    conn.commit()


class TestTasteUpdating:
    """The row says whether the person's taste portrait is being made again, so it can show it
    from its first paint and follow it."""

    def test_a_portrait_being_made_is_said_with_the_picks(self, conn, viewer):
        _portrait_run(conn, "viewer")

        assert _get(viewer)["taste_updating"] is True

    def test_a_portrait_that_is_made_or_gave_up_is_not_said(self, conn, viewer):
        _portrait_run(conn, "viewer", finished=True)
        # A run nobody finished for a long while is taken for dead.
        _portrait_run(conn, "viewer", minutes_ago=24 * 60)

        assert _get(viewer)["taste_updating"] is False

    def test_another_persons_portrait_being_made_is_not_said(self, conn, viewer):
        insert_admin_user(conn, username="other", role="viewer")
        _portrait_run(conn, "other")

        assert _get(viewer)["taste_updating"] is False
