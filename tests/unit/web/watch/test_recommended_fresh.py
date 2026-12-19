"""The latest picks feel fresh on each visit: one shown large at the top that changes from
visit to visit, those made since the visit before marked new and first, and the rest in an
order of the day that holds all that day."""

from __future__ import annotations

import itertools
from datetime import UTC, date, datetime, timedelta

import pytest

from mediaman.domain.library import catalog as catalog
from mediaman.domain.library.catalog import _arr, _library
from mediaman.web.repository.recommended_visits import choose_spotlight
from mediaman.web.routes.watch import recommended_api
from tests.helpers.factories import insert_suggestion
from tests.unit.web.watch.test_watch_catalog_api import FakeArr
from tests.unit.web.watch.test_watch_recommended_api import (
    _client,
    _get,
    insert_user_pick,
)

START = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
MADE = "2026-12-14T09:00:00+00:00"


class _Clock:
    def __init__(self, monkeypatch):
        self.now = START
        clock = self

        class _Today(date):
            @classmethod
            def today(cls):
                return clock.now.date()

        monkeypatch.setattr(recommended_api, "now_utc", lambda: clock.now)
        monkeypatch.setattr(recommended_api, "date", _Today)

    def step(self, **by):
        self.now += timedelta(**by)


@pytest.fixture
def clock(monkeypatch):
    return _Clock(monkeypatch)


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


@pytest.fixture
def viewer(app_factory, conn, arr):
    return _client(app_factory, conn, "viewer")


def _picks(conn, count, batch="2026-12-14", made=MADE, first_id=100):
    for i in range(count):
        insert_user_pick(
            conn,
            "viewer",
            title=f"Pick {i}",
            tmdb_id=first_id + i,
            batch_id=batch,
            created_at=made,
            backdrop_url="https://image.tmdb.org/t/p/original/wide.jpg",
            trailer_key="dQw4w9WgXcQ",
        )


def _visit(client):
    return _get(client, visit="true")


def _titles(body):
    return [i["title"] for i in body["items"]]


def _user_id(conn):
    return conn.execute("SELECT id FROM admin_users WHERE username = 'viewer'").fetchone()[0]


class TestChooseSpotlight:
    def test_the_last_one_is_never_chosen_again(self):
        assert choose_spotlight(["a", "b"], "a", {}) == "b"

    def test_one_never_shown_comes_before_one_shown(self):
        assert choose_spotlight(["a", "b", "c"], None, {"a": "2026-12-01"}) == "b"

    def test_of_those_shown_the_one_shown_longest_ago_comes_first(self):
        shown = {"a": "2026-12-03", "b": "2026-12-01", "c": "2026-12-02"}
        assert choose_spotlight(["a", "b", "c"], None, shown) == "b"

    def test_with_only_the_last_one_left_it_is_shown_again(self):
        assert choose_spotlight(["a"], "a", {}) == "a"

    def test_with_no_candidate_none_is_shown(self):
        assert choose_spotlight([], "a", {}) is None


