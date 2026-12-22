"""Tests for the press that swaps a title's file that cannot play for a copy that plays, and for
where that swap is."""

from __future__ import annotations

from pathlib import Path

import defusedxml.ElementTree as ET
import pytest
from fastapi.testclient import TestClient

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition import swap
from mediaman.domain.engine.api import EngineError
from mediaman.domain.library.metadata.plex_watch import PlexItem, PlexMedia, PlexWatch
from mediaman.domain.media_actions import requests as download
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter
from mediaman.web.middleware.csrf import CSRFOriginMiddleware
from mediaman.web.routes.watch import another_copy_api, languages_api
from tests.unit.domain.acquisition.test_swap import FakePlex, FakeRadarr, FakeSonarr, _release
from tests.unit.domain.acquisition.test_swap_engine import (
    FILM,
    _no_arr,
    file_of,
    film_engine,
    switch_on,
)
from tests.unit.domain.acquisition.test_swap_engine import NOW as ENGINE_NOW
from tests.unit.domain.acquisition.test_swap_engine import _Boom as Boom

PLEX_URL = "http://plex-lan.example.test:32400"
DV5 = PlexMedia(part_id="601", resolution="4k", dovi_profile=5)


def _item(key: str) -> PlexItem:
    # 201 and 202 are episodes 7 and 8, which one file holds.
    if key in ("201", "202"):
        index = 7 if key == "201" else 8
        return PlexItem("episode", key, "Ep", "", None, 1500, "1", None, False,
                        index=index, parent_index=1, parent_rating_key="210",
                        grandparent_rating_key="199", grandparent_title="Show", media=DV5)  # fmt: skip
    # 404 is in a library this person cannot see.
    library = "9" if key == "404" else "1"
    return PlexItem("movie", key, "Film", "", 2020, 6000, library, None, False, media=DV5)


@pytest.fixture
def radarr(tmp_path):
    return FakeRadarr(tmp_path / "movies")


@pytest.fixture
def sonarr(tmp_path):
    return FakeSonarr(tmp_path / "tv")


@pytest.fixture
def started(monkeypatch):
    """The swaps started, each run through at once rather than in the background."""
    keys: list[str] = []

    def start(secret, key):
        keys.append(key)
        swap.run(get_db(), secret, key)

    monkeypatch.setattr(swap, "start", start)
    return keys


def services(monkeypatch, conn, radarr, sonarr):
    """Plex, Radarr and Sonarr as the routes and the swap reach them, faked; Plex is set up."""
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks=False: _item(key))
    monkeypatch.setattr(
        PlexWatch, "_metadata", lambda self, key, query="": (None, ET.fromstring("<Video/>"))
    )
    monkeypatch.setattr(download, "DOWNLOAD_ADMIN_LIMITER", RateLimiter(60, 60, key="actor"))
    monkeypatch.setattr(another_copy_api, "_SEARCH_LIMITER", RateLimiter(60, 60, key="actor"))
    monkeypatch.setattr(another_copy_api, "_STATE_LIMITER", RateLimiter(60, 60, key="actor"))
    for module in (another_copy_api, swap):
        monkeypatch.setattr(module, "build_radarr_from_db", lambda conn, secret: radarr)
        monkeypatch.setattr(module, "build_sonarr_from_db", lambda conn, secret: sonarr)
    plays = FakePlex({"401": radarr.playing, "201": lambda: sonarr.both})
    monkeypatch.setattr(swap, "build_plex_from_db", lambda conn, secret: plays)
    monkeypatch.setattr(swap, "_sleep", lambda s: None)


@pytest.fixture
def app(app_factory, conn, monkeypatch, radarr, sonarr, started):
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " radarr_id, tmdb_id, added_at, file_path, file_size_bytes)"
        " VALUES ('401', 'Film', 'movie', 1, '401', 55, 603, datetime('now'), '/m', 1),"
        " ('402', 'Unmatched', 'movie', 1, '402', NULL, 604, datetime('now'), '/m', 1)"
    )
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, season_number, plex_library_id,"
        " plex_rating_key, sonarr_id, tmdb_id, added_at, file_path, file_size_bytes)"
        " VALUES ('210', 'Show', 'tv_season', 1, 1, '210', 77, 700, datetime('now'), '/m', 1)"
    )
    for key, value in (("plex_url", PLEX_URL), ("plex_token", "tok"), ("plex_libraries", '["1"]')):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES (?, ?, 0, datetime('now'))",
            (key, value),
        )
    conn.commit()
    services(monkeypatch, conn, radarr, sonarr)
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


