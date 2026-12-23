"""Getting again what the library holds whose file is gone from its disk: only a press lets go
of it, and only of a file that is truly not there."""

from __future__ import annotations

import os
import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.session_store import create_session
from mediaman.domain.downloads import titles
from mediaman.domain.engine import current, state
from mediaman.domain.engine.api import EpisodeRef, TitleKey
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.run import mark_root
from mediaman.domain.engine.library import on_disk, presence, store, wanted
from mediaman.domain.engine.live import lost
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.library import catalog
from mediaman.domain.library.metadata.plex_watch import (
    PlexEpisode,
    PlexSeason,
    PlexShow,
    PlexUnavailable,
)
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.media_actions import requests as media_requests
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.watch import catalog_api, pages, title_now
from tests.helpers.factories import (
    insert_admin_user,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)

STAMP = (now_utc() - timedelta(days=9)).isoformat()
FILM, SHOW = "/api/watch/title/tmdb-movie-501", "/api/watch/title/tmdb-tv-601"


class Home:
    """A film and a five-episode season beside others, each with its file on the disk."""

    def __init__(self, conn, tmp_path) -> None:
        self.conn = conn
        self.films, self.tv = tmp_path / "films", tmp_path / "tv"
        for folder in (self.films, self.tv):
            folder.mkdir()
        films = store.add_root_folder(conn, "movie", str(self.films), STAMP)
        tv = store.add_root_folder(conn, "tv", str(self.tv), STAMP)
        for tmdb_id, name in ((501, "Quarry"), (502, "Low Water")):
            movie = store.add_movie(
                conn,
                tmdb_id=tmdb_id,
                title=name,
                now=STAMP,
                year=2024,
                root_folder_id=films,
                path=name,
            )
            store.add_movie_file(conn, movie, "film.mkv", STAMP, quality_resolution=1080)
            self._write(self.films / name / "film.mkv")
        self.film = self.films / "Quarry" / "film.mkv"
        self.film_id = 1
        self.show = store.add_series(
            conn, tmdb_id=601, tvdb_id=9601, title="Harbour Lights", now=STAMP, year=2024,
            root_folder_id=tv, path="Harbour Lights",
        )  # fmt: skip
        self.list_episodes(5)
        for row in store.list_episodes(conn, self.show):
            path = self.episode(row["episode_number"])
            store.add_episode_file(conn, row["id"], f"Season 1/{path.name}", STAMP)
            self._write(path)
        conn.commit()

    @staticmethod
    def _write(path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"video")

    def episode(self, n: int):
        return self.tv / "Harbour Lights" / "Season 1" / f"S01E{n:02}.mkv"

    def list_episodes(self, count: int) -> None:
        store.refresh_episodes(
            self.conn,
            self.show,
            [
                {
                    "tmdb_episode_id": 1000 + n, "season_number": 1, "episode_number": n,
                    "air_date_utc": "2024-01-01",
                }
                for n in range(1, count + 1)
            ],
            STAMP,
        )  # fmt: skip

    def film_stands(self) -> tuple[bool, bool]:
        """Whether the film is held, and whether it is looked for."""
        row = store.get_movie(self.conn, self.film_id)
        sought = {r["tmdb_id"] for r in wanted.wanted_movies(self.conn, lambda *_: False)}
        return row["file_id"] is not None, 501 in sought

    def held(self) -> list[int]:
        rows = store.list_episodes(self.conn, self.show)
        return [r["episode_number"] for r in rows if r["file_id"] is not None]

    def sought(self) -> list[int]:
        return [r["episode_number"] for r in wanted.wanted_episodes(self.conn, lambda *_: False)]


@pytest.fixture
def home(conn, tmp_path):
    return Home(conn, tmp_path)


@pytest.fixture
def pressed() -> list[object]:
    """What was searched for at once."""
    return []


