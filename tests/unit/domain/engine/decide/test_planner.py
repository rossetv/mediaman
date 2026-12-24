"""What is searched for and when: the wanted lists, the timing after an airing, the backoff and
the capped cutoff sweep."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine import current, failures, state
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.planner import DueSearch, next_search_at
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import store, wanted
from tests.helpers.fake_engine import FakeEngine

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def _iso(when):
    return when.isoformat()


def _profile(conn, kind, cutoff):
    cur = conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES (?, ?, 'SDTV', ?, 'Remux-2160p')",
        (f"Example {kind} {cutoff}", kind, cutoff),
    )
    conn.commit()
    return cur.lastrowid


def _movie(conn, n, *, quality=None, **fields):
    mid = store.add_movie(conn, tmdb_id=700 + n, title=f"Example Film {n}", now=_iso(NOW), **fields)
    if quality is not None:
        store.add_movie_file(conn, mid, f"film-{n}.mkv", _iso(NOW), quality_name=quality)
    return mid


def _on_a_readable_disk(conn, tmp_path, monkeypatch):
    """The sweep leaves a title be whose disk it cannot read, or while no engine runs to say
    which disks a download goes through."""
    monkeypatch.setattr(current, "engine", lambda: FakeEngine(now=NOW))
    root = store.add_root_folder(conn, "movie", str(tmp_path), _iso(NOW))
    conn.execute("UPDATE engine_movies SET root_folder_id = ?, path = title", (root,))
    conn.commit()


def _units(items):
    return {i.unit: i.slots for i in items}


def test_the_lists_hold_aired_missing_episodes_and_files_below_cutoff_only(conn):
    profile = _profile(conn, "tv", "WEBDL-1080p")
    sid = store.add_series(
        conn, tmdb_id=800, title="Example Show", now=_iso(NOW), profile_id=profile
    )
    aired, soon = _iso(NOW - timedelta(days=2)), _iso(NOW + timedelta(days=2))
    store.refresh_episodes(
        conn,
        sid,
        [
            {"tmdb_episode_id": 80 + n, "season_number": s, "episode_number": e, "air_date_utc": a}
            for n, (s, e, a) in enumerate(
                [(1, 1, aired), (1, 2, soon), (1, 3, None), (1, 4, aired), (2, 1, aired),
                 (3, 1, aired), (3, 2, aired), (4, 1, aired), (5, 1, aired)]
            )
        ],
        _iso(NOW),
    )  # fmt: skip
    ep = {
        (r["season_number"], r["episode_number"]): r["id"] for r in store.list_episodes(conn, sid)
    }
    for place, quality in (((2, 1), "HDTV-720p"), ((3, 1), "HDTV-720p"), ((1, 4), "Bluray-1080p")):
        store.add_episode_file(conn, ep[place], f"{place}.mkv", _iso(NOW), quality_name=quality)
    wanted.mark_evicted(conn, "series", sid, 4, _iso(NOW))
    state.begin_grab(
        conn, tracking_id="track-5", kind="tv", title_id=sid, release_title="Example.Show.S05E01",
        origin="backlog", now=_iso(NOW), episode_ids=[ep[5, 1]],
    )  # fmt: skip
    downloading = _movie(conn, 1)
    state.begin_grab(
        conn, tracking_id="track-6", kind="movie", title_id=downloading,
        release_title="Example.Film.1.2020", origin="backlog", now=_iso(NOW), movie_id=downloading,
    )  # fmt: skip

    lists = planner.wanted_lists(conn, NOW)

    assert _units(lists.missing) == {
        Unit("tv", sid, 1): (ep[1, 1],),
        Unit("tv", sid, 3): (ep[3, 2],),
    }
    assert _units(lists.cutoff_unmet) == {Unit("tv", sid, 2): (ep[2, 1],)}
    assert lists.missing[0].last_aired == NOW - timedelta(days=2)


def test_a_cutoff_override_moves_a_movie_on_or_off_the_cutoff_unmet_list(conn):
    profile = _profile(conn, "movie", "Bluray-1080p")
    plain = _movie(conn, 1, quality="WEBDL-1080p", profile_id=profile)
    lowered = _movie(
        conn, 2, quality="WEBDL-1080p", profile_id=profile,
        profile_overrides=json.dumps({"cutoff_quality": "WEBDL-1080p"}),
    )  # fmt: skip
    lists = planner.wanted_lists(conn, NOW)
    assert _units(lists.cutoff_unmet) == {Unit("movie", plain): (plain,)}
    assert lowered not in {i.unit.title_id for i in lists.missing}


def test_a_new_episode_is_searched_at_its_steps_after_airing_then_with_backoff():
    aired = NOW
    seen, last, searches = [], None, 0
    for _ in range(15):
        due = next_search_at(aired, last_aired=aired, last_searched_at=last, searches=searches)
        seen.append((due - aired) / timedelta(hours=1))
        last, searches = due, searches + 1
    assert seen == [0.25, 0.5, 1, 2, 4, 6, 9, 12, 18, 24, 27, 30, 36, 60, 84]


@pytest.mark.parametrize(("searches", "wait"), [(1, 15), (2, 30), (3, 60), (20, 24 * 60)])
def test_the_backoff_doubles_from_a_quarter_hour_up_to_a_day(searches, wait):
    last = NOW - timedelta(days=30)
    assert next_search_at(NOW, last_searched_at=last, searches=searches) == last + wait * MINUTE


def test_a_unit_never_searched_is_due_now_and_one_that_gave_up_weekly():
    assert next_search_at(NOW) == NOW
    gave_up, last = NOW - timedelta(days=3), NOW - timedelta(days=1)
    assert next_search_at(NOW, gave_up_at=gave_up, last_searched_at=last, searches=9) == (
        last + timedelta(days=7)
    )
    assert next_search_at(NOW, pressed=True, gave_up_at=gave_up) == NOW


def _fails(conn, film, n, when):
    gid = state.begin_grab(
        conn, tracking_id=f"trk-{n}", kind="movie", title_id=film.title_id, guid=f"g-{n}",
        release_title=f"Example.Film.{n}.1080p.WEB-DL.x264-GRP", origin="backlog",
        now=_iso(when), movie_id=film.title_id, size_bytes=2_000_000_000,
    )  # fmt: skip
    state.set_grab_state(conn, gid, "queued", _iso(when))
    state.set_grab_state(conn, gid, "downloading", _iso(when))
    return failures.release_failed(
        conn, gid, "par failure", now=_iso(when), next_release=lambda unit: None
    )


def test_a_copy_that_fails_after_giving_up_leaves_the_title_a_week_before_its_next_search(conn):
    film = Unit("movie", _movie(conn, 1))
    for n in range(state.FAILURE_CAP):
        gave_up = _fails(conn, film, n, NOW)
    assert gave_up == [-1]
    day = timedelta(days=1)
    assert planner.due_searches(conn, NOW + 8 * day) == [DueSearch(film, "backlog")]

    _fails(conn, film, state.FAILURE_CAP, NOW + 8 * day)

    for later in (8, 12, 14):
        assert planner.due_searches(conn, NOW + later * day) == []
    assert planner.due_searches(conn, NOW + 15 * day) == [DueSearch(film, "backlog")]


def test_a_failure_record_holds_the_unit_back_until_its_time():
    later = NOW + timedelta(hours=3)
    assert next_search_at(NOW, not_before=later) == later


LONG_AGO = NOW - timedelta(days=400)
FILM = Unit("movie", 1)


def _next(last, **fields):
    fields.setdefault("asked_at", LONG_AGO)
    return next_search_at(NOW, last_searched_at=last, searches=20, unit=FILM, **fields)


@pytest.mark.parametrize("since", ["asked_at", "last_aired", "out_at"])
def test_a_week_after_it_is_asked_for_airs_or_comes_out_it_is_searched_weekly(since):
    last = NOW - timedelta(hours=1)

    assert _next(last, **{since: last - timedelta(days=5)}) == last + timedelta(days=1)

    first = _next(last, **{since: last - timedelta(days=6)})
    assert timedelta(days=1) <= first - last <= timedelta(days=8)
    assert _next(first, **{since: last - timedelta(days=6)}) == first + timedelta(days=7)
    # A run that comes late does not move the weekday it falls on.
    assert _next(first + timedelta(hours=5)) == first + timedelta(days=7)


def test_a_film_still_to_come_is_searched_on_its_release_date():
    out = NOW + timedelta(days=2)
    last = NOW - timedelta(days=5, hours=1)
    assert _next(last, out_at=out) == last + timedelta(days=7)
    assert _next(NOW - timedelta(hours=1), out_at=out) == out


def test_a_new_episode_of_a_show_asked_for_long_ago_keeps_its_early_steps():
    seen, last = [], None
    for searches in range(10):
        due = next_search_at(
            NOW, last_aired=NOW, last_searched_at=last, searches=searches, unit=FILM,
            asked_at=LONG_AGO,
        )  # fmt: skip
        seen.append((due - NOW) / timedelta(hours=1))
        last = due
    assert seen == [0.25, 0.5, 1, 2, 4, 6, 9, 12, 18, 24]


def test_titles_adopted_on_one_day_are_spread_over_the_week():
    last = NOW - timedelta(hours=1)
    weekdays = {
        next_search_at(
            NOW, last_searched_at=last, searches=20, unit=Unit("movie", n), asked_at=LONG_AGO
        ).weekday()
        for n in range(1, 13)
    }
    assert len(weekdays) >= 4


def test_when_a_title_was_asked_for_is_the_later_of_its_adding_and_its_last_press(conn):
    film = Unit("movie", _movie(conn, 1))
    show = _episode(conn, 804, timedelta(days=400))
    other = Unit("tv", show.title_id, 2)
    assert planner.asked_times(conn, [film])(film) == NOW
    search_state.enqueue(conn, film, "press", _iso(NOW + MINUTE))
    search_state.enqueue(conn, show, "press", _iso(NOW + 2 * MINUTE))
    search_state.enqueue(conn, other, "backlog", _iso(NOW + 3 * MINUTE))

    asked = planner.asked_times(conn, [film, show, other])

    assert asked(film) == NOW + MINUTE
    assert asked(show) == NOW + 2 * MINUTE
    assert asked(other) == NOW


def _episode(conn, tmdb, aired_ago):
    sid = store.add_series(conn, tmdb_id=tmdb, title=f"Example Show {tmdb}", now=_iso(NOW))
    store.refresh_episodes(
        conn,
        sid,
        [{"tmdb_episode_id": tmdb, "season_number": 1, "episode_number": 1,
          "air_date_utc": _iso(NOW - aired_ago)}],
        _iso(NOW),
    )  # fmt: skip
    return Unit("tv", sid, 1)


def test_due_searches_wait_for_the_first_step_after_airing_and_skip_queued_units(conn):
    just_aired = _episode(conn, 801, timedelta(minutes=10))
    new = _episode(conn, 802, timedelta(minutes=20))
    old = _episode(conn, 803, timedelta(days=400))
    queued = Unit("movie", _movie(conn, 1))
    search_state.enqueue(conn, queued, "backlog", _iso(NOW - MINUTE))

    assert planner.due_searches(conn, NOW) == [
        DueSearch(new, "new_episode"),
        DueSearch(old, "backlog"),
    ]
    assert DueSearch(just_aired, "new_episode") in planner.due_searches(conn, NOW + 5 * MINUTE)


def test_a_new_episode_does_not_wait_for_its_seasons_turn_in_the_backlog(conn):
    unit = _episode(conn, 801, timedelta(minutes=20))
    search_state.enqueue(conn, unit, "backlog", _iso(NOW - timedelta(days=2)))
    assert planner.due_searches(conn, NOW) == [DueSearch(unit, "new_episode")]

    search_state.enqueue(conn, unit, "new_episode", _iso(NOW))
    assert planner.due_searches(conn, NOW) == []


def test_the_cutoff_sweep_takes_one_an_hour_oldest_first_and_none_searched_this_week(
    conn, tmp_path, monkeypatch
):
    profile = _profile(conn, "movie", "Bluray-1080p")
    movies = [_movie(conn, n, quality="HDTV-720p", profile_id=profile) for n in range(3)]
    _on_a_readable_disk(conn, tmp_path, monkeypatch)
    for movie, ago in ((movies[0], timedelta(days=2)), (movies[1], timedelta(days=8)),
                       (movies[2], timedelta(days=9))):  # fmt: skip
        job = search_state.enqueue(conn, Unit("movie", movie), "cutoff", _iso(NOW - ago))
        conn.execute(
            "UPDATE engine_search_jobs SET started_at = created_at, finished_at = created_at"
            " WHERE id = ?",
            (job,),
        )
        conn.commit()

    assert planner.due_searches(conn, NOW) == [DueSearch(Unit("movie", movies[2]), "cutoff")]
    job = search_state.enqueue(conn, Unit("movie", movies[2]), "cutoff", _iso(NOW))
    # However long it waits, no other joins it: they would all run at once when they may.
    assert planner.due_searches(conn, NOW + 61 * MINUTE) == []
    conn.execute("UPDATE engine_search_jobs SET started_at = ? WHERE id = ?", (_iso(NOW), job))
    conn.commit()
    assert planner.due_searches(conn, NOW + 59 * MINUTE) == []
    assert planner.due_searches(conn, NOW + 61 * MINUTE) == [
        DueSearch(Unit("movie", movies[1]), "cutoff")
    ]


def test_a_cutoff_unmet_unit_is_swept_again_only_a_week_after_its_last_search(
    conn, tmp_path, monkeypatch
):
    profile = _profile(conn, "movie", "Bluray-1080p")
    unit = Unit("movie", _movie(conn, 1, quality="HDTV-720p", profile_id=profile))
    _on_a_readable_disk(conn, tmp_path, monkeypatch)
    job = search_state.enqueue(conn, unit, "cutoff", _iso(NOW - timedelta(hours=2)))
    conn.execute(
        "UPDATE engine_search_jobs SET started_at = created_at, finished_at = created_at"
        " WHERE id = ?",
        (job,),
    )
    conn.commit()
    assert planner.due_searches(conn, NOW + timedelta(days=6)) == []
    assert planner.due_searches(conn, NOW + timedelta(days=7)) == [DueSearch(unit, "cutoff")]


def test_an_episode_with_only_an_air_date_is_searched_from_the_start_of_that_day(conn):
    sid = store.add_series(conn, tmdb_id=810, title="Example Dated Show", now=_iso(NOW))
    store.refresh_episodes(
        conn,
        sid,
        [{"tmdb_episode_id": 811, "season_number": 1, "episode_number": 1,
          "air_date_utc": NOW.date().isoformat()}],
        _iso(NOW),
    )  # fmt: skip
    unit, start = Unit("tv", sid, 1), datetime(2026, 3, 1, tzinfo=UTC)
    assert planner.wanted_lists(conn, start - MINUTE).missing == ()
    assert planner.wanted_lists(conn, start).missing[0].last_aired == start
    assert planner.due_searches(conn, start + 15 * MINUTE) == [DueSearch(unit, "new_episode")]


def test_a_tick_deletes_old_finished_searches_and_keeps_the_rest(conn):
    def job(n, ago, *, finished):
        unit = Unit("movie", _movie(conn, n))
        job_id = search_state.enqueue(conn, unit, "backlog", _iso(NOW - ago))
        if finished:
            conn.execute(
                "UPDATE engine_search_jobs SET finished_at = created_at WHERE id = ?", (job_id,)
            )
        conn.commit()
        return job_id

    old_done = job(1, planner.JOB_KEPT_FOR + timedelta(days=1), finished=True)
    old_waiting = job(2, planner.JOB_KEPT_FOR + timedelta(days=1), finished=False)
    recent_done = job(3, timedelta(days=1), finished=True)

    planner.due_searches(conn, NOW)

    kept = {r[0] for r in conn.execute("SELECT id FROM engine_search_jobs")}
    assert kept == {old_waiting, recent_done}
    assert old_done not in kept


def test_a_film_not_yet_out_is_searched_weekly_until_its_release(conn):
    far, near, new = _movie(conn, 1), _movie(conn, 2), _movie(conn, 3)
    for movie, days in ((far, 30), (near, 2), (new, 30)):
        conn.execute(
            "UPDATE engine_movies SET release_date = ? WHERE id = ?",
            (_iso(NOW + timedelta(days=days)), movie),
        )
        conn.commit()
    for movie in (far, near):
        job = search_state.enqueue(conn, Unit("movie", movie), "backlog", _iso(NOW - 60 * MINUTE))
        conn.execute(
            "UPDATE engine_search_jobs SET started_at = created_at, finished_at = created_at"
            " WHERE id = ?",
            (job,),
        )
        conn.commit()

    def due(days):
        return [d.unit.title_id for d in planner.due_searches(conn, NOW + timedelta(days=days))]

    assert due(0) == [new]
    assert due(1) == [new]
    assert due(2) == [near, new]
    assert due(7) == [far, near, new]


def test_only_the_titles_asked_about_are_read(conn):
    film, other = Unit("movie", _movie(conn, 1)), Unit("movie", _movie(conn, 2))
    show = _episode(conn, 805, timedelta(days=400))
    search_state.enqueue(conn, other, "press", _iso(NOW))
    search_state.enqueue(conn, show, "press", _iso(NOW + MINUTE))

    asked = planner.asked_times(conn, [film, show])

    assert (asked(film), asked(show), asked(other)) == (NOW, NOW + MINUTE, None)
