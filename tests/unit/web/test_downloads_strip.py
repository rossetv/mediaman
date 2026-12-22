"""GET /api/downloads/strip: one answer for everybody, with titles a viewer may open."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import coming_up, requested, strip
from mediaman.domain.downloads.queue import _reset_previous_queue
from mediaman.domain.downloads.strip import StripItem
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, EpisodeRef, QueueStatus, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.catalog import LibraryIndex, clear_library_index
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware.viewer_guard import ViewerGuardMiddleware
from mediaman.web.routes import downloads
from mediaman.web.routes.downloads import router as downloads_router
from mediaman.web.routes.downloads_strip import mark_playable, router
from mediaman.web.routes.watch import ratings_warm
from tests.helpers.factories import insert_media_item
from tests.unit.web.test_library_mutations import _insert_tv_season


@pytest.fixture
def engine(monkeypatch):
    """The engine on, downloading two films, each 40% in."""

    def clear():
        _reset_previous_queue()
        strip.shared.clear()
        strip.on_page.clear()
        coming_up.forget()
        clear_library_index()

    clear()
    fake = FakeEngine(now=now_utc() - timedelta(minutes=1))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    _download(fake, 11, "Ember Coast")
    _download(fake, 12, "Dry Harbour")
    yield fake
    clear()


def _download(engine, tmdb_id, title, *, year=2024):
    key = TitleKey("movie", tmdb_id)
    engine.know_movie(tmdb_id, title, year=year)
    engine.add_title(key)
    engine.offer(Release(key, f"g{tmdb_id}", 1, "Indexer A", f"R.{tmdb_id}", "1080p", 1000, 1))
    engine.run_searches()
    ref = _ref(engine, tmdb_id)
    engine.progress(ref, 600)
    return ref


def _ref(engine, tmdb_id):
    return next(
        q.ref
        for q in engine.queue()
        if q.key.tmdb_id == tmdb_id and q.status is not QueueStatus.SEARCHING
    )


def _coming_soon(engine, tmdb_id, title):
    soon = date.today() + timedelta(days=30)
    engine.know_movie(tmdb_id, title, year=soon.year, release_date=soon)
    engine.add_title(TitleKey("movie", tmdb_id))


def _by_title(items):
    return {i["title"]: i for i in items}


# The films and the show these tests download, every one of which the viewer asked for: a viewer
# is told of their own downloads alone.
_ASKED = (
    *(("movie", n) for n in (11, 12, 13, 14, 15, *range(100, 100 + strip.MAX_ITEMS + 5))),
    ("tv", 5),
)


@pytest.fixture
def viewer(app_factory, conn):
    from fastapi.testclient import TestClient

    # Not create_user: hashing a password takes a second.
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('guest', 'x', 'viewer', '2026-01-01')"
    )
    asked_at = now_utc() - timedelta(days=1)
    for kind, tmdb_id in _ASKED:
        requested.record(conn, "guest", kind, tmdb_id, asked_at)
    app = app_factory(router, downloads_router, conn=conn)
    app.add_middleware(ViewerGuardMiddleware)
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "guest"))
    return client


@pytest.fixture
def asked(monkeypatch):
    """What TMDB told before, by its id, and whom it is asked of; an exception is raised."""
    held: dict[int, object] = {}
    ids: list[int] = []

    def held_details(_kind, tmdb_id):
        ids.append(tmdb_id)
        if isinstance(held.get(tmdb_id), Exception):
            raise held[tmdb_id]
        return held.get(tmdb_id)

    monkeypatch.setattr("mediaman.domain.library.catalog.held_details", held_details)
    return held, ids


def _get(client):
    return client.get("/api/downloads/strip")


def _as_admin(conn, *, asked: bool = True) -> None:
    """The person signed in is an admin, told of everybody's downloads; with *asked* false, one
    who asked for none of them."""
    conn.execute("UPDATE admin_users SET role = 'admin' WHERE username = 'guest'")
    if not asked:
        conn.execute("DELETE FROM user_download_requests")
    conn.commit()


def test_a_viewer_gets_their_own_downloads_with_a_title_to_open(engine, viewer, conn):
    insert_media_item(conn, id="900", title="Dry Harbour", media_type="movie")
    conn.execute("UPDATE media_items SET tmdb_id = 12 WHERE id = '900'")
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('plex_libraries', '[1]', '2026-01-01')"
    )
    conn.commit()
    body = _get(viewer).json()
    items = _by_title(body["items"])
    ember, harbour = items["Ember Coast"], items["Dry Harbour"]
    assert (ember["state"], ember["percent"]) == ("downloading", 40)
    assert (ember["ref"], ember["href"]) == ("tmdb-movie-11", "/movie/ember-coast-2024-tmdb11")
    assert (harbour["ref"], harbour["href"]) == ("movie-900", "/movie/dry-harbour-2024-900")
    assert body["summary"] == {
        "total": 2,
        "active": 2,
        "waiting": 0,
        "ready": 0,
        "percent": 40,
        "downloading": {"percent": 40, "minutes_left": None},
    }


def test_a_viewer_is_told_nothing_of_anybody_else_s_download(engine, viewer, conn):
    conn.execute("DELETE FROM user_download_requests WHERE tmdb_id = 12")
    conn.commit()
    resp = _get(viewer)
    body = resp.json()
    assert [i["title"] for i in body["items"]] == ["Ember Coast"]
    assert body["summary"]["total"] == 1
    assert "Dry Harbour" not in resp.text


def test_a_viewer_is_told_nothing_the_downloads_page_keeps_from_one(engine, viewer):
    body = _get(viewer)
    assert not {"abandon_visible", "searching_since"} & set(body.json()["items"][0])


def test_the_strip_says_how_many_titles_are_coming_soon(engine, viewer):
    _coming_soon(engine, 13, "Lanterns")
    assert _get(viewer).json()["soon"] == 1


def test_a_viewer_is_told_only_of_their_own_titles_coming_soon(engine, viewer, conn):
    _coming_soon(engine, 13, "Lanterns")
    _coming_soon(engine, 20, "Tides")
    assert _get(viewer).json()["soon"] == 1
    assert viewer.get("/api/downloads").json()["strip"]["soon"] == 1
    _as_admin(conn, asked=False)
    assert _get(viewer).json()["soon"] == 2


def _break(engine, monkeypatch):
    def fail(*_a, **_k):
        raise EngineError("http://10.0.0.9 refused")

    monkeypatch.setattr(engine, "queue", fail)


def test_an_engine_that_stops_answering_leaves_in_the_row_only_what_downloads_shows(
    engine, viewer, monkeypatch
):
    monkeypatch.setattr(strip, "HOLD_S", 0.0)
    _get(viewer)
    _break(engine, monkeypatch)
    resp = _get(viewer)
    body = resp.json()
    assert body["items"] == viewer.get("/api/downloads").json()["queue"] == []
    assert body["outage"] == "Downloads aren’t available"
    assert "10.0.0.9" not in resp.text


def test_when_nothing_is_known_and_it_fails_it_says_so_rather_than_nothing_downloads(
    engine, viewer, monkeypatch
):
    def broken(*_args):
        raise RuntimeError("no")

    monkeypatch.setattr("mediaman.web.routes.downloads_strip.build_downloads_response", broken)
    resp = _get(viewer)
    assert (resp.status_code, resp.json()["error"]) == (503, "busy")


def test_two_people_asking_cost_the_engine_one_ask(engine, viewer, monkeypatch):
    asked = []
    real = engine.queue
    monkeypatch.setattr(engine, "queue", lambda: asked.append(1) or real())
    _get(viewer)
    once = len(asked)
    _get(viewer)
    assert len(asked) == once


def test_nobody_is_told_without_a_session(engine, viewer):
    viewer.cookies.clear()
    assert _get(viewer).status_code == 401


def test_asking_is_no_sign_of_anyone_there(engine, viewer, conn):
    """The header asks from every open page, which must not keep it signed in for good."""
    long_ago = (now_utc() - timedelta(hours=2)).isoformat()
    conn.execute("UPDATE admin_sessions SET last_used_at = ?", (long_ago,))
    conn.commit()

    def used() -> str:
        return conn.execute("SELECT last_used_at FROM admin_sessions").fetchone()[0]

    assert _get(viewer).status_code == 200
    assert used() == long_ago
    viewer.get("/api/downloads")
    assert used() != long_ago


def test_a_session_left_alone_too_long_ends_for_this_too(engine, viewer, conn):
    conn.execute(
        "UPDATE admin_sessions SET last_used_at = ?",
        ((now_utc() - timedelta(hours=25)).isoformat(),),
    )
    conn.commit()
    assert _get(viewer).status_code == 401


def test_a_title_with_no_picture_gets_those_tmdb_told_of(engine, viewer, asked):
    held, _ids = asked
    held[11] = {"poster_url": "/api/watch/img/tmdb/w342/a.jpg", "backdrop_url": "/art/b.jpg"}
    ember = _by_title(_get(viewer).json()["items"])["Ember Coast"]
    assert (ember["poster_url"], ember["art_url"]) == (
        "/api/watch/img/tmdb/w342/a.jpg",
        "/art/b.jpg",
    )
    assert ember["small_poster_url"] == "/api/watch/img/tmdb/w185/a.jpg"


def test_a_title_the_library_holds_has_the_library_s_poster_though_tmdb_told_of_one(
    engine, viewer, conn, asked
):
    """Its address then stays the same as TMDB's details come in, and no tile empties."""
    held, _ids = asked
    held[12] = held[13] = {"poster_url": "/api/watch/img/tmdb/w342/a.jpg"}
    _coming_soon(engine, 13, "Salt Road")
    insert_media_item(conn, id="901", title="Salt Road", media_type="movie")
    conn.execute("UPDATE media_items SET tmdb_id = 13 WHERE id = '901'")

    strip_poster = _held_harbour(engine, viewer, conn)["poster_url"]
    page = viewer.get("/api/downloads").json()
    listed = _by_title([page["hero"], *page["queue"]])
    (coming,) = viewer.get("/api/downloads/coming-up").json()["items"]

    assert strip_poster == listed["Dry Harbour"]["poster_url"] == "/api/poster/900?w=360"
    assert coming["poster_url"].startswith("/api/poster/901?")


