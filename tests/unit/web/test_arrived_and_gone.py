"""A title that has just arrived and whose file is then deleted outside mediaman is not here, on
every page, and can be asked for like any other."""

# ruff: noqa: F811 - the fixtures shared from test_get_again are taken as arguments

from __future__ import annotations

import json
import shutil
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import requested, titles
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.importing.run import mark_root
from mediaman.domain.engine.library import presence
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import downloads_strip
from mediaman.web.routes.search import download as search_download
from mediaman.web.routes.watch import asked_api, catalog_api, title_now
from tests.helpers.factories import insert_download_notification
from tests.unit.web.watch.test_get_again import (  # noqa: F401 - fixtures
    FILM,
    SHOW,
    client,
    home,
    pressed,
)

QUARRY, HARBOUR = TitleKey("movie", 501), TitleKey("tv", 601)
AT_ONCE, A_DAY_ON = timedelta(minutes=1), timedelta(days=1, hours=2)


@pytest.fixture
def web(app_factory, conn, client):
    """mia's and the admin's requests to every page that tells of a title."""
    client("alex")  # the engine and the library are set up
    app = app_factory(
        downloads_strip.router, title_now.router, catalog_api.router, asked_api.router,
        search_download.router, conn=conn,
    )  # fmt: skip

    def as_(name: str = "mia") -> TestClient:
        made = TestClient(app)
        made.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return made

    return as_


def _arrived(conn, key: TitleKey, ago: timedelta, *episodes: int) -> None:
    """mia asked for it, and it landed *ago*."""
    at = now_utc() - ago
    requested.record(conn, "mia", key.kind, key.tmdb_id, at - timedelta(minutes=5))
    insert_download_notification(
        conn, title="Made up", tmdb_id=key.tmdb_id, username="mia", email="m@example.com",
        created_at=at, media_type=key.kind, service="sonarr" if key.kind == "tv" else "radarr",
    )  # fmt: skip
    conn.execute(
        "INSERT INTO engine_events (at, kind, ref, title_kind, tmdb_id, title, episodes,"
        " release_name, quality, replaced, reason)"
        " VALUES (?, 'imported', 'ref', ?, ?, ?, ?, 'R', '1080p', 0, '')",
        (
            at.isoformat(),
            key.kind,
            key.tmdb_id,
            "Quarry" if key.kind == "movie" else "Harbour Lights",
            json.dumps([[1, n] for n in episodes]),
        ),
    )
    # The engine's files landed then, too.
    for table in ("engine_movie_files", "engine_episode_files"):
        conn.execute(f"UPDATE {table} SET added_at = ?", (at.isoformat(),))  # nosec B608
    conn.commit()


def _told(web) -> dict:
    """What mia is told now, by the pages' own addresses."""
    titles.reset()
    mine = web()
    strip = mine.get("/api/downloads/strip").json()
    return {
        "rows": [r["key"] for r in strip["rows"]],
        "home": [o["key"] for o in strip["own"]],
        "card": [i.get("says") or i["state"] for i in mine.get("/api/watch/asked").json()["items"]],
    }


def _open_asks(conn) -> tuple[int, int]:
    """How many of mia's asks are open, and how many may still be mailed."""
    return (
        conn.execute(
            "SELECT COUNT(*) FROM user_download_requests WHERE done_at IS NULL"
        ).fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM download_notifications WHERE notified = 0").fetchone()[
            0
        ],
    )


def _get(web, key: TitleKey) -> dict:
    body = {"media_type": key.kind, "tmdb_id": key.tmdb_id, "title": "Made up"}
    return web().post("/api/search/download", json=body).json()


@pytest.mark.parametrize("ago", [AT_ONCE, A_DAY_ON], ids=["at once", "after a day"])
def test_a_film_deleted_after_it_arrived_is_not_here_and_can_be_asked_anew(conn, home, web, ago):
    _arrived(conn, QUARRY, ago)
    before = _told(web)
    home.film.unlink()

    after = _told(web)

    if ago == AT_ONCE:
        assert (before["rows"], before["card"]) == (["movie-501"], ["Nearly there"])
    assert after == {"rows": [], "home": [], "card": []}
    assert home.film_stands() == (False, False)
    assert _open_asks(conn) == (0, 0)
    page = web().get(f"{FILM}/now").json()
    assert (page["item"], page["plex"]) == (None, None)
    assert _get(web, QUARRY)["ok"] is True
    assert home.film_stands() == (False, True)


@pytest.mark.parametrize("ago", [AT_ONCE, A_DAY_ON], ids=["at once", "after a day"])
def test_a_season_deleted_after_it_arrived_is_not_here(conn, home, web, ago):
    _arrived(conn, HARBOUR, ago, 1, 2, 3, 4, 5)
    shutil.rmtree(home.episode(1).parent)

    after = _told(web)

    assert after == {"rows": [], "home": [], "card": []}
    assert home.held() == []
    assert _open_asks(conn) == (0, 0)
    (season,) = web().get(f"{SHOW}/now").json()["seasons"]
    assert (season["have"], season["part"]) == (0, None)


def test_of_a_season_only_the_episode_that_is_gone_is_let_go(conn, home, web):
    _arrived(conn, HARBOUR, A_DAY_ON, 1, 2, 3, 4, 5)
    home.episode(2).unlink()

    _told(web)

    assert home.held() == [1, 3, 4, 5]
    missing = web().get(f"{SHOW}/season/1").json()["missing"]
    assert [e["number"] for e in missing if e.get("state") == "stopped"] == [2]


def test_a_disk_that_is_away_is_no_deletion(conn, home, web):
    presence.note_seen(conn, mark_root)
    _arrived(conn, QUARRY, AT_ONCE)
    home.films.rename(home.films.with_name("unplugged"))

    after = _told(web)

    assert home.film_stands() == (True, False)
    assert (after["rows"], _open_asks(conn)[0]) == (["movie-501"], 1)


def test_what_is_there_and_plex_still_does_not_list_stops_being_nearly_there(conn, home, web):
    _arrived(conn, QUARRY, timedelta(minutes=30))

    after = _told(web)

    assert home.film_stands() == (True, False)
    assert (after["rows"], after["card"]) == ([], ["Not listed yet"])
    page = web().get(f"{FILM}/now").json()
    assert page["item"] is None
    assert page["plex"]["note"].startswith("It’s here")
    _arrived(conn, HARBOUR, timedelta(minutes=30), 1)
    titles.reset()
    found = titles.built(conn, "0" * 64)
    assert titles.season(conn, "0" * 64, found, "tv-601", 1) is None


def test_a_title_the_engine_no_longer_tracks_does_not_take_the_list_with_it(conn, home, web):
    _arrived(conn, QUARRY, AT_ONCE)
    _arrived(conn, TitleKey("movie", 999), AT_ONCE)

    assert _told(web)["rows"] == ["movie-501"]
