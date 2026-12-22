"""Carrying mediaman's arr-keyed rows over to the engine's ids, once, and never losing a row."""

from __future__ import annotations

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.library import store
from mediaman.domain.engine.migrate import id_map
from mediaman.domain.engine.migrate import rekey as rekey_module
from mediaman.domain.engine.migrate.rekey import RekeyRefused, problems, rekey, undo_rekey

NOW = "2026-02-01T12:00:00+00:00"


@pytest.fixture
def ids(conn):
    """Two films whose arr and engine ids cross, and a show with two episodes and a file."""
    films = [store.add_movie(conn, tmdb_id=t, title=f"Film {t}", now=NOW) for t in (11, 12)]
    show = store.add_series(conn, tmdb_id=21, title="Example Show", now=NOW)
    eps = [store.add_episode(conn, show, 1, n) for n in (1, 2)]
    efile = store.add_episode_file(conn, eps, "Season 1/one.mkv", NOW)
    id_map.record(conn, "radarr", "movie", films[1], films[0])
    id_map.record(conn, "radarr", "movie", films[0], films[1])
    id_map.record(conn, "sonarr", "series", 70, show)
    id_map.record(conn, "sonarr", "episode", 701, eps[0])
    id_map.record(conn, "sonarr", "episode", 702, eps[1])
    id_map.record(conn, "sonarr", "episodefile", 7001, efile)
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('admin', 'x', ?)",
        (NOW,),
    )
    conn.commit()
    return films, show, eps, efile


def _copy(conn, service, arr_id, episode_id=None, state="ready"):
    conn.execute(
        "INSERT INTO language_copies (username, rating_key, scope, language, service, arr_id,"
        " episode_id, release_languages, quality, asked_at, state)"
        " VALUES ('admin', ?, 'movie', 'fr', ?, ?, ?, '[]', 'WEBDL-1080p', ?, ?)",
        (f"rk-{service}-{arr_id}", service, arr_id, episode_id, NOW, state),
    )
    conn.commit()


def _swap(conn, key, service, arr_id, *, episode_id=None, episode_ids="", old_file_id=None,
          step="done"):  # fmt: skip
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id,"
        " episode_id, episode_ids, old_file_id, step, pressed_at, updated_at)"
        " VALUES (?, 'admin', 'x', 'm', ?, ?, ?, ?, ?, ?, ?, ?)",
        (key, service, arr_id, episode_id, episode_ids, old_file_id, step, NOW, NOW),
    )
    conn.commit()


def _unmonitor(
    conn, audit_id, media_type, *, radarr_id=None, sonarr_id=None, season=None, tmdb_id=None
):
    conn.execute(
        "INSERT INTO deleted_media (audit_id, media_type, season_number, tmdb_id, title)"
        " VALUES (?, ?, ?, ?, 'x')",
        (audit_id, media_type, season, tmdb_id),
    )
    conn.execute(
        "INSERT INTO pending_unmonitors (audit_id, radarr_id, sonarr_id) VALUES (?, ?, ?)",
        (audit_id, radarr_id, sonarr_id),
    )
    conn.commit()


def test_crossed_ids_are_each_mapped_once_and_a_second_run_changes_nothing(conn, ids):
    films, *_ = ids
    _copy(conn, "radarr", films[0])
    _copy(conn, "radarr", films[1])
    rekey(conn, now=NOW)
    again = rekey(conn, now=NOW)
    rows = conn.execute("SELECT rating_key, arr_id FROM language_copies").fetchall()
    assert {r[0]: r[1] for r in rows} == {
        f"rk-radarr-{films[0]}": films[1],
        f"rk-radarr-{films[1]}": films[0],
    }
    assert again.already_done


def test_a_swap_has_its_show_episodes_and_old_file_keyed_by_the_engine(conn, ids):
    _, show, eps, efile = ids
    _swap(conn, "rk-1", "sonarr", 70, episode_id=701, episode_ids="701,702", old_file_id=7001)
    rekey(conn, now=NOW)
    row = conn.execute("SELECT * FROM title_swaps").fetchone()
    assert (row["arr_id"], row["episode_id"], row["episode_ids"], row["old_file_id"]) == (
        show,
        eps[0],
        f"{eps[0]},{eps[1]}",
        efile,
    )