def test_a_press_swaps_the_film_in_with_nothing_deleted_first_and_shows_with_downloads(
    alice, radarr, conn
):
    resp = _press(alice)

    assert resp.status_code == 200, resp.text
    assert resp.json()["step"] == "looking"
    step, reason, tried = _state(alice)
    assert (step, tried) == ("done", True) and reason
    assert ("grab", "hdr") in radarr.done
    assert _requests(conn) == [("alice", "movie", 603)]


def test_a_press_with_no_copy_found_says_mediaman_looks_again_daily(alice, radarr):
    radarr.releases = radarr.releases[:1]

    _press(alice)

    step, reason, _ = _state(alice)
    assert step == "waiting" and "every day" in reason


def test_an_unmatched_title_cannot_be_swapped_and_nothing_is_asked(alice, radarr, started):
    assert _state(alice, "402")[0] == "not_in_arr"

    resp = _press(alice, "402")

    assert resp.status_code == 200
    assert resp.json()["step"] == "not_in_arr" and "Radarr" in resp.json()["reason"]
    assert radarr.done == [] and started == []


def test_without_radarr_set_up_the_title_cannot_be_swapped(alice, monkeypatch, started):
    monkeypatch.setattr(another_copy_api, "build_radarr_from_db", lambda conn, secret: None)

    step, reason, _ = _state(alice)

    assert step == "not_in_arr" and "set up" in reason
    assert _press(alice).json()["step"] == "not_in_arr" and started == []


def test_an_episode_is_swapped_through_sonarr_by_its_own_episode(alice, sonarr):
    sonarr.releases[9001] = [_release("both", "Show.S01E07E08", (9001, 9002))]

    assert _press(alice, "201").status_code == 200

    assert sonarr.done[0] == ("search", {"episodeId": 9001})
    assert _state(alice, "201")[0] == "done"


def test_a_swap_left_under_way_by_a_restart_is_carried_on_when_its_state_is_asked(
    alice, conn, started, monkeypatch
):
    monkeypatch.setattr(swap, "start", lambda secret, key: started.append(key))
    _press(alice)
    started.clear()

    assert _state(alice)[0] == "looking"
    assert started == ["401"]


def test_a_service_that_cannot_be_reached_changes_nothing(alice, sonarr, started):
    def down(series_id):
        raise SafeHTTPError(503, "down", "http://sonarr.test/api/v3/episode")

    sonarr.get_episodes = down

    resp = _press(alice, "201")

    assert (resp.status_code, resp.json()["error"]) == (502, "unreachable")
    assert started == []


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


def test_an_episode_pressed_while_its_file_is_swapped_for_another_is_told_that_swap(
    alice, conn, started, monkeypatch
):
    monkeypatch.setattr(swap, "start", lambda secret, key: started.append(key))
    _press(alice, "201")
    # The swap of episode 7 has found that its file holds episode 8 too, and downloads.
    conn.execute(
        "UPDATE title_swaps SET episode_ids = '9001,9002', step = 'downloading'"
        " WHERE rating_key = '201'"
    )
    conn.commit()

    assert _press(alice, "202").json()["step"] == "downloading"
    assert _state(alice, "202")[0] == "downloading"
    assert started == ["201", "201"]


def test_a_title_whose_new_copy_fails_too_may_be_pressed_again_up_to_the_limit(
    alice, radarr, started
):
    radarr.releases.append(_release("hdr2", "Film.2160p.HDR10.Other"))
    for _ in range(2):
        assert _press(alice).json()["step"] == "looking"
        assert _state(alice)[0] == "done"
        radarr.old = Path(radarr.file["path"])

    assert _press(alice).json()["step"] == "limit"
    assert started == ["401", "401"]


def test_a_title_that_has_had_the_most_replacements_is_told_so_before_a_press(
    alice, conn, radarr, started
):
    radarr.releases.append(_release("hdr2", "Film.2160p.HDR10.Other"))
    assert _press(alice).json()["step"] == "looking"
    assert "spent" not in alice.get("/api/watch/another-copy/401").json()
    radarr.old = Path(radarr.file["path"])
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


