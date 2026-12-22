"""The Downloading page, its actions and the top bar's strip while the engine is on."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import coming_up, requested, strip
from mediaman.domain.downloads.queue import _reset_previous_queue
from mediaman.domain.engine import current, news_server, state
from mediaman.domain.engine.api import QueueStatus, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.importing.run import not_placed_reason
from mediaman.domain.engine.library import store
from mediaman.domain.library.catalog import clear_library_index
from mediaman.domain.media_actions import jobs
from mediaman.domain.media_actions.jobs import forget_built
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.downloads import router as downloads_router
from mediaman.web.routes.downloads_strip import router as strip_router

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
FILM, DONE = TitleKey("movie", 601), TitleKey("movie", 602)


@pytest.fixture
def on(monkeypatch):
    """The engine on and starting; the clock at NOW."""

    def clear():
        _reset_previous_queue()
        strip.shared.clear()
        strip.on_page.clear()
        coming_up.forget()
        clear_library_index()

    clear()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [None])
    for target in ("domain.downloads.queue", "web.routes.downloads_strip"):
        monkeypatch.setattr(f"mediaman.{target}.now_utc", lambda: NOW)
    yield
    clear()


@pytest.fixture
def fake(on, monkeypatch):
    engine = FakeEngine(now=NOW - timedelta(minutes=1))
    monkeypatch.setattr(current, "_published", [engine])
    return engine


@pytest.fixture
def admin(app_factory, conn):
    # Not create_user: hashing a password takes a second.
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('alex', 'x', 'admin', '2026-01-01')"
    )
    conn.commit()
    client = TestClient(app_factory(downloads_router, strip_router, conn=conn))
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "alex"))
    return client


def _release(key: TitleKey, name: str) -> Release:
    return Release(
        key=key,
        guid=name,
        indexer_id=1,
        indexer="Indexer A",
        name=name,
        quality="1080p",
        size_bytes=4096,
        age_days=1,
    )


def _fill(engine: FakeEngine) -> str:
    """A film downloading, and a film imported a minute before NOW; the download's ref."""
    engine.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    engine.know_movie(DONE.tmdb_id, "Dry Harbour", year=2024)
    for key in (FILM, DONE):
        engine.add_title(key)
        engine.offer(_release(key, f"Release.{key.tmdb_id}"))
    engine.run_searches()
    refs = {q.key: q.ref for q in engine.queue() if q.status is not QueueStatus.SEARCHING}
    engine.progress(refs[FILM], 1024, bytes_per_second=10)
    engine.finish(refs[DONE])
    return refs[FILM]


def test_on_the_page_lists_the_engines_download_with_its_title_to_open(fake, admin):
    ref = _fill(fake)

    body = admin.get("/api/downloads").json()

    assert body["hero"]["id"] == f"engine:{ref}" and body["hero"]["progress"] == 75
    assert body["hero"]["title_ref"] == f"tmdb-movie-{FILM.tmdb_id}"
    assert [i["title"] for i in body["recent"]] == ["Dry Harbour"]


def test_on_the_strip_tells_a_title_the_engines_year_and_a_ready_films_size(fake, admin):
    _fill(fake)

    items = {i["title"]: i for i in admin.get("/api/downloads/strip").json()["items"]}

    assert items["Ember Coast"]["year"] == 2025
    assert items["Dry Harbour"]["state"] == "ready"
    assert items["Dry Harbour"]["size_bytes"] == 4096


def test_on_while_starting_an_abandon_answers_503_that_the_engine_is_starting(on, admin):
    reply = admin.post(f"/api/downloads/engine:search-movie-{FILM.tmdb_id}/abandon", json={})

    assert reply.status_code == 503
    assert current.STARTING in reply.text


def test_on_while_starting_the_strip_leaves_every_open_request_open(on, admin, conn):
    requested.record(conn, "alex", "movie", FILM.tmdb_id, NOW - timedelta(days=1))

    admin.get("/api/downloads/strip")

    open_rows = conn.execute("SELECT COUNT(*) FROM user_download_requests WHERE done_at IS NULL")
    assert open_rows.fetchone()[0] == 1


