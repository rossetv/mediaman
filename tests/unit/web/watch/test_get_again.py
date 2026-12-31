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
from mediaman.domain.auth.tv_viewer import Viewer, device_viewer
from mediaman.domain.downloads import titles
from mediaman.domain.engine import current, placing, state
from mediaman.domain.engine.api import EpisodeRef, TitleKey
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing.run import mark_root
from mediaman.domain.engine.library import on_disk, presence, store, wanted
from mediaman.domain.engine.live import lost as engine_lost
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.library import catalog
from mediaman.domain.library.metadata.plex_watch import (
    PlexEpisode,
    PlexItemNotFound,
    PlexSeason,
    PlexShow,
    PlexUnavailable,
)
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.media_actions import lost as asks
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions import withdraw
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.time import now_utc
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.repository import tv as tv_repo
from mediaman.web.routes import tv_app
from mediaman.web.routes.watch import catalog_api, pages, title_now
from tests.helpers.factories import (
    insert_admin_user,
    insert_audit_log,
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
            store.add_movie_file(
                conn, movie, "film.mkv", STAMP, quality_resolution=1080, size_bytes=9
            )
            self._write(self.films / name / "film.mkv", 9)
        self.film = self.films / "Quarry" / "film.mkv"
        self.film_id = 1
        self.show = store.add_series(
            conn, tmdb_id=601, tvdb_id=9601, title="Harbour Lights", now=STAMP, year=2024,
            root_folder_id=tv, path="Harbour Lights",
        )  # fmt: skip
        self.list_episodes(5)
        for row in store.list_episodes(conn, self.show):
            path = self.episode(row["episode_number"])
            size = 10 + row["episode_number"]
            store.add_episode_file(conn, row["id"], f"Season 1/{path.name}", STAMP, size_bytes=size)
            self._write(path, size)
        conn.commit()

    @staticmethod
    def _write(path, size: int) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"v" * size)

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
        connect=lambda: title_now.get_db(), runner=runner, grabber=None,  # type: ignore[arg-type]
        watcher=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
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


_NOT_NOW = "This title can’t be played right now, so nothing was changed. Try again in a minute."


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


@pytest.mark.parametrize(
    ("why", "badge"),
    [
        ("unplugged", "Can’t be played right now"),
        ("unplugged, its mount point left", "Can’t be played right now"),
        ("silent", "Can’t play yet"),
        ("failing", "Can’t play yet"),
        ("a disk inside the library unplugged", "File can’t be found"),
        ("a linked disk unplugged", "File can’t be found"),
    ],
)
def test_a_disk_that_is_unplugged_or_silent_offers_nothing_again(
    client, home, monkeypatch, tmp_path, why, badge
):
    presence.note_seen(home.conn, mark_root)
    answers = threading.Event()
    files = {str(home.film), str(home.episode(2))}
    real, look = os.stat, on_disk.look_at_all

    def bad(path, *args, **kwargs):
        if str(path) in files:
            if why == "silent":
                answers.wait()
            raise OSError(5, "Input/output error")
        return real(path, *args, **kwargs)

    if why in ("silent", "failing"):
        monkeypatch.setattr(os, "stat", bad)
        monkeypatch.setattr(on_disk, "look_at_all", lambda paths, read, **_: look(paths, read, 0.1))
    elif why.startswith("unplugged"):
        for library in (home.films, home.tv):
            library.rename(library.with_name(f"{library.name} unplugged"))
            if "left" in why:
                library.mkdir()
    elif why.startswith("a disk inside"):
        for table, library, name in (
            ("engine_movies", home.films, "Quarry"),
            ("engine_series", home.tv, "Harbour Lights"),
        ):
            (library / "second").mkdir()
            home.conn.execute(
                f"UPDATE {table} SET path = ? WHERE title = ?", (f"second/{name}", name)
            )
        home.conn.commit()
    else:
        for folder in (home.film.parent, home.episode(2).parent.parent):
            folder.rename(tmp_path / f"{folder.name} unplugged")
            folder.symlink_to(tmp_path / "gone")
    try:
        film = client("alex").get(f"{FILM}/now").json()["plex"]
        season = client("alex").get(f"{SHOW}/season/1").json()["missing"]
    finally:
        answers.set()

    assert film["badge"] == badge and "request" not in film
    assert {e["why"] for e in season} == {badge}
    assert not any(e.get("again") for e in season)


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


def _asked_by(home) -> set[tuple[str, str]]:
    """Who is to be mailed of what, and whose Downloads it is in."""
    mails = home.conn.execute("SELECT username, media_type FROM download_notifications")
    asks = home.conn.execute(
        "SELECT u.username, r.media_type FROM user_download_requests r"
        " JOIN admin_users u ON u.id = r.user_id"
    )
    found = {tuple(r) for r in mails}
    assert found == {tuple(r) for r in asks}
    return found


