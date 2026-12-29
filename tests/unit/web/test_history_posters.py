"""The poster each event of Activity is given, from what mediaman already holds."""

from __future__ import annotations

import pytest

from mediaman.domain.library import catalog
from mediaman.domain.library.pictures import stored_poster
from mediaman.web.routes._history_posters import add_posters
from mediaman.web.routes.history import router
from mediaman.web.routes.panes.activity import router as pane_router
from tests.helpers.factories import (
    insert_audit_log,
    insert_media_item,
    insert_settings,
    insert_suggestion,
)

TOLD = "/api/watch/img/tmdb/w342/told.jpg"


@pytest.fixture
def db(conn, monkeypatch):
    insert_settings(conn, plex_libraries='["1"]')
    insert_media_item(
        conn, id="10", plex_rating_key="10", title="Monsoon Hotel", media_type="movie"
    )
    insert_media_item(
        conn,
        id="21",
        plex_rating_key="21",
        show_rating_key="20",
        title="Season 1",
        show_title="Little Comet",
        media_type="tv_season",
    )
    insert_media_item(conn, id="30", plex_rating_key="30", title="Elsewhere", plex_library_id=2)
    for key in ("40", "41"):
        insert_media_item(conn, id=key, plex_rating_key=key, title="Twice Told", media_type="movie")
    conn.execute("UPDATE media_items SET tmdb_id = 100 WHERE id = '10'")
    conn.execute("UPDATE media_items SET tvdb_id = 200 WHERE id = '21'")
    conn.execute("UPDATE media_items SET tmdb_id = CAST(id AS INTEGER) WHERE id IN ('40', '41')")
    conn.commit()
    monkeypatch.setattr(
        catalog, "held_details", lambda kind, i: {"poster_url": TOLD} if i == 500 else None
    )
    return conn


def _item(title="", **fields):
    return {"action": "downloaded", "line_title": title, "is_security": False, **fields}


def _posters(db, *items):
    add_posters(db, items)
    return [item["poster"] for item in items]


def test_a_title_the_library_holds_has_its_poster_however_the_event_names_it(db) -> None:
    assert _posters(
        db,
        _item("x", plex_rating_key="10"),
        _item("x", media_item_id="tmdb:100"),
        _item("x", media_item_id="tvdb:200:s1"),
        _item("Little Comet\u00a0\u00b7\u00a0Season 1"),
        _item("monsoon hotel", media_type="movie"),
    ) == [
        "/api/poster/10?w=100",
        "/api/poster/10?w=100",
        "/api/poster/20?w=100",
        "/api/poster/20?w=100",
        "/api/poster/10?w=100",
    ]


def test_no_picture_is_guessed_from_a_title_two_have_or_given_of_a_library_not_scanned(db) -> None:
    assert _posters(
        db,
        _item("Twice Told"),
        _item("Elsewhere", plex_rating_key="30"),
        _item("Monsoon Hotel", media_type="movie", tmdb_id=999),
        _item("Signed in", is_security=True, plex_rating_key="10"),
    ) == ["", "", "", ""]


def test_a_title_no_longer_held_has_the_poster_a_record_of_it_leads_to(db) -> None:
    db.execute(
        "INSERT INTO deleted_media (audit_id, media_type, tmdb_id, title)"
        " VALUES (1, 'movie', 500, 'Copper Sky')"
    )
    insert_suggestion(
        db,
        title="Glasswater",
        media_type="movie",
        tmdb_id=501,
        poster_url="https://image.tmdb.org/t/p/w500/wished.jpg",
    )
    insert_audit_log(db, media_item_id="90", action="evicted", detail="")
    assert _posters(
        db,
        _item("Copper Sky"),
        _item("Glasswater", media_type="movie", tmdb_id=501),
        _item("Lowlands", action="evicted", media_item_id="90"),
        _item("Never Heard Of", plex_rating_key="91"),
    ) == [
        "/api/watch/img/tmdb/w185/told.jpg",
        "/api/watch/img/tmdb/w185/wished.jpg",
        "/api/poster/90?w=100",
        "",
    ]


@pytest.fixture
def keep_poster(db_path):
    """Keep a copy of Plex's poster under *name*, as the poster route stores it."""
    folder = db_path.parent / "poster_cache"
    folder.mkdir(exist_ok=True)
    return lambda name: stored_poster(folder, name).write_bytes(b"jpg")


