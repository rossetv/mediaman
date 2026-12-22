"""GET /api/downloads/strip: one answer for everybody, with titles a viewer may open."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests

from mediaman.domain.acquisition import fetcher
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import requested, strip
from mediaman.domain.downloads.queue import _reset_previous_queue
from mediaman.domain.downloads.strip import StripItem
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.library.catalog import LibraryIndex, clear_library_index, invalidate
from mediaman.domain.media_actions import deletion as delete_route
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.middleware.viewer_guard import ViewerGuardMiddleware
from mediaman.web.routes.downloads import router as downloads_router
from mediaman.web.routes.downloads_strip import mark_playable, router
from mediaman.web.routes.watch import ratings_warm
from tests.helpers.factories import insert_media_item
from tests.unit.web.test_library_mutations import SONARR, _app, _insert_tv_season, _sonarr

_TMDB = "https://image.tmdb.org/t/p/original"


def _movie(n: int, title: str, **over: object) -> dict[str, object]:
    return {
        "id": n,
        "tmdbId": n,
        "title": title,
        "year": 2024,
        "monitored": True,
        "hasFile": False,
        "isAvailable": True,
        "images": [
            {"coverType": "poster", "remoteUrl": f"{_TMDB}/p{n}.jpg"},
            {"coverType": "fanart", "remoteUrl": f"{_TMDB}/f{n}.jpg"},
        ],
    } | over


@pytest.fixture
def services(monkeypatch):
    """Radarr, Sonarr and NZBGet; Radarr downloads two films."""

    def clear():
        _reset_previous_queue()
        strip.shared.clear()
        strip.on_page.clear()
        clear_library_index()
        invalidate()

    clear()
    radarr, sonarr, nzbget = MagicMock(), MagicMock(), MagicMock()
    for client in (radarr, sonarr, nzbget):
        client.get_queue.return_value = []
    _queue((radarr,), [_movie(11, "Ember Coast"), _movie(12, "Dry Harbour")])
    sonarr.get_series.return_value = []
    nzbget.get_status.return_value = {}
    for target, client in (
        ("domain.acquisition.build.build_radarr_from_db", radarr),
        ("domain.acquisition.build.build_sonarr_from_db", sonarr),
        ("domain.downloads.queue.build_nzbget_from_db", nzbget),
    ):
        monkeypatch.setattr(f"mediaman.{target}", lambda *a, client=client: client)
    yield radarr, sonarr, nzbget
    clear()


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


def _queue(services, movies):
    radarr = services[0]
    radarr.get_movies.return_value = movies
    radarr.get_queue.return_value = [
        {
            "movie": movie,
            "title": movie["title"],
            "status": "downloading",
            "size": 1000,
            "sizeleft": 600,
            "downloadId": str(movie["id"]),
        }
        for movie in movies
    ]


def _get(client):
    return client.get("/api/downloads/strip")


def _as_admin(conn, *, asked: bool = True) -> None:
    """The person signed in is an admin, told of everybody's downloads; with *asked* false, one
    who asked for none of them."""
    conn.execute("UPDATE admin_users SET role = 'admin' WHERE username = 'guest'")
    if not asked:
        conn.execute("DELETE FROM user_download_requests")
    conn.commit()


def test_a_viewer_gets_their_own_downloads_with_a_title_to_open(services, viewer, conn):
    insert_media_item(conn, id="900", title="Dry Harbour", media_type="movie")
    conn.execute("UPDATE media_items SET tmdb_id = 12")
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('plex_libraries', '[1]', '2026-01-01')"
    )
    conn.commit()
    body = _get(viewer).json()
    harbour, ember = body["items"]
    assert (ember["state"], ember["percent"]) == ("downloading", 40)
    assert (ember["ref"], ember["href"]) == ("tmdb-movie-11", "/movie/ember-coast-2024-tmdb11")
    assert ember["poster_url"] == "/api/watch/img/tmdb/w342/p11.jpg"
    assert ember["art_url"] == "/api/watch/img/tmdb/w1280/f11.jpg"
    assert (harbour["ref"], harbour["href"]) == ("movie-900", "/movie/dry-harbour-2024-900")
    assert body["summary"] == {
        "total": 2,
        "active": 2,
        "waiting": 0,
        "ready": 0,
        "percent": 40,
        "downloading": {"percent": 40, "minutes_left": None},
    }


def test_a_viewer_is_told_nothing_of_anybody_else_s_download(services, viewer, conn):
    conn.execute("DELETE FROM user_download_requests WHERE tmdb_id = 12")
    conn.commit()
    resp = _get(viewer)
    body = resp.json()
    assert [i["title"] for i in body["items"]] == ["Ember Coast"]
    assert body["summary"]["total"] == 1
    assert "Dry Harbour" not in resp.text


def test_a_viewer_is_told_nothing_the_downloads_page_keeps_from_one(services, viewer):
    body = _get(viewer)
    assert not {"arr_link", "arr_id", "arr_source", "abandon_visible", "queued_since"} & set(
        body.json()["items"][0]
    )
    assert "image.tmdb.org" not in body.text


def test_the_strip_says_how_many_titles_are_coming_soon(services, viewer):
    radarr = services[0]
    soon = _movie(13, "Lanterns", isAvailable=False)
    radarr.get_movies.return_value = [*radarr.get_movies.return_value, soon]
    assert _get(viewer).json()["soon"] == 1


def test_a_viewer_is_told_only_of_their_own_titles_coming_soon(services, viewer, conn):
    radarr = services[0]
    mine, theirs = _movie(13, "Lanterns", isAvailable=False), _movie(20, "Tides", isAvailable=False)
    radarr.get_movies.return_value = [*radarr.get_movies.return_value, mine, theirs]
    assert _get(viewer).json()["soon"] == 1
    assert viewer.get("/api/downloads").json()["strip"]["soon"] == 1
    _as_admin(conn, asked=False)
    assert _get(viewer).json()["soon"] == 2


def test_the_downloads_page_gives_a_viewer_no_release_name(services, viewer, conn):
    _queue(services, [])
    named, obfuscated = "Some.Film.2024.1080p.WEB-GRP.nzb", "aB3xK9qLm2Zt"
    services[2].get_queue.return_value = [
        {"NZBName": name, "Status": "DOWNLOADING", "FileSizeMB": 100, "RemainingSizeMB": 40}
        for name in (named, obfuscated)
    ]
    conn.execute(
        "INSERT INTO recent_downloads (dl_id, title) VALUES ('Old.Film.2020.x264-GRP', 'Old Film'),"
        " ('zZ9yX8wV', 'zZ9yX8wV'), ('radarr:Ember Coast', 'Ember Coast')"
    )
    conn.commit()
    answer = viewer.get("/api/downloads")
    for name in (named, obfuscated, "Old.Film", "zZ9yX8wV"):
        assert name not in answer.text
    # what only NZBGet holds was asked for by nobody, and what was had lately is told to no viewer
    body = answer.json()
    assert (body["hero"], body["queue"], body["recent"]) == (None, [], [])


def test_the_downloads_page_gives_an_admin_the_release_names(services, viewer, conn):
    _queue(services, [])
    services[2].get_queue.return_value = [{"NZBName": "aB3xK9qLm2Zt", "Status": "DOWNLOADING"}]
    conn.execute("UPDATE admin_users SET role = 'admin'")
    conn.commit()
    hero = viewer.get("/api/downloads").json()["hero"]
    assert (hero["id"], hero["title"]) == ("aB3xK9qLm2Zt", "aB3xK9qLm2Zt")


def test_a_service_that_stops_answering_leaves_in_the_row_only_what_downloads_shows(
    services, viewer, monkeypatch
):
    monkeypatch.setattr(strip, "HOLD_S", 0.0)
    monkeypatch.setattr(fetcher, "_BLIP_SECONDS", 0.0)
    _get(viewer)
    services[0].get_queue.side_effect = requests.ConnectionError("http://10.0.0.9:7878 refused")
    services[0].get_movies.side_effect = services[0].get_queue.side_effect
    _get(viewer)  # a blip that ends at once: the next missed answer is an outage
    resp = _get(viewer)
    body = resp.json()
    assert body["items"] == viewer.get("/api/downloads").json()["queue"] == []
    assert body["outage"] == "Downloads aren’t available"
    assert "10.0.0.9" not in resp.text


def test_when_nothing_is_known_and_it_fails_it_says_so_rather_than_nothing_downloads(
    services, viewer, monkeypatch
):
    def broken(*_args):
        raise RuntimeError("no")

    monkeypatch.setattr("mediaman.web.routes.downloads_strip.build_downloads_response", broken)
    resp = _get(viewer)
    assert (resp.status_code, resp.json()["error"]) == (503, "busy")


def test_two_people_asking_cost_the_services_one_ask(services, viewer):
    _get(viewer)
    asked = services[0].get_queue.call_count
    _get(viewer)
    assert services[0].get_queue.call_count == asked


def test_nobody_is_told_without_a_session(services, viewer):
    viewer.cookies.clear()
    assert _get(viewer).status_code == 401


def test_asking_is_no_sign_of_anyone_there(services, viewer, conn):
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


def test_a_session_left_alone_too_long_ends_for_this_too(services, viewer, conn):
    conn.execute(
        "UPDATE admin_sessions SET last_used_at = ?",
        ((now_utc() - timedelta(hours=25)).isoformat(),),
    )
    conn.commit()
    assert _get(viewer).status_code == 401


def test_a_title_radarr_has_no_picture_of_gets_those_tmdb_told_of(services, viewer, asked):
    held, ids = asked
    _queue(services, [_movie(11, "Ember Coast", images=[]), _movie(12, "Dry Harbour")])
    held[11] = {"poster_url": "/api/watch/img/tmdb/w342/a.jpg", "backdrop_url": "/art/b.jpg"}
    harbour, ember = _get(viewer).json()["items"]
    assert (ember["poster_url"], ember["art_url"]) == (
        "/api/watch/img/tmdb/w342/a.jpg",
        "/art/b.jpg",
    )
    assert harbour["poster_url"] == "/api/watch/img/tmdb/w342/p12.jpg"
    assert ids == [11]


def test_only_what_is_shown_is_looked_up(services, viewer, asked):
    over = strip.MAX_ITEMS + 5
    _queue(services, [_movie(n, f"Film No{n}", images=[]) for n in range(100, 100 + over)])
    body = _get(viewer).json()
    assert body["summary"]["total"] == over
    assert len(asked[1]) == strip.MAX_ITEMS


def test_a_title_whose_lookup_fails_takes_no_other_down(services, viewer, asked):
    _queue(services, [_movie(11, "Ember Coast", images=[]), _movie(12, "Dry Harbour")])
    asked[0][11] = AttributeError("malformed")
    resp = _get(viewer)
    assert resp.status_code == 200
    harbour, ember = resp.json()["items"]
    assert (ember["ref"], ember["poster_url"]) == ("tmdb-movie-11", "")
    assert harbour["art_url"] == "/api/watch/img/tmdb/w1280/f12.jpg"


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


def test_the_downloads_page_s_poll_tells_the_ring_and_asks_the_services_nothing_more(
    services, viewer
):
    radarr, sonarr, _ = services
    told = viewer.get("/api/downloads").json()["strip"]
    asked = (radarr.get_queue.call_count, radarr.get_movies.call_count)
    assert asked[0] == 1
    assert told["summary"] == {
        "total": 2,
        "active": 2,
        "waiting": 0,
        "ready": 0,
        "percent": 40,
        "downloading": {"percent": 40, "minutes_left": None},
    }
    # Who and what they are the page knows already; a viewer is told no more by this.
    assert told["items"] == []
    # As prompt as the page: the next poll has what it found, with no held answer before it.
    _queue(services, [_movie(11, "Ember Coast")])
    again = viewer.get("/api/downloads").json()
    assert again["strip"]["summary"]["total"] == 1
    assert radarr.get_queue.call_count == 2
    assert _get(viewer).json()["summary"] == again["strip"]["summary"]


def test_a_service_that_stops_answering_leaves_the_ring_on_downloads_what_it_shows(
    services, viewer, monkeypatch
):
    monkeypatch.setattr(fetcher, "_BLIP_SECONDS", 0.0)
    viewer.get("/api/downloads")
    services[0].get_queue.side_effect = requests.ConnectionError("down")
    viewer.get("/api/downloads")  # a blip that ends at once: the next missed answer is an outage
    after = viewer.get("/api/downloads").json()
    assert after["strip"]["summary"]["total"] == len(after["queue"]) + bool(after["hero"])
    assert after["strip"]["outage"] == "Downloads aren’t available"


def test_a_download_carries_what_critics_scored_it_as_the_ratings_cache_holds(
    services, viewer, conn
):
    conn.execute(
        "INSERT INTO ratings_cache (tmdb_id, media_type, imdb_rating, rt_rating, metascore,"
        " fetched_at) VALUES (11, 'movie', '7.1', '93%', NULL, '2026-01-01T00:00:00+00:00')"
    )
    conn.commit()
    harbour, ember = _get(viewer).json()["items"]
    assert (ember.get("rt"), ember.get("imdb")) == (93, "7.1")
    assert "rt" not in harbour


def test_a_download_is_noted_by_its_year_for_its_scores_to_be_asked(services, viewer, monkeypatch):
    monkeypatch.setattr(ratings_warm, "_wanted", {})
    _queue(services, [_movie(11, "Ember Coast", year=2019)])

    (ember,) = _get(viewer).json()["items"]

    assert ember["year"] == 2019
    assert ratings_warm._wanted == {("movie", 11): ("Ember Coast", 2019)}


def _every_state(services, conn):
    """Radarr's films in each state the grid shows; Dry Harbour is held by the library."""
    radarr = services[0]
    stuck = _movie(15, "Grey Pier")
    radarr.get_movies.return_value = [
        *radarr.get_movies.return_value,
        _movie(13, "Lanterns", isAvailable=False),
        _movie(14, "Quiet Field"),
        stuck,
    ]
    radarr.get_queue.return_value = [
        *radarr.get_queue.return_value,
        {
            "movie": stuck,
            "title": "Grey Pier",
            "status": "completed",
            "trackedDownloadStatus": "warning",
            "trackedDownloadState": "importPending",
            "statusMessages": [{"title": "x", "messages": ["No files found"]}],
            "size": 1,
            "sizeleft": 0,
            "downloadId": "15",
        },
    ]
    insert_media_item(conn, id="900", title="Dry Harbour", media_type="movie")
    conn.execute("UPDATE media_items SET tmdb_id = 12")
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('plex_libraries', '[1]', '2026-01-01')"
    )
    conn.commit()


