"""Tests for asking for another copy of a title whose Dolby Vision picture cannot play."""

from __future__ import annotations

import defusedxml.ElementTree as ET
import pytest

from mediaman.services.media_meta.plex_watch import PlexItem, PlexMedia, PlexWatch
from mediaman.services.rate_limit import ActionRateLimiter
from mediaman.web.middleware.csrf import CSRFOriginMiddleware
from mediaman.web.routes.search import download
from mediaman.web.routes.watch import another_copy_api

PLEX_URL = "http://plex-lan.example.test:32400"
DV5 = PlexMedia(part_id="601", resolution="4k", dovi_profile=5)


def _item(key: str) -> PlexItem:
    if key == "201":
        return PlexItem("episode", key, "Ep", "", None, 1500, "1", None, False,
                        index=7, parent_index=1, parent_rating_key="210",
                        grandparent_rating_key="199", grandparent_title="Show", media=DV5)  # fmt: skip
    media = PlexMedia(part_id="602", resolution="4k") if key == "402" else DV5
    return PlexItem("movie", key, "Film", "", 2020, 6000, "1", None, False, media=media)


def _release(guid: str, title: str) -> dict:
    return {
        "guid": guid,
        "indexerId": 4,
        "title": title,
        "quality": {"quality": {"name": "WEBDL-2160p", "resolution": 2160}},
        "rejected": False,
        "downloadAllowed": True,
    }


class FakeArr:
    def __init__(self) -> None:
        self.releases = [_release("dv", "Film.2160p.DV"), _release("hdr10", "Film.2160p.HDR10")]
        self.searched: list[dict] = []
        self.grabbed: list[str] = []
        self.queue: list[dict] = []

    def get_episodes(self, series_id):
        return [{"id": 9001, "seasonNumber": 1, "episodeNumber": 7}]

    def find_releases(self, **ids):
        self.searched.append(ids)
        return self.releases

    def grab_release(self, guid, indexer_id):
        # The service lists a grab in its queue only a while later.
        self.grabbed.append(guid)

    def get_queue(self):
        return self.queue


@pytest.fixture
def arr():
    return FakeArr()


@pytest.fixture
def app(app_factory, conn, monkeypatch, arr):
    for key, value in (("plex_url", PLEX_URL), ("plex_token", "tok"), ("plex_libraries", '["1"]')):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES (?, ?, 0, datetime('now'))",
            (key, value),
        )
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " radarr_id, tmdb_id, added_at, file_path, file_size_bytes)"
        " VALUES ('401', 'Film', 'movie', 1, '401', 55, 603, datetime('now'), '/m', 1),"
        " ('402', 'Plain', 'movie', 1, '402', 56, 604, datetime('now'), '/m', 1)"
    )
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, season_number, plex_library_id,"
        " plex_rating_key, sonarr_id, tmdb_id, added_at, file_path, file_size_bytes)"
        " VALUES ('210', 'Show', 'tv_season', 1, 1, '210', 77, 700, datetime('now'), '/m', 1)"
    )
    conn.commit()
    monkeypatch.setattr(another_copy_api, "_SEARCH_LIMITER", ActionRateLimiter(60, 60))
    monkeypatch.setattr(download, "_DOWNLOAD_ADMIN_LIMITER", ActionRateLimiter(60, 60))
    monkeypatch.setattr(another_copy_api, "_asked", {})
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks=False: _item(key))
    monkeypatch.setattr(
        PlexWatch, "_metadata", lambda self, key, query="": (None, ET.fromstring("<Video/>"))
    )
    for name in ("build_radarr_from_db", "build_sonarr_from_db"):
        monkeypatch.setattr(another_copy_api, name, lambda conn, secret: arr)
    built = app_factory(another_copy_api.router, conn=conn)
    built.add_middleware(CSRFOriginMiddleware)
    return built


@pytest.fixture
def alice(app, conn, authed_client):
    return authed_client(app, conn, username="alice")


def _ask(client, key="401", origin="http://testserver"):
    return client.post(f"/api/watch/another-copy/{key}", headers={"Origin": origin})


def _requests(conn):
    return conn.execute(
        "SELECT u.username, r.media_type, r.tmdb_id FROM user_download_requests r"
        " JOIN admin_users u ON u.id = r.user_id"
    ).fetchall()


def test_a_film_gets_the_best_copy_without_dolby_vision_as_the_person_s_request(alice, arr, conn):
    resp = _ask(alice)

    assert resp.status_code == 200, resp.text
    assert arr.searched == [{"movieId": 55}]
    assert arr.grabbed == ["hdr10"]
    assert [tuple(r) for r in _requests(conn)] == [("alice", "movie", 603)]
    said = conn.execute(
        "SELECT action, actor FROM audit_log WHERE media_item_id = '401'"
    ).fetchall()
    assert [tuple(r) for r in said] == [("downloaded", "alice")]


def test_an_episode_is_searched_for_by_itself_in_sonarr(alice, arr, conn):
    assert _ask(alice, "201").status_code == 200
    assert arr.searched == [{"episodeId": 9001}]
    assert [tuple(r) for r in _requests(conn)] == [("alice", "tv", 700)]


def test_a_second_press_while_the_copy_is_on_its_way_grabs_nothing_more(alice, arr):
    assert _ask(alice).status_code == 200
    again = _ask(alice)

    assert again.status_code == 409
    assert again.json()["error"] == "already_asked"
    assert arr.grabbed == ["hdr10"]


def test_a_copy_the_service_is_downloading_already_is_not_asked_for_again(alice, arr):
    arr.queue.append({"movieId": 55, "trackedDownloadState": "downloading"})

    assert _ask(alice).json()["error"] == "already_asked"
    assert arr.searched == [] and arr.grabbed == []


def test_where_every_copy_has_dolby_vision_nothing_is_grabbed_or_recorded(alice, arr, conn):
    arr.releases = arr.releases[:1]

    resp = _ask(alice)

    assert resp.status_code == 404
    assert resp.json()["error"] == "no_other_copy"
    assert arr.grabbed == [] and _requests(conn) == []
    # Nothing is on its way, so a later press looks again.
    arr.releases.append(_release("hdr10", "Film.2160p.HDR10"))
    assert _ask(alice).status_code == 200


def test_a_file_without_dolby_vision_is_not_replaced(alice, arr):
    assert _ask(alice, "402").json()["error"] == "not_dolby_vision"
    assert arr.searched == []


def test_nobody_signed_out_may_ask(app, arr):
    from fastapi.testclient import TestClient

    assert _ask(TestClient(app)).status_code == 401
    assert arr.searched == []


def test_a_press_from_another_site_is_refused(alice, arr):
    assert _ask(alice, origin="https://elsewhere.example").status_code == 403
    assert arr.searched == []