def test_only_what_is_shown_is_looked_up(engine, viewer, asked):
    over = strip.MAX_ITEMS + 5
    for n in range(100, 100 + over - 2):
        _download(engine, n, f"Film No{n}")
    body = _get(viewer).json()
    assert body["summary"]["total"] == over
    assert len(set(asked[1])) == strip.MAX_ITEMS


def test_a_title_whose_lookup_fails_takes_no_other_down(engine, viewer, asked):
    asked[0][11] = AttributeError("malformed")
    resp = _get(viewer)
    assert resp.status_code == 200
    ember = _by_title(resp.json()["items"])["Ember Coast"]
    assert (ember["ref"], ember["poster_url"]) == ("tmdb-movie-11", "")


def test_what_is_ready_says_what_each_person_marked_it_as(viewer, conn, monkeypatch):
    insert_media_item(conn, id="900", title="Dry Harbour", media_type="movie")
    conn.execute("UPDATE media_items SET tmdb_id = 12, plex_rating_key = '900'")
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('plex_libraries', '[1]', '2026-01-01')"
    )
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('other', 'x', 'viewer', '2026-01-01')"
    )
    guest, other = (
        conn.execute("SELECT id FROM admin_users WHERE username = ?", (name,)).fetchone()[0]
        for name in ("guest", "other")
    )
    for user, level, tmdb_id in ((guest, 2, 11), (other, -1, 12)):
        conn.execute(
            "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, title, updated_at)"
            " VALUES (?, 'movie', ?, ?, 'x', '2026-01-01')",
            (user, tmdb_id, level),
        )
    for user, tmdb_id in ((guest, 12), (other, 11)):
        conn.execute(
            "INSERT INTO user_seen_titles (user_id, media_type, tmdb_id, title, seen_at)"
            " VALUES (?, 'movie', ?, 'x', '2026-01-01')",
            (user, tmdb_id),
        )
    conn.commit()

    def item(title, tmdb_id, ref, state="ready"):
        return strip.StripItem(
            key=title, title=title, kind="movie", state=state, tmdb_id=tmdb_id, ref=ref,
            ready_seconds=50 if state == "ready" else None,
        )  # fmt: skip

    held = strip.Shared(clock=lambda: 0.0)
    items = (
        item("Ember Coast", 11, "tmdb-movie-11"),
        item("Dry Harbour", 12, "movie-900"),
        item("On its way", 13, "tmdb-movie-13", "downloading"),
        item("Unknown", None, None),
    )
    held.get(lambda _before: strip.Strip(items))
    monkeypatch.setattr(strip, "shared", held)
    _as_admin(conn)

    ember, harbour, coming, unknown = _get(viewer).json()["items"]
    said = ("tmdb_ref", "level", "watched", "mark_kind", "mark_key")
    assert [ember[k] for k in said] == ["tmdb-movie-11", 2, False, None, None]
    assert [harbour[k] for k in said] == ["tmdb-movie-12", None, True, "movie", "900"]
    assert coming["tmdb_ref"] == "tmdb-movie-13"
    assert not {"level", "watched"} & {*coming, *unknown}


