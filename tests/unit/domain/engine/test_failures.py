"""A failed download: a bad release is blocklisted with its twins, counted and replaced; a fault
of ours is held and never counted; a job deleted by hand is cancelled; the cap gives up once."""

from __future__ import annotations

import logging
import sqlite3
from datetime import timedelta

import pytest

from mediaman.domain.downloads.notifications import record_download_notification
from mediaman.domain.engine import failures, state
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import store
from mediaman.shared.time import parse_iso_utc

NOW = "2026-01-01T12:00:00+00:00"
POSTED = "2025-12-31T08:00:00+00:00"
RELEASE = "Example.Show.S01E01.1080p.WEB-DL.x264-GRP"
SIZE = 2_000_000_000


@pytest.fixture
def show(conn):
    series = store.add_series(conn, tmdb_id=901, title="Example Show", now=NOW, tvdb_id=4242)
    eps = {(s, n): store.add_episode(conn, series, s, n) for s in (1, 2) for n in (1, 2)}
    return series, eps


@pytest.fixture
def indexers(conn):
    ids = [
        int(
            conn.execute(
                "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
                " VALUES (?, ?, 'x', ?)",
                (f"indexer-{n}", f"https://indexer-{n}.example.invalid", NOW),
            ).lastrowid
        )
        for n in range(2)
    ]
    conn.commit()
    return ids


def _grab(conn, series, episodes, *, indexer=None, guid="g-own", origin="press", n=0):
    gid = state.begin_grab(
        conn, tracking_id=f"trk-{n}-{guid}", kind="tv", title_id=series, release_title=RELEASE,
        origin=origin, now=NOW, episode_ids=episodes, guid=guid, indexer_id=indexer,
        size_bytes=SIZE,
    )  # fmt: skip
    state.set_grab_state(conn, gid, "queued", NOW)
    state.set_grab_state(conn, gid, "downloading", NOW)
    return gid


def _found(conn, series, *rows):
    job = state.open_search_job(conn, "tv", series, "press", NOW, season_number=1)
    state.record_candidates(
        conn,
        job,
        [
            {
                "guid": g,
                "indexer_id": i,
                "release_title": RELEASE,
                "size_bytes": SIZE,
                "published_at": p,
            }
            for g, i, p in rows
        ],
        NOW,
    )


def _failures(conn, season=1):
    row = conn.execute(
        "SELECT failures, gave_up_at FROM engine_wanted_attempts WHERE season_number = ?",
        (season,),
    ).fetchone()
    return (0, None) if row is None else (row["failures"], row["gave_up_at"])


def _blocklisted_guids(conn):
    return {r["guid"] for r in conn.execute("SELECT guid FROM engine_blocklist")}


def _retry_searches(conn):
    return [
        (r["title_id"], r["season_number"])
        for r in conn.execute("SELECT * FROM engine_search_jobs WHERE reason = 'retry'")
    ]


def test_a_bad_release_is_blocklisted_with_its_twin_counted_once_and_replaced(conn, show, indexers):
    series, eps = show
    a, b = indexers
    _found(
        conn,
        series,
        ("g-own", a, POSTED),
        ("g-twin", b, "2025-12-31T08:00:40+00:00"),
        ("g-repost", b, "2026-01-01T08:00:00+00:00"),
    )
    gid = _grab(conn, series, [eps[(1, 1)]], indexer=a)
    asked = []

    gave_up = failures.release_failed(conn, gid, "par failure", now=NOW, next_release=asked.append)

    assert gave_up == []
    assert state.get_grab(conn, gid)["state"] == "failed"
    assert _blocklisted_guids(conn) == {"g-own", "g-twin"}
    assert state.is_blocklisted(conn, "tv", RELEASE, indexer_id=a, published_at=POSTED)
    assert _failures(conn) == (1, None)
    assert asked == [Unit("tv", series, 1)]
    assert _retry_searches(conn) == []


def test_a_failure_reported_twice_is_counted_and_blocklisted_once(conn, show, indexers):
    series, eps = show
    gid = _grab(conn, series, [eps[(1, 1)]], indexer=indexers[0])
    asked = []
    failures.release_failed(conn, gid, "par failure", now=NOW, next_release=asked.append)

    again = failures.release_failed(conn, gid, "par failure", now=NOW, next_release=asked.append)

    assert again is None
    assert _failures(conn) == (1, None)
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 1
    assert len(asked) == 1


def test_a_failed_replacement_is_blocklisted_and_replaced_but_never_counted(conn, show):
    series, eps = show
    gid = _grab(conn, series, [eps[(1, 1)]], origin="upgrade")
    asked = []

    failures.release_failed(conn, gid, "unpack failure", now=NOW, next_release=asked.append)

    assert _blocklisted_guids(conn) == {"g-own"}
    assert _failures(conn) == (0, None)
    assert asked == [Unit("tv", series, 1)]


