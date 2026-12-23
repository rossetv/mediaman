"""The Downloading page, its actions and the top bar's strip while the engine is on."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import coming_up, requested, strip, titles
from mediaman.domain.downloads.queue import _reset_previous_queue
from mediaman.domain.engine import current, news_server, state
from mediaman.domain.engine.api import Asks, EpisodeRef, QueueStatus, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.library import store
from mediaman.domain.library.catalog import clear_library_index
from mediaman.domain.media_actions.jobs import forget_built
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.downloads import router as downloads_router
from mediaman.web.routes.downloads_strip import router as strip_router
from tests.helpers.factories import insert_settings

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
FILM, DONE = TitleKey("movie", 601), TitleKey("movie", 602)


@pytest.fixture
def on(monkeypatch):
    """The engine on and starting; the clock at NOW."""

    def clear():
        _reset_previous_queue()
        strip.shared.clear()
        coming_up.forget()
        clear_library_index()

    clear()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [None])
    for target in (
        "domain.downloads.queue",
        "web.routes.downloads_strip",
        "domain.downloads.titles",
    ):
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


def _rows(client) -> list[dict]:
    return client.get("/api/downloads").json()["items"]


def test_on_the_page_lists_the_engines_download_with_its_title_to_open(fake, admin):
    _fill(fake)

    arrived, row = _rows(admin)

    assert (row["key"], row["state"], row["percent"]) == ("movie-601", "downloading", 75)
    # The film just imported is not in Plex yet.
    assert (arrived["title"], arrived["arriving"]) == ("Dry Harbour", True)
    assert row["href"].startswith("/movie/") and "601" in row["href"]


def test_on_the_strip_tells_a_title_the_engines_year_and_a_ready_films_size(fake, admin):
    _fill(fake)

    items = {i["title"]: i for i in admin.get("/api/downloads/strip").json()["items"]}

    assert items["Ember Coast"]["year"] == 2025
    assert items["Dry Harbour"]["state"] == "ready"
    assert items["Dry Harbour"]["size_bytes"] == 4096


def test_on_the_strip_tells_each_title_as_the_downloads_list_has_it(fake, admin):
    _fill(fake)
    fake.know_movie(603, "Still Water", year=2024)
    fake.add_title(TitleKey("movie", 603))
    fake.run_searches()  # nothing is offered, so it is only wanted

    items = {i["title"]: i for i in admin.get("/api/downloads/strip").json()["items"]}
    listed = {r["title"]: r for r in _rows(admin)}

    for title, group in (("Still Water", "looking"), ("Ember Coast", "way")):
        told = items[title]["listed"]
        assert told["group"] == group
        assert (told["key"], told["state"]) == (listed[title]["key"], listed[title]["state"])
        assert "episodes" not in told


def test_on_the_page_is_drawn_with_each_download_as_the_list_has_it(fake, admin, templates_stub):
    _fill(fake)
    told = {i["title"]: i["listed"] for i in admin.get("/api/downloads/strip").json()["items"]}

    admin.app.state.templates = templates_stub
    page = admin.get("/downloads").json()["page_data"]

    drawn = {i["title"]: i["listed"] for i in page["downloading"]["items"]}
    assert drawn == told and drawn["Ember Coast"]["group"] == "way"


def test_on_while_starting_the_strip_leaves_every_open_request_open(on, admin, conn):
    requested.record(conn, "alex", "movie", FILM.tmdb_id, NOW - timedelta(days=1))

    admin.get("/api/downloads/strip")

    open_rows = conn.execute("SELECT COUNT(*) FROM user_download_requests WHERE done_at IS NULL")
    assert open_rows.fetchone()[0] == 1


@pytest.mark.parametrize(
    ("finished", "row"),
    [
        (None, ("way", "searching", "another", "another")),
        (NOW.isoformat(), ("back", "tried", "none_better", None)),
    ],
    ids=["still-searching", "none-found"],
)
def test_on_a_replacement_asked_for_again_has_a_row_though_nothing_is_missing(
    fake, admin, conn, finished, row
):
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
        (movie, NOW.isoformat(), finished, finished and "none_taken"),
    )
    conn.commit()

    (card,) = _rows(admin)

    assert (card["group"], card["state"], card.get("told"), card.get("copy")) == row


@pytest.mark.parametrize("let_go", [False, True])
def test_a_try_for_another_copy_that_brought_one_in_doubt_asks_in_the_titles_one_row(
    fake, admin, conn, let_go
):
    stamp = NOW.isoformat()
    movie = store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="Ember Coast", now=stamp)
    store.add_movie_file(conn, movie, "Ember Coast.mkv", stamp)
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=movie, release_title="t1",
        origin="upgrade", now=stamp, movie_id=movie,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "cancelled", stamp, error=state.TRIED_ANOTHER)
    conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, reason, priority, created_at,"
        " finished_at, outcome) VALUES ('movie', ?, 'retry', 1, ?, ?, 'none_taken')",
        (movie, stamp, stamp),
    )
    conn.commit()
    fake.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    fake.add_title(FILM)
    fake.offer(_release(FILM, "one"))
    fake.finish(fake.grab(_release(FILM, "one")))
    fake.offer(_release(FILM, "two"))
    ref = fake.grab(_release(FILM, "two"), replace_existing=True)
    fake.fail_in_doubt(ref, "two.mkv", "its name says another")
    if let_go:
        fake.remove_kept(ref)
    rows = _rows(admin)
    tried = [row["told"] for row in rows if row["state"] == "tried"]
    asks = [row["kept"]["file"] for row in rows if row.get("stuck") == "doubt"]
    # One removed is a try that brought nothing: the row does not vanish with it.
    assert (tried, asks) == ((["none_better"], []) if let_go else ([], ["two.mkv"]))


def test_the_page_is_told_that_with_eviction_off_a_yes_removes_no_title(fake, admin, conn):
    insert_settings(conn, eviction_mode="off")
    fake.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    fake.add_title(FILM)
    fake.find_in_doubt(FILM, "one", "its name could also mean another")

    (row,) = _rows(admin)

    assert (row["kept"]["found"], row["kept"]["evicts"]) == (True, False)


@pytest.mark.parametrize("kept", [1, 3], ids=["another-seasons-copy", "its-own-seasons-copy"])
def test_a_copy_kept_in_doubt_explains_a_failed_try_of_its_own_season_alone(
    fake, admin, conn, kept
):
    stamp, show = NOW.isoformat(), TitleKey("tv", 700)
    series = store.add_series(conn, tmdb_id=show.tmdb_id, title="Salt Road", now=stamp)
    episode = store.add_episode(conn, series, 3, 1)
    store.add_episode_file(conn, [episode], "three.mkv", stamp)
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="tv", title_id=series, release_title="t1",
        origin="upgrade", now=stamp, episode_ids=[episode],
    )  # fmt: skip
    state.set_grab_state(conn, grab, "cancelled", stamp, error=state.TRIED_ANOTHER)
    conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, season_number, reason, priority,"
        " created_at, finished_at, outcome)"
        " VALUES ('tv', ?, 3, 'retry', 1, ?, ?, 'none_taken')",
        (series, stamp, stamp),
    )
    conn.commit()
    aired = [date(2025, 1, 1)]
    fake.know_show(show.tmdb_id, "Salt Road", tvdb_id=900, seasons={1: aired, 3: aired})
    fake.add_title(show, frozenset({kept}))
    first, second = (
        replace(_release(show, name), episodes=(EpisodeRef(kept, 1),)) for name in ("one", "two")
    )
    fake.offer(first)
    fake.finish(fake.grab(first))
    fake.offer(second)
    ref = fake.grab(second, replace_existing=True)
    fake.fail_in_doubt(ref, "odd.mkv", "its name says another")

    rows = _rows(admin)

    tried = [row["told"] for row in rows if row["state"] == "tried"]
    asks = [row["kept"]["file"] for row in rows if row.get("stuck") == "doubt"]
    assert (tried, asks) == ((["none_better"] if kept == 1 else []), ["odd.mkv"])


def test_a_find_the_librarys_absent_disk_holds_up_is_told_as_such(fake, admin):
    fake.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    fake.add_title(FILM)
    fake.searched(FILM, outcome="library_away")

    (row,) = _rows(admin)

    assert row["told"] == "library_away"


@pytest.mark.parametrize("held", [True, False], ids=["another-copy", "nothing-there"])
def test_a_find_the_news_server_holds_up_is_told_as_such_and_is_not_over(fake, admin, conn, held):
    stamp = NOW.isoformat()
    if held:
        movie = store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="Ember Coast", now=stamp)
        store.add_movie_file(conn, movie, "Ember Coast.mkv", stamp)
        grab = state.begin_grab(
            conn, tracking_id="t1", kind="movie", title_id=movie, release_title="Release.601",
            origin="upgrade", now=stamp, movie_id=movie,
        )  # fmt: skip
        state.set_grab_state(conn, grab, "cancelled", stamp, error=state.TRIED_ANOTHER)
        conn.execute(
            "INSERT INTO engine_search_jobs (kind, title_id, reason, priority, created_at,"
            " finished_at, outcome) VALUES ('movie', ?, 'retry', 1, ?, ?, 'client_busy')",
            (movie, stamp, stamp),
        )
        conn.commit()
    else:
        fake.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
        fake.add_title(FILM)
        fake.searched(FILM, outcome="client_busy")
    (busy,) = _rows(admin)
    assert busy.get("told") == "client_busy"

    news_server.stalled(conn, now=stamp)
    titles.reset()
    (card,) = _rows(admin)

    assert (card["state"], card["told"], "clear" in card["can"]) == (
        "searching",
        "news_server",
        False,
    )


def test_on_a_replacements_row_lasts_as_long_as_the_episode_it_was_for_has_a_file(
    fake, admin, conn
):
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
        return [c["title"] for c in _rows(admin)]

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

    from mediaman.domain.downloads import titles
    from mediaman.domain.library.catalog import _discover
    from mediaman.platform.rate_limit import RateLimiter
    from mediaman.platform.storage import disk_cache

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
    monkeypatch.setattr(titles.TmdbClient, "from_db", lambda *_a, **_k: tmdb)
    monkeypatch.setattr(_discover, "_POSTER_READS", _InlinePool())
    monkeypatch.setattr(_discover, "_POSTER_LIMITER", RateLimiter(100, 60, key="actor"))
    _fill(fake)

    body = admin.get("/api/downloads").json()

    assert "emberCoastPoster01.jpg" in body["items"][0]["poster_url"]
    assert ("movie", FILM.tmdb_id) in asked
    admin.get("/api/downloads")
    assert asked.count(("movie", FILM.tmdb_id)) == 1


def test_on_a_tmdb_that_fails_leaves_the_page_without_a_poster_and_is_not_asked_each_view(
    fake, admin, monkeypatch, tmp_path
):

    from mediaman.domain.downloads import titles
    from mediaman.domain.library.catalog import _discover
    from mediaman.platform.http import SafeHTTPError
    from mediaman.platform.rate_limit import RateLimiter
    from mediaman.platform.storage import disk_cache

    disk_cache.init(tmp_path)
    asked = []

    def details(media_type, tmdb_id):
        asked.append((media_type, tmdb_id))
        raise SafeHTTPError(status_code=500, body_snippet="", url="https://tmdb.invalid")

    tmdb = SimpleNamespace(token="t", details_or_raise=details)
    monkeypatch.setattr(titles.TmdbClient, "from_db", lambda *_a, **_k: tmdb)
    monkeypatch.setattr(_discover, "_POSTER_READS", _InlinePool())
    monkeypatch.setattr(_discover, "_POSTER_LIMITER", RateLimiter(100, 60, key="actor"))
    _fill(fake)

    first = admin.get("/api/downloads")
    again = admin.get("/api/downloads")

    assert first.status_code == again.status_code == 200
    assert {i["poster_url"] for i in again.json()["items"]} == {""}
    assert asked.count(("movie", FILM.tmdb_id)) == 1


def test_a_title_of_an_empty_folder_gives_only_an_admin_the_page_that_asks(
    fake, admin, conn, monkeypatch
):
    fake.know_movie(FILM.tmdb_id, "Ember Coast", year=2025)
    fake.add_title(FILM)
    fake.searched(FILM, outcome="library_away")
    queue = fake.queue
    page = "settings/files/library-7"
    monkeypatch.setattr(
        fake, "queue", lambda: tuple(replace(q, asks=Asks("films", page)) for q in queue())
    )

    requested.record(conn, "alex", "movie", FILM.tmdb_id, NOW - timedelta(days=1))

    [mine] = _rows(admin)
    conn.execute("UPDATE admin_users SET role = 'viewer'")
    conn.commit()
    [theirs] = _rows(admin)

    assert mine["asks"] == {"folder": "films", "page": page, "unwritable": False}
    assert theirs["asks"] == {"folder": "films", "page": "", "unwritable": False}