def test_the_downloads_page_s_poll_tells_the_ring_and_asks_the_engine_nothing_more(
    engine, viewer, monkeypatch
):
    asked, by_the_ring = [], []
    real, ring = engine.queue, downloads._ring
    monkeypatch.setattr(engine, "queue", lambda: asked.append(1) or real())

    def counted(*args, **kwargs):
        before = len(asked)
        made = ring(*args, **kwargs)
        by_the_ring.append(len(asked) - before)
        return made

    monkeypatch.setattr(downloads, "_ring", counted)
    told = viewer.get("/api/downloads").json()["strip"]
    assert told["summary"]["total"] == 2 and told["summary"]["percent"] == 40
    # Who and what they are the page knows already; a viewer is told no more by this.
    assert told["items"] == []
    assert by_the_ring == [0]
    # As prompt as the page: the next poll has what it found, with no held answer before it.
    engine.progress(_ref(engine, 11), 200)
    again = viewer.get("/api/downloads").json()["strip"]
    assert again["summary"]["percent"] == 60
    assert _get(viewer).json()["summary"] == again["summary"]


def test_an_engine_that_stops_answering_leaves_the_ring_on_downloads_what_it_shows(
    engine, viewer, monkeypatch
):
    monkeypatch.setattr("mediaman.web.routes.downloads._BUILT_HOLD_S", 0.0)
    viewer.get("/api/downloads")
    _break(engine, monkeypatch)
    after = viewer.get("/api/downloads").json()
    assert after["strip"]["summary"]["total"] == len(after["queue"]) + bool(after["hero"]) == 0
    assert after["strip"]["outage"] == "Downloads aren’t available"