# ── With the download engine on ──


def _engine_world(monkeypatch, conn, engine, *, ready=True):
    """The engine switched on in place of Radarr and Sonarr, which must not be built."""
    switch_on(monkeypatch, conn, engine, ready=ready)
    for module in (another_copy_api, swap, languages_api):
        monkeypatch.setattr(module, "build_radarr_from_db", _no_arr)
        monkeypatch.setattr(module, "build_sonarr_from_db", _no_arr)


def test_with_the_engine_on_a_press_swaps_the_film_through_it(alice, conn, monkeypatch):
    fake = film_engine()
    _engine_world(monkeypatch, conn, fake)
    monkeypatch.setattr(swap, "now_utc", lambda: ENGINE_NOW)
    plays = FakePlex({"401": lambda: file_of(fake, FILM)})
    monkeypatch.setattr(swap, "build_plex_from_db", lambda conn, secret: plays)
    monkeypatch.setattr(swap, "_sleep", lambda s: fake.finish(fake.queue()[0].ref))

    assert _press(alice).json()["step"] == "looking"

    assert _state(alice)[0] == "done"
    assert swap.load(conn, "401").arr_id == fake.ids_of(FILM).title
    assert "HDR10" in file_of(fake, FILM)


def test_with_the_engine_on_a_title_it_lacks_cannot_be_swapped_in_plain_words(
    alice, conn, monkeypatch, started
):
    _engine_world(monkeypatch, conn, film_engine())

    step, reason, _ = _state(alice, "402")

    assert step == "not_in_arr" and "download engine" in reason and "Radarr" not in reason
    assert _press(alice, "402").json()["step"] == "not_in_arr" and started == []


def test_while_the_engine_starts_nothing_is_pressed_and_no_arr_is_asked(
    alice, conn, monkeypatch, started
):
    _engine_world(monkeypatch, conn, None)

    assert _state(alice) == (None, None, False)
    resp = _press(alice)

    assert resp.status_code == 503 and resp.json()["message"] == arr_or_engine.STARTING
    assert swap.load(conn, "401") is None and started == []


def test_until_the_swaps_are_moved_to_the_engines_ids_nothing_is_pressed(
    alice, conn, monkeypatch, started
):
    _engine_world(monkeypatch, conn, Boom(), ready=False)

    assert _state(alice) == ("not_in_arr", swap.NOT_READY, False)
    assert _press(alice).json()["reason"] == swap.NOT_READY
    assert swap.load(conn, "401") is None and started == []


def test_with_the_engine_on_a_swap_kept_from_radarr_is_told_without_naming_it(
    alice, conn, monkeypatch, started
):
    _press(alice)
    conn.execute(
        "UPDATE title_swaps SET step = 'not_in_arr', reason = ?",
        (swap.not_in_arr_reason("radarr"),),
    )
    conn.commit()
    _engine_world(monkeypatch, conn, film_engine())

    assert _state(alice) == ("not_in_arr", None, True)


def test_after_a_rollback_before_the_ids_are_turned_back_a_press_writes_and_asks_nothing(
    alice, conn, radarr, monkeypatch, started
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, ?)", ("arr_rekeyed_at", "x"))
    conn.commit()

    resp = _press(alice)

    assert resp.json()["reason"] == languages_api.ROLLED_BACK
    assert swap.load(conn, "401") is None and started == []
    assert radarr.done == []


def test_in_shadow_a_press_still_goes_through_radarr(alice, radarr, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    monkeypatch.setattr(arr_or_engine, "_published", [Boom()])

    _press(alice)

    assert ("grab", "hdr") in radarr.done


@pytest.mark.parametrize("method", ["title_for", "ids_of"])
def test_with_the_engine_on_an_engine_that_cannot_be_read_refuses_the_press_in_plain_words(
    alice, conn, monkeypatch, started, method
):
    fake = film_engine()
    _engine_world(monkeypatch, conn, fake)

    def unreadable(*args, **kwargs):
        raise EngineError("the engine's store is locked")

    monkeypatch.setattr(fake, method, unreadable)

    resp = _press(alice)

    assert resp.status_code == 502 and "download engine" in resp.json()["message"]
    assert swap.load(conn, "401") is None and started == []
    assert _state(alice) == (None, None, False)
