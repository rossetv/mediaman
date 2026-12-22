"""Whether a title could be downloaded again: asked ahead in a paced way and again at eviction."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, EpisodeRef, Release, TitleKey, UnknownTitle
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.eviction import copies
from mediaman.domain.eviction.copies import (
    AHEAD_PER_LINE,
    KEPT_FOR,
    SEARCH_EVERY,
    CopyResult,
    check_ahead,
    check_now,
    is_fresh,
)
from tests.helpers.factories import insert_admin_user, insert_media_item, insert_settings

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
_SHOW = TitleKey("tv", 900)


class Searches:
    """The engine's copy searches: what was asked for, and what stands in for its answer."""

    def __init__(self, engine: FakeEngine) -> None:
        self.engine = engine
        self.asked: list[tuple[int, int | None]] = []
        self.answer: bool | None = None
        self.error: Exception | None = None
        self.on_search = lambda: None
        self._real = engine.can_redownload

    def __call__(self, key: TitleKey, season: int | None = None) -> bool:
        self.on_search()
        self.asked.append((key.tmdb_id, season))
        if self.error:
            raise self.error
        return self._real(key, season) if self.answer is None else self.answer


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
def engine(monkeypatch):
    fake = FakeEngine(now=NOW)
    searches = Searches(fake)
    monkeypatch.setattr(fake, "can_redownload", searches)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return searches


def _movie(conn, engine, id="m1", tmdb_id=11, *, tracked=True, offered=True):
    """A film the engine tracks, with a release on offer unless *offered* is off."""
    if tracked:
        key = TitleKey("movie", tmdb_id)
        engine.engine.know_movie(tmdb_id, f"Film {tmdb_id}", year=2020)
        engine.engine.add_title(key)
        if offered:
            engine.engine.offer(Release(key, id, 1, "Indexer", "Film", "1080p", 10, 1))
    return _insert(conn, id, "movie", tmdb_id)


def _season(conn, engine, id="s1", season=2):
    """A season of a show the engine tracks, with a release of it on offer."""
    aired = [date(2025, 1, 1)]
    engine.engine.know_show(_SHOW.tmdb_id, "Show", tvdb_id=9900, seasons={1: aired, 2: aired})
    engine.engine.add_title(_SHOW)
    engine.engine.offer(
        Release(_SHOW, id, 1, "Indexer", "Show.S02", "1080p", 10, 1, episodes=(EpisodeRef(2, 1),))
    )
    return _insert(conn, id, "season", _SHOW.tmdb_id, season_number=season)


def _insert(conn, id, media_type, tmdb_id, **fields):
    insert_media_item(conn, id=id, plex_rating_key=id, media_type=media_type, **fields)
    conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (tmdb_id, id))
    conn.commit()
    return id


def _row(conn, id):
    row = conn.execute("SELECT * FROM copy_checks WHERE media_item_id = ?", (id,)).fetchone()
    return None if row is None else (bool(row["found"]), row["reason"])


def _now(conn, id, **kw):
    return check_now(conn, id, now=NOW, **kw)


def _ahead(conn, lines, **kw):
    return check_ahead(conn, lines, now=NOW, **kw)


# ── The moment of eviction ──


def test_a_movie_with_a_release_to_take_is_found_and_the_answer_kept(conn, engine):
    _movie(conn, engine)
    assert _now(conn, "m1") == CopyResult(True)
    assert engine.asked == [(11, None)]
    assert _row(conn, "m1") == (True, None)


def test_a_season_is_searched_by_its_show_and_season_number(conn, engine):
    _season(conn, engine)
    assert _now(conn, "s1").found
    assert engine.asked == [(_SHOW.tmdb_id, 2)]


def test_no_release_to_take_is_none_found(conn, engine):
    _movie(conn, engine, offered=False)
    assert _now(conn, "m1") == CopyResult(False, "none_found")
    assert _row(conn, "m1") == (False, "none_found")


@pytest.mark.parametrize("error", [EngineError("no answer"), ValueError("bad body")])
def test_an_error_counts_as_not_found_with_the_reason_error(conn, engine, error):
    _movie(conn, engine)
    engine.error = error
    assert _now(conn, "m1") == CopyResult(False, "error")
    assert _row(conn, "m1") == (False, "error")


def test_a_title_the_engine_forgot_during_the_search_is_not_tracked(conn, engine):
    _movie(conn, engine)
    engine.error = UnknownTitle("gone")
    assert _now(conn, "m1") == CopyResult(False, "not_tracked")


def test_the_stored_answer_is_not_trusted_at_eviction(conn, engine):
    _movie(conn, engine)
    clock = Clock()
    _now(conn, "m1", clock=clock, sleep=clock.sleep)
    engine.answer = False
    assert _now(conn, "m1", clock=clock, sleep=clock.sleep) == CopyResult(False, "none_found")
    assert len(engine.asked) == 2