@pytest.fixture
def client(app_factory, conn, home, pressed, monkeypatch):
    insert_settings(
        conn, plex_libraries='["1"]', plex_url="http://plex.example:32400", plex_token="token"
    )
    runner = SimpleNamespace(
        problems=list,
        press=lambda unit, **k: pressed.append(unit) or 1,
        retry_later=lambda *a, **k: None,
        waited_for=frozenset,
    )
    parts = RuntimeParts(
        mode="on", connect=lambda: title_now.get_db(), runner=runner, grabber=None,  # type: ignore[arg-type]
        watcher=None, workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [LiveEngine(parts, clock=now_utc)])
    monkeypatch.setattr(TmdbClient, "from_db", lambda *_a, **_k: None)
    monkeypatch.setattr(catalog, "held_details", lambda kind, i: None)
    media_requests.DOWNLOAD_ADMIN_LIMITER.reset()
    media_requests.DOWNLOAD_IP_LIMITER.reset()
    catalog.clear_library_index()
    titles.forget_built()
    web = app_factory(title_now.router, catalog_api.router, conn=conn)
    for name, role in (("alex", "admin"), ("mia", "viewer")):
        insert_admin_user(conn, username=name, role=role)

    def as_(name: str = "mia") -> TestClient:
        made = TestClient(web)
        made.cookies.set(HOST_SESSION_COOKIE, create_session(conn, name))
        return made

    yield as_
    catalog.clear_library_index()
    titles.forget_built()


def _again(client, url=FILM, name="mia", **body):
    return client(name).post(f"{url}/again", json=body)


# --- What is offered -----------------------------------------------------


def test_a_lost_film_is_offered_again_and_one_that_is_there_is_not(client, home):
    there = client().get(f"{FILM}/now").json()["plex"]
    home.film.unlink()
    lost = client().get(f"{FILM}/now").json()["plex"]

    assert "request" not in there
    assert lost["note"] == "Its file can’t be found, so it can’t be played just now."
    # The page's press is what it says.
    assert client().post(lost["request"]["url"], json=lost["request"]["body"]).status_code == 200
    assert home.film_stands() == (False, True)


def test_only_the_lost_episodes_of_a_season_are_offered_again(client, home):
    home.episode(2).unlink()
    missing = client().get(f"{SHOW}/season/1").json()["missing"]
    assert [e["number"] for e in missing if e.get("again")] == [2]


def test_opening_the_page_lets_nothing_go(client, home):
    home.film.unlink()
    home.episode(2).unlink()
    for url in (f"{FILM}/now", f"{SHOW}/now", f"{SHOW}/season/1"):
        assert client("alex").get(url).status_code == 200
    assert home.film_stands() == (True, False)
    assert home.held() == [1, 2, 3, 4, 5]


# --- What a press does ---------------------------------------------------


@pytest.mark.parametrize("name", ["mia", "alex"])
def test_a_lost_film_is_fetched_again_as_an_ask_of_whoever_pressed(client, home, pressed, name):
    home.film.unlink()

    answer = _again(client, name=name)

    assert answer.json()["ok"] is True
    assert home.film_stands() == (False, True)
    assert len(pressed) == 1
    asked = home.conn.execute("SELECT username FROM download_notifications").fetchall()
    assert [r[0] for r in asked] == [name]


def test_a_second_press_asks_for_nothing_more(client, home, pressed):
    home.film.unlink()
    _again(client)
    second = _again(client)
    assert (second.status_code, second.json()["message"]) == (200, "'Quarry' was asked for already")
    assert len(pressed) == 1


def test_of_two_presses_at_once_the_slower_asks_for_nothing(client, home, pressed, monkeypatch):
    home.episode(2).unlink()
    real, others = presence.is_away, []

    def meanwhile(conn, *args):
        if not others:
            others.append(None)
            others.append(lost.let_go(conn, TitleKey("tv", 601), {EpisodeRef(1, 2)}))
        return real(conn, *args)

    monkeypatch.setattr(presence, "is_away", meanwhile)
    slower = _again(client, SHOW, season=1, episodes=[2])

    assert others[1].gone == {EpisodeRef(1, 2)}
    assert slower.json()["message"] == "'Harbour Lights' was asked for already"
    assert pressed == []


def test_only_the_lost_episodes_pressed_are_fetched_again(client, home, pressed):
    home.conn.execute("UPDATE engine_series SET monitor_new = 'none'")
    # One was never here, and nobody wants it; the fourth's file is lost too, and not asked for.
    home.conn.commit()
    home.list_episodes(6)
    wanted.set_episodes_wanted(home.conn, home.show, [(1, 6)], False)
    for n in (2, 3, 4):
        home.episode(n).unlink()

    # The fifth is there: a page that is behind asks for it all the same.
    answer = _again(client, SHOW, season=1, episodes=[2, 3, 5])

    assert answer.json()["ok"] is True
    assert home.held() == [1, 4, 5]
    assert home.sought() == [2, 3]
    assert len(pressed) == 1


