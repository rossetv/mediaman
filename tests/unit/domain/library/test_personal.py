"""What a person may read of their own, and what only an admin may read of everyone's."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.library.personal import (
    NotAllowed,
    admin_library,
    history,
    recommendations,
    taste,
)
from mediaman.web.repository.history import viewer_for
from tests.helpers.factories import insert_media_item, insert_user_pick

NOW = datetime(2026, 3, 1, 12, tzinfo=UTC)
CREATED = (NOW - timedelta(days=30)).isoformat()


@pytest.fixture
def db(conn):
    conn.executemany(
        "INSERT INTO admin_users (username, password_hash, created_at, role) VALUES (?, 'x', ?, ?)",
        [("root", CREATED, "admin"), ("ana", CREATED, "viewer"), ("bob", CREATED, "viewer")],
    )
    conn.commit()
    return conn


def _id(db, name):
    return db.execute("SELECT id FROM admin_users WHERE username = ?", (name,)).fetchone()[0]


def _event(db, owner, minutes=0):
    return db.execute(
        "INSERT INTO audit_log (media_item_id, action, detail, created_at, actor, actor_id)"
        " VALUES ('m', 'snoozed', '', ?, ?, ?)",
        ((NOW + timedelta(minutes=minutes)).isoformat(), owner, _id(db, owner)),
    ).lastrowid


def _rate(db, owner, tmdb_id, level):
    db.execute(
        "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, updated_at)"
        " VALUES (?, 'movie', ?, ?, ?)",
        (_id(db, owner), tmdb_id, level, CREATED),
    )


def _seen(db, owner, tmdb_id):
    db.execute(
        "INSERT INTO user_seen_titles (user_id, media_type, tmdb_id, seen_at)"
        " VALUES (?, 'movie', ?, ?)",
        (_id(db, owner), tmdb_id, CREATED),
    )


# --- taste ---


def test_taste_holds_only_the_persons_own_ratings_and_seen(db):
    _rate(db, "ana", 10, 2)
    _rate(db, "bob", 20, -1)
    _seen(db, "ana", 11)
    _seen(db, "bob", 21)
    db.commit()
    own = taste(db, "ana")
    assert own["ratings"] == [{"media_type": "movie", "tmdb_id": 10, "level": 2}]
    assert [s["tmdb_id"] for s in own["seen"]] == [11]  # type: ignore[attr-defined]
    assert own["portrait"] is None


# --- recommendations ---


def test_recommendations_are_the_persons_own_and_leave_out_what_they_marked_seen(db):
    insert_user_pick(db, "ana", title="Kept", tmdb_id=1)
    insert_user_pick(db, "ana", title="Seen", tmdb_id=2)
    insert_user_pick(db, "bob", title="Bobs", tmdb_id=3)
    _seen(db, "ana", 2)
    db.commit()
    titles = [i["title"] for b in recommendations(db, "ana") for i in b["items"]]  # type: ignore[attr-defined]
    assert titles == ["Kept"]


# --- history ---


def test_own_history_is_the_persons_even_for_an_admin(db):
    ana, bob, root = _event(db, "ana"), _event(db, "bob", 1), _event(db, "root", 2)
    assert [e.id for e in history(db, viewer_for(db, "ana"), page=1, scope="own").entries] == [ana]
    assert [e.id for e in history(db, viewer_for(db, "root"), page=1, scope="own").entries] == [
        root
    ]
    assert bob not in [e.id for e in history(db, viewer_for(db, "ana")).entries]


def test_everyones_history_is_an_admins(db):
    ana, bob = _event(db, "ana"), _event(db, "bob", 1)
    got = history(db, viewer_for(db, "root"), page=1, scope="everyone")
    assert sorted(e.id for e in got.entries) == [ana, bob]
    with pytest.raises(NotAllowed):
        history(db, viewer_for(db, "ana"), page=1, scope="everyone")


def test_history_pages_follow_each_other_and_a_page_past_the_last_reads_the_last(db):
    ids = [_event(db, "ana", m) for m in range(3)]
    viewer = viewer_for(db, "ana")
    assert [e.id for e in history(db, viewer, page=2, per_page=2).entries] == [ids[0]]
    assert history(db, viewer, page=9, per_page=2).page == 2


# --- the library ---


def _movie(db, mid, year, size, added):
    insert_media_item(db, id=mid, title=f"Movie {mid}", file_size_bytes=size, added_at=added)
    db.execute("UPDATE media_items SET year = ? WHERE id = ?", (year, mid))


def _library(db, **kw):
    items, total = admin_library(db, role="admin", **kw)
    return sorted(i["title"] for i in items), total


def test_the_library_is_an_admins(db):
    with pytest.raises(NotAllowed):
        admin_library(db, role="viewer")


def test_year_size_and_age_bounds_narrow_the_library(db):
    _movie(db, "a", 1990, 100, "2020-01-01T00:00:00+00:00")
    _movie(db, "b", 2005, 500, "2022-01-01T00:00:00+00:00")
    _movie(db, "c", 2020, 900, "2024-01-01T00:00:00+00:00")
    assert _library(db)[1] == 3
    assert _library(db, year_from=2000, year_to=2010) == (["Movie b"], 1)
    assert _library(db, min_bytes=500)[0] == ["Movie b", "Movie c"]
    assert _library(db, max_bytes=500)[0] == ["Movie a", "Movie b"]
    assert _library(db, added_after="2023-01-01")[0] == ["Movie c"]
    assert _library(db, added_before="2021-01-01")[0] == ["Movie a"]


def test_a_show_meets_the_bounds_as_a_whole(db):
    for n, (year, size) in enumerate([(2010, 300), (2012, 400)]):
        insert_media_item(
            db,
            id=f"s{n}",
            title=f"S{n}",
            media_type="tv_season",
            show_title="Show",
            show_rating_key="sk",
            season_number=n + 1,
            file_size_bytes=size,
        )
        db.execute("UPDATE media_items SET year = ? WHERE id = ?", (year, f"s{n}"))
    assert _library(db, min_bytes=600)[1] == 1
    assert _library(db, min_bytes=800)[1] == 0
    assert _library(db, year_to=2010)[1] == 1
    assert _library(db, year_from=2011)[1] == 0


# --- paging bounds ---


def test_a_zero_or_negative_page_and_size_read_the_first_page_of_one(db):
    ids = [_event(db, "ana", m) for m in range(3)]
    got = history(db, viewer_for(db, "ana"), page=0, per_page=-1)
    assert got.page == 1
    assert [e.id for e in got.entries] == [ids[2]]


def test_history_and_library_sizes_are_cut_to_a_hundred(db):
    for m in range(101):
        _movie(db, f"m{m}", 2000, 1, "2026-01-01T00:00:00+00:00")
    db.commit()
    assert len(admin_library(db, role="admin", per_page=500)[0]) == 100
    assert len(admin_library(db, role="admin", per_page=-1)[0]) == 1
    assert admin_library(db, role="admin", page=-4)[1] == 101


def test_a_cancelled_download_has_a_history_label_in_the_downloads_group():
    from mediaman.web.repository.history import GROUPS
    from mediaman.web.routes.history import ACTION_LABELS

    assert ACTION_LABELS["download_cancelled"].lower() == "download cancelled"
    assert "download_cancelled" in GROUPS["downloads"]


def test_a_viewer_who_passes_filters_that_show_everyone_still_reads_only_their_own(db):
    from mediaman.web.repository.history import Filters

    ana, bob = _event(db, "ana"), _event(db, "bob", 1)
    got = history(db, viewer_for(db, "ana"), filters=Filters())
    assert [e.id for e in got.entries] == [ana]
    assert bob not in [e.id for e in got.entries]
    with pytest.raises(NotAllowed):
        history(db, viewer_for(db, "ana"), filters=Filters(), scope="everyone")