def test_a_pack_over_two_seasons_counts_once_for_each(conn, show):
    series, eps = show
    gid = _grab(conn, series, [eps[(1, 1)], eps[(1, 2)], eps[(2, 1)]])

    failures.release_failed(conn, gid, "health check", now=NOW)

    assert (_failures(conn, 1), _failures(conn, 2)) == ((1, None), (1, None))
    assert sorted(_retry_searches(conn)) == [(series, 1), (series, 2)]


def test_with_no_next_release_or_one_that_raises_a_retry_search_is_queued(conn, show):
    series, eps = show
    gid = _grab(conn, series, [eps[(1, 1)]])

    def broken(_unit):
        raise RuntimeError("indexer down")

    failures.release_failed(conn, gid, "par failure", now=NOW, next_release=broken)

    assert _retry_searches(conn) == [(series, 1)]


def test_the_eighth_failure_gives_up_once_mails_and_grabs_nothing_in_its_place(conn, show):
    series, eps = show
    record_download_notification(
        conn, email="viewer@example.invalid", title="Example Show", media_type="tv",
        service="sonarr", tvdb_id=4242, season_number=1,
    )  # fmt: skip
    conn.commit()
    asked = []
    for n in range(state.FAILURE_CAP - 1):
        gid = _grab(conn, series, [eps[(1, 1)]], n=n)
        failures.release_failed(conn, gid, "par failure", now=NOW, next_release=asked.append)
    owed = "SELECT gave_up_at FROM download_notifications"
    assert conn.execute(owed).fetchone()[0] is None

    last = _grab(conn, series, [eps[(1, 1)]], n=99)
    gave_up = failures.release_failed(conn, last, "par failure", now=NOW, next_release=asked.append)

    assert gave_up == [1]
    assert _failures(conn) == (state.FAILURE_CAP, NOW)
    assert len(asked) == state.FAILURE_CAP - 1
    assert _retry_searches(conn) == []
    assert conn.execute(owed).fetchone()[0] is not None


def test_only_downloads_that_arrived_count_towards_giving_up_and_its_one_mail(conn, show):
    series, eps = show
    record_download_notification(
        conn, email="viewer@example.invalid", title="Example Show", media_type="tv",
        service="sonarr", tvdb_id=4242, season_number=1,
    )  # fmt: skip
    conn.commit()
    gave_up = []
    for n in range(2 * state.FAILURE_CAP):
        gid = _grab(conn, series, [eps[(1, 1)]], n=n)
        gave_up.append(failures.release_failed(conn, gid, "par FAILURE", now=NOW, dead=n % 2 == 0))

    assert gave_up == [[]] * (2 * state.FAILURE_CAP - 1) + [[1]]
    assert _failures(conn) == (state.FAILURE_CAP, NOW)
    owed = "SELECT COUNT(*) FROM download_notifications WHERE gave_up_at IS NOT NULL"
    assert conn.execute(owed).fetchone()[0] == 1


def test_a_fault_of_ours_holds_without_blocklist_or_count_and_tells_once(conn, show, caplog):
    series, eps = show
    gid = _grab(conn, series, [eps[(1, 1)]])
    state.set_grab_state(conn, gid, "completed", NOW)
    caplog.set_level(logging.WARNING, logger=failures.__name__)

    for _ in range(2):
        state.set_grab_state(conn, gid, "importing", NOW)
        assert failures.hold(conn, gid, "the disk is full", now=NOW)

    row = state.get_grab(conn, gid)
    assert (row["state"], row["our_fault"], row["last_error"]) == ("held", 1, "the disk is full")
    assert _blocklisted_guids(conn) == set()
    assert _failures(conn) == (0, None)
    assert len([r for r in caplog.records if "held" in r.getMessage()]) == 1
    assert failures.held_problems(conn) == (f"{RELEASE} is held: the disk is full",)


def _import_another_copy(conn, series, episodes):
    gid = _grab(conn, series, episodes, guid="g-two", n=1)
    state.set_grab_state(conn, gid, "completed", NOW)
    state.set_grab_state(conn, gid, "importing", NOW)
    for episode in episodes:
        store.record_episode_file(conn, [episode], f"{episode}.mkv", NOW)
    state.set_grab_state(conn, gid, "imported", NOW)


