"""The state store: one active grab per item, allowed transitions, import steps, caps."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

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


def test_a_grab_cannot_skip_from_queued_to_importing(conn, eps):
    gid = _grab(conn, episodes=eps)
    state.set_grab_state(conn, gid, "queued", LATER)
    with pytest.raises(ValueError):
        state.set_grab_state(conn, gid, "importing", LATER)
    assert state.get_grab(conn, gid)["state"] == "queued"


@pytest.mark.parametrize(
    "path",
    [("queued", "completed"), ("downloading",), ("completed",)],
    ids=["queued-completed", "sending-downloading", "sending-completed"],
)
def test_a_client_report_found_after_a_crash_moves_the_grab_on(conn, eps, path):
    gid = _grab(conn, episodes=eps)
    for step in path:
        state.set_grab_state(conn, gid, step, LATER)
    assert state.get_grab(conn, gid)["state"] == path[-1]


@pytest.mark.parametrize(
    "before", [("queued", "downloading"), ("completed",), ("completed", "importing")]
)
def test_an_import_failure_of_ours_holds_the_grab_with_its_items_and_can_resume(conn, eps, before):
    gid = _grab(conn, episodes=eps)
    for step in before:
        state.set_grab_state(conn, gid, step, NOW)
    state.set_grab_state(conn, gid, "held", LATER, error="disk full", our_fault=True)
    row = state.get_grab(conn, gid)
    assert (row["state"], row["state_since"]) == ("held", LATER)
    assert _active(conn, gid) == [1, 1]
    state.set_grab_state(conn, gid, "importing", LATER)


def test_state_since_follows_each_change_of_state(conn, eps):
    gid = _grab(conn, episodes=eps)
    assert state.get_grab(conn, gid)["state_since"] == NOW
    state.set_grab_state(conn, gid, "queued", LATER)
    assert state.get_grab(conn, gid)["state_since"] == LATER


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


def test_an_import_step_cannot_be_skipped_and_done_cannot_fail(conn, eps):
    gid = _grab(conn, episodes=eps)
    sid = state.begin_import_step(conn, gid, "/dl/a.mkv", NOW)
    with pytest.raises(ValueError):
        state.advance_import_step(conn, sid, "verified", LATER)
    for step in state.IMPORT_STEPS[1:]:
        state.advance_import_step(conn, sid, step, LATER)
    with pytest.raises(ValueError):
        state.advance_import_step(conn, sid, "failed", LATER)


T0 = "2026-01-01T10:00:00+00:00"


@pytest.fixture
def indexers(conn):
    conn.executemany(
        "INSERT INTO engine_indexers (id, name, base_url, api_key, added_at)"
        " VALUES (?, 'Example', 'https://example.invalid', 'k', ?)",
        [(4, NOW), (5, NOW)],
    )
    conn.commit()


def test_the_blocklist_matches_the_same_guid(conn):
    state.add_blocklist(conn, "tv", 1, "Rel.A", NOW, guid="g1")
    assert state.is_blocklisted(conn, "tv", "Other", guid="g1")
    assert not state.is_blocklisted(conn, "tv", "Rel.A", guid="g2")


def test_the_blocklist_matches_title_and_indexer_within_two_minutes_in_any_time_form(
    conn, indexers
):
    state.add_blocklist(conn, "tv", 1, "Rel.B", NOW, indexer_id=4, published_at=T0)
    assert state.is_blocklisted(
        conn, "tv", "Rel.B", indexer_id=4, published_at="2026-01-01T10:00:00Z"
    )
    assert state.is_blocklisted(
        conn, "tv", "Rel.B", indexer_id=4, published_at="2026-01-01T10:01:59Z"
    )
    assert state.is_blocklisted(
        conn, "tv", "Rel.B", indexer_id=4, published_at="2026-01-01T11:00:00+01:00"
    )
    assert not state.is_blocklisted(
        conn, "tv", "Rel.B", indexer_id=4, published_at="2026-01-01T10:02:01Z"
    )
    assert not state.is_blocklisted(conn, "tv", "Rel.B", indexer_id=5, published_at=T0)
    assert not state.is_blocklisted(conn, "tv", "Rel.B", published_at=T0)
    state.add_blocklist(conn, "tv", 1, "Rel.E", NOW, published_at=T0)
    assert state.is_blocklisted(conn, "tv", "Rel.E", published_at="2026-01-01T10:01:00Z")
    assert not state.is_blocklisted(conn, "tv", "Rel.E", indexer_id=4, published_at=T0)


def test_the_blocklist_is_scoped_by_kind(conn, indexers):
    state.add_blocklist(conn, "movie", 1, "Rel.C", NOW, guid="g3", indexer_id=4, published_at=T0)
    assert not state.is_blocklisted(conn, "tv", "Rel.C", guid="g3")
    assert not state.is_blocklisted(conn, "tv", "Rel.C", indexer_id=4, published_at=T0)


def test_an_entry_with_nothing_but_a_title_blocks_no_other_release(conn):
    state.add_blocklist(conn, "tv", 1, "Rel.D", NOW)
    assert not state.is_blocklisted(conn, "tv", "Rel.D")


def test_the_eighth_failure_reports_the_cap_and_a_reset_clears_it(conn):
    results = [state.record_failure(conn, "tv", 1, NOW, season_number=2) for _ in range(10)]
    assert results == [False] * 7 + [True, False, False]
    assert not state.record_failure(conn, "tv", 1, NOW, season_number=3)
    state.reset_attempts(conn, "tv", 1, LATER, season_number=2)
    row = conn.execute(
        "SELECT failures, gave_up_at, reset_at FROM engine_wanted_attempts WHERE season_number = 2"
    ).fetchone()
    assert (row["failures"], row["gave_up_at"], row["reset_at"]) == (0, None, LATER)
    assert not state.record_failure(conn, "tv", 1, NOW, season_number=2)
    again = [state.record_failure(conn, "tv", 1, NOW, season_number=2) for _ in range(7)]
    assert again[-1] is True


def test_a_reset_with_no_failures_recorded_is_kept(conn):
    state.reset_attempts(conn, "movie", 7, LATER)
    row = conn.execute("SELECT failures, reset_at FROM engine_wanted_attempts").fetchone()
    assert (row["failures"], row["reset_at"]) == (0, LATER)


def test_an_import_resets_the_failures_of_each_season_it_was_for_and_no_other(conn, eps):
    series = store.get_episode(conn, eps[0])["series_id"]
    for season in (1, 2):
        for _ in range(state.FAILURE_CAP):
            state.record_failure(conn, "tv", series, NOW, season_number=season)
    gid = state.begin_grab(
        conn, tracking_id="t1", kind="tv", title_id=series, release_title="Example.Show.S01E01",
        origin="press", now=NOW, episode_ids=[eps[0]],
    )  # fmt: skip
    for step in ("queued", "completed", "importing", "imported"):
        state.set_grab_state(conn, gid, step, LATER)
    rows = conn.execute(
        "SELECT season_number, failures, gave_up_at FROM engine_wanted_attempts ORDER BY 1"
    ).fetchall()
    assert [tuple(r) for r in rows] == [(1, 0, None), (2, state.FAILURE_CAP, NOW)]


def test_a_movie_failure_counts_under_season_minus_one(conn):
    state.record_failure(conn, "movie", 5, NOW)
    assert conn.execute("SELECT season_number FROM engine_wanted_attempts").fetchone()[0] == -1


def test_a_scan_request_for_a_planned_folder_is_coalesced(conn):
    a = state.plan_scan(conn, "1", "/tv/Show", NOW)
    assert state.plan_scan(conn, "1", "/tv/Show", LATER) == a
    assert state.plan_scan(conn, "2", "/tv/Show", NOW) != a


def test_a_request_during_a_send_plans_a_new_scan(conn):
    a = state.plan_scan(conn, "1", "/tv/Show", NOW)
    assert state.claim_scan(conn, a)
    b = state.plan_scan(conn, "1", "/tv/Show", LATER)
    assert b != a
    state.set_scan_state(conn, a, "sent", LATER)
    assert (
        conn.execute("SELECT state FROM engine_plex_scans WHERE id = ?", (b,)).fetchone()[0]
        == "planned"
    )


def test_a_scan_is_claimed_once_and_sent_only_after_a_claim(conn):
    a = state.plan_scan(conn, "1", "/tv/Show", NOW)
    with pytest.raises(ValueError):
        state.set_scan_state(conn, a, "sent", LATER)
    assert state.claim_scan(conn, a)
    assert not state.claim_scan(conn, a)
    state.set_scan_state(conn, a, "planned", LATER)
    assert state.claim_scan(conn, a)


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


# === Intent first: each write lands before it returns ===

_WRITES = {
    "open_search_job": lambda c: state.open_search_job(c, "tv", 1, "press", NOW),
    "finish_search_job": lambda c: state.finish_search_job(c, 1, "none", NOW),
    "record_candidates": lambda c: state.record_candidates(c, 1, [], NOW),
    "purge_expired_candidates": lambda c: state.purge_expired_candidates(c, NOW),
    "begin_grab": lambda c: _grab(c, "tx", movie=1),
    "set_grab_state": lambda c: state.set_grab_state(c, 1, "queued", NOW),
    "set_grab_source": lambda c: state.set_grab_source(
        c, 1, guid="g", indexer_id=1, release_title="r", now=NOW
    ),
    "fail_sending_grab": lambda c: state.fail_sending_grab(c, 1, NOW, error="x", our_fault=True),
    "fail_release": lambda c: state.fail_release(c, 1, NOW, error="x"),
    "take_back_grab": lambda c: state.take_back_grab(c, 1, NOW, client_job_id="7"),
    "hold_failed_grab": lambda c: state.hold_failed_grab(c, 1, NOW, error="x"),
    "name_kept_file": lambda c: state.name_kept_file(c, 1, "{}"),
    "drop_in_doubt": lambda c: state.drop_in_doubt(c, 1, NOW),
    "use_kept": lambda c: state.use_kept(c, 1, NOW, why="used", replace=[]),
    "hand_over": lambda c: state.hand_over(c, 1, 2, [1], NOW, why="x"),
    "ask_again": lambda c: state.ask_again(c, 1, NOW),
    "take_up": lambda c: state.take_up(c, 1, NOW),
    "put_back": lambda c: state.put_back(c, 1),
    "cancel_grab": lambda c: state.cancel_grab(c, 1, NOW, error="x"),
    "release_kept": lambda c: state.release_kept(c, 1, NOW),
    "mark_retrying": lambda c: state.mark_retrying(c, 1),
    "begin_import_step": lambda c: state.begin_import_step(c, 1, "/dl/a", NOW),
    "advance_import_step": lambda c: state.advance_import_step(c, 1, "transferring", NOW),
    "wait_import_step": lambda c: state.wait_import_step(c, 1),
    "cancel_waiting_import": lambda c: state.cancel_waiting_import(c, 1, NOW, error="x"),
    "doubt_since": lambda c: state.doubt_since(c, 1, NOW),
    "add_blocklist": lambda c: state.add_blocklist(c, "tv", 1, "r", NOW),
    "choose_release": lambda c: state.choose_release(c, 1, 0, outcome="no_space"),
    "refuse_release": lambda c: state.refuse_release(c, 1, 0, NOW, reason="x"),
    "narrow_chosen": lambda c: state.narrow_chosen(c, "tv", 1, [(1, "g")], [2]),
    "forget_chosen": lambda c: state.forget_chosen(c, "tv", 1, [(1, "g")]),
    "look_for_chosen": lambda c: state.look_for_chosen(
        c, "tv", 1, [(1, "g")], datetime.now(UTC), [state.Look()]
    ),
    "note_silent": lambda c: state.note_silent(
        c, "tv", 1, [(1, "g")], ["1 way"], datetime.now(UTC)
    ),
    "add_post": lambda c: state.add_post(c, "tv", 1, "wish-1-0", {}, "way"),
    "put_off_chosen": lambda c: state.put_off_chosen(c, "tv", 1, "wish-1-0", tries=1, after=NOW),
    "remove_blocklist": lambda c: state.remove_blocklist(c, "tv", 1),
    "unblock_reason": lambda c: state.unblock_reason(c, "tv", 1, "r"),
    "record_failure": lambda c: state.record_failure(c, "tv", 1, NOW),
    "reset_attempts": lambda c: state.reset_attempts(c, "tv", 1, NOW),
    "plan_scan": lambda c: state.plan_scan(c, "1", "/tv", NOW),
    "claim_scan": lambda c: state.claim_scan(c, 1),
    "set_scan_state": lambda c: state.set_scan_state(c, 1, "failed", NOW),
    "clear_replacements_asked_again": lambda c: state.clear_replacements_asked_again(c, "tv", 1),
}


#: Writes that land with the change their caller makes, and so are only made inside its
#: transaction.
_JOINING = {
    "end_asks": lambda c: state.end_asks(c, "movie_id = ?", (1,)),
    "count_anew": lambda c: state.count_anew(c, 1, 1, NOW),
}


def test_every_write_of_the_state_store_is_guarded():
    readers = {"get_grab", "grab_units", "is_blocklisted", "blocklist_of", "own_transaction"}
    readers |= {"replacements_asked_again", "asked_items", "asked_of", "parts_since"}
    readers |= {
        "kept_in_doubt",
        "in_doubt_by_slot",
        "chosen_releases",
        "titles_chosen_for",
        "silent_key",
        "grab_slots",
        "another_copy_of",
        "imported_since",
        "replaced_by",
        "block_reasons",
        "given_up_items",
        "import_waits",
        "doubted_since",
        "marked_for",
        "to_look_at_again",
        "waiting_for_a_person",
        "was_just_stopped",
        "wrong_copies",
    }
    public = {
        name
        for name, value in vars(state).items()
        if callable(value)
        and not name.startswith("_")
        and getattr(value, "__module__", "") == state.__name__
        and not isinstance(value, type)
    }
    assert public - readers == set(_WRITES) | set(_JOINING)


@pytest.mark.parametrize("name", sorted(_WRITES))
def test_a_write_refuses_to_join_a_transaction_the_caller_has_open(conn, name):
    conn.execute("INSERT INTO settings (key, value, updated_at) VALUES ('k', 'v', ?)", (NOW,))
    assert conn.in_transaction
    with pytest.raises(state.OpenTransactionError):
        _WRITES[name](conn)
    conn.rollback()


@pytest.mark.parametrize("name", sorted(_JOINING))
def test_a_write_that_joins_its_caller_refuses_to_run_on_its_own(conn, name):
    assert not conn.in_transaction
    with pytest.raises(state.OpenTransactionError):
        _JOINING[name](conn)


def test_a_grab_is_on_disk_for_another_connection_when_begin_grab_returns(conn, eps, db_path):
    gid = _grab(conn, episodes=eps)
    other = sqlite3.connect(db_path)
    try:
        assert other.execute("SELECT state FROM engine_grabs WHERE id = ?", (gid,)).fetchone() == (
            "sending",
        )
    finally:
        other.close()


def test_a_refused_grab_inside_a_caller_transaction_leaves_no_grab_behind(conn, eps):
    _grab(conn, "t1", episodes=[eps[0]])
    conn.execute("UPDATE engine_series SET title = 'Renamed'")
    with pytest.raises((state.GrabRefused, state.OpenTransactionError)):
        _grab(conn, "t2", episodes=[eps[0]])
    conn.commit()
    assert [r[0] for r in conn.execute("SELECT tracking_id FROM engine_grabs")] == ["t1"]


@pytest.mark.parametrize(
    "before",
    [("queued",), ("queued", "downloading"), ("completed",), ("completed", "held")],
    ids=["queued", "downloading", "completed", "held"],
)
def test_a_grab_not_yet_importing_can_be_cancelled_and_frees_its_items(conn, eps, before):
    gid = _grab(conn, episodes=eps)
    for step in before:
        state.set_grab_state(conn, gid, step, NOW)
    state.set_grab_state(conn, gid, "cancelled", LATER)
    assert _active(conn, gid) == [0, 0]


# === Events ===


def _events(conn):
    return [
        (r["kind"], r["ref"], r["reason"])
        for r in conn.execute("SELECT kind, ref, reason FROM engine_events ORDER BY id")
    ]


def test_sending_a_grab_to_the_client_writes_one_grabbed_event_with_what_it_is(conn, eps):
    gid = _grab(conn, "t1", episodes=eps, quality_name="WEBDL-1080p")
    assert _events(conn) == []
    state.set_grab_state(conn, gid, "queued", LATER)
    state.set_grab_state(conn, gid, "downloading", LATER)
    row = conn.execute("SELECT * FROM engine_events").fetchone()
    assert (row["kind"], row["ref"], row["at"], row["grab_id"]) == ("grabbed", "t1", LATER, gid)
    assert (row["title_kind"], row["tmdb_id"], row["title"]) == ("tv", 1, "Example Show")
    assert (row["episodes"], row["release_name"], row["quality"]) == (
        "[[1, 1], [1, 2]]",
        "Example.Show.S01E01",
        "WEBDL-1080p",
    )
    assert _events(conn) == [("grabbed", "t1", "")]


def test_a_held_grab_sent_again_is_grabbed_only_once(conn, eps):
    gid = _grab(conn, "t1", episodes=eps)
    state.set_grab_state(conn, gid, "held", NOW, error="disk full", our_fault=True)
    state.set_grab_state(conn, gid, "sending", NOW)
    state.set_grab_state(conn, gid, "queued", LATER)
    assert [e[0] for e in _events(conn)] == ["grabbed"]


def test_every_download_ends_in_exactly_one_terminal_event(conn, eps):
    ends = {
        "imported": ("completed", "importing"),
        "failed": ("downloading",),
        "cancelled": ("queued",),
    }
    for n, (end, path) in enumerate(ends.items()):
        series = store.add_series(conn, tmdb_id=100 + n, title=f"Show {n}", now=NOW)
        ep = store.add_episode(conn, series, 1, 1)
        gid = state.begin_grab(
            conn, tracking_id=f"x{n}", kind="tv", title_id=series, release_title="r",
            origin="press", now=NOW, episode_ids=[ep],
        )  # fmt: skip
        for step in path:
            state.set_grab_state(conn, gid, step, NOW)
        state.set_grab_state(conn, gid, end, LATER, error=None if end == "imported" else "why")
        with pytest.raises(ValueError):
            state.set_grab_state(conn, gid, end, LATER)
    terminal = [e for e in _events(conn) if e[0] != "grabbed"]
    assert terminal == [("imported", "x0", ""), ("failed", "x1", "why"), ("cancelled", "x2", "why")]


def test_an_import_that_took_the_place_of_a_file_is_a_replacement(conn, eps):
    gid = _grab(conn, "t1", episodes=eps)
    for step in ("completed", "importing"):
        state.set_grab_state(conn, gid, step, NOW)
    state.begin_import_step(conn, gid, "/dl/a.mkv", NOW, old_file_id=7)
    state.set_grab_state(conn, gid, "imported", LATER)
    assert conn.execute("SELECT replaced FROM engine_events WHERE kind = 'imported'").fetchone()[0]


def test_a_failed_send_and_a_cancelled_grab_write_their_events(conn, eps):
    gid = _grab(conn, "t1", episodes=[eps[0]])
    assert state.fail_sending_grab(conn, gid, LATER, error="client down", our_fault=True)
    assert not state.fail_sending_grab(conn, gid, LATER, error="again", our_fault=True)
    other = _grab(conn, "t2", episodes=[eps[0]])
    assert state.cancel_grab(conn, other, LATER, error="gone")
    assert not state.cancel_grab(conn, other, LATER, error="gone")
    assert _events(conn) == [("failed", "t1", "client down"), ("cancelled", "t2", "gone")]


@pytest.mark.parametrize(
    "cancel",
    [
        lambda c, gid: state.cancel_grab(c, gid, LATER, error="gone"),
        lambda c, gid: state.set_grab_state(c, gid, "cancelled", LATER),
    ],
    ids=["before it is downloaded", "from any state"],
)
def test_a_cancel_and_the_note_of_what_it_leaves_stand_or_fall_together(
    conn, eps, monkeypatch, cancel
):
    gid = _grab(conn, "t1", episodes=eps)

    def fails(_conn, _ref):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(state, "await_stopped", fails)
    with pytest.raises(sqlite3.OperationalError):
        cancel(conn, gid)
    assert state.get_grab(conn, gid)["state"] == "sending" and _events(conn) == []


def test_a_change_and_its_event_stand_or_fall_together(conn, eps):
    gid = _grab(conn, "t1", episodes=eps)
    conn.execute("DROP TABLE engine_events")
    with pytest.raises(sqlite3.OperationalError):
        state.set_grab_state(conn, gid, "failed", LATER, error="boom")
    assert state.get_grab(conn, gid)["state"] == "sending"
    assert _active(conn, gid) == [1, 1]


def test_a_refused_transition_writes_no_event(conn, eps):
    gid = _grab(conn, "t1", episodes=eps)
    with pytest.raises(ValueError):
        state.set_grab_state(conn, gid, "imported", LATER)
    assert _events(conn) == []


def test_the_search_that_reaches_the_cap_writes_one_gave_up_event(conn, eps):
    for _ in range(state.FAILURE_CAP - 1):
        assert not state.record_failure(conn, "tv", 1, NOW, season_number=1)
    assert _events(conn) == []
    assert state.record_failure(conn, "tv", 1, LATER, season_number=1)
    assert not state.record_failure(conn, "tv", 1, LATER, season_number=1)
    assert _events(conn) == [("gave_up", "search-tv-1-s1", "")]


def test_a_movie_that_gives_up_has_a_search_ref_without_a_season(conn):
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    for _ in range(state.FAILURE_CAP):
        state.record_failure(conn, "movie", movie, NOW)
    row = conn.execute("SELECT * FROM engine_events").fetchone()
    assert (row["kind"], row["ref"], row["title_kind"], row["episodes"]) == (
        "gave_up",
        "search-movie-9",
        "movie",
        "[]",
    )


def test_a_title_that_is_gone_writes_no_event_and_does_not_fail_the_change(conn, eps):
    gid = _grab(conn, "t1", episodes=eps)
    conn.execute("DELETE FROM engine_series")
    conn.commit()
    state.set_grab_state(conn, gid, "failed", LATER, error="x")
    assert state.get_grab(conn, gid)["state"] == "failed"
    assert _events(conn) == []
