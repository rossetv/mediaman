"""The state store: one active grab per item, allowed transitions, import steps, caps."""

from __future__ import annotations

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.library import store

NOW = "2026-01-01T12:00:00+00:00"
LATER = "2026-01-02T12:00:00+00:00"


def _grab(conn, tracking_id="t1", episodes=(), movie=None, **kw):
    return state.begin_grab(
        conn,
        tracking_id=tracking_id,
        kind="movie" if movie else "tv",
        title_id=1,
        release_title="Example.Show.S01E01",
        origin="press",
        now=NOW,
        episode_ids=episodes,
        movie_id=movie,
        **kw,
    )


@pytest.fixture
def eps(conn):
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    return [store.add_episode(conn, series, 1, n) for n in (1, 2)]


def _active(conn, grab_id):
    return [
        r["active"]
        for r in conn.execute("SELECT active FROM engine_grab_items WHERE grab_id = ?", (grab_id,))
    ]


def test_a_grab_starts_sending_with_active_items(conn, eps):
    gid = _grab(conn, episodes=eps, guid="g1")
    assert state.get_grab(conn, gid)["state"] == "sending"
    assert state.get_grab(conn, gid)["guid"] == "g1"
    assert _active(conn, gid) == [1, 1]


def test_a_second_grab_for_an_active_episode_is_refused_and_writes_nothing(conn, eps):
    _grab(conn, "t1", episodes=[eps[0]])
    with pytest.raises(state.GrabRefused):
        _grab(conn, "t2", episodes=[eps[1], eps[0]])
    assert conn.execute("SELECT COUNT(*) FROM engine_grabs").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM engine_grab_items").fetchone()[0] == 1


def test_a_second_grab_for_an_active_movie_is_refused(conn):
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    _grab(conn, "t1", movie=movie)
    with pytest.raises(state.GrabRefused):
        _grab(conn, "t2", movie=movie)


def test_a_failed_grab_frees_its_items_for_a_new_grab(conn, eps):
    gid = _grab(conn, "t1", episodes=eps)
    state.set_grab_state(conn, gid, "failed", LATER, error="boom", our_fault=True)
    row = state.get_grab(conn, gid)
    assert (row["state"], row["last_error"], row["our_fault"]) == ("failed", "boom", 1)
    assert _active(conn, gid) == [0, 0]
    _grab(conn, "t2", episodes=eps)


def test_a_held_grab_keeps_its_items(conn, eps):
    gid = _grab(conn, episodes=eps)
    state.set_grab_state(conn, gid, "held", LATER)
    assert _active(conn, gid) == [1, 1]


def test_a_grab_walks_to_imported_and_not_backwards(conn, eps):
    gid = _grab(conn, episodes=eps)
    for step in ("queued", "downloading", "completed", "importing", "imported"):
        state.set_grab_state(conn, gid, step, LATER, client_job_id="job")
    assert state.get_grab(conn, gid)["client_job_id"] == "job"
    with pytest.raises(ValueError):
        state.set_grab_state(conn, gid, "queued", LATER)


def test_a_grab_cannot_skip_to_completed(conn, eps):
    gid = _grab(conn, episodes=eps)
    with pytest.raises(ValueError):
        state.set_grab_state(conn, gid, "completed", LATER)
    assert state.get_grab(conn, gid)["state"] == "sending"


def test_unknown_values_are_refused(conn, eps):
    gid = _grab(conn, episodes=eps)
    with pytest.raises(ValueError):
        state.set_grab_state(conn, gid, "paused", LATER)
    with pytest.raises(ValueError):
        state.begin_grab(
            conn, tracking_id="t2", kind="tv", title_id=1, release_title="r", origin="bogus",
            now=NOW, episode_ids=[eps[0]],
        )  # fmt: skip
    with pytest.raises(ValueError):
        state.open_search_job(conn, "tv", 1, "whim", NOW)
    with pytest.raises(ValueError):
        state.set_scan_state(conn, 1, "lost", NOW)


def test_import_steps_only_go_forward_or_to_failed(conn, eps):
    gid = _grab(conn, episodes=eps)
    sid = state.begin_import_step(conn, gid, "/dl/a.mkv", NOW, target_path="/tv/a.mkv")
    step = lambda: conn.execute(  # noqa: E731
        "SELECT step FROM engine_import_steps WHERE id = ?", (sid,)
    ).fetchone()[0]
    assert step() == "planned"
    state.advance_import_step(conn, sid, "transferring", LATER)
    with pytest.raises(ValueError):
        state.advance_import_step(conn, sid, "planned", LATER)
    state.advance_import_step(conn, sid, "failed", LATER, error="disk full")
    assert step() == "failed"
    with pytest.raises(ValueError):
        state.advance_import_step(conn, sid, "done", LATER)


def test_the_blocklist_matches_by_guid_or_title_indexer_and_time(conn):
    state.add_blocklist(conn, "tv", 1, "Rel.A", NOW, guid="g1", published_at="p1")
    state.add_blocklist(conn, "tv", 1, "Rel.B", NOW, indexer_id=None, published_at="p2")
    assert state.is_blocklisted(conn, "Other", guid="g1")
    assert state.is_blocklisted(conn, "Rel.B", published_at="p2")
    assert not state.is_blocklisted(conn, "Rel.B", published_at="p3")
    assert not state.is_blocklisted(conn, "Rel.A", guid="g2", published_at="p9")
    assert not state.is_blocklisted(conn, "Unknown")


def test_the_eighth_failure_reports_the_cap_and_a_reset_clears_it(conn):
    results = [state.record_failure(conn, "tv", 1, NOW, season_number=2) for _ in range(8)]
    assert results == [False] * 7 + [True]
    assert not state.record_failure(conn, "tv", 1, NOW, season_number=3)
    state.reset_attempts(conn, "tv", 1, LATER, season_number=2)
    row = conn.execute(
        "SELECT failures, gave_up_at, reset_at FROM engine_wanted_attempts WHERE season_number = 2"
    ).fetchone()
    assert (row["failures"], row["gave_up_at"], row["reset_at"]) == (0, None, LATER)
    assert not state.record_failure(conn, "tv", 1, NOW, season_number=2)


def test_a_movie_failure_counts_under_season_minus_one(conn):
    state.record_failure(conn, "movie", 5, NOW)
    assert conn.execute("SELECT season_number FROM engine_wanted_attempts").fetchone()[0] == -1


def test_a_scan_request_for_a_planned_folder_is_coalesced(conn):
    a = state.plan_scan(conn, "1", "/tv/Show", NOW)
    assert state.plan_scan(conn, "1", "/tv/Show", LATER) == a
    assert state.plan_scan(conn, "2", "/tv/Show", NOW) != a
    state.set_scan_state(conn, a, "sent", LATER)
    assert state.plan_scan(conn, "1", "/tv/Show", LATER) != a


def test_candidates_are_stored_and_expire(conn):
    job = state.open_search_job(conn, "tv", 1, "press", NOW, season_number=1)
    n = state.record_candidates(
        conn,
        job,
        [
            {"guid": "g", "release_title": "r", "parsed": {"a": 1}},
            {"guid": "h", "release_title": "s"},
        ],
        expires_at=LATER,
    )
    assert n == 2
    assert state.purge_expired_candidates(conn, NOW) == 0
    assert state.purge_expired_candidates(conn, LATER) == 2
