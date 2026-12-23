"""Tests for the press that swaps a title's file that cannot play for a copy that plays, and for
where that swap is."""

from __future__ import annotations

import itertools
from datetime import timedelta

import defusedxml.ElementTree as ET
import pytest
from fastapi.testclient import TestClient

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, EpisodeRef
from mediaman.domain.engine.library import store
from mediaman.domain.library.metadata.plex_watch import PlexItem, PlexMedia, PlexWatch
from mediaman.domain.media_actions import requests as download
from mediaman.domain.media_actions import swap
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.middleware.csrf import CSRFOriginMiddleware
from mediaman.web.routes.watch import another_copy_api
from tests.unit.domain.media_actions.test_swap import (
    FILM,
    NOW,
    SHOW,
    FakePlex,
    _Boom,
    coming,
    file_of,
    film_engine,
    finish,
    release,
    show_engine,
    switch_on,
)

PLEX_URL = "http://plex-lan.example.test:32400"
DV5 = PlexMedia(part_id="601", resolution="4k", dovi_profile=5)


def _item(key: str) -> PlexItem:
    # 201 and 202 are episodes 7 and 8 of the show's first season.
    if key in ("201", "202"):
        index = 7 if key == "201" else 8
        return PlexItem("episode", key, "Ep", "", None, 1500, "1", None, False,
                        index=index, parent_index=1, parent_rating_key="210",
                        grandparent_rating_key="199", grandparent_title="Show", media=DV5)  # fmt: skip
    # 404 is in a library this person cannot see.
    library = "9" if key == "404" else "1"
    return PlexItem("movie", key, "Film", "", 2020, 6000, library, None, False, media=DV5)


@pytest.fixture
def engine(request):
    """The download engine: tracking the film, unless a test asks for another."""
    return getattr(request, "param", film_engine)()


@pytest.fixture
def started(monkeypatch):
    """The swaps started, each run through at once rather than in the background."""
    keys: list[str] = []

    def start(secret, key):
        keys.append(key)
        swap.run(get_db(), secret, key)

    monkeypatch.setattr(swap, "start", start)
    return keys


def services(monkeypatch, conn, engine):
    """Plex and the download engine as the routes and the swap reach them, faked; Plex is set
    up, and the engine puts each download in at once."""
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks=False: _item(key))
    monkeypatch.setattr(
        PlexWatch, "_metadata", lambda self, key, query="": (None, ET.fromstring("<Video/>"))
    )
    monkeypatch.setattr(download, "DOWNLOAD_ADMIN_LIMITER", RateLimiter(60, 60, key="actor"))
    monkeypatch.setattr(another_copy_api, "_SEARCH_LIMITER", RateLimiter(60, 60, key="actor"))
    monkeypatch.setattr(another_copy_api, "_STATE_LIMITER", RateLimiter(60, 60, key="actor"))
    switch_on(monkeypatch, conn, engine)
    plays = FakePlex(
        {
            "401": lambda: file_of(engine, FILM),
            "201": lambda: file_of(engine, SHOW, EpisodeRef(1, 7)),
        }
    )
    ticks = itertools.count()
    monkeypatch.setattr(swap, "build_plex_from_db", lambda conn, secret: plays)
    monkeypatch.setattr(swap, "now_utc", lambda: NOW + timedelta(microseconds=next(ticks)))
    monkeypatch.setattr(swap, "_sleep", finish(engine))


@pytest.fixture
def app(app_factory, conn, monkeypatch, engine, started):
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " tmdb_id, added_at, file_path, file_size_bytes)"
        " VALUES ('401', 'Film', 'movie', 1, '401', 603, datetime('now'), '/m', 1),"
        " ('402', 'Unmatched', 'movie', 1, '402', 604, datetime('now'), '/m', 1)"
    )
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, season_number, plex_library_id,"
        " plex_rating_key, tmdb_id, added_at, file_path, file_size_bytes)"
        " VALUES ('210', 'Show', 'tv_season', 1, 1, '210', 700, datetime('now'), '/m', 1)"
    )
    for key, value in (("plex_url", PLEX_URL), ("plex_token", "tok"), ("plex_libraries", '["1"]')):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES (?, ?, 0, datetime('now'))",
            (key, value),
        )
    conn.commit()
    services(monkeypatch, conn, engine)
    built = app_factory(another_copy_api.router, conn=conn)
    built.add_middleware(CSRFOriginMiddleware)
    return built