@pytest.mark.parametrize("url", [FILM, SHOW], ids=["film", "episode"])
def test_a_second_press_joins_the_first_and_searches_for_nothing_more(client, home, pressed, url):
    home.film.unlink()
    home.episode(2).unlink()
    body = {} if url == FILM else {"season": 1, "episodes": [2]}
    _again(client, url, "alex", **body)

    second = _again(client, url, "mia", **body).json()

    assert second["ok"] is second["joined"] is True
    assert "is already on its way" in second["message"]
    kind = "movie" if url == FILM else "tv"
    assert _asked_by(home) == {("alex", kind), ("mia", kind)}
    assert len(pressed) == 1


@pytest.mark.parametrize("url", [FILM, SHOW], ids=["film", "episode"])
def test_of_two_presses_at_once_both_are_noted_and_one_searches(
    client, home, pressed, monkeypatch, url
):
    home.film.unlink()
    home.episode(2).unlink()
    real, first = presence.is_away, []
    kind = "movie" if url == FILM else "tv"

    def meanwhile(conn, *args):
        if not first:
            first.append(None)
            engine = current.engine()
            title = engine.title_for(kind, tmdb_id=501 if url == FILM else 601)
            first.append(
                asks.get_again(
                    conn,
                    engine,
                    title,
                    name="It",
                    season=None if url == FILM else 1,
                    episodes=[2],
                    played=set,
                    user="alex",
                    secret_key="k" * 64,
                    client_ip=None,
                )
            )
        return real(conn, *args)

    monkeypatch.setattr(presence, "is_away", meanwhile)
    body = {} if url == FILM else {"season": 1, "episodes": [2]}
    slower = _again(client, url, "mia", **body).json()

    assert first[1].ok and slower["joined"] is True
    assert _asked_by(home) == {("alex", kind), ("mia", kind)}
    assert len(pressed) == 1


def _stop(home, conn) -> None:
    wanted.unmonitor(conn, "movie", home.film_id, None, STAMP)
    wanted.set_episodes_wanted(conn, home.show, [(1, 2)], False)


def _other_press(conn, url: str) -> None:
    """Another person's press lets the file go and asks."""
    kind, tmdb_id = ("movie", 501) if url == FILM else ("tv", 601)
    engine = current.engine()
    done = asks.get_again(
        conn, engine, engine.title_for(kind, tmdb_id=tmdb_id), name="It",
        season=None if url == FILM else 1, episodes=[2], played=set, user="alex",
        secret_key="k" * 64, client_ip=None,
    )  # fmt: skip
    assert done.ok


def _body(url: str) -> dict:
    return {} if url == FILM else {"season": 1, "episodes": [2]}


@pytest.mark.parametrize("name", ["mia", "alex"])
@pytest.mark.parametrize("url", [FILM, SHOW], ids=["film", "episode"])
def test_a_stop_after_another_press_let_the_file_go_holds(
    client, home, pressed, monkeypatch, url, name
):
    home.film.unlink()
    home.episode(2).unlink()
    real, others = on_disk.look_at_all, []

    def slow(paths, read, seconds=None):
        found = real(paths, read, seconds)
        if seconds == on_disk.SAVE_SECONDS and not others:
            others.append(url)
            _other_press(title_now.get_db(), url)
            _stop(home, title_now.get_db())
        return found

    monkeypatch.setattr(on_disk, "look_at_all", slow)

    answer = _again(client, url, name, **_body(url))

    assert others and answer.status_code == 409
    assert "isn’t looked for any more" in answer.json()["message"]
    assert answer.json()["retry"] is False
    assert home.film_stands()[1] is False
    assert home.sought() == []
    assert len(pressed) == 1  # the other's


@pytest.mark.parametrize("url", [FILM, SHOW], ids=["film", "episode"])
def test_a_page_left_open_never_has_a_stopped_title_wanted_again(client, home, pressed, url):
    home.film.unlink()
    home.episode(2).unlink()
    _again(client, url, "alex", **_body(url))
    _stop(home, home.conn)

    answer = _again(client, url, "mia", **_body(url))

    assert answer.status_code == 409
    assert "isn’t looked for any more" in answer.json()["message"]
    assert home.film_stands()[1] is False
    assert home.sought() == []
    assert len(pressed) == 1


