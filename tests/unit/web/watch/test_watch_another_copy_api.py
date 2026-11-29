"""Tests for asking for another copy of a title whose Dolby Vision picture cannot play."""

from __future__ import annotations

import importlib
from datetime import timedelta

import defusedxml.ElementTree as ET
import pytest
from fastapi.testclient import TestClient

from mediaman.core.time import now_utc
from mediaman.services.infra import SafeHTTPError
from mediaman.services.media_meta.plex_watch import (
    PlexItem,
    PlexItemNotFound,
    PlexMedia,
    PlexWatch,
)
from mediaman.services.rate_limit import RateLimiter
from mediaman.web.middleware.csrf import CSRFOriginMiddleware
from mediaman.web.routes.search import download
from mediaman.web.routes.watch import another_copy_api

PLEX_URL = "http://plex-lan.example.test:32400"
DV5 = PlexMedia(part_id="601", resolution="4k", dovi_profile=5)


def _item(key: str, gone: set[str]) -> PlexItem:
    if key in gone:
        raise PlexItemNotFound("Item not found in Plex")
    if key in ("201", "202"):
        return PlexItem("episode", key, "Ep", "", None, 1500, "1", None, False,
                        index=int(key) - 194, parent_index=1, parent_rating_key="210",
                        grandparent_rating_key="199", grandparent_title="Show", media=DV5)  # fmt: skip
    media = {
        "402": PlexMedia(part_id="602", resolution="4k"),
        "403": PlexMedia(part_id="603", resolution="4k", dovi_profile=8),
    }.get(key, DV5)
    # 404 is in a library this person cannot see.
    library = "9" if key == "404" else "1"
    return PlexItem("movie", key, "Film", "", 2020, 6000, library, None, False, media=media)


def _release(guid: str, title: str, episodes: tuple[int, ...] = (), height: int = 2160) -> dict:
    return {
        "guid": guid,
        "indexerId": 4,
        "title": title,
        "quality": {"quality": {"name": f"WEBDL-{height}p", "resolution": height}},
        "rejected": False,
        "downloadAllowed": True,
        "mappedEpisodeInfo": [{"id": e} for e in episodes],
    }


class FakeArr:
    def __init__(self) -> None:
        self.releases = [_release("dv", "Film.2160p.DV"), _release("hdr10", "Film.2160p.HDR10")]
        self.searched: list[dict] = []
        self.queue: list[dict] = []
        # What was changed in the service, in order.
        self.done: list[tuple] = []
        self.has_file = True
        self.queue_fails: Exception | None = None
        # The file's dynamic range as the service read it.
        self.range = "DV"
        self.file_id = 801
        self.episode_file_id = 802
        # The episodes the episode file holds.
        self.in_file = (9001,)
        # Of an episode, what a search for it finds; any other finds `releases`.
        self.by_episode: dict[int, list[dict]] = {}
        self.delete_fails: Exception | None = None
        self.grab_fails: Exception | None = None

    def _media(self):
        # None: the service has not read the file yet.
        return {} if self.range is None else {"mediaInfo": {"videoDynamicRangeType": self.range}}

    def get_movie_by_id(self, movie_id):
        movie = {"id": movie_id, "hasFile": self.has_file}
        file = {"movieFile": {"id": self.file_id, **self._media()}}
        return movie | (file if self.has_file else {})

    def get_episodes(self, series_id):
        out = []
        for n, episode_id in enumerate((9001, 9002, 9003)):
            held = self.has_file and episode_id in self.in_file
            file = (
                {"episodeFileId": self.episode_file_id, "hasFile": True}
                if held
                else {"hasFile": False}
            )
            out.append({"id": episode_id, "seasonNumber": 1, "episodeNumber": 7 + n, **file})
        return out

    def get_episode_files(self, series_id):
        return [{"id": self.episode_file_id, **self._media()}] if self.has_file else []

    def find_releases(self, **ids):
        self.searched.append(ids)
        return self.by_episode.get(ids.get("episodeId"), self.releases)

    def delete_movie_file(self, file_id):
        self._delete(file_id)

    def delete_episode_files(self, ids):
        self._delete(*ids)

    def _delete(self, *ids):
        if self.delete_fails:
            raise self.delete_fails
        self.done.append(("delete", *ids))
        self.has_file = False

    def grab_release(self, guid, indexer_id):
        if self.grab_fails:
            raise self.grab_fails
        # The service lists a grab in its queue only a while later.
        self.done.append(("grab", guid))

    def get_queue(self):
        if self.queue_fails:
            raise self.queue_fails
        return self.queue