def test_a_download_carries_what_critics_scored_it_as_the_ratings_cache_holds(engine, viewer, conn):
    conn.execute(
        "INSERT INTO ratings_cache (tmdb_id, media_type, imdb_rating, rt_rating, metascore,"
        " fetched_at) VALUES (11, 'movie', '7.1', '93%', NULL, '2026-01-01T00:00:00+00:00')"
    )
    conn.commit()
    harbour, ember = _get(viewer).json()["items"]
    assert (ember.get("rt"), ember.get("imdb")) == (93, "7.1")
    assert "rt" not in harbour


def test_a_download_is_noted_by_its_year_for_its_scores_to_be_asked(engine, viewer, monkeypatch):
    monkeypatch.setattr(ratings_warm, "_wanted", {})
    _download(engine, 13, "Old Tide", year=2019)

    old = _by_title(_get(viewer).json()["items"])["Old Tide"]

    assert old["year"] == 2019
    assert ratings_warm._wanted[("movie", 13)] == ("Old Tide", 2019)


def _every_state(engine, conn):
    """Films in each state the grid shows; Dry Harbour is held by the library."""
    _coming_soon(engine, 13, "Lanterns")
    engine.know_movie(14, "Quiet Field", year=2024)
    engine.add_title(TitleKey("movie", 14))
    engine.hold(_download(engine, 15, "Grey Pier"), "No files found")
    insert_media_item(conn, id="900", title="Dry Harbour", media_type="movie")
    conn.execute("UPDATE media_items SET tmdb_id = 12 WHERE id = '900'")
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('plex_libraries', '[1]', '2026-01-01')"
    )
    conn.commit()