def test_a_season_an_admin_deletes_while_the_disk_is_read_says_so(
    client, home, pressed, monkeypatch
):
    home.episode(2).unlink()
    real = on_disk.look_at_all

    def slow(paths, read, seconds=None):
        found = real(paths, read, seconds)
        if seconds == on_disk.SAVE_SECONDS:
            conn = title_now.get_db()
            wanted.mark_evicted(conn, "series", home.show, 1, STAMP)
            _delete_by_hand(home, season=1, conn=conn)
        return found

    monkeypatch.setattr(on_disk, "look_at_all", slow)

    answer = _again(client, SHOW, season=1, episodes=[2])

    assert answer.status_code == 403
    assert "deleted by an admin" in answer.json()["message"]
    assert home.sought() == []
    assert pressed == []


# --- What refuses a press ------------------------------------------------


def _delete_by_hand(home, *, season: int | None = None, conn=None) -> None:
    """An admin deleted it before, and it came back without anybody asking."""
    conn = conn or home.conn
    with conn:
        audit = insert_audit_log(conn, action="deleted", actor="alex")
        record_deleted_media(
            conn, audit_id=audit, title="Quarry" if season is None else "Harbour Lights",
            media_type="movie" if season is None else "tv_season", season_number=season,
            tmdb_id=501 if season is None else 601, tvdb_id=None if season is None else 9601,
        )  # fmt: skip


def _refuse(home, why: str) -> None:
    if why == "deleted by an admin":
        _delete_by_hand(home)
        _delete_by_hand(home, season=1)
    elif why == "copies stopped":
        wanted.unmonitor(home.conn, "movie", home.film_id, None, STAMP)
        wanted.set_episodes_wanted(home.conn, home.show, [(1, 2)], False)
    elif why == "being deleted":
        # Plex has the files at another path than mediaman does.
        for key, media, tmdb in (("m", "movie", 501), ("s", "tv_season", 601)):
            insert_media_item(
                home.conn, id=key, media_type=media, plex_library_id=9, file_path=f"/plex/{key}",
                show_title="Harbour Lights" if media != "movie" else None,
                season_number=1 if media != "movie" else None,
            )  # fmt: skip
            home.conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (tmdb, key))
            insert_scheduled_action(
                home.conn, media_item_id=key, delete_status="deleting", token=key
            )


@pytest.mark.parametrize(
    ("why", "status"),
    [("deleted by an admin", 403), ("copies stopped", 403), ("being deleted", 409)],
)
@pytest.mark.parametrize("url", [FILM, SHOW], ids=["film", "episode"])
def test_a_refused_press_leaves_no_trace_however_often_it_is_made(
    client, home, pressed, url, why, status
):
    home.film.unlink()
    home.episode(2).unlink()
    _refuse(home, why)
    before = list(home.conn.iterdump())
    body = {} if url == FILM else {"season": 1, "episodes": [2]}

    answers = [_again(client, url, "mia", **body) for _ in range(2)]

    assert [a.status_code for a in answers] == [status] * 2, answers[0].text
    assert _rows(before) == _rows(home.conn.iterdump())
    assert pressed == []


def _rows(dump) -> list[str]:
    """The engine's rows and who asked for what, of a dump of the database."""
    return [
        line
        for line in dump
        if 'INTO "engine_' in line or 'INTO "download_' in line or 'INTO "user_download' in line
    ]


@pytest.mark.parametrize("why", ["deleted by an admin", "copies stopped"])
def test_what_a_viewer_may_not_get_again_is_offered_to_admins_alone(client, home, why):
    home.film.unlink()
    home.episode(2).unlink()
    _refuse(home, why)

    offered = {}
    for name in ("mia", "alex"):
        plex = client(name).get(f"{FILM}/now").json()["plex"]
        missing = client(name).get(f"{SHOW}/season/1").json()["missing"]
        offered[name] = ("request" in plex, any(e.get("again") for e in missing))

    assert offered == {"mia": (False, False), "alex": (True, True)}
    assert _again(client, name="alex").status_code == 200
    assert _again(client, SHOW, "alex", season=1, episodes=[2]).status_code == 200
    assert home.film_stands() == (False, True)
    assert home.sought() == [2]


@pytest.mark.parametrize("url", [FILM, SHOW], ids=["film", "episode"])
def test_a_stop_an_admin_makes_while_the_disk_is_read_holds(
    client, home, pressed, monkeypatch, url
):
    home.film.unlink()
    home.episode(2).unlink()
    real = on_disk.look_at_all

    def slow(paths, read, seconds=None):
        found = real(paths, read, seconds)
        # The press's own look, and not the page's before it.
        if seconds == on_disk.SAVE_SECONDS:
            wanted.unmonitor(title_now.get_db(), "movie", home.film_id, None, STAMP)
            wanted.set_episodes_wanted(title_now.get_db(), home.show, [(1, 2)], False)
        return found

    monkeypatch.setattr(on_disk, "look_at_all", slow)
    body = {} if url == FILM else {"season": 1, "episodes": [2]}

    answer = _again(client, url, "mia", **body)

    assert answer.status_code == 403
    assert "only an admin" in answer.json()["message"]
    assert home.film_stands() == (True, False)
    assert home.held() == [1, 2, 3, 4, 5]
    assert pressed == []