@pytest.fixture
def arr():
    return FakeArr()


@pytest.fixture
def gone():
    """The titles Plex no longer has."""
    return set()


@pytest.fixture
def app(app_factory, conn, monkeypatch, arr, gone):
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
    monkeypatch.setattr(download, "_DOWNLOAD_ADMIN_LIMITER", RateLimiter(60, 60, key="actor"))
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks=False: _item(key, gone))
    monkeypatch.setattr(
        PlexWatch, "_metadata", lambda self, key, query="": (None, ET.fromstring("<Video/>"))
    )
    return _started(app_factory, conn, monkeypatch, arr)


def _started(app_factory, conn, monkeypatch, arr):
    """The routes as a fresh mediaman has them, nothing held from before."""
    monkeypatch.setattr(another_copy_api, "_SEARCH_LIMITER", RateLimiter(60, 60, key="actor"))
    monkeypatch.setattr(another_copy_api, "_asked", {})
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
    rows = conn.execute(
        "SELECT u.username, r.media_type, r.tmdb_id FROM user_download_requests r"
        " JOIN admin_users u ON u.id = r.user_id"
    ).fetchall()
    return [tuple(r) for r in rows]


def _said(conn, media_id):
    rows = conn.execute(
        "SELECT action, actor FROM audit_log WHERE media_item_id = ? ORDER BY id", (media_id,)
    ).fetchall()
    return [tuple(r) for r in rows]


def test_the_dolby_vision_file_is_removed_through_radarr_before_the_copy_is_grabbed(
    alice, arr, conn
):
    resp = _ask(alice)

    assert resp.status_code == 200, resp.text
    assert arr.searched == [{"movieId": 55}]
    assert arr.done == [("delete", 801), ("grab", "hdr10")]
    assert _requests(conn) == [("alice", "movie", 603)]
    assert _said(conn, "401") == [("delete_replaced", "alice"), ("downloaded", "alice")]


def test_an_episode_s_file_is_removed_and_replaced_through_sonarr(alice, arr, conn):
    assert _ask(alice, "201").status_code == 200
    assert arr.searched == [{"episodeId": 9001}]
    assert arr.done == [("delete", 802), ("grab", "hdr10")]
    assert _requests(conn) == [("alice", "tv", 700)]


def test_a_file_the_service_will_not_remove_is_kept_and_nothing_is_grabbed(alice, arr, conn):
    arr.delete_fails = SafeHTTPError(500, "boom", "http://radarr.test/api/v3/moviefile/801")

    resp = _ask(alice)

    assert resp.status_code == 502
    assert resp.json()["error"] == "not_removed"
    assert arr.done == []
    assert _said(conn, "401") == [] and _requests(conn) == []
    # Nothing changed, so it may be asked for again at once.
    arr.delete_fails = None
    assert _ask(alice).status_code == 200


def test_a_grab_that_fails_once_the_file_is_gone_is_said_and_can_be_asked_again(
    alice, arr, conn, gone
):
    arr.grab_fails = SafeHTTPError(400, "no", "http://radarr.test/api/v3/release")

    failed = _ask(alice)

    assert failed.status_code == 502
    assert failed.json()["error"] == "removed_not_requested"
    assert arr.done == [("delete", 801)]
    # Plex may have let go of the title with its file; the copy is asked for all the same.
    gone.add("401")
    arr.grab_fails = None
    again = _ask(alice)

    assert again.status_code == 200, again.text
    assert arr.done == [("delete", 801), ("grab", "hdr10")]
    assert _requests(conn) == [("alice", "movie", 603)]


