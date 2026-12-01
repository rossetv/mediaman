"""What the downloads panel reads: who asked for each download, NZBGet's speed for an admin, and
Coming up, a viewer told only of what they asked for."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

from fastapi.testclient import TestClient

from mediaman.services.downloads import requested
from mediaman.services.downloads.coming_up import Coming
from mediaman.services.downloads.strip import Answer, Strip, StripItem
from mediaman.web.auth.session_store import create_session
from mediaman.web.routes.downloads import router as downloads_router
from tests.helpers.factories import insert_admin_user

NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)


def _item(item_id: str, tmdb_id: int, kind: str = "movie") -> dict:
    return {
        "id": item_id,
        "title": "T " + item_id,
        "media_type": kind,
        "kind": kind,
        "state": "downloading",
        "state_label": "Downloading",
        "progress": 40,
        "tmdb_id": tmdb_id,
        "abandon_visible": False,
        "stuck_seasons": [],
        "arr_id": 1,
        "arr_link": "",
        "arr_source": "Radarr",
    }


def _payload(*_args, **_kw):
    return {
        "hero": _item("radarr:A#1", 1),
        "queue": [_item("radarr:B#2", 2), _item("sonarr:C", 3, "tv")],
        "upcoming": [],
        "recent": [],
        "subtitle": "",
        "unreachable": [],
        "refused": [],
        "outage": "",
        "downloads_set_up": {"movies": True, "shows": True},
        "rate": 6_500_000,
    }


def _client(app_factory, conn, me: str) -> TestClient:
    for name, role in (("alex", "admin"), ("sam", "viewer"), ("maya", "viewer")):
        insert_admin_user(conn, username=name, role=role)
    requested.record(conn, "sam", "movie", 1, NOW)
    requested.record(conn, "maya", "movie", 1, NOW)
    requested.record(conn, "alex", "tv", 3, NOW)
    client = TestClient(downloads_app(app_factory, conn), raise_server_exceptions=True)
    client.cookies.set("session_token", create_session(conn, me))
    return client


def downloads_app(app_factory, conn):
    return app_factory(downloads_router, conn=conn)


def _downloads(app_factory, conn, me: str) -> dict:
    client = _client(app_factory, conn, me)
    with patch("mediaman.web.routes.downloads.build_downloads_response", side_effect=_payload):
        return client.get("/api/downloads").json()


def _every(body: dict) -> list[dict]:
    return [body["hero"], *body["queue"]]


def test_an_admin_is_told_who_asked_for_each_download_and_which_are_their_own(app_factory, conn):
    body = _downloads(app_factory, conn, "alex")
    assert [(i["asked_by"], i["mine"]) for i in _every(body)] == [
        (["sam", "maya"], False),
        ([], False),
        ([], True),
    ]


def test_each_download_s_poster_is_also_given_at_the_size_the_list_draws_it(app_factory, conn):
    def with_posters(*args, **kwargs):
        payload = _payload(*args, **kwargs)
        payload["hero"]["poster_url"] = "/p1.jpg"
        return payload

    client = _client(app_factory, conn, "alex")
    with (
        patch("mediaman.web.routes.downloads.build_downloads_response", side_effect=with_posters),
        patch(
            "mediaman.web.routes.downloads.title_art",
            return_value={"poster_url": "/api/poster/900"},
        ),
        patch("mediaman.web.routes.downloads.library_title", return_value="movie-900"),
    ):
        body = client.get("/api/downloads").json()
    assert [i["small_poster_url"] for i in _every(body)] == [
        "/api/watch/img/tmdb/w185/p1.jpg",
        "/api/poster/900?w=200",
        "/api/poster/900?w=200",
    ]


def test_a_viewer_is_told_only_of_their_own_and_never_who_else_asked(app_factory, conn):
    body = _downloads(app_factory, conn, "sam")
    assert [(i["title"], i["mine"]) for i in _every(body)] == [("T radarr:A#1", True)]
    assert all("asked_by" not in i for i in _every(body))
    assert "maya" not in str(body)
    # nobody else's download, by its title or its place in the queue
    assert "T radarr:B#2" not in str(body) and "T sonarr:C" not in str(body)
    assert body["subtitle"] == "1 item in progress"


def _upcoming_answer(*coming):
    return Answer(Strip((), soon=len(coming), coming=tuple(coming)), 0.0)


def test_a_title_s_page_is_told_whether_it_is_coming_soon_whoever_asked_for_it(app_factory, conn):
    client = _client(app_factory, conn, "sam")
    answer = _upcoming_answer(("movie", 9))
    with (
        patch("mediaman.web.routes.downloads.current", return_value=answer),
        patch("mediaman.web.routes.downloads.build_downloads_response") as build,
    ):
        told = client.get("/api/downloads?soon=tmdb-movie-9&soon=movie-4").json()
        other = client.get("/api/downloads?soon=tmdb-movie-8").json()
        other_kind = client.get("/api/downloads?soon=tmdb-tv-9").json()
    # of the title alone, and asked of nobody
    assert (told, other, other_kind) == ({"soon": True}, {"soon": False}, {"soon": False})
    build.assert_not_called()


def test_the_queue_is_built_once_for_calls_within_a_few_seconds_and_again_after_an_action(
    app_factory, conn, monkeypatch
):
    monkeypatch.setattr("mediaman.web.routes.downloads._BUILT_HOLD_S", 4.0)
    client = _client(app_factory, conn, "alex")
    with patch(
        "mediaman.web.routes.downloads.build_downloads_response", side_effect=_payload
    ) as build:
        first = client.get("/api/downloads").json()
        second = client.get("/api/downloads").json()
        assert build.call_count == 1 and first["queue"] == second["queue"]
        paused = {"state": "paused", "paused_ids": [5]}
        with (
            patch("mediaman.web.routes.downloads._lookup_dl_item", return_value=paused),
            patch("mediaman.web.routes.downloads.build_nzbget_from_db"),
        ):
            assert client.post("/api/downloads/radarr:B%232/resume", json={}).status_code == 200
        client.get("/api/downloads")
    assert build.call_count == 2


def test_only_an_admin_is_told_nzbget_s_speed(app_factory, conn):
    client = _client(app_factory, conn, "alex")
    with patch("mediaman.web.routes.downloads.build_downloads_response", side_effect=_payload):
        assert client.get("/api/downloads").json()["rate"] == 6_500_000
        client.cookies.set("session_token", create_session(conn, "sam"))
        assert "rate" not in client.get("/api/downloads").json()


SOON = [
    Coming("tv", 3, "Saltmarsh", "2026-12-03T20:00:00Z", "https://artworks.example/3.jpg", 2, 4),
    Coming("movie", 1, "Orchard Road", "2026-12-04", "https://image.tmdb.org/t/p/original/o.jpg"),
    Coming("movie", 9, "Kite Season", "2026-12-18"),
]


def _coming(app_factory, conn, me: str, waiting: list[StripItem] | None = None) -> dict:
    client = _client(app_factory, conn, me)
    shared = Answer(Strip(tuple(waiting or [])), 0.0)
    with (
        patch("mediaman.web.routes.downloads.coming_up.soon", return_value=SOON),
        patch("mediaman.web.routes.downloads.current", return_value=shared),
        patch("mediaman.web.routes.downloads.build_downloads_response") as built,
    ):
        body = client.get("/api/downloads/coming-up").json()
    # what is waiting is read from the answer every page shares, not asked of the services again
    assert not built.called
    return body


def test_an_admin_sees_everything_coming_up_with_who_asked(app_factory, conn):
    items = _coming(app_factory, conn, "alex")["items"]
    assert [(i["title"], i["asked_by"], i["mine"]) for i in items] == [
        ("Saltmarsh", [], True),
        ("Orchard Road", ["sam", "maya"], False),
        ("Kite Season", [], False),
    ]
    show = items[0]
    assert (show["season"], show["episode"], show["date"]) == (2, 4, "2026-12-03T20:00:00Z")
    assert show["href"] == "/#title=tmdb-tv-3"


def test_a_viewer_sees_only_what_they_asked_for_coming_up(app_factory, conn):
    items = _coming(app_factory, conn, "sam")["items"]
    assert [i["title"] for i in items] == ["Orchard Road"]
    assert "asked_by" not in items[0]


def test_a_title_waiting_to_download_is_not_repeated_in_coming_up(app_factory, conn):
    searching = StripItem("radarr::1", "Orchard Road", "movie", "searching", tmdb_id=1)
    items = _coming(app_factory, conn, "alex", [searching])["items"]
    assert [i["title"] for i in items] == ["Saltmarsh", "Kite Season"]


def test_a_title_downloading_now_still_shows_what_is_coming_up_for_it(app_factory, conn):
    # Only a title waiting to download is not repeated; one in progress may have a next episode.
    going = StripItem("sonarr::3", "Saltmarsh", "show", "downloading", 40, tmdb_id=3)
    items = _coming(app_factory, conn, "alex", [going])["items"]
    assert [i["title"] for i in items] == ["Saltmarsh", "Orchard Road", "Kite Season"]


def test_a_poster_is_given_at_mediaman_s_own_address_and_never_another_site_s(app_factory, conn):
    items = _coming(app_factory, conn, "alex")["items"]
    film = items[1]
    assert film["poster_url"].startswith("/api/watch/img/tmdb/w185/")
    assert "image.tmdb.org" not in film["poster_url"]
    assert all("artworks" not in i["poster_url"] for i in items)


def test_a_library_poster_coming_up_is_asked_at_the_size_the_list_draws_it(app_factory, conn):
    with (
        patch("mediaman.web.routes.downloads.title_ref", return_value="movie-900"),
        patch(
            "mediaman.web.routes.downloads.title_art",
            return_value={"poster_url": "/api/poster/900"},
        ),
    ):
        items = _coming(app_factory, conn, "alex")["items"]
    kite = items[2]
    assert kite["poster_url"] == "/api/poster/900?w=100"


def test_coming_up_needs_a_session(app_factory, conn):
    client = TestClient(downloads_app(app_factory, conn), raise_server_exceptions=False)
    assert client.get("/api/downloads/coming-up").status_code == 401