def _page_items(body):
    return [*([body["hero"]] if body["hero"] else []), *body["queue"], *body["upcoming"]]


def test_every_download_on_the_page_opens_the_title_the_row_s_card_opens(engine, viewer, conn):
    _every_state(engine, conn)

    items = _get(viewer).json()["items"]
    row = {i["title"]: i["title_ref"] for i in items}
    page = {
        i["title"]: (i["state"], i["title_ref"])
        for i in _page_items(viewer.get("/api/downloads").json())
    }

    assert page == {
        "Ember Coast": ("downloading", "tmdb-movie-11"),
        "Dry Harbour": ("downloading", "movie-900"),
        "Lanterns": ("upcoming", "tmdb-movie-13"),
        "Quiet Field": ("searching", "tmdb-movie-14"),
        "Grey Pier": ("needs_attention", "tmdb-movie-15"),
    }
    assert row == {i["title"]: i["ref"] for i in items}
    assert {t: ref for t, (_, ref) in page.items() if t in row} == row


def test_the_page_and_the_row_carry_what_critics_scored_each_download_as_the_cache_holds(
    engine, viewer, conn, monkeypatch
):
    monkeypatch.setattr(ratings_warm, "_wanted", {})
    conn.execute(
        "INSERT INTO ratings_cache (tmdb_id, media_type, imdb_rating, rt_rating, metascore,"
        " fetched_at) VALUES (11, 'movie', '7.1', '93%', NULL, '2026-01-01T00:00:00+00:00'),"
        " (12, 'movie', '6.4', NULL, NULL, '2026-01-01T00:00:00+00:00')"
    )
    conn.commit()

    page = {i["title"]: i["scores"] for i in _page_items(viewer.get("/api/downloads").json())}
    row = {i["title"]: i["scores"] for i in _get(viewer).json()["items"]}

    assert (
        page
        == row
        == {
            "Ember Coast": {"rt": 93, "imdb": "7.1"},
            "Dry Harbour": {"rt": None, "imdb": "6.4"},
        }
    )
    # The scores are read from the cache; OMDb is left to the background job.
    assert set(ratings_warm._wanted) == {("movie", 11), ("movie", 12)}


def test_a_title_coming_soon_has_no_scores_where_the_cache_holds_none(engine, viewer):
    _coming_soon(engine, 13, "Lanterns")

    (soon,) = viewer.get("/api/downloads").json()["upcoming"]

    assert (soon["title_ref"], soon["scores"]) == ("tmdb-movie-13", None)


def test_a_title_looking_for_a_copy_tells_an_admin_alone_since_when_it_has_been_searched(
    engine, viewer, conn
):
    _every_state(engine, conn)
    _as_admin(conn)

    items = _by_title(_page_items(viewer.get("/api/downloads").json()))

    assert items["Quiet Field"]["searching_since"] > 0
    assert items["Ember Coast"]["searching_since"] == 0.0

    conn.execute("UPDATE admin_users SET role = 'viewer'")
    conn.commit()
    items = _by_title(_page_items(viewer.get("/api/downloads").json()))
    assert "searching_since" not in items["Quiet Field"]


def test_titles_the_row_does_not_show_are_noted_for_their_scores_by_the_page(
    engine, viewer, monkeypatch
):
    monkeypatch.setattr(strip, "MAX_ITEMS", 1)
    _coming_soon(engine, 13, "Lanterns")
    _get(viewer)
    monkeypatch.setattr(ratings_warm, "_wanted", {})

    viewer.get("/api/downloads")

    assert set(ratings_warm._wanted) == {("movie", 11), ("movie", 12), ("movie", 13)}