def test_after_a_restart_the_copy_of_a_title_plex_let_go_of_is_still_asked_for(
    app_factory, conn, monkeypatch, alice, arr, gone
):
    arr.grab_fails = SafeHTTPError(400, "no", "http://radarr.test/api/v3/release")
    assert _ask(alice).json()["error"] == "removed_not_requested"
    gone.add("401")
    arr.grab_fails = None

    importlib.reload(another_copy_api)
    restarted = TestClient(_started(app_factory, conn, monkeypatch, arr), cookies=alice.cookies)
    again = _ask(restarted)

    assert again.status_code == 200, again.text
    assert arr.done == [("delete", 801), ("grab", "hdr10")]


def test_a_file_there_since_its_removal_is_never_removed_again(alice, arr, gone):
    arr.grab_fails = SafeHTTPError(400, "no", "http://radarr.test/api/v3/release")
    _ask(alice)
    gone.add("401")
    arr.grab_fails = None
    # The copy came by some other way.
    arr.has_file = True

    assert _ask(alice).json()["error"] == "already_asked"
    assert arr.done == [("delete", 801)]


def test_a_title_whose_file_is_already_gone_but_plex_still_says_dolby_vision_is_asked_for(
    alice, arr
):
    arr.has_file = False

    assert _ask(alice).status_code == 200
    assert arr.done == [("grab", "hdr10")]


def test_a_second_press_while_the_copy_is_on_its_way_grabs_nothing_more(alice, arr):
    assert _ask(alice).status_code == 200
    again = _ask(alice)

    assert again.status_code == 409
    assert again.json()["error"] == "already_asked"
    assert arr.done == [("delete", 801), ("grab", "hdr10")]


def test_a_copy_the_service_is_downloading_already_is_not_asked_for_again(alice, arr):
    arr.queue.append({"movieId": 55, "trackedDownloadState": "downloading"})

    assert _ask(alice).json()["error"] == "already_asked"
    assert arr.searched == [] and arr.done == []


def test_where_the_queue_cannot_be_read_nothing_is_removed_or_grabbed(alice, arr, conn):
    arr.queue.append({"movieId": 55, "trackedDownloadState": "downloading"})
    arr.queue_fails = SafeHTTPError(503, "down", "http://radarr.test/api/v3/queue")

    resp = _ask(alice)

    assert resp.status_code == 502
    assert resp.json()["error"] == "unreachable"
    assert arr.done == [] and _said(conn, "401") == []


def test_a_standard_definition_file_is_replaced_at_its_own_height(alice, arr, monkeypatch):
    sd = PlexMedia(part_id="601", resolution="sd", dovi_profile=5)
    monkeypatch.setattr(
        PlexWatch,
        "get_item",
        lambda self, key, marks=False: PlexItem(
            "movie", key, "Film", "", 2020, 6000, "1", None, False, media=sd
        ),
    )
    arr.releases = [_release("remux", "Film.2160p.Remux"), _release("sd", "Film.480p", height=480)]

    assert _ask(alice).status_code == 200
    assert arr.done == [("delete", 801), ("grab", "sd")]


def test_where_every_copy_has_dolby_vision_nothing_is_removed_grabbed_or_recorded(alice, arr, conn):
    arr.releases = arr.releases[:1]

    resp = _ask(alice)

    assert resp.status_code == 404
    assert resp.json()["error"] == "no_other_copy"
    assert arr.done == [] and _requests(conn) == []
    # Nothing is on its way, so a later press looks again.
    arr.releases.append(_release("hdr10", "Film.2160p.HDR10"))
    assert _ask(alice).status_code == 200


def test_a_file_without_dolby_vision_is_not_replaced(alice, arr):
    assert _ask(alice, "402").json()["error"] == "not_dolby_vision"
    assert arr.searched == [] and arr.done == []


