"""What an admin changes of a title from its page, with its files and refused copies: admins only,
and there only while the engine is on."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, MediaFile, Overrides, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import manage_api
from tests.helpers.factories import insert_admin_user, insert_settings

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
    monkeypatch.setattr(current, "_published", [engine])
    # A press is made at the engine's own time.
    monkeypatch.setattr(manage_api, "now_utc", lambda: NOW)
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


def _wanted(engine, season):
    return [e.episode.number for e in engine.episodes(SHOW, season) if e.wanted]


# Each route, as (method, path, body).
_ROUTES = [
    ("get", "/files", None),
    ("get", "/refused", None),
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
    monkeypatch.setattr(current, "_published", [None])

    resp = admin.get("/api/watch/manage/tmdb-tv-601/files")

    assert resp.status_code == 503 and "starting" in resp.json()["message"]


@pytest.mark.parametrize("ref", ["tmdb-tv-999", "tmdb-movie-501", "rec-4", "show-77"])
def test_a_title_the_engine_does_not_have_is_404(admin, ref):
    assert admin.get(f"/api/watch/manage/{ref}/files").status_code == 404
    assert admin.post(f"/api/watch/manage/{ref}/search").status_code == 404


def test_wanting_one_episode_fetches_it_alone(admin, fake):
    resp = admin.post(
        "/api/watch/manage/tmdb-tv-601/wanted", json={"wanted": True, "season": 2, "episodes": [1]}
    )

    # The answer is the title's card as it now is.
    assert [(s["number"], s["wanted"]) for s in resp.json()["engine"]["seasons"]] == [
        (1, True), (2, True)
    ]  # fmt: skip
    assert _wanted(fake, 2) == [1]


def test_an_episode_of_a_season_deleted_to_free_space_is_refused_with_why(admin, fake):
    fake.forget_files(SHOW, 1)

    resp = admin.post(
        "/api/watch/manage/tmdb-tv-601/wanted", json={"wanted": True, "season": 1, "episodes": [1]}
    )

    assert resp.status_code == 409 and "deleted to free space" in resp.json()["message"]
    admin.post("/api/watch/manage/tmdb-tv-601/wanted", json={"wanted": True, "season": 1})
    assert _wanted(fake, 1) == [1, 2]


def test_a_profile_change_keeps_the_rest_of_the_titles_overrides(admin, fake, conn):
    conn.execute(
        "INSERT INTO engine_quality_profiles (id, name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES (4, 'Shows HD', 'tv', 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p')"
    )
    conn.commit()
    fake.set_overrides(SHOW, Overrides(dolby_vision_allowed=False))

    resp = admin.post("/api/watch/manage/tmdb-tv-601/profile", json={"profile_id": 4})

    assert resp.json()["engine"]["profile_id"] == 4
    assert fake.title_for("tv", tmdb_id=601).overrides == Overrides(  # type: ignore[union-attr]
        quality_profile_id=4, dolby_vision_allowed=False
    )
    refused = admin.post("/api/watch/manage/tmdb-tv-601/profile", json={"profile_id": 99})
    assert refused.status_code == 400


def test_unblocking_one_release_lets_the_rest_stay_blocked(admin, fake):
    first = fake.block(SHOW, "Harbour.Lights.S01.720p-x")
    fake.block(SHOW, "Harbour.Lights.S01.1080p-y")

    resp = admin.post("/api/watch/manage/tmdb-tv-601/unblock", json={"ids": [first]})

    assert resp.json()["engine"]["refused"] == 1
    assert [b.release_name for b in fake.blocklist(SHOW)] == ["Harbour.Lights.S01.1080p-y"]


def test_search_now_says_whether_anything_was_missing(admin, fake):
    assert admin.post("/api/watch/manage/tmdb-tv-601/search").json()["searching"] is True

    fake.offer(_pack(1, [1, 2], "s1"))
    fake.run_searches()
    fake.finish(fake.queue()[0].ref)

    assert admin.post("/api/watch/manage/tmdb-tv-601/search").json()["searching"] is False


def test_a_search_of_one_season_leaves_the_others_be(admin, fake):
    fake.offer(_pack(1, [1, 2], "s1"))
    fake.run_searches()
    fake.finish(fake.queue()[0].ref)
    fake.set_wanted(SHOW, True, frozenset({2}))

    def search(season):
        return admin.post("/api/watch/manage/tmdb-tv-601/search", json={"season": season})

    assert [search(n).json()["searching"] for n in (1, 2)] == [False, True]
    assert search(9).status_code == 400


def _replacing(conn, ref: str) -> None:
    """A person's try for another copy, whose download is *ref*."""
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, section_id, service,"
        " arr_id, step, download_id, pressed_at, updated_at) VALUES (?, 'u', 'Harbour Lights',"
        " '510', '1', 'sonarr', 5, 'downloading', ?, ?, ?)",
        (ref, ref, NOW.isoformat(), NOW.isoformat()),
    )
    conn.commit()


