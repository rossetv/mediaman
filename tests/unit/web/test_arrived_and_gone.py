"""A title that has just arrived and whose file is then deleted outside mediaman is not here, on
every page, and can be asked for like any other."""

# ruff: noqa: F811 - the fixtures shared from test_get_again are taken as arguments

from __future__ import annotations

import json
import shutil
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import gone, requested, titles
from mediaman.domain.engine import state
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.importing.run import mark_root
from mediaman.domain.engine.library import presence, wanted
from mediaman.domain.engine.live import lost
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


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The job's clock, which a test moves on."""
    gone.reset()
    at = [1000.0]
    monkeypatch.setattr(gone, "time", SimpleNamespace(monotonic=lambda: at[0]))
    return at


def _looks(conn, clock, times: int = 2) -> None:
    """The job's runs, a minute apart."""
    for _ in range(times):
        gone.let_go_lost(conn)
        clock[0] += 60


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
def test_a_film_deleted_after_it_arrived_is_not_here_and_can_be_asked_anew(
    conn, home, web, clock, ago
):
    _arrived(conn, QUARRY, ago)
    before = _told(web)
    home.film.unlink()
    _looks(conn, clock)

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
def test_a_season_deleted_after_it_arrived_is_not_here(conn, home, web, clock, ago):
    _arrived(conn, HARBOUR, ago, 1, 2, 3, 4, 5)
    shutil.rmtree(home.episode(1).parent)
    _looks(conn, clock)

    after = _told(web)

    assert after == {"rows": [], "home": [], "card": []}
    assert home.held() == []
    assert _open_asks(conn) == (0, 0)
    (season,) = web().get(f"{SHOW}/now").json()["seasons"]
    assert (season["have"], season["part"]) == (0, None)


def test_of_a_season_only_the_episode_that_is_gone_is_let_go(conn, home, web, clock):
    _arrived(conn, HARBOUR, A_DAY_ON, 1, 2, 3, 4, 5)
    home.episode(2).unlink()
    _looks(conn, clock)

    assert home.held() == [1, 3, 4, 5]
    missing = web().get(f"{SHOW}/season/1").json()["missing"]
    assert [e["number"] for e in missing if e.get("state") == "stopped"] == [2]


def test_a_disk_that_is_away_is_no_deletion(conn, home, web, clock):
    presence.note_seen(conn, mark_root)
    _arrived(conn, QUARRY, AT_ONCE)
    home.films.rename(home.films.with_name("unplugged"))
    _looks(conn, clock)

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


def test_a_title_the_engine_no_longer_tracks_does_not_take_the_list_with_it(conn, home, web, clock):
    _arrived(conn, QUARRY, AT_ONCE)
    _arrived(conn, TitleKey("movie", 999), AT_ONCE)
    _looks(conn, clock)

    assert _told(web)["rows"] == ["movie-501"]


def test_reading_the_list_asks_no_disk_and_lets_nothing_go(conn, home, web, monkeypatch):
    _arrived(conn, QUARRY, AT_ONCE)
    home.film.unlink()
    for name in ("gone", "let_go"):
        monkeypatch.setattr(lost, name, lambda *_a, **_k: pytest.fail("a page asked the disk"))

    for _ in range(2):
        after = _told(web)

    assert after["rows"] == ["movie-501"]
    assert home.film_stands() == (True, False)


def test_one_look_is_not_enough_nor_two_close_together(conn, home, web, clock):
    _arrived(conn, QUARRY, AT_ONCE)
    home.film.unlink()

    gone.let_go_lost(conn)
    clock[0] += 10
    gone.let_go_lost(conn)

    assert home.film_stands() == (True, False)
    clock[0] += 50
    gone.let_go_lost(conn)
    assert home.film_stands() == (False, False)


@pytest.mark.parametrize("why", ["away", "back"])
def test_a_second_look_that_does_not_find_it_gone_starts_anew(conn, home, web, clock, why):
    presence.note_seen(conn, mark_root)
    _arrived(conn, QUARRY, AT_ONCE)
    home.film.unlink()
    spare = home.films.with_name("unplugged")
    _looks(conn, clock, times=1)
    if why == "away":
        home.films.rename(spare)
    else:
        home.film.write_bytes(b"v" * 9)
    _looks(conn, clock, times=1)
    if why == "away":
        spare.rename(home.films)
    else:
        home.film.unlink()

    _looks(conn, clock, times=1)

    assert home.film_stands() == (True, False)