def test_nobody_signed_out_may_ask(app, arr):
    assert _ask(TestClient(app)).status_code == 401
    assert arr.searched == []


def test_a_press_from_another_site_is_refused(alice, arr):
    assert _ask(alice, origin="https://elsewhere.example").status_code == 403
    assert arr.searched == []


def test_a_dolby_vision_file_of_another_profile_is_never_removed(alice, arr):
    # Profile 8 has an HDR10 picture that plays everywhere.
    assert _ask(alice, "403").json()["error"] == "not_dolby_vision"
    assert arr.searched == [] and arr.done == []


def test_a_file_the_service_does_not_read_as_dolby_vision_is_not_removed(alice, arr, conn):
    arr.range = "HDR10"

    assert _ask(alice).json()["error"] == "not_dolby_vision"
    assert arr.done == [] and _said(conn, "401") == []


def test_a_press_once_the_copy_has_come_never_removes_it_whatever_plex_still_says(
    alice, arr, monkeypatch
):
    assert _ask(alice).status_code == 200
    # Long after: the copy is in, and Plex has not read it yet.
    monkeypatch.setattr(another_copy_api, "_asked", {})
    arr.has_file = True

    again = _ask(alice)

    assert again.json()["error"] == "already_asked"
    assert arr.done == [("delete", 801), ("grab", "hdr10")]


def test_every_episode_a_file_holds_gets_a_copy_once_the_file_goes(alice, arr, conn):
    arr.in_file = (9001, 9002)
    arr.by_episode = {
        9001: [_release("e7", "Show.S01E07.2160p.HDR10", (9001,))],
        9002: [_release("e8", "Show.S01E08.2160p.HDR10", (9002,))],
    }

    assert _ask(alice, "201").status_code == 200
    assert arr.done == [("delete", 802), ("grab", "e7"), ("grab", "e8")]


def test_a_copy_that_holds_every_episode_of_the_file_is_grabbed_once(alice, arr):
    arr.in_file = (9001, 9002)
    both = [_release("e7e8", "Show.S01E07E08.2160p.HDR10", (9001, 9002))]
    arr.by_episode = {9001: both, 9002: both}

    assert _ask(alice, "201").status_code == 200
    assert arr.done == [("delete", 802), ("grab", "e7e8")]


def test_a_file_of_several_episodes_stays_where_one_of_them_has_no_other_copy(alice, arr):
    arr.in_file = (9001, 9002)
    arr.by_episode = {
        9001: [_release("e7", "Show.S01E07.2160p.HDR10", (9001,))],
        9002: [_release("dv", "Show.S01E08.2160p.DV", (9002,))],
    }

    assert _ask(alice, "201").json()["error"] == "no_other_copy"
    assert arr.done == []


def test_a_retry_after_a_failed_grab_asks_for_every_episode_the_file_held(alice, arr):
    arr.in_file = (9001, 9002)
    arr.by_episode = {
        9001: [_release("e7", "Show.S01E07.2160p.HDR10", (9001,))],
        9002: [_release("e8", "Show.S01E08.2160p.HDR10", (9002,))],
    }
    arr.grab_fails = SafeHTTPError(400, "no", "http://sonarr.test/api/v3/release")
    assert _ask(alice, "201").json()["error"] == "removed_not_requested"
    arr.grab_fails = None

    assert _ask(alice, "201").status_code == 200
    assert arr.done == [("delete", 802), ("grab", "e7"), ("grab", "e8")]


def test_a_file_one_of_whose_episodes_is_on_its_way_already_is_left(alice, arr):
    arr.in_file = (9001, 9002)
    arr.queue.append({"episodeId": 9002, "trackedDownloadState": "downloading"})

    assert _ask(alice, "201").json()["error"] == "already_asked"
    assert arr.done == []


def _on_its_way(client, key="401"):
    resp = client.get(f"/api/watch/another-copy/{key}")
    assert resp.status_code == 200, resp.text
    return resp.json()["on_its_way"]