@pytest.mark.parametrize("press", [{"season": 1}, {"season": 1, "episodes": [1, 2]}, {}])
def test_what_is_no_longer_fetched_ends_the_try_for_another_copy_and_keeps_the_files(
    admin, conn, fake, press
):
    fake.offer(_pack(1, [1, 2], "s1"))
    fake.run_searches()
    fake.finish(fake.queue()[0].ref)
    again, other = _pack(1, [1, 2], "again"), _pack(2, [1], "s2")
    fake.set_wanted(SHOW, True, frozenset({2}))
    fake.offer(again)
    fake.offer(other)
    stopped, goes_on = fake.grab(again, replace_existing=True), fake.grab(other)
    fake.downloaded(goes_on)
    for ref in (stopped, goes_on):
        _replacing(conn, ref)

    resp = admin.post("/api/watch/manage/tmdb-tv-601/wanted", json={"wanted": False, **press})

    assert resp.status_code == 200
    steps = dict(conn.execute("SELECT rating_key, step FROM title_swaps").fetchall())
    # One being imported cannot be stopped any more, so its try goes on.
    assert steps == {stopped: "not_in_arr", goes_on: "downloading"}
    assert [i.ref for i in fake.queue() if i.release_name] == [goes_on]
    assert len(fake.files_of(SHOW, 1)) == 2


def test_the_files_of_a_season_say_where_they_came_from_and_which_disk_they_are_on(
    admin, conn, fake, tmp_path, monkeypatch
):
    (tmp_path / "tv").mkdir()
    insert_settings(
        conn, plex_libraries='["2"]', disk_thresholds=f'{{"2": {{"path": "{tmp_path / "tv"}"}}}}'
    )
    both = (EpisodeRef(1, 1), EpisodeRef(1, 2))
    files = (
        MediaFile(f"{tmp_path}/tv/Harbour Lights/b.mkv", 70, "WEBDL-1080p", NOW, both, "r", True,
                  "Example Index"),
        MediaFile("/elsewhere/a.mkv", 30, "DVD", NOW, (EpisodeRef(1, 3),)),
    )  # fmt: skip
    monkeypatch.setattr(fake, "files_of", lambda key, season=None: files if season == 1 else ())

    got = admin.get("/api/watch/manage/tmdb-tv-601/files?season=1").json()["files"]

    assert got == [
        {"season": 1, "episodes": [1, 2], "quality": "WEBDL-1080p", "bytes": 70, "file": "b.mkv",
         "arrived": NOW.isoformat(), "from": "Example Index", "disk": "tv", "library": None},
        {"season": 1, "episodes": [3], "quality": "DVD", "bytes": 30, "file": "a.mkv",
         "arrived": None, "from": None, "disk": None, "library": None},
    ]  # fmt: skip


def test_a_season_the_engine_does_not_know_has_no_files_known(admin):
    assert admin.get("/api/watch/manage/tmdb-tv-601/files?season=8").json()["files"] == []


@pytest.mark.parametrize(
    ("name", "season", "episodes", "quality"),
    [
        ("Harbour.Lights.S03E08.1080p.WEB-DL.x264-GRP", 3, [8], "WEBDL-1080p"),
        ("Harbour.Lights.S03E08E09.720p.HDTV.x264-GRP", 3, [8, 9], "HDTV-720p"),
        ("Harbour.Lights.S03.1080p.WEB-DL.x264-GRP", 3, [], "WEBDL-1080p"),
        ("Harbour.Lights.S01-S03.1080p.WEB-DL.x264-GRP", None, [], "WEBDL-1080p"),
        ("Harbour Lights the complete thing", None, [], ""),
        ("Harbour.Lights.S03E08." + "x" * 500, None, [], ""),
    ],
)
def test_a_refused_copy_says_what_its_name_says_it_was_for(
    admin, fake, name, season, episodes, quality
):
    fake.block(SHOW, name)

    (item,) = admin.get("/api/watch/manage/tmdb-tv-601/refused").json()["items"]

    assert (item["season"], item["episodes"], item["quality"]) == (season, episodes, quality)
    assert (item["release"], item["why"], item["from"]) == (name, "The download failed", None)


def test_a_refused_copy_of_a_film_has_no_season(admin, fake):
    fake.add_title(FILM)
    fake.block(FILM, "The.Glass.Orchard.2024.1080p.BluRay.x264-GRP", "It is broken")

    (item,) = admin.get("/api/watch/manage/tmdb-movie-501/refused").json()["items"]

    assert (item["season"], item["episodes"], item["why"]) == (None, [], "It is broken")
    assert item["quality"] == "Bluray-1080p"