class TestSpotlight:
    def test_each_visit_shows_another_pick_first_with_its_art(self, viewer, conn, clock):
        _picks(conn, 3)

        tops = []
        for _ in range(4):
            body = _visit(viewer)
            first = body["items"][0]
            assert body["spotlight"] == first["pick_ref"]
            assert first["spotlight"] is True
            assert first["backdrop_url"] == "/api/watch/img/tmdb/w1280/wide.jpg"
            assert first["trailer_key"] == "dQw4w9WgXcQ"
            tops.append(first["title"])
            clock.step(hours=2)

        assert all(a != b for a, b in itertools.pairwise(tops))
        # Every pick has its turn before any comes round again.
        assert len(set(tops[:3])) == 3

    def test_a_pick_rated_or_sent_for_download_is_never_put_at_the_top(
        self, viewer, conn, clock, arr
    ):
        insert_user_pick(conn, "viewer", title="Rated", tmdb_id=1, created_at=MADE)
        insert_user_pick(conn, "viewer", title="Fetched", tmdb_id=2, created_at=MADE)
        arr.movies.append({"tmdbId": 2, "title": "Fetched", "hasFile": False})
        insert_user_pick(conn, "viewer", title="Free", tmdb_id=3, created_at=MADE)
        conn.execute(
            "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, updated_at)"
            " VALUES (?, 'movie', 1, 1, '2026')",
            (_user_id(conn),),
        )
        conn.commit()

        assert _visit(viewer)["items"][0]["title"] == "Free"
        clock.step(hours=2)
        # Free is the only one left: it stays at the top rather than none.
        second = _visit(viewer)
        assert [i["title"] for i in second["items"] if i.get("spotlight")] == ["Free"]

    def test_a_show_sonarr_has_or_a_title_that_cannot_be_fetched_is_never_put_at_the_top(
        self, viewer, conn, clock, arr, monkeypatch
    ):
        insert_user_pick(conn, "viewer", title="Added", media_type="tv", tmdb_id=1, created_at=MADE)
        # Unmonitored, so it has no download state: only being tracked marks it.
        arr.series.append({"tmdbId": 1, "tvdbId": 71, "title": "Added", "monitored": False})
        insert_user_pick(conn, "viewer", title="No TMDB", tmdb_id=None, created_at=MADE)
        insert_user_pick(conn, "viewer", title="Free", tmdb_id=3, created_at=MADE)

        tops = []
        for _ in range(3):
            tops.append(_visit(viewer)["items"][0]["title"])
            clock.step(hours=2)
        assert tops == ["Free"] * 3

        # With Radarr not set up, no film can be fetched, so none is put there.
        monkeypatch.setattr(_arr.arr_build, "build_radarr_from_db", lambda *_a: None)
        catalog.invalidate()
        assert _visit(viewer)["spotlight"] is None

    def test_reading_the_picks_again_in_a_visit_keeps_its_spotlight(self, viewer, conn, clock):
        _picks(conn, 3)
        top = _visit(viewer)["spotlight"]

        clock.step(minutes=5)
        assert _get(viewer)["spotlight"] == top
        assert _get(viewer)["items"][0]["pick_ref"] == top

    def test_reading_the_picks_before_any_visit_shows_none_at_the_top(self, viewer, conn, clock):
        _picks(conn, 3)

        assert _get(viewer)["spotlight"] is None


class TestTopPicks:
    def test_five_of_her_own_still_to_be_decided_are_shown_large_the_spotlight_first(
        self, viewer, conn, clock
    ):
        _picks(conn, 7)
        insert_suggestion(
            conn,
            title="Shared",
            tmdb_id=50,
            batch_id="2026-12-14",
            created_at=MADE,
            poster_url="/p.jpg",
            backdrop_url="https://image.tmdb.org/t/p/original/wide.jpg",
        )
        conn.execute(
            "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, updated_at)"
            " VALUES (?, 'movie', 101, 1, '2026')",
            (_user_id(conn),),
        )
        conn.commit()

        body = _visit(viewer)
        tops = body["top_picks"]
        by_ref = {i["pick_ref"]: i for i in body["items"]}

        assert len(tops) == 5 and tops[0] == body["spotlight"]
        assert "Shared" not in [i["title"] for i in body["items"]]
        places = [[i["pick_ref"] for i in body["items"]].index(r) for r in tops]
        assert places == sorted(places)
        assert "Pick 1" not in [by_ref[r]["title"] for r in tops]
        assert all(by_ref[r]["own"] and by_ref[r]["backdrop_url"] for r in tops)
        assert not any(i.get("backdrop_url") for i in body["items"] if i["pick_ref"] not in tops)

    def test_with_none_in_the_spotlight_none_are_shown_large(self, viewer, conn, clock):
        _picks(conn, 3)

        assert _get(viewer)["top_picks"] == []