def test_a_queued_grab_can_be_held(conn, show):
    series, eps = show
    gid = state.begin_grab(
        conn, tracking_id="trk-queued", kind="tv", title_id=series, release_title=RELEASE,
        origin="press", now=NOW, episode_ids=[eps[(1, 1)]],
    )  # fmt: skip
    state.set_grab_state(conn, gid, "queued", NOW)

    assert failures.hold(conn, gid, "the script failed", now=NOW)

    assert failures.held_problems(conn) == (f"{RELEASE} is held: the script failed",)


def test_a_job_deleted_by_hand_is_cancelled_with_no_blocklist_or_count(conn, show):
    series, eps = show
    gid = _grab(conn, series, [eps[(1, 1)]])

    assert failures.job_deleted(conn, gid, now=NOW)

    assert state.get_grab(conn, gid)["state"] == "cancelled"
    assert _blocklisted_guids(conn) == set()
    assert _failures(conn) == (0, None)
    _grab(conn, series, [eps[(1, 1)]], n=1)  # its episode is free again


def test_a_job_deleted_by_hand_leaves_its_season_waiting_before_the_next_search(conn, show):
    series, eps = show
    gid = _grab(conn, series, [eps[(1, 1)]])
    later = "2026-01-01T13:00:00+00:00"

    failures.job_deleted(conn, gid, now=later)

    progress = search_state.search_progress(conn, Unit("tv", series, 1))
    due = planner.next_search_at(
        parse_iso_utc(later),
        last_searched_at=progress.last_searched_at,
        searches=progress.searches,
    )
    assert due == parse_iso_utc(later) + planner.BACKOFF_FIRST


def test_a_job_deleted_after_it_finished_is_left_as_it_is(conn, show):
    series, eps = show
    gid = _grab(conn, series, [eps[(1, 1)]])
    state.set_grab_state(conn, gid, "completed", NOW)

    assert not failures.job_deleted(conn, gid, now=NOW)
    assert state.get_grab(conn, gid)["state"] == "completed"


def test_a_failure_after_giving_up_asks_for_no_next_release_and_queues_no_search(conn, show):
    series, eps = show
    for n in range(state.FAILURE_CAP):
        failures.release_failed(conn, _grab(conn, series, [eps[(1, 1)]], n=n), "bad", now=NOW)
    conn.execute("DELETE FROM engine_search_jobs")
    conn.commit()
    asked = []

    weekly = _grab(conn, series, [eps[(1, 1)]], n=99)
    failures.release_failed(conn, weekly, "par failure", now=NOW, next_release=asked.append)

    assert asked == []
    assert _retry_searches(conn) == []


def _events(conn):
    return [
        (r["kind"], r["ref"], r["retrying"], r["reason"])
        for r in conn.execute("SELECT * FROM engine_events WHERE kind != 'grabbed' ORDER BY id")
    ]


def test_a_failure_is_an_event_flagged_retrying_when_the_next_release_was_grabbed(conn, show):
    series, eps = show
    gid = _grab(conn, series, [eps[(1, 1)]], n=1)

    def grab_next(unit):
        _grab(conn, series, [eps[(1, 1)]], n=2)

    failures.release_failed(conn, gid, "par failure", now=NOW, next_release=grab_next)

    assert _events(conn) == [("failed", "trk-1-g-own", 1, "par failure")]


def test_a_failure_with_only_a_retry_search_queued_is_not_flagged_retrying(conn, show):
    series, eps = show
    gid = _grab(conn, series, [eps[(1, 1)]], n=1)
    failures.release_failed(conn, gid, "par failure", now=NOW)
    assert _events(conn) == [("failed", "trk-1-g-own", 0, "par failure")]


def test_the_failure_that_gives_up_writes_failed_then_gave_up_for_its_season(conn, show):
    series, eps = show
    for n in range(state.FAILURE_CAP):
        gid = _grab(conn, series, [eps[(1, 1)], eps[(1, 2)]], n=n)
        failures.release_failed(conn, gid, "par failure", now=NOW)
    last = _events(conn)[-2:]
    assert [e[0] for e in last] == ["failed", "gave_up"]
    assert last[1][1] == f"trk-{state.FAILURE_CAP - 1}-g-own"
    row = conn.execute("SELECT episodes FROM engine_events WHERE kind = 'gave_up'").fetchone()
    assert row[0] == "[[1, 1], [1, 2]]"
    assert len([e for e in _events(conn) if e[0] == "gave_up"]) == 1


def test_a_job_deleted_by_hand_is_a_cancelled_event_with_the_reason(conn, show):
    series, eps = show
    gid = _grab(conn, series, [eps[(1, 1)]])
    failures.job_deleted(conn, gid, now=NOW)
    assert _events(conn) == [("cancelled", "trk-0-g-own", 0, failures.DELETED_BY_HAND)]


