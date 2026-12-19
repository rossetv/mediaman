"""An evicted film's title says where the person asking left it, so that its way back can say
their place is kept."""

from __future__ import annotations

from typing import Any

import pytest

from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.time import now_utc
from mediaman.web.repository.watch_progress import save_progress
from mediaman.web.routes.watch.catalog_api import fill_evicted
from tests.helpers.factories import insert_settings


def _evict(conn) -> None:
    insert_settings(conn, plex_libraries='["1"]')
    for user in ("amy", "bob"):
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at, role)"
            " VALUES (?, 'x', '2026-01-01', 'viewer')",
            (user,),
        )
    audit_id = log_audit(conn, "201", "evicted", "for:Quiet Engines", space_bytes=8 << 30)
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie",
        tmdb_id=77,
        tvdb_id=None,
        season_number=None,
        title="Lantern",
    )
    conn.commit()


def _left_at(conn, username: str, position_s: float) -> None:
    save_progress(
        conn,
        username=username,
        rating_key="201",
        media_item_id="201",
        show_rating_key=None,
        position_s=position_s,
        duration_s=6000,
        played_s=position_s,
        now=now_utc(),
    )


def _place(conn, username: str | None = "amy") -> Any:
    out: dict[str, Any] = {"evicted": None, "evicted_seasons": []}
    fill_evicted(out, conn, ["1"], None, kind="movie", tmdb_id=77, username=username)
    return out["evicted"]["kept_place"]


def test_an_evicted_film_says_where_the_person_left_it(conn):
    _evict(conn)
    _left_at(conn, "amy", 2460.6)
    _left_at(conn, "bob", 600)

    assert _place(conn) == 2460


def test_a_place_set_aside_as_the_film_left_the_library_is_still_said(conn):
    _evict(conn)
    _left_at(conn, "amy", 2460)
    conn.execute(
        "INSERT INTO pruned_progress (username, rating_key, media_item_id, position_s, duration_s,"
        " watched, updated_at, file_path, pruned_at) SELECT username, rating_key, media_item_id,"
        " position_s, duration_s, watched, updated_at, '/films/lantern.mkv', updated_at"
        " FROM watch_progress"
    )
    conn.execute("DELETE FROM watch_progress")
    conn.commit()

    assert _place(conn) == 2460


@pytest.mark.parametrize("how", ["not begun", "watched", "someone else's", "nobody asking"])
def test_no_place_is_said_where_the_person_has_none_to_go_back_to(conn, how):
    _evict(conn)
    if how == "watched":
        _left_at(conn, "amy", 5990)
    elif how == "someone else's":
        _left_at(conn, "bob", 600)
    elif how == "nobody asking":
        _left_at(conn, "amy", 2460)

    assert _place(conn, None if how == "nobody asking" else "amy") is None