def test_on_an_admin_abandons_a_film_the_engine_has_long_searched_for(on, admin, monkeypatch):
    engine = FakeEngine(now=NOW - timedelta(hours=11))
    engine.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    engine.add_title(FILM)
    engine.advance(timedelta(hours=11))
    monkeypatch.setattr(current, "_published", [engine])

    reply = admin.post(f"/api/downloads/engine:search-movie-{FILM.tmdb_id}/abandon", json={})

    assert reply.status_code == 200
    assert engine.queue() == ()


def test_on_an_admin_has_the_engine_try_another_copy_of_a_stuck_download(fake, admin):
    ref = _fill(fake)
    fake.offer(_release(FILM, "Release.Other"))
    fake.hold(ref, "the download is broken")

    reply = admin.post(f"/api/downloads/engine:{ref}/try-again", json={})

    assert reply.status_code == 200
    assert [q.release_name for q in fake.queue() if q.key == FILM] == ["Release.Other"]


@pytest.mark.parametrize(
    ("finished", "outcome", "said"),
    [
        (None, None, "looking"),
        (NOW.isoformat(), "none_taken", "No other copy found yet"),
        (
            NOW.isoformat(),
            "daily_limit",
            "Every indexer has used up its daily limit: ask again after midnight UTC",
        ),
    ],
    ids=["still-searching", "none-found", "daily-limit"],
)
def test_on_a_title_searched_for_says_how_its_try_for_another_copy_stands(
    fake, admin, conn, finished, outcome, said
):
    fake.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    fake.add_title(FILM)
    movie = store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="Ember Coast", now=NOW.isoformat())
    conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, reason, priority, created_at,"
        " finished_at, outcome) VALUES ('movie', ?, 'retry', 1, ?, ?, ?)",
        (movie, NOW.isoformat(), finished, outcome),
    )
    conn.commit()

    body = admin.get("/api/downloads").json()

    cards = [*([body["hero"]] if body["hero"] else []), *body["queue"]]
    assert [c.get("other_copy") for c in cards] == [said]


@pytest.mark.parametrize(
    ("finished", "outcome", "said"),
    [(None, None, "looking"), (NOW.isoformat(), "none_taken", "No better copy was found")],
    ids=["still-searching", "none-found"],
)
def test_on_a_replacement_asked_for_again_has_a_row_though_nothing_is_missing(
    fake, admin, conn, monkeypatch, finished, outcome, said
):
    monkeypatch.setattr("mediaman.domain.media_actions.jobs.now_utc", lambda: NOW)
    movie = store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="Ember Coast", now=NOW.isoformat())
    store.add_movie_file(conn, movie, "Ember Coast.mkv", NOW.isoformat())
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=movie, release_title="Release.601",
        origin="upgrade", now=NOW.isoformat(), movie_id=movie,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "cancelled", NOW.isoformat(), error=state.TRIED_ANOTHER)
    conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, reason, priority, created_at,"
        " finished_at, outcome) VALUES ('movie', ?, 'retry', 1, ?, ?, ?)",
        (movie, NOW.isoformat(), finished, outcome),
    )
    conn.commit()

    body = admin.get("/api/downloads").json()

    cards = [*([body["hero"]] if body["hero"] else []), *body["queue"]]
    assert [(c["title"], c["other_copy"], c["other_copy_hint"]) for c in cards] == [
        ("Ember Coast", said, "The file you have stays")
    ]
    assert cards[0].get("finished", False) is (outcome is not None)