def test_what_finished_says_when_it_did_and_how_big_its_file_is(engine, viewer, conn):
    _as_admin(conn)
    engine.finish(_ref(engine, 11))
    engine.know_show(5, "Harrow Lane", tvdb_id=50, seasons={1: [date(2025, 1, 1)]})
    show_key = TitleKey("tv", 5)
    engine.add_title(show_key)
    engine.offer(
        Release(show_key, "s", 1, "Indexer A", "Harrow.S01", "1080p", 1000, 1, (EpisodeRef(1, 1),))
    )
    engine.run_searches()
    engine.finish(_ref(engine, 5))

    items = _by_title(_get(viewer).json()["items"])

    film, show, coming = items["Ember Coast"], items["Harrow Lane"], items["Dry Harbour"]
    assert (film["state"], film["size_bytes"]) == ("ready", 1000)
    assert (show["state"], show["size_bytes"]) == ("ready", None)
    assert film["finished_at"] and show["finished_at"]
    assert (coming["finished_at"], coming["size_bytes"]) == (None, None)


def _delete_title(conn, media_type, tmdb_id, title, *, at, season=None):
    audit_id = conn.execute(
        "INSERT INTO audit_log (media_item_id, action, created_at) VALUES ('x', 'deleted', ?)",
        (at.isoformat(),),
    ).lastrowid
    conn.execute(
        "INSERT INTO deleted_media (audit_id, media_type, tmdb_id, season_number, title)"
        " VALUES (?, ?, ?, ?, ?)",
        (audit_id, media_type, tmdb_id, season, title),
    )
    conn.commit()


def _finished_film(engine, conn):
    _as_admin(conn)
    engine.finish(_ref(engine, 11))


def test_a_title_deleted_after_its_download_landed_leaves_the_row(engine, viewer, conn):
    _finished_film(engine, conn)
    kept = _by_title(_get(viewer).json()["items"])["Ember Coast"]
    assert kept["state"] == "ready" and kept["playable"] is False

    _delete_title(conn, "movie", 11, "Ember Coast", at=now_utc())
    strip.shared.clear()

    assert "Ember Coast" not in _by_title(_get(viewer).json()["items"])


def test_a_deletion_before_the_download_landed_does_not_hide_it(engine, viewer, conn):
    _finished_film(engine, conn)
    _delete_title(conn, "movie", 11, "Ember Coast", at=now_utc() - timedelta(days=3))

    assert "Ember Coast" in _by_title(_get(viewer).json()["items"])


def _landed_show(engine, conn, *, media_type="tv_season", scanned_since=True, seasons=(1,)):
    """A show's download done a moment ago, of which the library holds *seasons* as read before
    that, and a film read since, unless *scanned_since* is false."""
    engine.know_show(5, "The Show", tvdb_id=50, seasons={1: [date(2025, 1, 1)]})
    key = TitleKey("tv", 5)
    engine.add_title(key)
    engine.offer(
        Release(key, "s", 1, "Indexer A", "Show.S01", "1080p", 1000, 1, (EpisodeRef(1, 1),))
    )
    engine.run_searches()
    engine.finish(_ref(engine, 5))
    for season in seasons:
        _insert_tv_season(conn, media_id=f"s{season}", season=season)
    before = (now_utc() - timedelta(days=1)).isoformat()
    conn.execute("UPDATE media_items SET media_type = ?, last_scanned_at = ?", (media_type, before))
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('plex_libraries', '[1]', '2026-01-01')"
    )
    read = now_utc().isoformat() if scanned_since else before
    insert_media_item(conn, id="other", last_scanned_at=read)
    conn.commit()


def _delete_season(conn, season=1):
    conn.execute("DELETE FROM media_items WHERE id = ?", (f"s{season}",))
    _delete_title(conn, "tv_season", None, "The Show", at=now_utc(), season=season)
    clear_library_index()
    strip.shared.clear()


def _strip_titles(conn, viewer):
    _as_admin(conn)
    return set(_by_title(_get(viewer).json()["items"]))


