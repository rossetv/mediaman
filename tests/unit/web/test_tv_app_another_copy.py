"""A swap of a title that cannot play, pressed on the TV as the person chosen on it."""

# The fixtures of the TV tests are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import pytest

from mediaman.domain.auth import tv_viewer
from mediaman.domain.engine.api import EngineError
from mediaman.domain.media_actions import swap
from mediaman.platform.rate_limit import RateLimiter
from tests.unit.domain.media_actions.test_swap import coming, film_engine
from tests.unit.web.test_tv import clock, lookups, person, plex  # noqa: F401
from tests.unit.web.test_tv_app_routes import app  # noqa: F401
from tests.unit.web.test_tv_device_app import amy, bob, home, tv  # noqa: F401
from tests.unit.web.test_tv_device_app import app as device_app  # noqa: F401
from tests.unit.web.watch.test_watch_another_copy_api import services, started  # noqa: F401


@pytest.fixture
def engine(app, conn, monkeypatch, started):
    """The download engine, faked, holding the film 401 whose Plex file is Dolby Vision
    Profile 5."""
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " tmdb_id, added_at, file_path, file_size_bytes)"
        " VALUES ('401', 'Film', 'movie', 1, '401', 603, datetime('now'), '/m', 1)"
    )
    conn.commit()
    fake = film_engine()
    services(monkeypatch, conn, fake)
    return fake


def _said(conn):
    rows = conn.execute("SELECT action, actor FROM audit_log ORDER BY id").fetchall()
    return [tuple(r) for r in rows]


def test_the_copy_is_swapped_as_the_person_chosen_on_the_tv(tv, home, engine, conn, started):
    resp = tv.post("app/another-copy/401", {})

    assert resp.status_code == 200, resp.text
    assert started == ["401"] and swap.load(conn, "401").step == "done"
    said = _said(conn)
    assert ("downloaded", "amy") in said
    assert ("sec:tv.app.another_copy", "amy") in said


def test_an_engine_that_cannot_search_changes_nothing(tv, home, engine, conn, started, monkeypatch):
    def down(*args):
        raise EngineError("no indexer answered")

    monkeypatch.setattr(engine, "search_releases", down)

    resp = tv.post("app/another-copy/401", {})

    assert resp.status_code == 200
    assert swap.load(conn, "401").step == "retry"
    assert coming(engine) == []


def test_a_tv_with_nobody_chosen_or_no_pairing_asks_for_nothing(tv, home, engine, conn, started):
    conn.execute("UPDATE tvs SET viewer_id = NULL")
    conn.commit()
    assert tv.post("app/another-copy/401", {}).status_code == 409
    assert tv.post("app/another-copy/401", {}, token="x" * 43).status_code == 404
    assert started == []


def _logged(conn):
    rows = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'sec:tv.app.another_copy' ORDER BY id"
    ).fetchall()
    return [row["detail"] for row in rows]


def test_every_press_from_the_tv_is_logged_with_where_the_swap_is(tv, home, engine, conn):
    tv.post("app/another-copy/401", {})
    conn.execute("UPDATE media_items SET tmdb_id = 999 WHERE id = '401'")
    conn.commit()
    tv.post("app/another-copy/401", {})

    pressed, unmatched = _logged(conn)
    assert '"outcome":"looking"' in pressed and "401" in pressed
    assert '"outcome":"not_in_arr"' in unmatched


def test_a_tv_that_asks_too_often_is_held_back_before_anything_is_asked(
    tv, home, engine, conn, monkeypatch, started
):
    monkeypatch.setattr(
        tv_viewer, "REQUESTS", RateLimiter(max_attempts=1, window_seconds=60, key="actor")
    )
    assert tv.post("app/another-copy/401", {}).status_code == 200

    resp = tv.post("app/another-copy/401", {})

    assert resp.status_code == 429 and resp.headers["Retry-After"]
    assert started == ["401"]


def test_the_tv_reads_where_the_swap_is_without_pressing(tv, home, engine, conn, started):
    assert tv.get("app/another-copy/401").json() == {
        "ok": True,
        "step": None,
        "reason": None,
        "tried": False,
    }

    tv.post("app/another-copy/401", {})
    told = tv.get("app/another-copy/401").json()

    assert told["ok"] is True and told["step"] is not None and told["tried"] is True
    assert started == ["401"]


def test_the_tv_is_told_a_done_swap_of_a_title_at_the_most_replacements_is_spent(
    tv, home, engine, conn, started
):
    tv.post("app/another-copy/401", {})
    conn.execute("UPDATE title_swaps SET step = 'done', done_count = ?", (swap.MOST_REPLACEMENTS,))
    conn.commit()

    assert tv.get("app/another-copy/401").json()["spent"] is True
    conn.execute("UPDATE title_swaps SET done_count = 1")
    conn.commit()
    assert "spent" not in tv.get("app/another-copy/401").json()


def test_a_tv_with_nobody_chosen_or_no_pairing_reads_nothing(tv, home, engine, conn):
    conn.execute("UPDATE tvs SET viewer_id = NULL")
    conn.commit()
    assert tv.get("app/another-copy/401").status_code == 409
    assert tv.get("app/another-copy/401", token="x" * 43).status_code == 404


def test_an_older_tv_sending_the_dropped_field_is_still_answered(tv, home, engine, started):
    resp = tv.post("app/another-copy/401", {"nothing_to_delete": True})

    assert resp.status_code == 200, resp.text
    assert started == ["401"]