def test_a_locked_database_while_flagging_retrying_still_reports_what_gave_up(
    conn, show, monkeypatch, caplog
):
    series, eps = show
    for n in range(state.FAILURE_CAP - 1):
        failures.release_failed(conn, _grab(conn, series, [eps[(1, 1)]], n=n), "par", now=NOW)
    last = _grab(conn, series, [eps[(1, 1)]], n=99)

    def locked(conn, grab_id):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(state, "mark_retrying", locked)
    with caplog.at_level(logging.WARNING):
        gave_up = failures.release_failed(conn, last, "par failure", now=NOW)

    assert gave_up == [1]
    assert "database is locked" in caplog.text


def test_a_failure_reads_no_kept_release_of_another_name(conn, show, indexers, monkeypatch):
    # A long show keeps thousands of releases; reading each one holds up every other request.
    series, eps = show
    a, b = indexers
    _found(conn, series, ("g-own", a, POSTED), ("g-twin", b, POSTED))
    job = state.open_search_job(conn, "tv", series, "press", NOW, season_number=1)
    others = [
        {"guid": f"g-{n}", "indexer_id": a, "release_title": f"Example.Show.S01E{n}-OTHER"}
        for n in range(50)
    ]
    state.record_candidates(conn, job, others, NOW)
    gid = _grab(conn, series, [eps[(1, 1)]], indexer=a)
    read = []
    parse = failures.parse_release
    monkeypatch.setattr(failures, "parse_release", lambda *args: read.append(args) or parse(*args))

    failures.release_failed(conn, gid, "par failure", now=NOW, next_release=lambda unit: None)

    assert _blocklisted_guids(conn) == {"g-own", "g-twin"}
    assert len(read) == 2


# --- the wait after downloads that ended with nothing blamed --------------------------------


def _day(number: float) -> str:
    return (parse_iso_utc(NOW) + timedelta(days=number)).isoformat()


def _sent(conn, series, episodes, at):
    (number,) = conn.execute("SELECT COUNT(*) FROM engine_grabs").fetchone()
    gid = state.begin_grab(
        conn, tracking_id=f"wait-{number}", kind="tv", title_id=series, release_title=RELEASE,
        origin="retry", now=at, episode_ids=episodes, client_job_id="7",
    )  # fmt: skip
    for step in ("queued", "downloading", "completed", "importing"):
        state.set_grab_state(conn, gid, step, at)
    return gid


def _ends(conn, series, episodes, at):
    failures.blameless(conn, _sent(conn, series, episodes, at), "verify_failed: x", now=at)


def _waits(conn, series, episodes, at):
    gid = _sent(conn, series, episodes, at)
    waits = failures.next_waits(conn, gid, now=at)
    failures.blameless(conn, gid, "verify_failed: x", now=at)
    return waits


def test_another_episode_that_comes_in_does_not_begin_the_wait_of_one_that_fails_anew(conn, show):
    series, eps = show
    for number in range(2):
        _ends(conn, series, [eps[1, 1]], _day(number / 10))
        good = _sent(conn, series, [eps[1, 2]], _day(number / 10))
        state.set_grab_state(conn, good, "imported", _day(number / 10 + 0.05))
    assert _waits(conn, series, [eps[1, 1]], _day(0.3))
    assert not _waits(conn, series, [eps[1, 2]], _day(0.3))


@pytest.mark.parametrize("begins", ["it came in", "a person asked"])
def test_the_wait_of_an_episode_begins_anew_once(conn, show, begins):
    series, eps = show
    for number in range(4):
        _ends(conn, series, [eps[1, 1]], _day(number / 10))
    if begins == "it came in":
        good = _sent(conn, series, [eps[1, 1]], _day(0.5))
        state.set_grab_state(conn, good, "imported", _day(0.5))
    else:
        with state.own_transaction(conn):
            state.count_anew(conn, series, 1, _day(0.5))
    asked = [_waits(conn, series, [eps[1, 1]], _day(0.6 + n / 10)) for n in range(3)]
    assert asked == [False, False, True]


def test_a_pack_counts_for_each_episode_it_holds(conn, show):
    series, eps = show
    for number in range(2):
        _ends(conn, series, [eps[1, 1], eps[1, 2]], _day(number / 10))
    assert _waits(conn, series, [eps[1, 2]], _day(0.3))
    assert not _waits(conn, series, [eps[2, 1]], _day(0.3))


def test_a_wait_noted_while_the_clock_was_ahead_holds_nothing_back(conn, show):
    series, eps = show
    for number in range(2):
        _ends(conn, series, [eps[1, 1]], _day(300 + number))
    assert not _waits(conn, series, [eps[1, 1]], _day(1))
