"""One claim on a title, read from what already says it is being worked on."""

from __future__ import annotations

import pytest

from mediaman.domain.disks import claims
from mediaman.domain.engine import state
from mediaman.domain.engine.library import store
from tests.helpers.factories import insert_media_item

NOW = "2026-03-01T12:00:00+00:00"


def _show(conn):
    sid = store.add_series(conn, tmdb_id=7, title="Example Show", now=NOW)
    store.refresh_episodes(
        conn,
        sid,
        [{"tmdb_episode_id": 70 + s, "season_number": s, "episode_number": 1} for s in (1, 2)],
        NOW,
    )
    return sid, [e["id"] for e in store.list_episodes(conn, sid)]


def _item(conn, season, item_id):
    insert_media_item(
        conn, id=item_id, media_type="tv_season", season_number=season, plex_rating_key=item_id
    )
    conn.execute("UPDATE media_items SET tmdb_id = 7 WHERE id = ?", (item_id,))


def _move(conn, title, season, state_="queued"):
    cur = conn.execute(
        "INSERT INTO engine_moves (kind, title_id, season, from_disk, to_disk, why, state, asked_at)"
        " VALUES ('tv', ?, ?, 1, 2, 'room', ?, ?)",
        (title, season, state_, NOW),
    )
    conn.commit()
    return cur.lastrowid


def _download(conn, sid, episodes):
    state.begin_grab(
        conn, tracking_id="one", kind="tv", title_id=sid, release_title="one", origin="backlog",
        now=NOW, episode_ids=episodes,
    )  # fmt: skip


def _claim(conn, sid, eps, what):
    if what == "download":
        _download(conn, sid, eps[:1])
        return
    _item(conn, 1, "s1")
    if what == "swap":
        conn.execute(
            "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id, step,"
            " pressed_at, updated_at) VALUES ('1', 'u', 'n', 's1', 'sonarr', 1, 'looking', ?, ?)",
            (NOW, NOW),
        )
    elif what == "delete":
        conn.execute(
            "INSERT INTO delete_intents (media_item_id, target_id, started_at) VALUES ('s1', 't', ?)",
            (NOW,),
        )
    else:
        conn.execute(
            "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, delete_status)"
            " VALUES ('s1', 'scheduled_deletion', ?, 'deleting')",
            (NOW,),
        )
    conn.commit()


@pytest.mark.parametrize("what", ["download", "swap", "delete", "evicting"])
def test_a_season_that_is_worked_on_is_not_moved_but_another_is(conn, what):
    sid, eps = _show(conn)
    _claim(conn, sid, eps, what)
    one, two = _move(conn, sid, 1), _move(conn, sid, 2)

    assert claims.held(conn, "tv", sid, 1)
    assert not claims.take_move(conn, one)
    assert claims.take_move(conn, two)


def test_a_move_is_taken_once_and_then_holds_its_season(conn):
    sid, _ = _show(conn)
    move = _move(conn, sid, 1)

    assert claims.held(conn, "tv", sid, 1) is None
    assert claims.take_move(conn, move)
    assert not claims.take_move(conn, move)
    assert claims.held(conn, "tv", sid, 1)
    assert claims.held(conn, "tv", sid, None)
    assert claims.held(conn, "tv", sid, 2) is None


def test_a_download_may_join_another_but_not_a_move_or_a_deletion(conn):
    sid, eps = _show(conn)
    _claim(conn, sid, eps, "download")

    assert claims.held(conn, "tv", sid, 1, grabbing=True) is None
    _move(conn, sid, 1, "copying")
    assert claims.held(conn, "tv", sid, 1, grabbing=True)


def test_two_copies_are_one_parted_from_and_on_a_disk_that_is_there(conn):
    root = store.add_root_folder(conn, "movie", "/media/film", NOW)
    disk = conn.execute(
        "INSERT INTO engine_disks (name, path, added_at) VALUES ('Garage', '/media', ?)", (NOW,)
    ).lastrowid
    conn.execute("UPDATE engine_root_folders SET disk_id = ?", (disk,))
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    store.set_title_path(conn, "movie", movie, root, "Example Film")
    old = store.add_movie_file(conn, movie, "old.mkv", NOW)
    assert not claims.two_copies(conn, "movie", movie, None)
    conn.execute(
        "INSERT INTO engine_parted_files (kind, slot_id, file_id, parted_at, why)"
        " VALUES ('movie', ?, ?, ?, 'again')",
        (movie, old, NOW),
    )
    move = conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, asked_at)"
        " VALUES ('movie', ?, 1, 2, 'room', ?)",
        (movie, NOW),
    ).lastrowid
    conn.commit()

    assert claims.two_copies(conn, "movie", movie, None)
    assert not claims.take_move(conn, move)

    conn.execute("UPDATE engine_disks SET away_since = ?", (NOW,))
    conn.commit()

    assert not claims.two_copies(conn, "movie", movie, None)
    assert claims.take_move(conn, move)