def _page_items(body):
    return [*([body["hero"]] if body["hero"] else []), *body["queue"], *body["upcoming"]]


def test_every_download_on_the_page_opens_the_title_the_row_s_card_opens(services, viewer, conn):
    _every_state(services, conn)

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


def test_a_download_with_no_tmdb_id_opens_no_title(services, viewer, conn):
    _as_admin(conn)
    _queue(services, [])
    services[2].get_queue.return_value = [
        {"NZBName": "Some.Film.2024.1080p.nzb", "Status": "DOWNLOADING"}
    ]

    hero = viewer.get("/api/downloads").json()["hero"]

    assert (hero["title_ref"], hero["scores"]) == (None, None)


def test_the_page_and_the_row_carry_what_critics_scored_each_download_as_the_cache_holds(
    services, viewer, conn, monkeypatch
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


def test_a_title_coming_soon_has_no_scores_where_the_cache_holds_none(services, viewer):
    radarr = services[0]
    radarr.get_movies.return_value = [_movie(13, "Lanterns", isAvailable=False)]
    radarr.get_queue.return_value = []

    (soon,) = viewer.get("/api/downloads").json()["upcoming"]

    assert (soon["title_ref"], soon["scores"]) == ("tmdb-movie-13", None)


def test_a_title_looking_for_a_copy_tells_an_admin_alone_since_when_it_has_been_searched(
    services, viewer, conn
):
    _every_state(services, conn)
    conn.execute("UPDATE admin_users SET role = 'admin'")
    conn.commit()
    viewer.get("/api/downloads")
    conn.execute("UPDATE arr_searching_since SET since = '2026-11-20T09:00:00+00:00'")
    conn.commit()
    _reset_previous_queue()

    items = {i["title"]: i for i in _page_items(viewer.get("/api/downloads").json())}

    assert items["Quiet Field"]["searching_since"] == 1_795_165_200.0
    assert "search_count" in items["Quiet Field"]
    assert items["Ember Coast"]["searching_since"] == 0.0

    conn.execute("UPDATE admin_users SET role = 'viewer'")
    conn.commit()
    items = {i["title"]: i for i in _page_items(viewer.get("/api/downloads").json())}
    assert "searching_since" not in items["Quiet Field"]


def test_a_download_with_a_tmdb_id_out_of_range_opens_no_title_and_has_no_scores(
    services, viewer, conn
):
    _as_admin(conn)
    _queue(services, [_movie(11, "Ember Coast", tmdbId=-5)])

    page, row = viewer.get("/api/downloads"), _get(viewer)

    assert (page.status_code, row.status_code) == (200, 200)
    hero = page.json()["hero"]
    assert (hero["title_ref"], hero["scores"]) == (None, None)
    assert row.json()["items"][0]["title_ref"] is None


def test_titles_the_row_does_not_show_are_noted_for_their_scores_by_the_page(
    services, viewer, monkeypatch
):
    monkeypatch.setattr(strip, "MAX_ITEMS", 1)
    radarr = services[0]
    radarr.get_movies.return_value = [
        *radarr.get_movies.return_value,
        _movie(13, "Lanterns", year=2027, isAvailable=False),
    ]
    _get(viewer)
    monkeypatch.setattr(ratings_warm, "_wanted", {})

    viewer.get("/api/downloads")

    assert ratings_warm._wanted == {
        ("movie", 11): ("Ember Coast", 2024),
        ("movie", 12): ("Dry Harbour", 2024),
        ("movie", 13): ("Lanterns", 2027),
    }


def test_what_finished_says_when_it_did_and_how_big_its_file_is(services, viewer, conn):
    _as_admin(conn)
    radarr = services[0]
    _queue(services, [_movie(12, "Dry Harbour")])
    radarr.get_movies.return_value = [
        _movie(11, "Ember Coast", hasFile=True, movieFile={"size": 14_200_000_000}),
        _movie(12, "Dry Harbour"),
    ]
    completed = now_utc().replace(microsecond=0) - timedelta(seconds=5)
    conn.execute(
        "INSERT INTO recent_downloads (dl_id, title, media_type, completed_at) VALUES"
        " ('radarr:Ember Coast#11', 'Ember Coast', 'movie', ?),"
        " ('sonarr:Harrow Lane', 'Harrow Lane', 'series', ?)",
        (f"{completed:%Y-%m-%d %H:%M:%S}",) * 2,
    )
    conn.commit()

    items = {i["title"]: i for i in _get(viewer).json()["items"]}

    film, show, coming = items["Ember Coast"], items["Harrow Lane"], items["Dry Harbour"]
    assert (film["state"], film["finished_at"], film["size_bytes"]) == (
        "ready",
        completed.timestamp(),
        14_200_000_000,
    )
    assert (show["state"], show["finished_at"], show["size_bytes"]) == (
        "ready",
        completed.timestamp(),
        None,
    )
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


def _finished_film(services, conn, completed):
    _as_admin(conn)
    _queue(services, [_movie(12, "Dry Harbour")])
    services[0].get_movies.return_value = [
        _movie(11, "Ember Coast", hasFile=True, movieFile={"size": 1}),
        _movie(12, "Dry Harbour"),
    ]
    conn.execute(
        "INSERT INTO recent_downloads (dl_id, title, media_type, completed_at)"
        " VALUES ('radarr:Ember Coast#11', 'Ember Coast', 'movie', ?)",
        (f"{completed:%Y-%m-%d %H:%M:%S}",),
    )
    conn.commit()


def test_a_title_deleted_after_its_download_landed_leaves_the_row(services, viewer, conn):
    completed = now_utc().replace(microsecond=0) - timedelta(minutes=10)
    _finished_film(services, conn, completed)
    kept = {i["title"]: i for i in _get(viewer).json()["items"]}["Ember Coast"]
    assert kept["state"] == "ready" and kept["playable"] is False

    _delete_title(conn, "movie", 11, "Ember Coast", at=completed + timedelta(minutes=5))
    strip.shared.clear()

    assert "Ember Coast" not in {i["title"] for i in _get(viewer).json()["items"]}


def test_a_deletion_before_the_download_landed_does_not_hide_it(services, viewer, conn):
    completed = now_utc().replace(microsecond=0) - timedelta(minutes=10)
    _finished_film(services, conn, completed)
    _delete_title(conn, "movie", 11, "Ember Coast", at=completed - timedelta(days=3))

    assert "Ember Coast" in {i["title"] for i in _get(viewer).json()["items"]}


def _landed_show(conn, *, media_type="tv_season", scanned_since=True, seasons=(1,)):
    """A show's download done ten minutes ago, of which the library holds *seasons* as read
    before that, and a film read since, unless *scanned_since* is false."""
    done = now_utc().replace(microsecond=0) - timedelta(minutes=10)
    for season in seasons:
        _insert_tv_season(conn, media_id=f"s{season}", season=season)
    # Season 2 has a folder and no files of season 1's, which a delete of it would refuse.
    conn.execute(
        "UPDATE media_items SET file_path = '/media/tv/The Show/Season 02', tracked_files = NULL"
        " WHERE season_number = 2"
    )
    conn.execute(
        "UPDATE media_items SET media_type = ?, last_scanned_at = ?",
        (media_type, (done - timedelta(days=1)).isoformat()),
    )
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('plex_libraries', '[1]', '2026-01-01')"
    )
    read = now_utc() if scanned_since else done - timedelta(days=1)
    insert_media_item(conn, id="other", last_scanned_at=read.isoformat())
    conn.execute(
        "INSERT INTO recent_downloads (dl_id, title, media_type, completed_at)"
        " VALUES ('sonarr:The Show', 'The Show', 'series', ?)",
        (f"{done:%Y-%m-%d %H:%M:%S}",),
    )
    conn.commit()