@pytest.mark.parametrize("media_type", ["tv_season", "anime_season"])
def test_a_show_deleted_after_its_download_landed_leaves_the_row(engine, viewer, conn, media_type):
    _landed_show(engine, conn, media_type=media_type)
    assert "The Show" in _strip_titles(conn, viewer)

    _delete_season(conn)

    assert "The Show" not in _strip_titles(conn, viewer)


def test_deleting_an_old_season_keeps_a_show_that_landed_and_is_not_scanned_yet(
    engine, viewer, conn
):
    _landed_show(engine, conn, scanned_since=False)

    _delete_season(conn)

    assert "The Show" in _strip_titles(conn, viewer)


def test_a_show_with_a_season_left_in_the_library_stays(engine, viewer, conn):
    _landed_show(engine, conn, seasons=(1, 2))

    _delete_season(conn)

    assert "The Show" in _strip_titles(conn, viewer)


def test_a_show_with_a_season_still_downloading_stays(engine, conn):
    _landed_show(engine, conn)
    _delete_season(conn)
    ready = StripItem(key="a", title="The Show", kind="show", state="ready", ready_seconds=60)
    coming = replace(ready, key="b", state="downloading", ready_seconds=None)

    shown = mark_playable(conn, [ready, coming], LibraryIndex())

    assert [i.key for i in shown] == ["a", "b"]


def test_each_download_says_whether_the_person_asking_asked_for_it(engine, viewer, conn):
    _as_admin(conn, asked=False)
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('other', 'x', 'admin', '2026-01-01')"
    )
    requested.record(conn, "guest", "movie", 11, now_utc())
    requested.record(conn, "other", "movie", 12, now_utc())
    body = _get(viewer).json()
    # an admin's row has everybody's; only the guest's own is marked theirs
    assert {i["title"]: i["mine"] for i in body["items"]} == {
        "Ember Coast": True,
        "Dry Harbour": False,
    }


def test_a_person_s_own_download_is_sent_past_the_row_s_limit(engine, viewer, conn, monkeypatch):
    monkeypatch.setattr(strip, "MAX_ITEMS", 1)
    _as_admin(conn, asked=False)
    asked_at = now_utc()
    requested.record(conn, "guest", "movie", 11, asked_at)
    items = _get(viewer).json()["items"]
    assert [(i["title"], i["mine"]) for i in items] == [
        ("Dry Harbour", False),
        ("Ember Coast", True),
    ]
    assert items[1]["asked_at"] == asked_at.isoformat()


def test_a_film_not_out_yet_keeps_its_request_open(engine, viewer, conn):
    _coming_soon(engine, 13, "Lanterns")
    requested.record(conn, "guest", "movie", 13, now_utc() - timedelta(hours=1))
    assert _get(viewer).json()["soon"] == 1
    open_requests = conn.execute(
        "SELECT COUNT(*) FROM user_download_requests WHERE done_at IS NULL AND tmdb_id = 13"
    ).fetchone()[0]
    assert open_requests == 1


def _held_harbour(engine, viewer, conn) -> dict:
    """The strip's item of a film the library holds."""
    insert_media_item(conn, id="900", title="Dry Harbour", media_type="movie")
    conn.execute("UPDATE media_items SET tmdb_id = 12 WHERE id = '900'")
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('plex_libraries', '[1]', '2026-01-01')"
    )
    conn.commit()
    return _by_title(_get(viewer).json()["items"])["Dry Harbour"]


def test_a_library_poster_in_the_strip_is_asked_at_its_largest_drawing(engine, viewer, conn):
    # The Downloading page draws the strip's poster as a whole card, up to 170 CSS px wide.
    assert _held_harbour(engine, viewer, conn)["poster_url"] == "/api/poster/900?w=360"


def test_a_library_poster_in_the_strip_is_also_given_at_its_smallest_drawings(engine, viewer, conn):
    # The top bar's list and the Downloading row draw it 36 to 52 CSS px wide.
    assert _held_harbour(engine, viewer, conn)["small_poster_url"] == "/api/poster/900?w=200"


def test_a_library_backdrop_in_the_strip_is_asked_at_the_narrower_width(engine, viewer, conn):
    assert _held_harbour(engine, viewer, conn)["art_url"] == "/api/poster/900?kind=art&w=1280"