@pytest.mark.parametrize("let_go", [False, True])
def test_a_try_for_another_copy_that_brought_one_in_doubt_says_who_has_to_look(
    fake, admin, conn, monkeypatch, let_go
):
    monkeypatch.setattr("mediaman.domain.media_actions.jobs.now_utc", lambda: NOW)
    stamp = NOW.isoformat()
    movie = store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="Ember Coast", now=stamp)
    store.add_movie_file(conn, movie, "Ember Coast.mkv", stamp)

    def grab(tracking):
        return state.begin_grab(
            conn, tracking_id=tracking, kind="movie", title_id=movie, release_title=tracking,
            origin="upgrade", now=stamp, movie_id=movie,
        )  # fmt: skip

    state.set_grab_state(conn, grab("t1"), "cancelled", stamp, error=state.TRIED_ANOTHER)
    for tracking in ("t2", "t3"):
        doubted = grab(tracking)
        state.set_grab_state(conn, doubted, "failed", stamp)
        state.hold_failed_grab(
            conn, doubted, stamp, error=not_placed_reason(1, "its name says"), in_doubt=True
        )
        if let_go:
            state.drop_in_doubt(conn, doubted, stamp)
    conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, reason, priority, created_at,"
        " finished_at, outcome) VALUES ('movie', ?, 'retry', 1, ?, ?, 'none_taken')",
        (movie, stamp, stamp),
    )
    conn.commit()

    body = admin.get("/api/downloads").json()

    # One let go is a try that brought nothing: the row does not vanish with it.
    cards = [*([body["hero"]] if body["hero"] else []), *body["queue"]]
    [said] = [c["other_copy"] for c in cards if c.get("other_copy")]
    assert ("No better copy" if let_go else "An admin has to say") in said


def test_a_try_for_another_copy_the_news_server_holds_up_says_so_and_is_not_over(
    on, conn, monkeypatch
):
    monkeypatch.setattr(jobs, "now_utc", lambda: NOW)
    stamp = NOW.isoformat()
    movie = store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="Ember Coast", now=stamp)
    store.add_movie_file(conn, movie, "Ember Coast.mkv", stamp)
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=movie, release_title="Release.601",
        origin="upgrade", now=stamp, movie_id=movie,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "cancelled", stamp, error=state.TRIED_ANOTHER)
    news_server.stalled(conn, now=stamp)
    conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, reason, priority, created_at,"
        " finished_at, outcome) VALUES ('movie', ?, 'retry', 1, ?, ?, 'client_busy')",
        (movie, stamp, stamp),
    )
    conn.commit()

    (admins,) = jobs.other_copy_rows(conn, [], admin=True)
    (viewers,) = jobs.other_copy_rows(conn, [], admin=False)

    assert news_server.CAUSE in admins["other_copy"] and news_server.CAUSE in news_server.PROBLEM
    assert "admin" in viewers["other_copy"] and "NZBGet" not in viewers["other_copy"]
    assert "news server" not in viewers["other_copy"]
    assert not admins["finished"] and not viewers["finished"]


def test_on_a_finished_try_for_another_copy_is_cleared_by_an_admin(fake, admin, conn, monkeypatch):
    monkeypatch.setattr("mediaman.domain.media_actions.jobs.now_utc", lambda: NOW)
    stamp = NOW.isoformat()
    movie = store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="Ember Coast", now=stamp)
    store.add_movie_file(conn, movie, "Ember Coast.mkv", stamp)
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=movie, release_title="Release.601",
        origin="upgrade", now=stamp, movie_id=movie,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "cancelled", stamp, error=state.TRIED_ANOTHER)
    conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, reason, priority, created_at,"
        " finished_at, outcome) VALUES ('movie', ?, 'retry', 1, ?, ?, 'none_taken')",
        (movie, stamp, stamp),
    )
    conn.commit()
    (card,) = admin.get("/api/downloads").json()["queue"]

    cleared = admin.post(f"/api/downloads/{card['id']}/clear", json={})
    again = admin.post(f"/api/downloads/{card['id']}/clear", json={})

    assert (cleared.status_code, again.status_code) == (200, 404)
    assert admin.get("/api/downloads").json()["queue"] == []