def test_a_title_the_engine_does_not_track_is_not_searched(conn, engine):
    _movie(conn, engine, tracked=False)
    assert _now(conn, "m1") == CopyResult(False, "not_tracked")
    assert engine.asked == []


def test_a_season_with_no_season_number_is_not_searched(conn, engine):
    _season(conn, engine, season=None)
    assert _now(conn, "s1") == CopyResult(False, "not_tracked")
    assert engine.asked == []


def test_a_title_with_no_row_is_not_tracked(conn, engine):
    assert _now(conn, "gone") == CopyResult(False, "not_tracked")
    assert engine.asked == []


def test_a_swapped_in_copy_is_hand_picked_without_a_search(conn, engine):
    _movie(conn, engine)
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id,"
        " step, done_count, pressed_at, updated_at)"
        " VALUES ('m1', 'a', 'Film', 'm1', 'radarr', 11, 'done', 1, 'x', 'x')"
    )
    conn.commit()
    assert _now(conn, "m1") == CopyResult(False, "hand_picked")
    assert engine.asked == []


def test_a_swap_that_found_nothing_does_not_make_a_title_hand_picked(conn, engine):
    _movie(conn, engine)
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
def test_a_language_copy_of_an_episode_makes_its_season_hand_picked(conn, engine, state):
    _season(conn, engine)
    _language_copy(conn, state)
    assert _now(conn, "s1") == CopyResult(False, "hand_picked")
    assert engine.asked == []


def test_a_language_copy_that_never_came_does_not_make_a_title_hand_picked(conn, engine):
    _season(conn, engine)
    _language_copy(conn, "gone")
    assert _now(conn, "s1").found


def test_with_the_setting_off_nothing_is_searched_or_written(conn, engine):
    _movie(conn, engine)
    insert_settings(conn, evict_only_recoverable="false")
    assert _now(conn, "m1") == CopyResult(True)
    assert engine.asked == []
    assert _row(conn, "m1") is None


# ── Ahead of time ──


def test_ahead_only_the_first_five_of_a_line_are_checked(conn, engine):
    ids = [f"m{i}" for i in range(AHEAD_PER_LINE + 2)]
    for i, id in enumerate(ids):
        _movie(conn, engine, id, i + 1)
    clock = Clock()
    for _ in ids:
        _ahead(conn, [ids], clock=clock)
        clock.at += 20
    assert {i for i in ids if _row(conn, i)} == set(ids[:AHEAD_PER_LINE])


def test_ahead_searches_are_twenty_seconds_apart(conn, engine):
    for i in (1, 2):
        _movie(conn, engine, f"m{i}", i)
    clock = Clock()
    assert list(_ahead(conn, [["m1", "m2"]], clock=clock)) == ["m1"]
    clock.at += 19
    assert _ahead(conn, [["m1", "m2"]], clock=clock) == {}
    clock.at += 1
    assert list(_ahead(conn, [["m1", "m2"]], clock=clock)) == ["m2"]
    assert engine.asked == [(1, None), (2, None)]


def test_ahead_the_pace_is_shared_with_the_check_at_eviction(conn, engine):
    _movie(conn, engine, "m1", 1)
    _movie(conn, engine, "m2", 2)
    clock = Clock()
    _now(conn, "m1", clock=clock)
    assert _ahead(conn, [["m2"]], clock=clock) == {}


def test_ahead_a_title_needing_no_search_is_answered_while_the_pace_holds_the_rest(conn, engine):
    _movie(conn, engine, "m1", 1)
    _movie(conn, engine, "m2", 2)
    _movie(conn, engine, "m3", 3, tracked=False)
    clock = Clock()
    done = _ahead(conn, [["m1", "m2", "m3"]], clock=clock)
    assert done == {"m1": CopyResult(True), "m3": CopyResult(False, "not_tracked")}


def test_ahead_the_lines_are_taken_in_turn(conn, engine):
    for i in (1, 2, 3, 4):
        _movie(conn, engine, f"m{i}", i)
    clock = Clock()
    lines = [["m1", "m2"], ["m3", "m4"]]
    first = list(_ahead(conn, lines, clock=clock))
    clock.at += 20
    second = list(_ahead(conn, lines, clock=clock))
    assert first + second == ["m1", "m3"]


def test_ahead_an_answer_under_a_week_old_is_not_asked_again(conn, engine):
    _movie(conn, engine)
    _ahead(conn, [["m1"]], clock=Clock())
    clock = Clock()
    clock.at = 5000
    later = NOW + timedelta(days=6, hours=23)
    assert check_ahead(conn, [["m1"]], now=later, clock=clock) == {}
    assert len(engine.asked) == 1


