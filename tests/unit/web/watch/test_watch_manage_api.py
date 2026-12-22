"""A title's Manage dialog behind its routes: admins only, there only while the engine is on."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain import arr_or_engine
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine.api import EpisodeRef, Overrides, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import manage_api
from tests.helpers.factories import insert_admin_user, insert_media_item

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = NOW.date() - timedelta(days=30)
SHOW = TitleKey("tv", 601)
FILM = TitleKey("movie", 501)


def _pack(season: int, numbers: list[int], guid: str) -> Release:
    return Release(
        key=SHOW, guid=guid, indexer_id=1, indexer="Indexer A",
        name=f"Harbour.Lights.S{season:02d}.1080p.WEB-DL-{guid}", quality="WEBDL-1080p",
        size_bytes=1_000 * len(numbers), age_days=2,
        episodes=tuple(EpisodeRef(season, n) for n in numbers),
    )  # fmt: skip


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_show(
        SHOW.tmdb_id, "Harbour Lights", tvdb_id=9601,
        seasons={1: [PAST, PAST], 2: [PAST, date(2026, 4, 1)]},
        titles={EpisodeRef(1, 1): "The Lamp Room"},
    )  # fmt: skip
    engine.know_movie(FILM.tmdb_id, "The Glass Orchard", year=2024)
    engine.add_title(SHOW, frozenset({1}))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(arr_or_engine, "_published", [engine])
    return engine


def _client(app_factory, conn, role: str | None) -> TestClient:
    client = TestClient(app_factory(manage_api.router, conn=conn))
    if role is not None:
        insert_admin_user(conn, username=role, role=role)
        client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, role))
    return client


@pytest.fixture
def admin(app_factory, conn, fake):
    return _client(app_factory, conn, "admin")


def _state(client, ref="tmdb-tv-601"):
    resp = client.get(f"/api/watch/manage/{ref}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _wanted(state, season):
    found = next(s for s in state["seasons"] if s["number"] == season)
    return [e["number"] for e in found["episodes"] if e["wanted"]]


# Each route, as (method, path, body).
_ROUTES = [
    ("get", "", None),
    ("post", "/profile", {"profile_id": None}),
    ("post", "/wanted", {"wanted": False, "season": 1}),
    ("post", "/unblock", {}),
    ("post", "/search", None),
]


def _ask(client, method, path, body):
    url = f"/api/watch/manage/tmdb-tv-601{path}"
    return client.get(url) if method == "get" else client.post(url, json=body)


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
@pytest.mark.parametrize(("role", "status"), [(None, 401), ("viewer", 403)])
def test_only_an_admin_reaches_any_route(app_factory, conn, fake, role, status, method, path, body):
    client = _client(app_factory, conn, role)

    assert _ask(client, method, path, body).status_code == status
    assert [s.wanted for s in fake.states([SHOW])[SHOW].seasons] == [True, False]


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
@pytest.mark.parametrize("mode", ["off", "shadow"])
def test_every_route_is_404_unless_the_engine_is_on(admin, monkeypatch, mode, method, path, body):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)

    assert _ask(admin, method, path, body).status_code == 404


def test_an_engine_still_starting_is_503(admin, monkeypatch):
    monkeypatch.setattr(arr_or_engine, "_published", [None])

    resp = admin.get("/api/watch/manage/tmdb-tv-601")

    assert resp.status_code == 503 and "starting" in resp.json()["message"]


@pytest.mark.parametrize("ref", ["tmdb-tv-999", "tmdb-movie-501", "rec-4", "show-77"])
def test_a_title_the_engine_does_not_have_is_404(admin, ref):
    assert admin.get(f"/api/watch/manage/{ref}").status_code == 404


def test_a_library_show_is_found_by_its_ids(admin, conn):
    insert_media_item(conn, id="510", plex_rating_key="510", media_type="tv_season",
                      season_number=1, show_rating_key="500", show_title="Harbour Lights")  # fmt: skip
    conn.execute("UPDATE media_items SET tmdb_id = 601, tvdb_id = 9601 WHERE id = '510'")
    conn.commit()

    assert _state(admin, "show-500")["title"] == "Harbour Lights"


def test_the_state_says_each_season_and_episode_and_what_is_wanted(admin):
    state = _state(admin)

    assert state["kind"] == "tv" and [s["number"] for s in state["seasons"]] == [1, 2]
    one = state["seasons"][0]
    assert (one["wanted"], one["evicted"]) == (True, False)
    assert one["episodes"][0] == {
        "number": 1, "title": "The Lamp Room", "air_date": PAST.isoformat(), "wanted": True,
        "has_file": False, "quality": "",
    }  # fmt: skip
    assert _wanted(state, 2) == []


def test_wanting_one_episode_fetches_it_alone(admin):
    resp = admin.post(
        "/api/watch/manage/tmdb-tv-601/wanted", json={"wanted": True, "season": 2, "episodes": [1]}
    )

    assert resp.status_code == 200
    assert _wanted(resp.json(), 2) == [1]


def test_an_episode_of_a_season_deleted_to_free_space_is_refused_with_why(admin, fake):
    fake.forget_files(SHOW, 1)

    resp = admin.post(
        "/api/watch/manage/tmdb-tv-601/wanted", json={"wanted": True, "season": 1, "episodes": [1]}
    )

    assert resp.status_code == 409 and "deleted to free space" in resp.json()["message"]
    again = admin.post("/api/watch/manage/tmdb-tv-601/wanted", json={"wanted": True, "season": 1})
    assert _wanted(again.json(), 1) == [1, 2]


def test_a_profile_change_keeps_the_rest_of_the_titles_overrides(admin, fake, conn):
    conn.execute(
        "INSERT INTO engine_quality_profiles (id, name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES (4, 'Shows HD', 'tv', 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p')"
    )
    conn.commit()
    fake.set_overrides(SHOW, Overrides(dolby_vision_allowed=False))

    resp = admin.post("/api/watch/manage/tmdb-tv-601/profile", json={"profile_id": 4})

    assert resp.json()["profile_id"] == 4
    assert fake.title_for("tv", tmdb_id=601).overrides == Overrides(  # type: ignore[union-attr]
        quality_profile_id=4, dolby_vision_allowed=False
    )
    refused = admin.post("/api/watch/manage/tmdb-tv-601/profile", json={"profile_id": 99})
    assert refused.status_code == 400


def test_unblocking_one_release_lets_the_rest_stay_blocked(admin, fake):
    first = fake.block(SHOW, "Harbour.Lights.S01.720p-x")
    fake.block(SHOW, "Harbour.Lights.S01.1080p-y")

    resp = admin.post("/api/watch/manage/tmdb-tv-601/unblock", json={"ids": [first]})

    assert [b["release"] for b in resp.json()["blocked"]] == ["Harbour.Lights.S01.1080p-y"]


def test_search_now_says_whether_anything_was_missing(admin, fake):
    assert admin.post("/api/watch/manage/tmdb-tv-601/search").json()["searching"] is True

    fake.offer(_pack(1, [1, 2], "s1"))
    fake.run_searches()
    fake.finish(fake.queue()[0].ref)

    assert admin.post("/api/watch/manage/tmdb-tv-601/search").json()["searching"] is False