@pytest.fixture
def alice(app, conn, authed_client):
    return authed_client(app, conn, username="alice")


def _press(client, key="401", origin="http://testserver"):
    return client.post(f"/api/watch/another-copy/{key}", headers={"Origin": origin})


def _state(client, key="401"):
    resp = client.get(f"/api/watch/another-copy/{key}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return body["step"], body["reason"], body["tried"]


def _requests(conn):
    rows = conn.execute(
        "SELECT u.username, r.media_type, r.tmdb_id FROM user_download_requests r"
        " JOIN admin_users u ON u.id = r.user_id"
    ).fetchall()
    return [tuple(r) for r in rows]


def test_a_title_never_pressed_offers_the_swap(alice):
    assert _state(alice) == (None, None, False)


def test_a_press_swaps_the_film_in_through_the_engine_and_shows_with_downloads(alice, engine, conn):
    resp = _press(alice)

    assert resp.status_code == 200, resp.text
    assert resp.json()["step"] == "looking"
    step, reason, tried = _state(alice)
    assert (step, tried) == ("done", True) and reason
    assert swap.load(conn, "401").arr_id == engine.ids_of(FILM).title
    assert "HDR10" in file_of(engine, FILM)
    assert _requests(conn) == [("alice", "movie", 603)]


def test_a_press_with_no_copy_found_says_mediaman_looks_again_daily(alice, engine, monkeypatch):
    monkeypatch.setattr(engine, "search_releases", lambda *a: ())

    _press(alice)

    step, reason, _ = _state(alice)
    assert step == "waiting" and "every day" in reason


def test_a_title_the_engine_lacks_cannot_be_swapped_and_nothing_is_asked(alice, engine, started):
    step, reason, _ = _state(alice, "402")
    assert step == "not_in_arr" and "download engine" in reason

    resp = _press(alice, "402")

    assert resp.status_code == 200 and resp.json()["step"] == "not_in_arr"
    assert coming(engine) == [] and started == []


@pytest.mark.parametrize("engine", [show_engine], indirect=True)
def test_an_episode_is_swapped_by_its_own_episode(alice, engine):
    other = file_of(engine, SHOW, EpisodeRef(1, 8))

    assert _press(alice, "201").status_code == 200

    assert _state(alice, "201")[0] == "done"
    assert "Show.S01E07.2160p.HDR10" in file_of(engine, SHOW, EpisodeRef(1, 7))
    assert file_of(engine, SHOW, EpisodeRef(1, 8)) == other


def test_a_press_takes_a_copy_that_was_stopped_before(alice, engine):
    stopped = next(r for r in engine.search_releases(FILM) if "HDR10" in r.name)
    engine.retry(engine.grab(stopped, replace_existing=True), fetch_next=False)
    engine.set_wanted(FILM, False)

    _press(alice)

    assert _state(alice)[0] == "done"
    assert "HDR10" in file_of(engine, FILM)


@pytest.fixture
def mia(app, conn, authed_client):
    client = authed_client(app, conn, username="mia")
    conn.execute("UPDATE admin_users SET role = 'viewer' WHERE username = 'mia'")
    conn.commit()
    return client


def test_a_viewers_press_leaves_a_film_that_was_switched_off_so(mia, engine):
    engine.set_wanted(FILM, False)
    asked = []
    engine.set_wanted = lambda *a, **k: asked.append(a)

    _press(mia)

    assert _state(mia)[0] == "done" and "HDR10" in file_of(engine, FILM)
    assert asked == []


@pytest.mark.parametrize(
    ("engine", "key"), [(film_engine, "401"), (show_engine, "201")], indirect=["engine"]
)
def test_a_viewers_press_is_refused_where_copies_of_the_file_were_stopped(
    mia, conn, engine, started, key
):
    was = file_of(engine, FILM if key == "401" else SHOW)
    if key == "401":
        title = engine.ids_of(FILM).title
        conn.execute(
            "INSERT INTO engine_movies (id, tmdb_id, title, added_at) VALUES (?, 603, 'F', '')",
            (title,),
        )
        store.add_movie_file(conn, title, "F.mkv", NOW.isoformat())
        conn.execute("UPDATE engine_movie_files SET upgrades_stopped = 1")
    else:
        ids = engine.ids_of(SHOW)
        conn.execute(
            "INSERT INTO engine_series (id, tmdb_id, title, added_at) VALUES (?, 700, 'S', '')",
            (ids.title,),
        )
        episode = store.add_episode(conn, ids.title, 1, 7)
        conn.execute(
            "UPDATE engine_episodes SET id = ? WHERE id = ?",
            (ids.episodes[EpisodeRef(1, 7)], episode),
        )
        store.add_episode_file(conn, ids.episodes[EpisodeRef(1, 7)], "S.mkv", NOW.isoformat())
        conn.execute("UPDATE engine_episode_files SET upgrades_stopped = 1")
    conn.commit()

    said = _press(mia, key).json()

    assert (said["step"], said["tried"]) == ("not_in_arr", False) and "admin" in said["reason"]
    assert started == [] and coming(engine) == [] and swap.load(conn, key) is None
    assert file_of(engine, FILM if key == "401" else SHOW) == was


@pytest.mark.parametrize("engine", [show_engine], indirect=True)
def test_a_press_wants_the_stopped_episodes_of_its_file_again_and_no_others(alice, engine):
    held = {EpisodeRef(1, 7), EpisodeRef(1, 8)}
    engine.set_wanted(SHOW, False)

    _press(alice, "201")

    assert _state(alice, "201")[0] == "done"
    assert {e.episode for e in engine.episodes(SHOW) if e.wanted} <= held
    assert engine.episodes(SHOW)[6].wanted


def test_a_press_does_not_bring_back_a_film_deleted_to_free_space(alice, engine):
    engine.forget_files(FILM)

    _press(alice)

    assert engine.states([FILM])[FILM].evicted and coming(engine) == []


def test_a_swap_left_under_way_by_a_restart_is_carried_on_when_its_state_is_asked(
    alice, started, monkeypatch
):
    monkeypatch.setattr(swap, "start", lambda secret, key: started.append(key))
    _press(alice)
    started.clear()

    assert _state(alice)[0] == "looking"
    assert started == ["401"]


def test_where_the_swap_is_is_not_told_of_a_title_the_person_cannot_watch(alice, started):
    assert alice.get("/api/watch/another-copy/404").status_code == 404
    assert _press(alice, "404").status_code == 404 and started == []


def test_nobody_signed_out_may_press(app, started):
    assert _press(TestClient(app)).status_code == 401
    assert started == []


def test_a_press_from_another_site_is_refused(alice, started):
    assert _press(alice, origin="https://elsewhere.example").status_code == 403
    assert started == []


def test_where_a_swap_is_is_told_without_asking_plex(alice, monkeypatch):
    _press(alice)

    def unreachable(self, key, marks=False):
        raise AssertionError("Plex was asked")

    monkeypatch.setattr(PlexWatch, "get_item", unreachable)

    assert _state(alice)[0] == "done"


@pytest.mark.parametrize("engine", [show_engine], indirect=True)
def test_an_episode_pressed_while_its_file_is_swapped_for_another_is_told_that_swap(
    alice, conn, engine, started, monkeypatch
):
    monkeypatch.setattr(swap, "start", lambda secret, key: started.append(key))
    _press(alice, "201")
    # The swap of episode 7 has found that its file holds episode 8 too, and downloads.
    ids = engine.ids_of(SHOW).episodes
    conn.execute(
        "UPDATE title_swaps SET episode_ids = ?, step = 'downloading' WHERE rating_key = '201'",
        (f"{ids[EpisodeRef(1, 7)]},{ids[EpisodeRef(1, 8)]}",),
    )
    conn.commit()

    assert _press(alice, "202").json()["step"] == "downloading"
    assert _state(alice, "202")[0] == "downloading"
    assert started == ["201", "201"]


def _two_copies(engine) -> None:
    engine.offer(release(FILM, "Film.2020.2160p.HDR10.Other"))


def test_a_title_whose_new_copy_fails_too_may_be_pressed_again_up_to_the_limit(
    alice, engine, started
):
    _two_copies(engine)
    for _ in range(2):
        assert _press(alice).json()["step"] == "looking"
        assert _state(alice)[0] == "done"

    assert _press(alice).json()["step"] == "limit"
    assert started == ["401", "401"]


def test_a_title_that_has_had_the_most_replacements_is_told_so_before_a_press(
    alice, conn, engine, started
):
    _two_copies(engine)
    assert _press(alice).json()["step"] == "looking"
    assert "spent" not in alice.get("/api/watch/another-copy/401").json()
    assert _press(alice).json()["step"] == "looking"

    # The second swap is done: told as done, for the one that just ended, and as spent.
    done = alice.get("/api/watch/another-copy/401").json()
    assert (done["step"], done["spent"]) == ("done", True)

    # A swap that waits or tries again, with nothing left to try, is at the limit.
    conn.execute("UPDATE title_swaps SET step = 'waiting', reason = 'None yet.'")
    conn.commit()
    limit = alice.get("/api/watch/another-copy/401").json()
    assert limit["step"] == "limit"
    assert "twice" in limit["reason"]


def test_where_a_swap_is_is_limited_per_person(alice, monkeypatch):
    monkeypatch.setattr(another_copy_api, "_STATE_LIMITER", RateLimiter(1, 60, key="actor"))

    assert _state(alice)[0] is None
    assert alice.get("/api/watch/another-copy/401").status_code == 429


@pytest.mark.parametrize(
    ("mode", "said"),
    [("on", current.STARTING), ("off", current.DOWNLOADS_OFF)],
    ids=["starting", "downloads off"],
)
def test_without_an_engine_running_nothing_is_pressed_and_the_refusal_says_why(
    alice, conn, monkeypatch, started, mode, said
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(current, "_published", [None])

    assert _state(alice) == (None, None, False)
    resp = _press(alice)

    assert resp.status_code == 503 and resp.json()["message"] == said
    assert swap.load(conn, "401") is None and started == []


def test_until_the_swaps_are_moved_to_the_engines_ids_nothing_is_pressed(
    alice, conn, monkeypatch, started
):
    conn.execute("DELETE FROM engine_meta WHERE key = 'arr_rekeyed_at'")
    conn.commit()
    monkeypatch.setattr(current, "_published", [_Boom()])

    assert _state(alice) == ("not_in_arr", swap.NOT_READY, False)
    assert _press(alice).json()["reason"] == swap.NOT_READY
    assert swap.load(conn, "401") is None and started == []


def test_a_reason_kept_from_before_the_engine_is_told_without_naming_radarr(
    alice, conn, started, monkeypatch
):
    monkeypatch.setattr(swap, "start", lambda secret, key: None)
    _press(alice)
    conn.execute(
        "UPDATE title_swaps SET step = 'not_in_arr', reason = 'Radarr doesn’t have this film.'"
    )
    conn.commit()

    assert _state(alice) == ("not_in_arr", None, True)


@pytest.mark.parametrize("method", ["title_for", "ids_of"])
def test_an_engine_that_cannot_be_read_refuses_the_press_in_plain_words(
    alice, conn, engine, monkeypatch, started, method
):
    def unreadable(*args, **kwargs):
        raise EngineError("the engine's store is locked")

    monkeypatch.setattr(engine, method, unreadable)

    resp = _press(alice)

    assert resp.status_code == 502 and "download engine" in resp.json()["message"]
    assert swap.load(conn, "401") is None and started == []
    assert _state(alice) == (None, None, False)