class TestNewPicks:
    def test_a_pick_made_and_shown_during_a_visit_is_not_new_on_the_next(self, viewer, conn, clock):
        _picks(conn, 3)
        _visit(viewer)
        clock.step(minutes=5)
        insert_user_pick(
            conn,
            "viewer",
            title="Made while here",
            tmdb_id=900,
            batch_id="2026-12-14",
            created_at=clock.now.isoformat(),
        )
        clock.step(minutes=1)
        # The row read again once the new picks are in.
        assert "Made while here" in _titles(_get(viewer))
        clock.step(hours=3)

        assert not any(i.get("new") for i in _visit(viewer)["items"])

    def test_nothing_is_new_on_the_first_visit(self, viewer, conn, clock):
        _picks(conn, 3)

        assert not any(i.get("new") for i in _visit(viewer)["items"])

    def test_a_visit_after_days_of_idle_reads_takes_new_from_the_last_read(
        self, viewer, conn, clock
    ):
        _picks(conn, 3)
        _visit(viewer)
        clock.step(days=1)
        _visit(viewer)
        clock.step(hours=1)
        insert_user_pick(
            conn, "viewer", title="Shown", tmdb_id=900, created_at=clock.now.isoformat()
        )
        # A screen left open re-reads the picks, for two days and until a minute ago.
        for _ in range(12):
            clock.step(hours=4)
            _get(viewer)
        clock.step(minutes=1)
        insert_user_pick(
            conn, "viewer", title="Fresh", tmdb_id=901, created_at=clock.now.isoformat()
        )
        clock.step(minutes=1)

        assert {i["title"] for i in _visit(viewer)["items"] if i.get("new")} == {"Fresh"}

    def test_a_pick_made_since_the_last_visit_is_new_first_and_stays_new_through_the_visit(
        self, viewer, conn, clock
    ):
        _picks(conn, 10)
        _visit(viewer)
        clock.step(hours=3)
        for i, name in enumerate(("Fresh A", "Fresh B")):
            insert_user_pick(
                conn,
                "viewer",
                title=name,
                tmdb_id=900 + i,
                batch_id="2026-12-14",
                created_at=(clock.now - timedelta(hours=1)).isoformat(),
            )
        clock.step(hours=3)

        body = _visit(viewer)
        rest = [i["title"] for i in body["items"] if not i.get("spotlight")]
        new = {i["title"] for i in body["items"] if i.get("new")}
        assert new == {"Fresh A", "Fresh B"}
        assert set(rest[: len(new - {body["items"][0]["title"]})]) <= new

        # Read again, or come back within the sitting: still new.
        clock.step(minutes=10)
        assert {i["title"] for i in _get(viewer)["items"] if i.get("new")} == new
        assert {i["title"] for i in _visit(viewer)["items"] if i.get("new")} == new

        # A visit after the sitting has ended: seen before, so no longer new.
        clock.step(hours=2)
        assert not any(i.get("new") for i in _visit(viewer)["items"])


class TestOrderOfTheDay:
    def test_the_order_holds_all_day_and_changes_the_next(self, viewer, conn, clock):
        _picks(conn, 10)

        morning = _titles(_get(viewer))
        clock.step(hours=5)
        assert _titles(_get(viewer)) == morning
        clock.step(days=1)
        tomorrow = _titles(_get(viewer))

        assert sorted(tomorrow) == sorted(morning)
        assert tomorrow != morning
        assert morning != [f"Pick {i}" for i in range(10)]

    def test_the_rest_stay_in_place_when_one_is_rated_away(self, viewer, conn, clock):
        _picks(conn, 8)
        before = _titles(_get(viewer))
        conn.execute(
            "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, updated_at)"
            " VALUES (?, 'movie', 103, -2, '2026')",
            (_user_id(conn),),
        )
        conn.commit()

        assert _titles(_get(viewer)) == [t for t in before if t != "Pick 3"]

    def test_a_stored_shared_pick_is_never_shown_and_an_own_pick_rated_leaves_the_pool(
        self, viewer, conn, clock
    ):
        _picks(conn, 4)
        for i in range(3):
            insert_suggestion(
                conn,
                title=f"Shared {i}",
                tmdb_id=500 + i,
                batch_id="2026-12-14",
                created_at=MADE,
                poster_url="/p.jpg",
            )
        conn.execute(
            "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, updated_at)"
            " VALUES (?, 'movie', 101, -1, '2026')",
            (_user_id(conn),),
        )
        conn.commit()

        titles = _titles(_get(viewer))

        assert sorted(titles) == ["Pick 0", "Pick 2", "Pick 3"]

    def test_an_older_batch_keeps_its_order_with_nothing_new_or_on_top(self, viewer, conn, clock):
        _picks(conn, 6, batch="2026-11-01", made="2026-11-01T09:00:00+00:00")
        _picks(conn, 2, first_id=300)
        _visit(viewer)
        clock.step(hours=3)
        _visit(viewer)

        older = _get(viewer, batch="2026-11-01")

        assert _titles(older) == [f"Pick {i}" for i in range(6)]
        assert older["spotlight"] is None
        assert not any(i.get("new") or i.get("spotlight") for i in older["items"])


def _fit_pick(conn, title, tmdb_id, fit_score=None, made=MADE, **fields):
    return insert_user_pick(
        conn,
        "viewer",
        title=title,
        tmdb_id=tmdb_id,
        batch_id="2026-12-14",
        created_at=made,
        fit_score=fit_score,
        backdrop_url="https://image.tmdb.org/t/p/original/wide.jpg",
        **fields,
    )