def test_a_season_followed_by_itself_still_takes_its_new_episodes(client, home, monkeypatch):
    """Also where the asking failed after the file was let go of."""
    home.conn.execute("UPDATE engine_series SET monitor_new = 'none'")
    home.conn.commit()
    home.episode(2).unlink()

    def down(*_a, **_k):
        raise current.EngineUnavailable("no")

    monkeypatch.setattr(LiveEngine, "set_episodes_wanted", down)
    assert _again(client, SHOW, season=1, episodes=[2]).status_code == 503
    home.list_episodes(6)
    home.list_episodes(7)

    assert home.sought() == [6, 7]


# --- What Plex plays already ---------------------------------------------

LISTED = "/api/watch/title/show-700"


@pytest.fixture
def plex(client, home, monkeypatch):
    """The show is in the library; ``episodes`` are those Plex plays of its first season, None
    while it does not answer."""
    insert_media_item(
        home.conn, id="701", media_type="tv_season", title="Season 1", season_number=1,
        show_title="Harbour Lights", show_rating_key="700", tmdb_id=601, tvdb_id=9601,
        plex_library_id=1, file_path=str(home.episode(1).parent),
    )  # fmt: skip
    catalog.clear_library_index()
    said = SimpleNamespace(episodes=[1, 2, 3, 4, 5])
    season = PlexSeason("701", 1, "Season 1")

    def show(_key):
        if said.episodes is None:
            raise PlexUnavailable("no answer")
        return PlexShow("700", "Harbour Lights", "", 2024, None, None, "1", None, [season])

    asked = SimpleNamespace(
        get_show=show,
        get_season_episodes=lambda _key: [
            PlexEpisode(str(710 + n), n, f"Part {n}", 60, None) for n in said.episodes
        ],
    )
    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: asked)
    return said


@pytest.mark.parametrize("url", [LISTED, SHOW], ids=["its library page", "a page left open"])
def test_an_episode_plex_plays_under_another_name_is_not_fetched(client, home, pressed, plex, url):
    home.episode(2).rename(home.episode(2).with_name("Part Two.mkv"))

    answer = _again(client, url, season=1, episodes=[2])

    assert answer.json()["message"] == "It can be played already, so nothing was fetched."
    assert answer.json()["back"] is True
    assert _nothing_changed(home, pressed)


def test_of_several_episodes_only_those_really_lost_are_fetched(client, home, plex):
    home.episode(2).rename(home.episode(2).with_name("Part Two.mkv"))
    home.episode(3).unlink()
    # The fourth's file is back, and Plex has not listed it yet.
    plex.episodes = [1, 2, 5]

    answer = _again(client, LISTED, season=1, episodes=[2, 3, 4])

    assert answer.json()["message"] == (
        "1 episode was asked for again. 2 are there already, so they were left alone."
    )
    assert home.held() == [1, 2, 4, 5]
    assert home.sought() == [3]


def test_a_file_of_two_episodes_is_kept_while_plex_plays_one_of_them(client, home, pressed, plex):
    rows = {r["episode_number"]: r["id"] for r in store.list_episodes(home.conn, home.show)}
    store.add_episode_file(home.conn, [rows[2], rows[3]], "Season 1/both.mkv", STAMP)
    plex.episodes = [1, 2, 4, 5]

    answer = _again(client, LISTED, season=1, episodes=[3])

    assert answer.json()["back"] is True
    assert _nothing_changed(home, pressed)


def test_episodes_that_are_all_there_are_said_to_be(client, home, pressed, plex):
    plex.episodes = [1, 2]
    answer = _again(client, LISTED, season=1, episodes=[2, 3])
    assert answer.json()["message"] == "They are there already, so nothing was fetched."
    assert _nothing_changed(home, pressed)


def test_a_library_that_does_not_answer_is_asked_again_later(client, home, pressed, plex):
    home.episode(3).unlink()
    plex.episodes = None

    answer = _again(client, LISTED, season=1, episodes=[3])

    assert answer.status_code == 409
    assert answer.json()["message"] == (
        "The library isn’t answering, so nothing was changed. Try again in a minute."
    )
    assert _nothing_changed(home, pressed)


# --- What leaves everything as it is -------------------------------------


def _nothing_changed(home, pressed) -> bool:
    return home.film_stands() == (True, False) and home.held() == [1, 2, 3, 4, 5] and not pressed


def test_a_file_that_is_back_is_not_fetched(client, home, pressed):
    film, season = _again(client), _again(client, SHOW, season=1, episodes=[1, 2])
    assert film.json()["message"] == "Its file is there again, so nothing was fetched."
    assert film.json()["back"] is season.json()["back"] is True
    assert _nothing_changed(home, pressed)