def _state(client, key="401"):
    resp = client.get(f"/api/watch/another-copy/{key}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _days_on(monkeypatch, days):
    """The clock as it reads *days* after now."""
    later = now_utc() + timedelta(days=days)
    monkeypatch.setattr(another_copy_api, "now_utc", lambda: later)


def test_a_copy_is_said_to_be_on_its_way_only_once_it_was_asked_for(alice, arr):
    assert _state(alice)["on_its_way"] is False
    arr.grab_fails = SafeHTTPError(400, "no", "http://radarr.test/api/v3/release")
    _ask(alice)
    # The file went, but no copy is coming: another may still be asked for.
    assert _state(alice)["on_its_way"] is False
    arr.grab_fails = None
    _ask(alice)

    assert _state(alice)["on_its_way"] is True
    assert _state(alice, "402")["on_its_way"] is False


def test_a_copy_is_on_its_way_while_the_service_downloads_it_however_long_ago_it_was_asked(
    alice, arr, monkeypatch
):
    _ask(alice)
    _days_on(monkeypatch, 5)
    arr.queue.append({"movieId": 55, "trackedDownloadState": "downloading"})

    assert _state(alice)["on_its_way"] is True


def test_a_copy_neither_downloading_nor_come_days_on_is_offered_again_as_a_retry(
    alice, arr, monkeypatch
):
    _ask(alice)
    _days_on(monkeypatch, 3)

    assert _state(alice) == {"ok": True, "on_its_way": False, "tried": True}


def test_a_copy_that_has_come_is_no_longer_on_its_way(alice, arr):
    _ask(alice)
    arr.has_file, arr.file_id = True, 901

    assert _state(alice)["on_its_way"] is False


def test_whether_a_copy_is_coming_is_not_told_of_a_title_the_person_cannot_watch(alice):
    assert alice.get("/api/watch/another-copy/404").status_code == 404


def _came_as_profile_5_too(arr, file_id=901):
    """The copy that came is Profile 5 as well, as both Plex and Radarr read it."""
    arr.has_file, arr.file_id = True, file_id
    another_copy_api._asked.clear()


def test_a_copy_that_came_with_dolby_vision_5_too_is_replaced_once_more_by_another_release(
    alice, arr
):
    arr.releases.append(_release("hdr10-b", "Film.2160p.HDR10.B"))
    assert _ask(alice).status_code == 200
    _came_as_profile_5_too(arr)

    resp = _ask(alice)

    assert resp.status_code == 200, resp.text
    # The release that came mislabelled is not grabbed again.
    assert arr.done == [("delete", 801), ("grab", "hdr10"), ("delete", 901), ("grab", "hdr10-b")]


def test_a_copy_that_came_with_dolby_vision_5_too_stays_where_no_other_release_is_left(alice, arr):
    assert _ask(alice).status_code == 200
    _came_as_profile_5_too(arr)

    resp = _ask(alice)

    assert resp.json()["error"] == "no_other_copy"
    assert arr.done == [("delete", 801), ("grab", "hdr10")]


def test_a_title_is_replaced_once_more_and_no_more(alice, arr):
    arr.releases += [_release("hdr10-b", "Film.HDR10.B"), _release("hdr10-c", "Film.HDR10.C")]
    _ask(alice)
    _came_as_profile_5_too(arr, 901)
    _ask(alice)
    _came_as_profile_5_too(arr, 902)

    assert _ask(alice).json()["error"] == "already_asked"
    assert arr.done == [("delete", 801), ("grab", "hdr10"), ("delete", 901), ("grab", "hdr10-b")]


def _removal_on_record(conn, rating_key):
    from mediaman.core.audit import log_audit

    with conn:
        log_audit(
            conn,
            rating_key,
            "delete_replaced",
            f"Deleted 'Film' by bob to replace its Dolby Vision copy"
            f" [rk:{rating_key}] [radarr:55 f:801 h:2160]",
            actor="bob",
        )


def test_a_removal_on_record_opens_no_title_the_person_cannot_watch(alice, arr, conn):
    _removal_on_record(conn, "404")

    assert alice.get("/api/watch/another-copy/404").status_code == 404
    assert _ask(alice, "404").status_code == 404
    assert arr.searched == [] and arr.done == []


def test_a_title_plex_let_go_of_with_its_removed_file_is_still_answered(alice, arr, conn, gone):
    _removal_on_record(conn, "401")
    gone.add("401")

    assert _state(alice)["on_its_way"] is False


def test_a_copy_that_came_and_plays_is_never_removed(alice, arr):
    _ask(alice)
    arr.has_file, arr.file_id, arr.range = True, 901, "HDR10"
    another_copy_api._asked.clear()

    assert _ask(alice).status_code == 409
    assert arr.done == [("delete", 801), ("grab", "hdr10")]


def test_a_file_the_service_has_not_read_yet_is_not_removed_and_says_so(alice, arr):
    arr.range = None

    resp = _ask(alice)

    assert resp.json()["error"] == "dv_unknown"
    assert arr.done == []


def _ask_quietly(client, key="401"):
    """A retry of one whose copy was deleted already: there is nothing to delete."""
    return client.post(
        f"/api/watch/another-copy/{key}",
        json={"nothing_to_delete": True},
        headers={"Origin": "http://testserver"},
    )


def test_a_quiet_retry_that_finds_a_file_there_deletes_nothing_and_asks_first(alice, arr):
    # A copy came meanwhile, Profile 5 as well.
    resp = _ask_quietly(alice)

    assert resp.status_code == 409
    assert resp.json()["error"] == "ask_first"
    assert arr.done == []


@pytest.mark.parametrize(
    ("why", "error"),
    [("not_dolby_vision", "not_dolby_vision"), ("no_release", "no_other_copy")],
)
def test_a_quiet_retry_that_would_be_refused_anyway_is_refused_without_asking_first(
    alice, arr, why, error
):
    if why == "not_dolby_vision":
        arr.range = "HDR10"
    else:
        arr.releases = arr.releases[:1]

    resp = _ask_quietly(alice)

    assert resp.json()["error"] == error
    assert arr.done == []


def test_a_quiet_retry_past_the_removals_allowed_is_refused_without_asking_first(alice, arr):
    arr.releases += [_release("hdr10-b", "Film.HDR10.B"), _release("hdr10-c", "Film.HDR10.C")]
    _ask(alice)
    _came_as_profile_5_too(arr, 901)
    _ask(alice)
    _came_as_profile_5_too(arr, 902)
    done = list(arr.done)

    resp = _ask_quietly(alice)

    assert resp.json()["error"] == "already_asked"
    assert arr.done == done


def test_a_quiet_retry_with_no_file_there_asks_for_the_copy(alice, arr):
    arr.has_file = False

    assert _ask_quietly(alice).status_code == 200
    assert arr.done == [("grab", "hdr10")]


def test_the_episodes_of_one_file_share_what_was_grabbed_and_removed_for_it(alice, arr):
    arr.in_file = (9001, 9002)
    both = [
        _release("e7e8", "Show.S01E07E08.2160p.HDR10", (9001, 9002)),
        _release("e7e8-b", "Show.S01E07E08.2160p.HDR10.B", (9001, 9002)),
        _release("e7e8-c", "Show.S01E07E08.2160p.HDR10.C", (9001, 9002)),
    ]
    arr.by_episode = {9001: both, 9002: both}
    assert _ask(alice, "201").status_code == 200
    # The copy that came is Profile 5 too; asked again from the file's other episode.
    arr.has_file, arr.episode_file_id = True, 803
    another_copy_api._asked.clear()

    assert _ask(alice, "202").status_code == 200
    arr.has_file, arr.episode_file_id = True, 804
    another_copy_api._asked.clear()

    assert _ask(alice, "201").json()["error"] == "already_asked"
    assert arr.done == [("delete", 802), ("grab", "e7e8"), ("delete", 803), ("grab", "e7e8-b")]