def _delete_in_app(app_factory, authed_client, conn, media_id="s1"):
    admin = authed_client(_app(app_factory, conn), conn)
    nothing_plays = PlayingNow(frozenset(), frozenset(), True)
    with (
        patch.object(delete_route, "playing_now", return_value=nothing_plays),
        patch(SONARR, return_value=_sonarr()),
    ):
        assert admin.post(f"/api/media/{media_id}/delete").status_code == 200
    strip.shared.clear()


def _strip_titles(conn, viewer):
    _as_admin(conn)
    return {i["title"] for i in _get(viewer).json()["items"]}


@pytest.mark.parametrize("media_type", ["tv_season", "anime_season"])
def test_a_show_deleted_after_its_download_landed_leaves_the_row(
    services, viewer, app_factory, authed_client, conn, media_type
):
    _landed_show(conn, media_type=media_type)
    assert "The Show" in _strip_titles(conn, viewer)

    _delete_in_app(app_factory, authed_client, conn)

    assert "The Show" not in _strip_titles(conn, viewer)


def test_deleting_an_old_season_keeps_a_show_that_landed_and_is_not_scanned_yet(
    services, viewer, app_factory, authed_client, conn
):
    _landed_show(conn, scanned_since=False)

    _delete_in_app(app_factory, authed_client, conn)

    assert "The Show" in _strip_titles(conn, viewer)