def test_a_film_plex_lists_under_another_name_is_not_fetched(client, home, pressed):
    renamed = home.film.with_name("Quarry (2024).mkv")
    home.film.rename(renamed)
    insert_media_item(
        home.conn, id="77", title="Quarry", media_type="movie", tmdb_id=501, plex_library_id=1,
        file_path=str(renamed),
    )  # fmt: skip
    catalog.clear_library_index()

    answer = _again(client)

    assert answer.json()["message"] == "It can be played already, so nothing was fetched."
    assert _nothing_changed(home, pressed)


@pytest.mark.parametrize("left", ["nothing", "an empty folder", "a marker"])
def test_a_disk_that_is_away_is_said_and_changes_nothing(client, home, pressed, left):
    insert_media_item(
        home.conn, id="b", title="Low Water", file_path=str(home.films / "Low Water" / "film.mkv")
    )
    presence.note_seen(home.conn, mark_root)
    home.films.rename(home.films.with_name("unplugged"))
    if left != "nothing":
        home.films.mkdir()
    if left == "a marker":
        (home.films / presence.MARKER).touch()

    answer = _again(client)

    assert answer.status_code == 409
    assert answer.json()["message"] == "The disk it’s on isn’t connected, so nothing was changed."
    assert _nothing_changed(home, pressed)


def test_a_disk_that_goes_away_while_it_is_read_changes_nothing(client, home, pressed, monkeypatch):
    real, unplugged = os.stat, home.films.with_name("unplugged")

    def unplugging(path, *args, **kwargs):
        if str(path) == str(home.film) and os.path.lexists(home.film):
            home.films.rename(unplugged)
            home.films.mkdir()
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", unplugging)
    assert _again(client).status_code == 409
    assert _nothing_changed(home, pressed)


@pytest.mark.parametrize("why", ["hangs", "fails", "refuses its folder", "links elsewhere"])
def test_a_disk_that_cannot_be_read_changes_nothing(
    client, home, pressed, monkeypatch, tmp_path, why
):
    answers = threading.Event()
    real, lost = os.stat, home.episode(2)

    def bad(path, *args, **kwargs):
        if str(path) == str(lost):
            if why == "hangs":
                answers.wait()
            raise OSError(5, "Input/output error")
        return real(path, *args, **kwargs)

    if why in ("hangs", "fails"):
        monkeypatch.setattr(os, "stat", bad)
        monkeypatch.setattr(on_disk, "SAVE_SECONDS", 0.05)
    elif why == "links elsewhere":
        lost.parent.rename(tmp_path / "another disk, unplugged")
        lost.parent.symlink_to(tmp_path / "another disk")
    else:
        lost.unlink()
        monkeypatch.setattr(os, "listdir", lambda _p: (_ for _ in ()).throw(PermissionError()))
    try:
        answer = _again(client, SHOW, season=1, episodes=[2])
    finally:
        answers.set()

    assert answer.status_code == 409
    assert "can’t be read just now" in answer.json()["message"]
    assert _nothing_changed(home, pressed)


@pytest.mark.parametrize("why", ["a download", "a deletion"])
def test_work_under_way_on_the_film_is_left_to_end(client, home, pressed, why):
    home.film.unlink()
    if why == "a download":
        state.begin_grab(
            home.conn, tracking_id="t", kind="movie", title_id=home.film_id,
            release_title="Quarry.2024.1080p", origin="press", now=STAMP, movie_id=home.film_id,
        )  # fmt: skip
    else:
        item = insert_media_item(
            home.conn, id="m", plex_library_id=9, file_path=str(home.film), tmdb_id=9
        )
        insert_scheduled_action(home.conn, media_item_id=item, delete_status="deleting")

    answer = _again(client)

    assert answer.status_code == 409
    assert "nothing was changed" in answer.json()["message"]
    assert _nothing_changed(home, pressed)


def test_another_episode_downloading_does_not_hold_up_a_lost_one_but_an_import_does(client, home):
    rows = {r["episode_number"]: r["id"] for r in store.list_episodes(home.conn, home.show)}
    for n in (1, 2):
        home.episode(n).unlink()
    grab = state.begin_grab(
        home.conn, tracking_id="t", kind="tv", title_id=home.show, release_title="S01E05",
        origin="press", now=STAMP, episode_ids=[rows[5]],
    )  # fmt: skip
    assert _again(client, SHOW, season=1, episodes=[1]).status_code == 200
    state.set_grab_state(home.conn, grab, "completed", STAMP)
    assert _again(client, SHOW, season=1, episodes=[2]).status_code == 409
    assert home.held() == [2, 3, 4, 5]