@pytest.mark.parametrize(("season", "episodes"), [(77, [1]), (1, [99])])
def test_a_made_up_season_or_episode_is_refused_and_nobody_is_noted_as_asking(
    client, home, pressed, season, episodes
):
    answer = _again(client, SHOW, season=season, episodes=episodes)

    assert answer.status_code == 404
    assert "no such" in answer.json()["message"]
    assert _asked_by(home) == set()
    assert _nothing_changed(home, pressed)


def test_an_episode_of_an_evicted_season_says_to_get_the_season(client, home, pressed):
    home.episode(2).unlink()
    wanted.mark_evicted(home.conn, "series", home.show, 1, STAMP, files=())

    answer = _again(client, SHOW, "alex", season=1, episodes=[2])

    assert answer.status_code == 409
    assert "whole season" in answer.json()["message"]
    assert home.held() == [1, 2, 3, 4, 5]


# --- What may be there under another name --------------------------------


@pytest.mark.parametrize(
    ("name", "said"), [("mia", "The library has to see it first"), ("alex", "Plex has to see it")]
)
@pytest.mark.parametrize("url", [FILM, SHOW], ids=["film", "episode"])
def test_a_renamed_file_plex_has_not_seen_yet_is_not_fetched(
    client, home, pressed, url, name, said
):
    home.film.rename(home.film.with_name("Quarry (2024).mkv"))
    home.episode(2).rename(home.episode(2).parent.with_name("Part Two.mkv"))
    body = {} if url == FILM else {"season": 1, "episodes": [2]}

    answer = _again(client, url, name, **body)

    assert answer.status_code == 409
    assert "file that may be it" in answer.json()["message"]
    assert said in answer.json()["message"]
    assert _nothing_changed(home, pressed)


@pytest.mark.parametrize("url", [FILM, SHOW], ids=["film", "episode"])
def test_a_file_converted_to_another_container_is_not_fetched_again(client, home, pressed, url):
    for path in (home.film, home.episode(2)):
        home._write(path.with_suffix(".mp4"), 3)
        path.unlink()
    body = {} if url == FILM else {"season": 1, "episodes": [2]}

    answer = _again(client, url, **body)

    assert answer.status_code == 409
    assert "file that may be it" in answer.json()["message"]
    assert _nothing_changed(home, pressed)


def test_a_file_of_unknown_size_may_be_any_video_nobody_recorded(client, home, pressed):
    home.conn.execute("UPDATE engine_movie_files SET size_bytes = 0")
    home.conn.commit()
    home.film.rename(home.film.with_name("Quarry (2024).mkv"))
    assert _again(client).status_code == 409
    assert _nothing_changed(home, pressed)


def test_another_video_in_its_folder_does_not_keep_a_lost_film(client, home):
    home._write(home.film.with_name("film-trailer.mkv"), 3)
    home.film.unlink()
    assert _again(client).status_code == 200
    assert home.film_stands() == (False, True)


def test_of_several_a_renamed_one_is_left_and_the_lost_one_fetched(client, home):
    home.episode(2).rename(home.episode(2).with_name("Part Two.mkv"))
    home.episode(3).unlink()

    answer = _again(client, SHOW, season=1, episodes=[2, 3, 4])

    assert answer.json()["message"] == (
        "1 episode was asked for again. 1 is there already, so it was left alone."
        " 1 may be there under another name: the library has to see it first."
    )
    assert home.held() == [1, 2, 4, 5]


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
    said = SimpleNamespace(episodes=[1, 2, 3, 4, 5], dropped=False, meanwhile=lambda: None)
    season = PlexSeason("701", 1, "Season 1")

    def show(_key, **_how):
        if said.episodes is None:
            raise PlexUnavailable("no answer")
        said.meanwhile()
        if said.dropped:
            raise PlexItemNotFound("700")
        return PlexShow("700", "Harbour Lights", "", 2024, None, None, "1", None, [season])

    asked = SimpleNamespace(
        get_show=show,
        get_season_episodes=lambda _key: [
            PlexEpisode(str(710 + n), n, f"Part {n}", 60, None) for n in said.episodes
        ],
    )
    monkeypatch.setattr(pages, "PlexWatch", lambda *_a, **_k: asked)
    return said