def _rate(conn, title, level, tmdb_id):
    conn.execute(
        "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, title, updated_at)"
        " VALUES (?, 'movie', ?, ?, ?, '2026')",
        (_user_id(conn), tmdb_id, level, title),
    )
    conn.commit()


def _ranks(body) -> dict[str, int]:
    return {i["title"]: i["fit"] for i in body["items"]}


class TestBestFit:
    def test_each_pick_is_ranked_by_its_fit_what_they_did_with_it_and_the_median(
        self, viewer, conn, clock
    ):
        # Rated titles a pick was made because of, not picks themselves.
        _rate(conn, "Loved Film", 2, 801)
        _rate(conn, "Hated Film", -2, 802)
        _fit_pick(conn, "Hated", 1, 5, because_of='["Hated Film"]')
        _fit_pick(conn, "Unscored", 2)
        opened = _fit_pick(conn, "Opened", 3, 4)
        _fit_pick(conn, "Loved", 4, 4, because_of='["loved film"]')
        _fit_pick(conn, "Other", 5, 5)
        conn.execute(
            "INSERT INTO user_pick_opens (pick_id, opened_at) VALUES (?, ?)", (opened, MADE)
        )
        conn.commit()

        # Unscored stands at the median of 5, 4, 4 and 5: 4.5. Opened and Loved rise to 5
        # above it, Hated falls to 4 below it.
        for body in (_get(viewer), _get(viewer, flat="true")):
            ranks = _ranks(body)
            assert sorted(ranks.values()) == [1, 2, 3, 4, 5]
            assert (ranks["Unscored"], ranks["Hated"]) == (4, 5)

    def test_a_pick_new_to_them_ranks_above_a_slightly_better_fit(self, viewer, conn, clock):
        _fit_pick(conn, "Older", 1, 5)
        _visit(viewer)
        clock.step(hours=3)
        _fit_pick(conn, "Fresh", 2, 4, made=(clock.now - timedelta(hours=1)).isoformat())
        clock.step(hours=3)

        assert _ranks(_visit(viewer)) == {"Fresh": 1, "Older": 2}

    def test_the_picks_shown_large_are_the_five_that_fit_best(self, viewer, conn, clock):
        for n in range(8):
            _fit_pick(conn, f"Fit {n}", 10 + n, n)

        for _ in range(3):
            body = _visit(viewer)
            by_ref = {i["pick_ref"]: i["title"] for i in body["items"]}
            assert {by_ref[r] for r in body["top_picks"]} == {f"Fit {n}" for n in range(3, 8)}
            clock.step(hours=2)

    def test_the_fit_score_and_its_evidence_never_reach_the_page(self, viewer, conn, clock):
        _fit_pick(conn, "Scored", 1, 7, fit_parts='{"parts": {"lane": [2, "secret evidence"]}}')

        for body in (_visit(viewer), _get(viewer, flat="true")):
            [item] = body["items"]
            assert not {"fit_score", "fit_parts", "because_of", "opened"} & set(item)
            assert item["fit"] == 1 and "secret evidence" not in str(body)

    def test_a_pick_has_the_same_rank_in_its_row_and_in_the_list_of_every_pick(
        self, viewer, conn, clock
    ):
        _fit_pick(conn, "Latest Low", 1, 2)
        insert_user_pick(
            conn,
            "viewer",
            title="Old Best",
            tmdb_id=2,
            batch_id="2026-10-01",
            created_at="2026-10-01T09:00:00+00:00",
            fit_score=9,
        )

        every = _ranks(_get(viewer, flat="true"))
        assert every == {"Old Best": 1, "Latest Low": 2}
        row = _get(viewer)
        assert _ranks(row) == {"Latest Low": 2}
        assert _ranks(_get(viewer, batch=row["next_batch"], start=row["batch"])) == {"Old Best": 1}

    def test_a_pick_new_to_them_counts_as_new_when_the_spotlight_is_chosen(
        self, viewer, conn, clock
    ):
        for n in range(5):
            _fit_pick(conn, f"Five {n}", 10 + n, 5)
        _visit(viewer)
        clock.step(hours=3)
        _fit_pick(conn, "Fresh", 2, 4, made=(clock.now - timedelta(hours=1)).isoformat())
        clock.step(hours=3)

        assert _visit(viewer)["items"][0]["title"] == "Fresh"