def test_ahead_an_answer_a_week_old_is_asked_again(conn, engine):
    _movie(conn, engine)
    _ahead(conn, [["m1"]], clock=Clock())
    clock = Clock()
    clock.at = 5000
    later = NOW + timedelta(days=7)
    assert list(check_ahead(conn, [["m1"]], now=later, clock=clock)) == ["m1"]
    assert conn.execute("SELECT checked_at FROM copy_checks").fetchone()[0] == later.isoformat()


def test_ahead_a_failed_answer_is_tried_again_after_the_rest(conn, engine):
    _movie(conn, engine, "m1", 1)
    _movie(conn, engine, "m2", 2)
    engine.error = EngineError("slow")
    clock = Clock()
    assert _ahead(conn, [["m1", "m2"]], clock=clock) == {"m1": CopyResult(False, "error")}
    clock.at += 20
    engine.error = None
    assert list(_ahead(conn, [["m1", "m2"]], clock=clock)) == ["m2"]
    clock.at += 20
    assert _ahead(conn, [["m1", "m2"]], clock=clock) == {"m1": CopyResult(True)}


def test_ahead_with_the_setting_off_nothing_is_searched(conn, engine):
    _movie(conn, engine)
    insert_settings(conn, evict_only_recoverable="false")
    assert _ahead(conn, [["m1"]], clock=Clock()) == {}
    assert engine.asked == []
    assert _row(conn, "m1") is None


def test_ahead_an_answer_that_needs_no_search_is_asked_again_on_every_pass(conn, engine):
    _movie(conn, engine, tracked=False)
    _season(conn, engine)
    _language_copy(conn, "asked")
    clock = Clock()
    both = {"m1": CopyResult(False, "not_tracked"), "s1": CopyResult(False, "hand_picked")}
    assert _ahead(conn, [["m1", "s1"]], clock=clock) == both
    assert _ahead(conn, [["m1", "s1"]], clock=clock) == both


def test_ahead_an_answer_from_a_search_is_still_held_for_a_week(conn, engine):
    _movie(conn, engine, offered=False)
    clock = Clock()
    assert _ahead(conn, [["m1"]], clock=clock) == {"m1": CopyResult(False, "none_found")}
    clock.at += SEARCH_EVERY
    assert _ahead(conn, [["m1"]], clock=clock) == {}


def test_eviction_checks_wait_for_the_pace_one_after_another(conn, engine):
    for i in (1, 2, 3):
        _movie(conn, engine, f"m{i}", i)
    clock = Clock()
    for i in (1, 2, 3):
        _now(conn, f"m{i}", clock=clock, sleep=clock.sleep)
    assert clock.slept == [SEARCH_EVERY, SEARCH_EVERY]
    assert len(engine.asked) == 3


def test_eviction_check_after_a_pause_longer_than_the_pace_does_not_wait(conn, engine):
    _movie(conn, engine, "m1", 1)
    _movie(conn, engine, "m2", 2)
    clock = Clock()
    _now(conn, "m1", clock=clock, sleep=clock.sleep)
    clock.at += SEARCH_EVERY + 1
    _now(conn, "m2", clock=clock, sleep=clock.sleep)
    assert clock.slept == []


def test_ahead_does_not_start_a_search_while_another_is_still_running(conn, engine):
    _movie(conn, engine, "m1", 1)
    _movie(conn, engine, "m2", 2)
    clock = Clock()
    seen = []

    def while_another_is_asked():
        if not seen:
            seen.append(None)
            seen[0] = _ahead(conn, [["m2"]], clock=clock)

    engine.on_search = while_another_is_asked
    _ahead(conn, [["m1"]], clock=clock)
    assert seen == [{}]
    assert engine.asked == [(1, None)]


def test_ahead_rows_older_than_a_week_and_rows_of_gone_titles_are_dropped(conn, engine):
    _movie(conn, engine, "m1", 1)
    _movie(conn, engine, "old", 2)
    rows = [
        ("old", NOW - KEPT_FOR),
        ("fresh", NOW - KEPT_FOR + timedelta(seconds=1)),
        ("gone", NOW),
    ]
    _movie(conn, engine, "fresh", 3)
    for id, at in rows:
        conn.execute(
            "INSERT INTO copy_checks (media_item_id, checked_at, found) VALUES (?, ?, 1)",
            (id, at.isoformat()),
        )
    conn.commit()
    _ahead(conn, [["m1"]], clock=Clock())
    kept = {r[0] for r in conn.execute("SELECT media_item_id FROM copy_checks")}
    assert kept == {"m1", "fresh"}


def test_ahead_an_old_search_that_found_no_copy_is_kept_until_searched_again(conn, engine):
    _movie(conn, engine, "m1", 1)
    _movie(conn, engine, "missed", 2)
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