def test_a_show_plex_has_dropped_is_said_to_be_gone_from_the_library(client, home, pressed, plex):
    home.episode(3).unlink()
    plex.dropped = True

    answer = _again(client, LISTED, season=1, episodes=[3])

    assert answer.status_code == 409
    assert answer.json()["message"].startswith("The library doesn’t list this show any more")
    assert _nothing_changed(home, pressed)


@pytest.mark.parametrize("url", [LISTED, SHOW], ids=["its library page", "a page left open"])
def test_an_episode_plex_plays_under_another_name_is_not_fetched(client, home, pressed, plex, url):
    home.episode(2).rename(home.episode(2).with_name("Part Two.mkv"))

    answer = _again(client, url, season=1, episodes=[2])

    assert answer.json()["message"] == "It can be played already, so nothing was fetched."
    assert answer.json()["back"] is True
    assert _nothing_changed(home, pressed)


def test_a_stop_an_admin_makes_while_plex_is_asked_holds(client, home, pressed, plex):
    home.episode(2).unlink()
    plex.episodes = [1, 3, 4, 5]

    def meanwhile():
        wanted.set_episodes_wanted(title_now.get_db(), home.show, [(1, 2)], False)

    plex.meanwhile = meanwhile

    answer = _again(client, LISTED, season=1, episodes=[2])

    assert answer.status_code == 403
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


@pytest.mark.parametrize(
    ("name", "said"),
    [
        ("mia", "This title can’t be played right now, so nothing was changed. Try again later."),
        ("alex", "The disk it’s on isn’t connected, so nothing was changed."),
    ],
)
@pytest.mark.parametrize("left", ["nothing", "an empty folder", "a marker"])
def test_a_disk_that_is_away_is_said_and_changes_nothing(client, home, pressed, left, name, said):
    insert_media_item(
        home.conn, id="b", title="Low Water", file_path=str(home.films / "Low Water" / "film.mkv")
    )
    presence.note_seen(home.conn, mark_root)
    home.films.rename(home.films.with_name("unplugged"))
    if left != "nothing":
        home.films.mkdir()
    if left == "a marker":
        (home.films / presence.MARKER).touch()

    answer = _again(client, name=name)

    assert answer.status_code == 409
    assert answer.json()["message"] == said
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


@pytest.mark.parametrize("why", ["its disk", "its disk and folder", "a link", "a link to nothing"])
def test_an_empty_mount_point_inside_the_library_is_no_deletion(
    client, home, pressed, tmp_path, why
):
    inner = home.films / "second"
    if why.startswith("its disk"):
        home.conn.execute("UPDATE engine_movies SET path = 'second/Quarry' WHERE tmdb_id = 501")
        home.conn.commit()
        if why == "its disk":
            inner.mkdir()
    else:
        # What the link led to is there, and empty: its disk's mount point.
        point = (tmp_path if why == "a link" else home.films) / "point"
        point.mkdir()
        home.film.parent.rename(tmp_path / "unplugged")
        if why == "a link":
            home.film.parent.symlink_to(point)
        else:
            home.film.parent.symlink_to(tmp_path / "gone")

    answer = _again(client)

    assert answer.status_code == 409
    assert answer.json()["message"] == _NOT_NOW
    assert _nothing_changed(home, pressed)


@pytest.mark.parametrize("left", ["nothing", "a hidden file"])
def test_a_bare_mount_point_younger_than_its_titles_is_no_deletion(client, home, pressed, left):
    """Titles taken over keep dates years old, and a file manager may write in it meanwhile."""
    young = now_utc().timestamp()
    for table, library, name in (
        ("engine_movies", home.films, "Quarry"),
        ("engine_series", home.tv, "Harbour Lights"),
    ):
        point = library / "second"
        point.mkdir()
        if left == "a hidden file":
            (point / ".DS_Store").write_bytes(b"x")
        os.utime(point, (young, young))
        home.conn.execute(f"UPDATE {table} SET path = ? WHERE title = ?", (f"second/{name}", name))
    home.conn.commit()

    film = client("alex").get(f"{FILM}/now").json()["plex"]
    missing = client("alex").get(f"{SHOW}/season/1").json()["missing"]
    answers = [
        _again(client, FILM, "alex"),
        _again(client, SHOW, "alex", season=1, episodes=[2]),
    ]

    assert "request" not in film and not any(e.get("again") for e in missing)
    for answer in answers:
        assert answer.status_code == 409
        assert "can’t be read just now" in answer.json()["message"]
    assert _nothing_changed(home, pressed)


