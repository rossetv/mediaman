"""Whether a title could be downloaded again: asked ahead in a paced way and again at eviction."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import requests

from mediaman.services.eviction import copies
from mediaman.services.eviction.copies import (
    AHEAD_PER_LINE,
    KEPT_FOR,
    SEARCH_EVERY,
    CopyResult,
    check_ahead,
    check_now,
    is_fresh,
)
from mediaman.services.infra import SafeHTTPError
from tests.helpers.factories import insert_admin_user, insert_media_item, insert_settings

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)


def _release(guid="g1", **fields):
    return {"guid": guid, "indexerId": 3, "downloadAllowed": True, **fields}


class FakeArr:
    def __init__(self, releases=(), error=None):
        self.releases = list(releases)
        self.error = error
        self.asked: list[dict] = []

    def find_releases(self, **ids):
        self.asked.append(ids)
        if self.error:
            raise self.error
        return self.releases


class Clock:
    def __init__(self):
        self.at = 1000.0
        self.slept: list[float] = []

    def __call__(self):
        return self.at

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.at += seconds


@pytest.fixture(autouse=True)
def _fresh_pace(monkeypatch):
    monkeypatch.setattr(copies, "_last_search", None)


@pytest.fixture
def arr(monkeypatch, conn):
    insert_settings(conn, radarr_url="http://r", radarr_api_key="k")
    fake = FakeArr([_release()])
    monkeypatch.setattr(copies, "build_radarr_from_db", lambda c, s: fake)
    monkeypatch.setattr(copies, "build_sonarr_from_db", lambda c, s: fake)
    return fake


def _movie(conn, id="m1", radarr_id=11):
    return insert_media_item(
        conn, id=id, plex_rating_key=id, media_type="movie", radarr_id=radarr_id
    )


def _season(conn, id="s1", sonarr_id=21, season=2):
    return insert_media_item(
        conn,
        id=id,
        plex_rating_key=id,
        media_type="season",
        sonarr_id=sonarr_id,
        season_number=season,
    )


def _row(conn, id):
    row = conn.execute("SELECT * FROM copy_checks WHERE media_item_id = ?", (id,)).fetchone()
    return None if row is None else (bool(row["found"]), row["reason"])


def _now(conn, id, **kw):
    return check_now(conn, id, secret_key="s", now=NOW, **kw)


def _ahead(conn, lines, **kw):
    return check_ahead(conn, lines, secret_key="s", now=NOW, **kw)


# ── The moment of eviction ──


def test_a_movie_with_a_release_to_take_is_found_and_the_answer_kept(conn, arr):
    _movie(conn)
    assert _now(conn, "m1") == CopyResult(True)
    assert arr.asked == [{"movieId": 11}]
    assert _row(conn, "m1") == (True, None)


def test_a_season_is_searched_by_its_series_and_season_number(conn, arr):
    _season(conn)
    assert _now(conn, "s1").found
    assert arr.asked == [{"seriesId": 21, "seasonNumber": 2}]


@pytest.mark.parametrize(
    "releases",
    [
        [],
        [_release(downloadAllowed=False)],
        [_release(rejected=True, rejections=["Unknown quality profile"])],
    ],
)
def test_no_release_that_could_be_grabbed_is_none_found(conn, arr, releases):
    _movie(conn)
    arr.releases = releases
    assert _now(conn, "m1") == CopyResult(False, "none_found")
    assert _row(conn, "m1") == (False, "none_found")


def test_a_release_refused_only_for_the_file_there_now_still_counts(conn, arr):
    _movie(conn)
    arr.releases = [_release(rejected=True, rejections=["Not an upgrade for existing file"])]
    assert _now(conn, "m1").found


@pytest.mark.parametrize(
    "error",
    [
        requests.Timeout("slow"),
        SafeHTTPError(500, "", "http://r/api"),
        ValueError("bad body"),
    ],
)
def test_an_error_counts_as_not_found_with_the_reason_error(conn, arr, error):
    _movie(conn)
    arr.error = error
    assert _now(conn, "m1") == CopyResult(False, "error")
    assert _row(conn, "m1") == (False, "error")


def test_a_title_the_service_answers_404_for_is_not_in_arr(conn, arr):
    _movie(conn)
    arr.error = SafeHTTPError(404, "", "http://r/api")
    assert _now(conn, "m1") == CopyResult(False, "not_in_arr")


def test_the_stored_answer_is_not_trusted_at_eviction(conn, arr):
    _movie(conn)
    clock = Clock()
    _now(conn, "m1", clock=clock, sleep=clock.sleep)
    arr.releases = []
    assert _now(conn, "m1", clock=clock, sleep=clock.sleep) == CopyResult(False, "none_found")
    assert len(arr.asked) == 2


@pytest.mark.parametrize(
    "fields",
    [{"radarr_id": None}, {"radarr_id": None, "sonarr_id": 5}],
)
def test_a_movie_the_service_does_not_know_is_not_in_arr_without_a_search(conn, arr, fields):
    insert_media_item(conn, id="m1", plex_rating_key="m1", media_type="movie", **fields)
    assert _now(conn, "m1") == CopyResult(False, "not_in_arr")
    assert arr.asked == []


def test_a_season_with_no_season_number_is_not_in_arr(conn, arr):
    insert_media_item(
        conn, id="s1", plex_rating_key="s1", media_type="season", sonarr_id=4, season_number=None
    )
    assert _now(conn, "s1") == CopyResult(False, "not_in_arr")
    assert arr.asked == []


def test_a_title_with_no_row_is_not_in_arr(conn, arr):
    assert _now(conn, "gone") == CopyResult(False, "not_in_arr")
    assert arr.asked == []


def test_a_service_that_is_not_set_up_is_not_in_arr(conn, arr, monkeypatch):
    _movie(conn)
    monkeypatch.setattr(copies, "build_radarr_from_db", lambda c, s: None)
    assert _now(conn, "m1") == CopyResult(False, "not_in_arr")


def test_a_swapped_in_copy_is_hand_picked_without_a_search(conn, arr):
    _movie(conn)
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id,"
        " step, done_count, pressed_at, updated_at)"
        " VALUES ('m1', 'a', 'Film', 'm1', 'radarr', 11, 'done', 1, 'x', 'x')"
    )
    conn.commit()
    assert _now(conn, "m1") == CopyResult(False, "hand_picked")
    assert arr.asked == []


def test_a_swap_that_found_nothing_does_not_make_a_title_hand_picked(conn, arr):
    _movie(conn)
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id,"
        " step, done_count, pressed_at, updated_at)"
        " VALUES ('m1', 'a', 'Film', 'm1', 'radarr', 11, 'waiting', 0, 'x', 'x')"
    )
    conn.commit()
    assert _now(conn, "m1").found


def _language_copy(conn, state, *, rating_key="e1", season_key="s1", scope="episode"):
    insert_admin_user(conn, username="a")
    conn.execute(
        "INSERT INTO language_copies (username, rating_key, season_key, scope, language, service,"
        " arr_id, release_languages, quality, asked_at, state)"
        " VALUES ('a', ?, ?, ?, 'fr', 'sonarr', 21, '[]', 'HD', 'x', ?)",
        (rating_key, season_key, scope, state),
    )
    conn.commit()


@pytest.mark.parametrize("state", ["asked", "ready", "lacks"])
def test_a_language_copy_of_an_episode_makes_its_season_hand_picked(conn, arr, state):
    _season(conn)
    _language_copy(conn, state)
    assert _now(conn, "s1") == CopyResult(False, "hand_picked")
    assert arr.asked == []


def test_a_language_copy_that_never_came_does_not_make_a_title_hand_picked(conn, arr):
    _season(conn)
    _language_copy(conn, "gone")
    assert _now(conn, "s1").found


def test_with_the_setting_off_nothing_is_searched_or_written(conn, arr):
    _movie(conn)
    insert_settings(conn, evict_only_recoverable="false")
    assert _now(conn, "m1") == CopyResult(True)
    assert arr.asked == []
    assert _row(conn, "m1") is None


# ── Ahead of time ──


def test_ahead_only_the_first_five_of_a_line_are_checked(conn, arr):
    ids = [f"m{i}" for i in range(AHEAD_PER_LINE + 2)]
    for i, id in enumerate(ids):
        _movie(conn, id, radarr_id=i + 1)
    clock = Clock()
    for _ in ids:
        _ahead(conn, [ids], clock=clock)
        clock.at += 20
    assert {i for i in ids if _row(conn, i)} == set(ids[:AHEAD_PER_LINE])


def test_ahead_searches_are_twenty_seconds_apart(conn, arr):
    for i in (1, 2):
        _movie(conn, f"m{i}", radarr_id=i)
    clock = Clock()
    assert list(_ahead(conn, [["m1", "m2"]], clock=clock)) == ["m1"]
    clock.at += 19
    assert _ahead(conn, [["m1", "m2"]], clock=clock) == {}
    clock.at += 1
    assert list(_ahead(conn, [["m1", "m2"]], clock=clock)) == ["m2"]
    assert [a["movieId"] for a in arr.asked] == [1, 2]


def test_ahead_the_pace_is_shared_with_the_check_at_eviction(conn, arr):
    _movie(conn, "m1", radarr_id=1)
    _movie(conn, "m2", radarr_id=2)
    clock = Clock()
    _now(conn, "m1", clock=clock)
    assert _ahead(conn, [["m2"]], clock=clock) == {}


def test_ahead_a_title_needing_no_search_is_answered_while_the_pace_holds_the_rest(conn, arr):
    _movie(conn, "m1", radarr_id=1)
    _movie(conn, "m2", radarr_id=2)
    insert_media_item(conn, id="m3", plex_rating_key="m3", media_type="movie", radarr_id=None)
    clock = Clock()
    done = _ahead(conn, [["m1", "m2", "m3"]], clock=clock)
    assert done == {"m1": CopyResult(True), "m3": CopyResult(False, "not_in_arr")}


def test_ahead_the_lines_are_taken_in_turn(conn, arr):
    for i in (1, 2, 3, 4):
        _movie(conn, f"m{i}", radarr_id=i)
    clock = Clock()
    lines = [["m1", "m2"], ["m3", "m4"]]
    first = list(_ahead(conn, lines, clock=clock))
    clock.at += 20
    second = list(_ahead(conn, lines, clock=clock))
    assert first + second == ["m1", "m3"]


def test_ahead_an_answer_under_a_week_old_is_not_asked_again(conn, arr):
    _movie(conn)
    _ahead(conn, [["m1"]], clock=Clock())
    clock = Clock()
    clock.at = 5000
    later = NOW + timedelta(days=6, hours=23)
    assert check_ahead(conn, [["m1"]], secret_key="s", now=later, clock=clock) == {}
    assert len(arr.asked) == 1


def test_ahead_an_answer_a_week_old_is_asked_again(conn, arr):
    _movie(conn)
    _ahead(conn, [["m1"]], clock=Clock())
    clock = Clock()
    clock.at = 5000
    later = NOW + timedelta(days=7)
    assert list(check_ahead(conn, [["m1"]], secret_key="s", now=later, clock=clock)) == ["m1"]
    assert conn.execute("SELECT checked_at FROM copy_checks").fetchone()[0] == later.isoformat()


def test_ahead_a_failed_answer_is_tried_again_after_the_rest(conn, arr):
    _movie(conn, "m1", radarr_id=1)
    _movie(conn, "m2", radarr_id=2)
    arr.error = requests.Timeout("slow")
    clock = Clock()
    assert _ahead(conn, [["m1", "m2"]], clock=clock) == {"m1": CopyResult(False, "error")}
    clock.at += 20
    arr.error = None
    assert list(_ahead(conn, [["m1", "m2"]], clock=clock)) == ["m2"]
    clock.at += 20
    assert _ahead(conn, [["m1", "m2"]], clock=clock) == {"m1": CopyResult(True)}


def test_ahead_with_the_setting_off_nothing_is_searched(conn, arr):
    _movie(conn)
    insert_settings(conn, evict_only_recoverable="false")
    assert _ahead(conn, [["m1"]], clock=Clock()) == {}
    assert arr.asked == []
    assert _row(conn, "m1") is None


def test_ahead_an_answer_that_needs_no_search_is_asked_again_on_every_pass(conn, arr):
    insert_media_item(conn, id="m1", plex_rating_key="m1", media_type="movie", radarr_id=None)
    _season(conn)
    _language_copy(conn, "asked")
    clock = Clock()
    both = {"m1": CopyResult(False, "not_in_arr"), "s1": CopyResult(False, "hand_picked")}
    assert _ahead(conn, [["m1", "s1"]], clock=clock) == both
    assert _ahead(conn, [["m1", "s1"]], clock=clock) == both


def test_ahead_a_404_from_a_search_holds_its_week_so_the_rest_of_the_line_is_checked(conn, arr):
    _movie(conn, "a", radarr_id=1)
    _movie(conn, "b", radarr_id=2)
    arr.error = SafeHTTPError(404, "", "http://r/api")
    clock = Clock()
    assert _ahead(conn, [["a", "b"]], clock=clock) == {"a": CopyResult(False, "not_in_arr")}
    arr.error = None
    clock.at += SEARCH_EVERY
    assert _ahead(conn, [["a", "b"]], clock=clock) == {"b": CopyResult(True)}


def test_ahead_an_answer_from_a_search_is_still_held_for_a_week(conn, arr):
    _movie(conn)
    arr.releases = []
    clock = Clock()
    assert _ahead(conn, [["m1"]], clock=clock) == {"m1": CopyResult(False, "none_found")}
    clock.at += SEARCH_EVERY
    assert _ahead(conn, [["m1"]], clock=clock) == {}


def test_a_key_that_cannot_be_read_is_an_error_not_not_in_arr(conn, arr, monkeypatch):
    _movie(conn)
    monkeypatch.setattr(copies, "build_radarr_from_db", lambda c, s: None)
    monkeypatch.setattr(copies, "arr_key_unreadable", lambda c, service, s: service == "radarr")
    assert _now(conn, "m1") == CopyResult(False, "error")


def test_ahead_a_key_that_cannot_be_read_is_tried_again_on_the_next_pass(conn, arr, monkeypatch):
    _movie(conn)
    monkeypatch.setattr(copies, "build_radarr_from_db", lambda c, s: None)
    monkeypatch.setattr(copies, "arr_key_unreadable", lambda c, service, s: True)
    clock = Clock()
    assert _ahead(conn, [["m1"]], clock=clock) == {"m1": CopyResult(False, "error")}
    monkeypatch.setattr(copies, "build_radarr_from_db", lambda c, s: arr)
    assert _ahead(conn, [["m1"]], clock=clock) == {"m1": CopyResult(True)}


def test_eviction_checks_wait_for_the_pace_one_after_another(conn, arr):
    for i in (1, 2, 3):
        _movie(conn, f"m{i}", radarr_id=i)
    clock = Clock()
    for i in (1, 2, 3):
        _now(conn, f"m{i}", clock=clock, sleep=clock.sleep)
    assert clock.slept == [SEARCH_EVERY, SEARCH_EVERY]
    assert len(arr.asked) == 3


def test_eviction_check_after_a_pause_longer_than_the_pace_does_not_wait(conn, arr):
    _movie(conn, "m1", radarr_id=1)
    _movie(conn, "m2", radarr_id=2)
    clock = Clock()
    _now(conn, "m1", clock=clock, sleep=clock.sleep)
    clock.at += SEARCH_EVERY + 1
    _now(conn, "m2", clock=clock, sleep=clock.sleep)
    assert clock.slept == []


def test_ahead_does_not_start_a_search_while_another_is_still_running(conn, arr):
    _movie(conn, "m1", radarr_id=1)
    _movie(conn, "m2", radarr_id=2)
    clock = Clock()
    seen = []
    find = arr.find_releases

    def find_while_another_is_asked(**ids):
        if not seen:
            seen.append(_ahead(conn, [["m2"]], clock=clock))
        return find(**ids)

    arr.find_releases = find_while_another_is_asked
    _ahead(conn, [["m1"]], clock=clock)
    assert seen == [{}]
    assert arr.asked == [{"movieId": 1}]


def test_ahead_rows_older_than_a_week_and_rows_of_gone_titles_are_dropped(conn, arr):
    _movie(conn, "m1", radarr_id=1)
    _movie(conn, "old", radarr_id=2)
    rows = [
        ("old", NOW - KEPT_FOR),
        ("fresh", NOW - KEPT_FOR + timedelta(seconds=1)),
        ("gone", NOW),
    ]
    _movie(conn, "fresh", radarr_id=3)
    for id, at in rows:
        conn.execute(
            "INSERT INTO copy_checks (media_item_id, checked_at, found) VALUES (?, ?, 1)",
            (id, at.isoformat()),
        )
    conn.commit()
    _ahead(conn, [["m1"]], clock=Clock())
    kept = {r[0] for r in conn.execute("SELECT media_item_id FROM copy_checks")}
    assert kept == {"m1", "fresh"}


def test_ahead_an_old_search_that_found_no_copy_is_kept_until_searched_again(conn, arr):
    _movie(conn, "m1", radarr_id=1)
    _movie(conn, "missed", radarr_id=2)
    conn.execute(
        "INSERT INTO copy_checks (media_item_id, checked_at, found, reason)"
        " VALUES ('missed', ?, 0, 'none_found')",
        ((NOW - KEPT_FOR * 3).isoformat(),),
    )
    conn.commit()

    _ahead(conn, [["m1"]], clock=Clock())

    kept = {r[0] for r in conn.execute("SELECT media_item_id FROM copy_checks")}
    assert kept == {"m1", "missed"}


def test_an_answer_is_fresh_until_it_is_exactly_a_week_old(conn):
    assert is_fresh(NOW - KEPT_FOR + timedelta(seconds=1), NOW)
    assert not is_fresh(NOW - KEPT_FOR, NOW)
    assert is_fresh(NOW, NOW)