def test_a_sighting_from_before_a_run_that_did_not_look_counts_for_nothing(conn, home, web, clock):
    _arrived(conn, QUARRY, AT_ONCE)
    home.film.unlink()
    landed = conn.execute("SELECT at FROM engine_events").fetchone()[0]
    _looks(conn, clock, times=1)
    conn.execute("UPDATE engine_events SET at = ?", ("2020-01-01T00:00:00+00:00",))
    _looks(conn, clock, times=1)
    conn.execute("UPDATE engine_events SET at = ?", (landed,))

    _looks(conn, clock, times=1)

    assert home.film_stands() == (True, False)


def test_a_title_whose_whole_folder_is_missing_is_let_go_only_after_half_an_hour(
    conn, home, web, clock
):
    _arrived(conn, QUARRY, AT_ONCE)
    aside = home.films.parent / "aside"
    home.film.parent.rename(aside)

    _looks(conn, clock, times=29)
    assert home.film_stands() == (True, False)

    _looks(conn, clock, times=2)
    assert home.film_stands() == (False, False)


def test_a_folder_moved_aside_and_put_back_keeps_its_title_and_the_ask(conn, home, web, clock):
    _arrived(conn, QUARRY, AT_ONCE)
    aside = home.films.parent / "aside"
    home.film.parent.rename(aside)
    _looks(conn, clock, times=20)
    aside.rename(home.film.parent)
    _looks(conn, clock)
    home.film.parent.rename(aside)

    _looks(conn, clock, times=20)

    assert home.film_stands() == (True, False)
    assert _open_asks(conn) == (1, 1)


def test_a_folder_that_comes_back_without_its_file_is_given_two_looks(conn, home, web, clock):
    _arrived(conn, QUARRY, AT_ONCE)
    home.film.unlink()
    home.film.parent.rmdir()
    _looks(conn, clock, times=5)
    home.film.parent.mkdir()

    _looks(conn, clock, times=1)
    assert home.film_stands() == (True, False)

    _looks(conn, clock, times=1)
    assert home.film_stands() == (False, False)


def test_a_slow_disk_holds_a_run_for_some_seconds_and_the_rest_waits(
    conn, home, web, clock, monkeypatch
):
    other = TitleKey("movie", 502)
    _arrived(conn, QUARRY, AT_ONCE)
    _arrived(conn, other, AT_ONCE)
    asked: list[int] = []

    def slow(_conn, key, _episodes):
        asked.append(key.tmdb_id)
        clock[0] += 8
        return frozenset()

    monkeypatch.setattr(lost, "gone", slow)

    gone.let_go_lost(conn)
    first = list(asked)
    gone.let_go_lost(conn)

    assert len(first) == 1
    assert sorted(asked) == [501, 502]


def test_a_file_being_replaced_is_left_alone(conn, home, web, clock):
    _arrived(conn, QUARRY, AT_ONCE)
    state.begin_grab(
        conn, tracking_id="t", kind="movie", title_id=home.film_id, release_title="Quarry.2024",
        origin="press", now=now_utc().isoformat(), movie_id=home.film_id,
    )  # fmt: skip
    home.film.unlink()

    _looks(conn, clock)

    assert home.film_stands()[0] is True


def test_what_is_let_go_of_a_followed_season_is_not_fetched_again(conn, home, web, clock):
    _arrived(conn, HARBOUR, AT_ONCE, 1, 2, 3, 4, 5)
    home.episode(2).unlink()

    _looks(conn, clock)
    home.list_episodes(6)  # the guide adds one

    sought = [r["episode_number"] for r in wanted.wanted_episodes(conn, lambda *_: False)]
    assert sought == [6]


def test_the_minutes_job_looks(conn, monkeypatch):
    from mediaman.bootstrap import scan_jobs
    from mediaman.domain.eviction import run

    looked = []
    monkeypatch.setattr(gone, "let_go_lost", looked.append)
    monkeypatch.setattr(run, "run_eviction", lambda *_a, **_k: None)
    monkeypatch.setattr("mediaman.domain.setup.progress.setup_under_way", lambda _c: False)

    scan_jobs._run_eviction_job("k")

    assert len(looked) == 1