def test_a_row_the_map_lacks_is_kept_names_no_engine_row_and_is_reported(conn, ids):
    _copy(conn, "sonarr", 99, episode_id=701)
    done = rekey(conn, now=NOW)
    row = conn.execute("SELECT arr_id, episode_id FROM language_copies").fetchone()
    assert row["arr_id"] < 0 and row["episode_id"] == ids[2][0]
    assert any("arr_id=99" in line for line in done.unmatched)


@pytest.mark.parametrize(
    "setup",
    [
        lambda c: _swap(c, "rk-1", "radarr", 1, step="downloading"),
        lambda c: _swap(c, "rk-1", "radarr", 1, step="retry"),
        lambda c: _copy(c, "radarr", 1, state="asked"),
    ],
    ids=["swap-under-way", "swap-to-retry", "copy-asked"],
)
def test_it_refuses_while_something_still_moves_through_the_arr_and_changes_nothing(
    conn, ids, setup
):
    setup(conn)
    with pytest.raises(RekeyRefused):
        rekey(conn, now=NOW)
    assert conn.execute("SELECT arr_id FROM title_swaps UNION ALL SELECT arr_id FROM"
                        " language_copies").fetchall()[0][0] == 1  # fmt: skip
    assert conn.execute("SELECT 1 FROM engine_meta WHERE key = 'arr_rekeyed_at'").fetchone() is None


def test_it_refuses_before_the_migration_has_filled_the_map(conn):
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('admin', 'x', ?)",
        (NOW,),
    )
    _copy(conn, "radarr", 5)
    assert problems(conn)


def test_a_deletion_the_arr_was_never_told_of_is_evicted_in_the_engine_and_kept(conn, ids):
    films, show, *_ = ids
    _unmonitor(conn, 1, "movie", radarr_id=films[0])
    _unmonitor(conn, 2, "season", sonarr_id=70, season=1)
    done = rekey(conn, now=NOW)
    assert store.is_evicted(conn, movie_id=films[1])
    assert not store.is_evicted(conn, movie_id=films[0])
    assert store.is_evicted(conn, episode_ids=ids[2][:1])
    assert done.evicted == 2
    assert rekey(conn, now=NOW).evicted == 0
    assert conn.execute("SELECT COUNT(*) FROM pending_unmonitors").fetchone()[0] == 2


def test_a_run_after_one_that_finished_changes_nothing_even_where_it_would_refuse(conn, ids):
    films, *_ = ids
    _unmonitor(conn, 1, "movie", radarr_id=films[0])
    rekey(conn, now=NOW)
    conn.execute("UPDATE engine_movies SET evicted_at = NULL, monitored = 1")
    conn.commit()
    _swap(conn, "rk-1", "radarr", films[0], step="downloading")
    assert rekey(conn, now=NOW).already_done
    assert not store.is_evicted(conn, movie_id=films[1])
    assert conn.execute("SELECT arr_id FROM title_swaps").fetchone()[0] == films[0]


def test_a_deletion_with_no_arr_id_finds_its_film_by_its_tmdb_id(conn, ids):
    films, *_ = ids
    _unmonitor(conn, 1, "movie", tmdb_id=12)
    rekey(conn, now=NOW)
    assert store.is_evicted(conn, movie_id=films[1])


def test_a_booked_deletion_with_no_deletion_record_is_listed_not_dropped(conn, ids):
    films, *_ = ids
    conn.execute("INSERT INTO pending_unmonitors (audit_id, radarr_id) VALUES (9, ?)", (films[0],))
    conn.commit()
    done = rekey(conn, now=NOW)
    assert any("pending_unmonitors 9" in line for line in done.unmatched)


def _grab_of(conn, movie_id):
    return state.begin_grab(
        conn, tracking_id=f"trk-{movie_id}", kind="movie", title_id=movie_id,
        release_title="Film.2020.1080p", origin="press", now=NOW, movie_id=movie_id,
    )  # fmt: skip


def test_a_run_cut_short_after_its_evictions_still_hands_back_the_grabs_to_cancel(
    conn, ids, monkeypatch
):
    films, *_ = ids
    grab = _grab_of(conn, films[1])
    _unmonitor(conn, 1, "movie", radarr_id=films[0])

    def cut(*_args):
        raise RuntimeError("stopped")

    monkeypatch.setattr(rekey_module, "_language_copies", cut)
    with pytest.raises(RuntimeError):
        rekey(conn, now=NOW)
    monkeypatch.undo()

    assert rekey(conn, now=NOW).grabs == [grab]