def test_a_show_with_a_season_left_in_the_library_stays(
    services, viewer, app_factory, authed_client, conn
):
    _landed_show(conn, seasons=(1, 2))

    _delete_in_app(app_factory, authed_client, conn)

    assert "The Show" in _strip_titles(conn, viewer)


def test_a_show_with_a_season_still_downloading_stays(services, app_factory, authed_client, conn):
    _landed_show(conn)
    _delete_in_app(app_factory, authed_client, conn)
    ready = StripItem(key="a", title="The Show", kind="show", state="ready", ready_seconds=60)
    coming = replace(ready, key="b", state="downloading", ready_seconds=None)

    shown = mark_playable(conn, [ready, coming], LibraryIndex())

    assert [i.key for i in shown] == ["a", "b"]


def test_each_download_says_whether_the_person_asking_asked_for_it(services, viewer, conn):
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


def test_a_person_s_own_download_is_sent_past_the_row_s_limit(services, viewer, conn, monkeypatch):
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


def test_a_film_not_out_yet_keeps_its_request_open(services, viewer, conn):
    radarr = services[0]
    soon = _movie(13, "Lanterns", isAvailable=False)
    radarr.get_movies.return_value = [*radarr.get_movies.return_value, soon]
    requested.record(conn, "guest", "movie", 13, now_utc() - timedelta(hours=1))
    assert _get(viewer).json()["soon"] == 1
    open_requests = conn.execute(
        "SELECT COUNT(*) FROM user_download_requests WHERE done_at IS NULL AND tmdb_id = 13"
    ).fetchone()[0]
    assert open_requests == 1