def test_a_film_deleted_from_a_folder_beside_others_is_lost(client, home):
    """A folder between the library and the title that holds something is no mount point."""
    (home.films / "second" / "Another").mkdir(parents=True)
    home.film.parent.rename(home.films / "second" / "Quarry")
    home.conn.execute("UPDATE engine_movies SET path = 'second/Quarry' WHERE tmdb_id = 501")
    home.conn.commit()
    (home.films / "second" / "Quarry" / "film.mkv").unlink()

    assert _again(client).status_code == 200
    assert home.film_stands() == (False, True)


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
    assert answer.json()["message"] == _NOT_NOW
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


# --- A disk that is away -------------------------------------------------


CANT = "This can’t be played right now. It may come back by itself."


class Disks:
    """Home's folders as the disk Media, shared with a second disk, Garage."""

    def __init__(self, home: Home, tmp_path) -> None:
        self.home, self.conn = home, home.conn
        self.garage = tmp_path / "garage"
        self.roots: dict[tuple[str, str], int] = {}
        self.media = self._disk("Media", {"movie": home.films, "tv": home.tv})
        self._disk("Garage", {kind: self.garage / kind for kind in ("movie", "tv")})
        self.conn.execute("UPDATE engine_movies SET plex_library_id = '1'")
        self.conn.execute("UPDATE engine_series SET plex_library_id = '2'")
        self.conn.commit()
        presence.note_seen(self.conn, mark_root)

    def _disk(self, name: str, folders) -> int:
        disk = self.conn.execute(
            "INSERT INTO engine_disks (name, path, shared, added_at) VALUES (?, ?, 1, ?)",
            (name, f"/disks/{name.lower()}", STAMP),
        ).lastrowid
        for kind, folder in folders.items():
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "kept").touch()
            row = self.conn.execute(
                "SELECT id FROM engine_root_folders WHERE path = ?", (str(folder),)
            ).fetchone()
            root = row["id"] if row else store.add_root_folder(self.conn, kind, str(folder), STAMP)
            self.conn.execute(
                "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = ? WHERE id = ?",
                (disk, "1" if kind == "movie" else "2", root),
            )
            self.roots[name, kind] = root
        return disk

    def on_garage(self, *numbers: int) -> list:
        """Move the files of these episodes over to Garage; where they are now."""
        moved = []
        for n in numbers:
            path = self.garage / "tv" / "Harbour Lights" / "Season 1" / f"S01E{n:02}.mkv"
            path.parent.mkdir(parents=True, exist_ok=True)
            self.home.episode(n).rename(path)
            self.conn.execute(
                "UPDATE engine_episode_files SET root_folder_id = ? WHERE relative_path = ?",
                (self.roots["Garage", "tv"], f"Season 1/{path.name}"),
            )
            moved.append(path)
        self.conn.commit()
        return moved

    def unplug(self) -> None:
        for folder in (self.home.films, self.home.tv):
            folder.rename(folder.with_name(f"{folder.name} unplugged"))

    def plug(self) -> None:
        for folder in (self.home.films, self.home.tv):
            folder.with_name(f"{folder.name} unplugged").rename(folder)


@pytest.fixture
def disks(home, tmp_path, monkeypatch):
    monkeypatch.setattr(presence, "_silent", {})
    return Disks(home, tmp_path)


def _listed_film(home) -> None:
    insert_media_item(
        home.conn, id="a", title="Quarry", file_path=str(home.film), plex_library_id=1
    )
    home.conn.execute("UPDATE media_items SET tmdb_id = 501 WHERE id = 'a'")
    home.conn.commit()


@pytest.mark.parametrize("who", ["mia", "alex"])
def test_a_film_on_a_disk_that_is_away_is_got_again_once(client, home, disks, pressed, who):
    _listed_film(home)
    disks.unplug()

    answer = client(who).get(f"{FILM}/now")
    now = answer.json()

    assert now["library_ref"] == "movie-a"
    assert now["plex"] == {
        "note": f"{CANT[:-1]}, or you can get it again.",
        "badge": "Can’t be played right now",
        "request": {"url": f"{FILM}/again", "body": {}},
    }
    assert "Media" not in answer.text and "Garage" not in answer.text

    first = _again(client, name=who).json()
    assert first["ok"] is True and "joined" not in first
    assert home.film_stands() == (False, True)
    assert _asked_by(home) == {(who, "movie")} and len(pressed) == 1
    grab = home.conn.execute(
        "INSERT INTO engine_grabs (kind, title_id, release_title, state, created_at, updated_at,"
        " state_since, origin, tracking_id, root_folder_id) VALUES ('movie', 1, 'Quarry',"
        " 'downloading', ?, ?, ?, 'request', 't1', ?)",
        (STAMP, STAMP, STAMP, disks.roots["Garage", "movie"]),
    ).lastrowid
    home.conn.execute(
        "INSERT INTO engine_grab_items (grab_id, movie_id, active) VALUES (?, 1, 1)", (grab,)
    )
    home.conn.commit()
    titles.forget_built()

    assert _again(client, name="alex").json()["joined"] is True
    assert len(pressed) == 1
    during = client("mia").get(f"{FILM}/now").json()["plex"]
    assert during == {"note": CANT, "badge": "Can’t be played right now"}