def test_on_a_replacements_row_lasts_as_long_as_the_episode_it_was_for_has_a_file(
    fake, admin, conn, monkeypatch
):
    monkeypatch.setattr("mediaman.domain.media_actions.jobs.now_utc", lambda: NOW)
    stamp = NOW.isoformat()
    series = store.add_series(conn, tmdb_id=901, title="Harbour Lights", now=stamp)
    first, second = (store.add_episode(conn, series, 1, n) for n in (1, 2))
    file = store.add_episode_file(conn, first, "S01E01.mkv", stamp)
    grabbed = {"kind": "tv", "title_id": series, "origin": "upgrade", "now": stamp}
    retried = state.begin_grab(
        conn, tracking_id="t1", release_title="t1", episode_ids=[first], **grabbed
    )
    later = state.begin_grab(
        conn, tracking_id="t2", release_title="t2", episode_ids=[second], **grabbed
    )
    state.set_grab_state(conn, retried, "cancelled", stamp, error=state.TRIED_ANOTHER)
    state.set_grab_state(conn, later, "cancelled", stamp, error="cancelled by request")
    conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, season_number, reason, priority,"
        " created_at, finished_at, outcome) VALUES ('tv', ?, 1, 'retry', 1, ?, ?, 'none_taken')",
        (series, stamp, stamp),
    )
    conn.commit()

    def rows() -> list[str]:
        forget_built()
        return [c["title"] for c in admin.get("/api/downloads").json()["queue"]]

    assert rows() == ["Harbour Lights"]
    conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE id = ?", (first,))
    store.remove_file(conn, "episode", file)
    conn.commit()
    assert rows() == []


class _InlinePool:
    """The poster lookups run on the spot, in the caller's thread."""

    def submit(self, fn, *args):
        from concurrent.futures import Future

        done: Future = Future()
        done.set_result(fn(*args))
        return done


def test_on_a_title_with_no_held_tmdb_details_gets_its_poster_from_tmdb(
    fake, admin, monkeypatch, tmp_path
):

    from mediaman.domain.library.catalog import _discover
    from mediaman.platform.rate_limit import RateLimiter
    from mediaman.platform.storage import disk_cache
    from mediaman.web.routes import downloads

    disk_cache.init(tmp_path)
    asked = []

    def details(media_type, tmdb_id):
        asked.append((media_type, tmdb_id))
        return {
            "id": tmdb_id,
            "title": "Ember Coast",
            "poster_path": "/emberCoastPoster01.jpg",
            "genres": [],
        }

    tmdb = SimpleNamespace(token="t", details_or_raise=details)
    monkeypatch.setattr(downloads.TmdbClient, "from_db", lambda *_a, **_k: tmdb)
    monkeypatch.setattr(_discover, "_POSTER_READS", _InlinePool())
    monkeypatch.setattr(_discover, "_POSTER_LIMITER", RateLimiter(100, 60, key="actor"))
    _fill(fake)

    body = admin.get("/api/downloads").json()

    assert "emberCoastPoster01.jpg" in body["hero"]["poster_url"]
    assert ("movie", FILM.tmdb_id) in asked
    admin.get("/api/downloads")
    assert asked.count(("movie", FILM.tmdb_id)) == 1


def test_on_a_tmdb_that_fails_leaves_the_page_without_a_poster_and_is_not_asked_each_view(
    fake, admin, monkeypatch, tmp_path
):

    from mediaman.domain.library.catalog import _discover
    from mediaman.platform.http import SafeHTTPError
    from mediaman.platform.rate_limit import RateLimiter
    from mediaman.platform.storage import disk_cache
    from mediaman.web.routes import downloads

    disk_cache.init(tmp_path)
    asked = []

    def details(media_type, tmdb_id):
        asked.append((media_type, tmdb_id))
        raise SafeHTTPError(status_code=500, body_snippet="", url="https://tmdb.invalid")

    tmdb = SimpleNamespace(token="t", details_or_raise=details)
    monkeypatch.setattr(downloads.TmdbClient, "from_db", lambda *_a, **_k: tmdb)
    monkeypatch.setattr(_discover, "_POSTER_READS", _InlinePool())
    monkeypatch.setattr(_discover, "_POSTER_LIMITER", RateLimiter(100, 60, key="actor"))
    _fill(fake)

    first = admin.get("/api/downloads")
    again = admin.get("/api/downloads")

    assert first.status_code == again.status_code == 200
    assert again.json()["hero"]["poster_url"] == ""
    assert asked.count(("movie", FILM.tmdb_id)) == 1