def _held_harbour(services, viewer, conn) -> dict:
    """The strip's item of a film the library holds, with no picture from Radarr."""
    insert_media_item(conn, id="900", title="Dry Harbour", media_type="movie")
    conn.execute("UPDATE media_items SET tmdb_id = 12")
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES ('plex_libraries', '[1]', '2026-01-01')"
    )
    conn.commit()
    _queue(services, [_movie(12, "Dry Harbour", images=[])])
    (harbour,) = _get(viewer).json()["items"]
    return harbour


def test_a_library_poster_in_the_strip_is_asked_at_its_largest_drawing(services, viewer, conn):
    # The Downloading page draws the strip's poster as a whole card, up to 170 CSS px wide.
    assert _held_harbour(services, viewer, conn)["poster_url"] == "/api/poster/900?w=360"


def test_a_library_poster_in_the_strip_is_also_given_at_its_smallest_drawings(
    services, viewer, conn
):
    # The top bar's list and the Downloading row draw it 36 to 52 CSS px wide.
    assert _held_harbour(services, viewer, conn)["small_poster_url"] == "/api/poster/900?w=200"


def test_a_library_backdrop_in_the_strip_is_asked_at_the_narrower_width(services, viewer, conn):
    assert _held_harbour(services, viewer, conn)["art_url"] == "/api/poster/900?kind=art&w=1280"


def test_a_tmdb_poster_in_the_strip_is_also_given_at_its_smallest_drawings(services, viewer):
    items = {i["title"]: i for i in _get(viewer).json()["items"]}
    assert items["Ember Coast"]["small_poster_url"] == "/api/watch/img/tmdb/w185/p11.jpg"