def _better_copy_under_way(home, disks, disk: str) -> None:
    grab = home.conn.execute(
        "INSERT INTO engine_grabs (kind, title_id, release_title, state, created_at, updated_at,"
        " state_since, origin, tracking_id, root_folder_id) VALUES ('movie', 1, 'Quarry',"
        " 'downloading', ?, ?, ?, 'upgrade', 't1', ?)",
        (STAMP, STAMP, STAMP, disks.roots[disk, "movie"]),
    ).lastrowid
    home.conn.execute(
        "INSERT INTO engine_grab_items (grab_id, movie_id, active) VALUES (?, 1, 1)", (grab,)
    )
    home.conn.commit()
    titles.forget_built()


@pytest.mark.parametrize(("disk", "stands"), [("Media", "cancelled"), ("Garage", "downloading")])
def test_a_download_bound_for_the_missing_disk_is_no_answer_to_the_press(
    client, home, disks, pressed, disk, stands
):
    _listed_film(home)
    _better_copy_under_way(home, disks, disk)
    disks.unplug()

    assert "request" in client().get(f"{FILM}/now").json()["plex"]
    assert _again(client).status_code == 200
    assert home.conn.execute("SELECT state FROM engine_grabs").fetchone()[0] == stands
    assert len(pressed) == (disk == "Media")
    [root] = placing.shared_roots(home.conn, pressed[0] if pressed else Unit("movie", 1))
    assert root.id == disks.roots["Garage", "movie"]


@pytest.mark.parametrize("away", [True, False])
def test_the_card_of_a_film_plex_lists_says_when_it_cannot_be_played(client, home, disks, away):
    _listed_film(home)
    if away:
        disks.unplug()

    said = catalog.download_view().says("movie", 501, listed=True)

    assert (said and said["text"]) == ("Can’t be played right now" if away else None)


def test_a_disk_back_while_its_film_is_downloaded_again_says_nothing(client, home, disks):
    _listed_film(home)
    disks.unplug()
    assert _again(client).status_code == 200

    disks.plug()

    assert client().get(f"{FILM}/now").json()["plex"] is None


@pytest.mark.parametrize("why", ["no other disk", "the other is away too", "may not ask"])
def test_where_no_new_copy_can_be_had_nothing_is_offered(client, home, disks, pressed, why):
    _listed_film(home)
    disks.unplug()
    if why == "no other disk":
        home.conn.execute("UPDATE engine_disks SET state = 'adding' WHERE name = 'Garage'")
    elif why == "the other is away too":
        disks.garage.rename(disks.garage.with_name("garage unplugged"))
    else:
        home.conn.execute("UPDATE admin_users SET may_ask = 0 WHERE username = 'mia'")
    home.conn.commit()

    plex = client().get(f"{FILM}/now").json()["plex"]

    assert plex == {"note": CANT, "badge": "Can’t be played right now"}
    assert _again(client).status_code in (403, 409)
    assert home.film_stands() == (True, False) and pressed == []


def test_a_film_plex_still_reads_plays_as_ever(client, home, disks, pressed):
    _listed_film(home)
    disks.unplug()
    home.conn.execute("UPDATE engine_disks SET plex_sees = 1 WHERE id = ?", (disks.media,))
    home.conn.commit()

    assert client().get(f"{FILM}/now").json()["plex"] is None
    assert _again(client).json()["message"] == "It can be played already, so nothing was fetched."
    assert home.film_stands() == (True, False) and pressed == []


def test_of_a_season_partly_away_only_the_missing_episodes_are_got(client, home, disks):
    disks.on_garage(1, 2)
    disks.unplug()

    [season] = client().get(f"{SHOW}/now").json()["seasons"]

    assert season["away"] == [3, 4, 5]
    assert season["again"] == {
        "url": f"{SHOW}/again",
        "body": {"season": 1, "episodes": [3, 4, 5]},
    }
    assert client().post(season["again"]["url"], json=season["again"]["body"]).status_code == 200
    assert home.held() == [1, 2] and home.sought() == [3, 4, 5]
    [after] = client().get(f"{SHOW}/now").json()["seasons"]
    assert after["away"] == [3, 4, 5]