def _gone(db, key, title, **fields):
    insert_audit_log(db, media_item_id=key, action="deleted", detail="")
    return _item(title, action="deleted", media_item_id=key, **fields)


def test_a_deleted_film_keeps_its_own_poster_when_one_of_its_name_is_held(db, keep_poster) -> None:
    keep_poster("90:w100")
    keep_poster("91:w600")
    insert_suggestion(
        db,
        title="Glasswater",
        media_type="movie",
        tmdb_id=501,
        poster_url="https://image.tmdb.org/t/p/w500/remake.jpg",
    )

    assert _posters(
        db,
        _gone(db, "90", "Monsoon Hotel", media_type="movie"),
        _gone(db, "91", "Monsoon Hotel"),
        _gone(db, "90", "Glasswater"),
    ) == ["/api/poster/90?w=100", "/api/poster/91?w=600", "/api/poster/90?w=100"]


def test_a_deleted_film_held_again_under_its_number_has_the_held_poster(db, keep_poster) -> None:
    keep_poster("90:w100")

    assert _posters(db, _gone(db, "90", "Monsoon Hotel", media_type="movie", tmdb_id=100)) == [
        "/api/poster/10?w=100"
    ]


def test_without_a_kept_copy_a_deleted_title_has_the_poster_its_name_leads_to(db) -> None:
    insert_suggestion(
        db,
        title="Glasswater",
        media_type="movie",
        tmdb_id=501,
        poster_url="https://image.tmdb.org/t/p/w500/wished.jpg",
    )

    assert _posters(
        db,
        _gone(db, "90", "Glasswater"),
        _gone(db, "91", "Monsoon Hotel"),
    ) == ["/api/watch/img/tmdb/w185/wished.jpg", "/api/poster/10?w=100"]


def test_a_deleted_season_of_a_show_still_held_has_the_shows_poster(db, keep_poster) -> None:
    keep_poster("92:w100")

    assert _posters(
        db,
        _gone(db, "92", "Little Comet\u00a0\u00b7\u00a0Season 2", media_type="tv"),
        _gone(db, "92", "Little Comet\u00a0\u00b7\u00a0Season 2"),
    ) == ["/api/poster/20?w=100", "/api/poster/20?w=100"]


def test_only_the_records_of_the_titles_on_the_page_are_read(db, monkeypatch) -> None:
    for n, title in enumerate(("Été Indien", "Glasswater", "Unrelated", "Also Unrelated")):
        insert_suggestion(
            db,
            title=title,
            media_type="movie",
            tmdb_id=600 + n,
            poster_url=f"https://image.tmdb.org/t/p/w500/{n}.jpg",
        )
    read: list[str] = []
    real = catalog.tmdb_image_url
    monkeypatch.setattr(
        catalog, "tmdb_image_url", lambda url, size: read.append(url) or real(url, size)
    )

    posters = _posters(
        db,
        _item("Été Indien\u00a0\u00b7\u00a0Season 1"),
        _item("x", media_type="movie", tmdb_id=601),
    )

    assert posters == ["/api/watch/img/tmdb/w185/0.jpg", "/api/watch/img/tmdb/w185/1.jpg"]
    assert len(read) == 2


def test_a_page_of_events_costs_no_more_queries_than_one_event(db) -> None:
    def queries(items):
        asked: list[str] = []
        db.set_trace_callback(asked.append)
        add_posters(db, items)
        db.set_trace_callback(None)
        return len(asked)

    assert queries([_item("Unknown to all", plex_rating_key="91")]) == queries(
        [_item(f"Unknown {n}", plex_rating_key=str(90 + n)) for n in range(50)]
    )


def test_the_history_answer_carries_each_events_poster(db, app_factory, authed_client) -> None:
    insert_audit_log(db, media_item_id="10", action="kept", detail="Kept 'Monsoon Hotel'")
    client = authed_client(app_factory(router, conn=db), db)

    (item,) = client.get("/api/history?action=kept").json()["items"]

    assert item["poster"] == "/api/poster/10?w=100"


def test_the_activity_pane_s_first_page_carries_them_too(
    db, app_factory, authed_client, templates_stub
) -> None:
    insert_audit_log(db, media_item_id="10", action="kept", detail="Kept 'Monsoon Hotel'")
    app = app_factory(pane_router, conn=db, state_extras={"templates": templates_stub})

    (item,) = authed_client(app, db).get("/pane/activity").json()["items"]

    assert item["poster"] == "/api/poster/10?w=100"