def test_a_later_run_hands_back_no_grab_of_a_title_wanted_again_since(conn, ids):
    films, *_ = ids
    _unmonitor(conn, 1, "movie", radarr_id=films[0])
    rekey(conn, now=NOW)
    conn.execute("UPDATE engine_movies SET evicted_at = NULL, monitored = 1")
    conn.commit()
    _grab_of(conn, films[1])

    assert rekey(conn, now=NOW).grabs == []


def test_the_grabs_of_an_evicted_season_are_handed_back(conn, ids):
    _films, show, eps, _ = ids
    grab = state.begin_grab(
        conn, tracking_id="trk-s1", kind="tv", title_id=show, release_title="Show.S01",
        origin="press", now=NOW, episode_ids=eps,
    )  # fmt: skip
    _unmonitor(conn, 1, "season", sonarr_id=70, season=1)

    assert rekey(conn, now=NOW).grabs == [grab]


def _rows(conn):
    copies = conn.execute("SELECT id, arr_id, episode_id FROM language_copies ORDER BY id")
    swaps = conn.execute(
        "SELECT rating_key, arr_id, episode_id, episode_ids, old_file_id FROM title_swaps"
        " ORDER BY rating_key"
    )
    return [tuple(r) for r in copies] + [tuple(r) for r in swaps]


def _rekeyed(conn):
    return conn.execute("SELECT 1 FROM engine_meta WHERE key = 'arr_rekeyed_at'").fetchone()


def test_undoing_the_rekey_gives_back_the_arr_ids_and_lets_it_run_again(conn, ids, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    films, *_ = ids
    _copy(conn, "radarr", films[0])
    _copy(conn, "radarr", films[1])
    _copy(conn, "sonarr", 99, episode_id=701)
    _swap(conn, "rk-1", "sonarr", 70, episode_id=701, episode_ids="701,702", old_file_id=7001)
    _swap(conn, "rk-2", "sonarr", 70, old_file_id=8001)
    arr_keyed = _rows(conn)
    rekey(conn, now=NOW)
    engine_keyed = _rows(conn)

    done = undo_rekey(conn)

    assert _rows(conn) == arr_keyed
    assert done.unmatched == [] and _rekeyed(conn) is None
    rekey(conn, now=NOW)
    assert _rows(conn) == engine_keyed


def test_a_row_the_engine_keyed_itself_is_kept_naming_no_arr_title(conn, ids, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    rekey(conn, now=NOW)
    added = store.add_movie(conn, tmdb_id=13, title="Film 13", now=NOW)
    _copy(conn, "radarr", added)

    done = undo_rekey(conn)

    assert conn.execute("SELECT arr_id FROM language_copies").fetchone()[0] == -added
    assert done.unmatched == [f"language_copies 1 arr_id={added}"]


@pytest.mark.parametrize(
    ("mode", "setup"),
    [
        ("on", lambda c: None),
        ("shadow", lambda c: _swap(c, "rk-9", "radarr", 1, step="downloading")),
        ("shadow", lambda c: _copy(c, "radarr", 1, state="asked")),
    ],
    ids=["engine-on", "swap-under-way", "copy-asked"],
)
def test_undoing_is_refused_while_the_engine_or_a_swap_still_uses_the_rows(
    conn, ids, monkeypatch, mode, setup
):
    films, *_ = ids
    _copy(conn, "radarr", films[0])
    rekey(conn, now=NOW)
    setup(conn)
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    before = _rows(conn)

    with pytest.raises(RekeyRefused):
        undo_rekey(conn)

    assert _rows(conn) == before and _rekeyed(conn) is not None


def test_undoing_before_any_rekey_changes_nothing(conn, ids, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    films, *_ = ids
    _copy(conn, "radarr", films[0])

    assert undo_rekey(conn).not_rekeyed
    assert conn.execute("SELECT arr_id FROM language_copies").fetchone()[0] == films[0]


def test_a_swapped_title_still_to_be_marked_does_not_hold_up_the_undo(conn, ids, monkeypatch):
    films, *_ = ids
    _swap(conn, "rk-1", "radarr", films[0])
    rekey(conn, now=NOW)
    conn.execute("INSERT INTO title_swap_marks (rating_key, mark_pending) VALUES ('rk-1', 1)")
    conn.commit()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")

    undo_rekey(conn)

    assert conn.execute("SELECT arr_id FROM title_swaps").fetchone()[0] == films[0]