@pytest.mark.parametrize("away", [False, True])
def test_a_file_deleted_from_a_second_disk_is_found_gone(client, home, disks, away):
    gone, _ = disks.on_garage(4, 5)
    gone.unlink()
    home.episode(2).unlink()
    if away:
        disks.garage.rename(disks.garage.with_name("garage unplugged"))

    missing = client().get(f"{SHOW}/season/1").json()["missing"]

    assert [e["number"] for e in missing if e.get("again")] == ([2] if away else [2, 4])
    seen = engine_lost.gone(home.conn, TitleKey("tv", 601), [EpisodeRef(1, 2), EpisodeRef(1, 4)])
    assert sorted(ref.number for ref in seen) == ([2] if away else [2, 4])
    assert _again(client, SHOW, season=1, episodes=[2]).status_code == 200
    assert home.held() == [1, 3, 4, 5]


@pytest.mark.parametrize("waits", ["completed", "held"])
def test_a_finished_download_that_waits_for_the_missing_disk_does_not_swallow_the_press(
    client, home, disks, pressed, waits
):
    _listed_film(home)
    _better_copy_under_way(home, disks, "Media")
    home.conn.execute("UPDATE engine_grabs SET state = ?", (waits,))
    home.conn.commit()
    disks.unplug()

    assert _again(client).status_code == 200

    assert home.conn.execute("SELECT state FROM engine_grabs").fetchone()[0] == "cancelled"
    assert len(pressed) == 1


# --- From the TV ----------------------------------------------------------


@pytest.fixture
def tv(app_factory, conn, client):
    """The TV app's routes, on a TV where mia, a viewer, is chosen."""
    held = tv_repo.Tv(1, "browser", "Lounge", "mia", None, "t" * 43, STAMP, None)
    web = app_factory(tv_app.router, conn=conn)
    web.dependency_overrides[device_viewer] = lambda: Viewer(held, "mia", 0)

    def press(ref: str, **body):
        return TestClient(web).post(f"/api/tv/device/app/title/{ref}/again", json=body)

    return press


def test_a_viewer_gets_again_from_the_tv_what_is_on_a_disk_that_is_away(tv, home, disks, pressed):
    _listed_film(home)
    disks.unplug()

    assert tv("tmdb-movie-501").status_code == 200

    assert home.film_stands() == (False, True)
    assert _asked_by(home) == {("mia", "movie")} and len(pressed) == 1


@pytest.mark.parametrize(
    ("ref", "body"),
    [("tmdb-movie-501", {}), ("tmdb-tv-601", {"season": 1, "episodes": [2]})],
    ids=["a film", "a season"],
)
def test_the_tv_gets_nothing_again_of_a_title_whose_disk_is_there(tv, home, pressed, ref, body):
    home.film.unlink()
    home.episode(2).unlink()

    answer = tv(ref, **body)

    assert (answer.status_code, answer.json()["error"]) == (409, "refused")
    assert home.film_stands()[0] and 2 in home.held() and pressed == []


def _take_back(home, name: str, user: str) -> None:
    built = titles.built(home.conn, "k" * 64)
    [key] = [r.item["key"] for r in built.rows if r.item["title"] == name]
    withdraw.withdraw(home.conn, "k" * 64, user, key)


@pytest.mark.parametrize("how", ["away", "lost"])
@pytest.mark.parametrize("followed", [True, False], ids=["followed", "not followed"])
def test_taking_back_a_get_again_leaves_the_season_followed_as_it_was(
    client, home, disks, how, followed
):
    if not followed:
        home.conn.execute("UPDATE engine_seasons SET monitored = 0")
        home.conn.commit()
    if how == "away":
        disks.unplug()
    else:
        home.episode(2).unlink()
    assert _again(client, SHOW, "mia", season=1, episodes=[2]).status_code == 200

    _take_back(home, "Harbour Lights", "mia")

    [state] = current.engine().states([TitleKey("tv", 601)]).values()
    assert [s.wanted for s in state.seasons if s.number == 1] == [followed]


@pytest.mark.parametrize("followed", [True, False], ids=["followed", "not followed"])
def test_taking_back_a_get_again_leaves_the_film_wanted_as_it_was(client, home, disks, followed):
    _listed_film(home)
    if not followed:
        home.conn.execute("UPDATE engine_movies SET monitored = 0")
        home.conn.commit()
    disks.unplug()
    answer = _again(client).json()
    assert answer["ok"] is True and "joined" not in answer
    assert home.film_stands() == (False, True)

    _take_back(home, "Quarry", "mia")

    assert home.film_stands() == (False, followed)
