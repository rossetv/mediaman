"""The libraries on the setup page: what Plex offers, and keeping the ones that are on."""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import config_store, quality_files
from mediaman.domain.engine.library import store
from mediaman.domain.setup import adopt_run
from mediaman.platform.storage import disk_reads
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import setup as setup_routes
from mediaman.web.routes import setup_import, setup_libraries
from tests.helpers.factories import insert_settings

FIXTURES = json.loads(
    (Path(__file__).parent / "js" / "setup_fixtures.json").read_text(encoding="utf-8")
)
NOW = "2026-01-01T00:00:00+00:00"


class _Plex:
    """Plex with a film library, a show library and music, whose folders are *folders*."""

    def __init__(self, folders):
        self.server = type("Server", (), {"friendlyName": "Attic Box"})()
        self.folders = folders

    def get_libraries(self, *, counts=False):
        listed = [
            {"id": "1", "type": "movie", "title": "Films", "folders": [self.folders["films"]]},
            {"id": "2", "type": "show", "title": "Telly", "folders": ["/data/telly"]},
            {"id": "3", "type": "artist", "title": "Music", "folders": ["/data/music"]},
        ]
        if counts:
            for section in listed:
                section["count"] = 12
        return listed


@pytest.fixture
def folders(tmp_path):
    made = {name: tmp_path / name for name in ("films", "telly")}
    for folder in made.values():
        folder.mkdir()
    return {name: str(folder) for name, folder in made.items()}


@pytest.fixture
def scans(monkeypatch, folders):
    """Stand in for Plex; the list holds the sessions a reading of it was started for."""
    started: list[str] = []
    monkeypatch.setattr(setup_libraries, "build_plex_from_db", lambda *_: _Plex(folders))

    def start_scan(_app, admin, _session):
        started.append(admin)
        return "job-1", None

    monkeypatch.setattr(setup_import, "start_scan", start_scan)
    return started


@pytest.fixture
def client(app_factory, conn):
    create_user(conn, "amy", "x", enforce_policy=False)
    token = create_session(conn, "amy")
    grant_recent_reauth(conn, token, "amy")
    client = TestClient(app_factory(setup_routes.router, conn=conn))
    client.cookies.set(HOST_SESSION_COOKIE, token)
    return client


def _save(client, *libraries):
    chosen = [{"id": i, "kind": kind, "folder": folder} for i, kind, folder in libraries]
    return client.post("/api/setup/libraries", json={"libraries": chosen})


def _stored(conn):
    """What is saved: the ticked libraries, and each library's folder."""
    ticked = conn.execute("SELECT value FROM settings WHERE key = 'plex_libraries'").fetchone()
    paths = {r["id"]: r["path"] for r in store.list_root_folders(conn)}
    return (
        None if ticked is None else json.loads(ticked[0]),
        {
            s["plex_library_id"]: paths.get(s["root_folder_id"])
            for s in config_store.list_library_settings(conn)
        },
    )


def test_films_and_shows_are_offered_with_plexs_folder_and_whether_it_is_here(
    client, scans, folders
):
    got = client.get("/api/setup/libraries?counts=1").json()

    assert got["server"] == "Attic Box"
    rows = [
        (x["id"], x["kind"], x["folder"], x["seen"], x["on"], x["takes"]) for x in got["libraries"]
    ]
    assert rows == [
        ("1", "movie", folders["films"], True, True, True),
        ("2", "tv", "/data/telly", False, True, True),
    ]
    made_up = FIXTURES["libraries"]["found"]
    assert set(got) == set(made_up)
    assert set(got["libraries"][0]) == set(made_up["libraries"][0])


def test_saving_ticks_the_libraries_files_them_and_has_plex_read(client, conn, scans, folders):
    answer = _save(client, ("1", "movie", folders["films"]), ("2", "tv", folders["telly"]))

    assert answer.status_code == 200, answer.text
    assert answer.json()["scan"] == "job-1"
    assert _stored(conn) == (["1", "2"], {"1": folders["films"], "2": folders["telly"]})


def test_a_library_turned_off_takes_nothing_new_and_comes_back_when_turned_on(
    client, conn, scans, folders
):
    films, telly = ("1", "movie", folders["films"]), ("2", "tv", folders["telly"])
    _save(client, films, telly)

    off = _save(client, films).json()

    assert _stored(conn) == (["1"], {"1": folders["films"], "2": None})
    assert [(x["on"], x["takes"]) for x in off["libraries"]] == [(True, True), (False, False)]
    assert _save(client, films, telly).status_code == 200
    assert _stored(conn)[1]["2"] == folders["telly"]


def test_a_folder_typed_too_wide_can_be_corrected(client, conn, scans, folders, tmp_path):
    assert _save(client, ("1", "movie", str(tmp_path))).status_code == 200

    assert _save(client, ("1", "movie", folders["films"])).status_code == 200
    assert [r["path"] for r in store.list_root_folders(conn)] == [folders["films"]]


@pytest.mark.parametrize(
    ("second", "why"),
    [
        (("2", "tv", ""), "no_folder"),
        (("2", "tv", "/nowhere/at/all"), "not_a_folder"),
        (("2", "tv", "{films}"), "other_kind"),
        (("2", "tv", "{films}/inner"), "overlap"),
        (("2", "movie", "{telly}"), "other_kind"),
        (("9", "tv", "{telly}"), "bad_choice"),
    ],
)
def test_one_library_refused_saves_none_of_them(client, conn, scans, folders, second, why):
    Path(folders["films"], "inner").mkdir()
    library, kind, folder = second

    answer = _save(
        client, ("1", "movie", folders["films"]), (library, kind, folder.format(**folders))
    )

    assert (answer.status_code, answer.json()["error"], answer.json()["at"]) == (400, why, library)
    assert _stored(conn) == (None, {})
    assert scans == []


def test_turning_every_library_off_is_refused(client, conn, scans):
    assert _save(client).json()["error"] == "none"


def test_a_finished_setup_saves_without_starting_a_reading(client, conn, scans, folders):
    insert_settings(conn, setup_finished="true")

    assert _save(client, ("1", "movie", folders["films"])).json()["scan"] is None
    assert scans == []


def test_libraries_stay_as_they_are_while_titles_are_brought_in(
    client, conn, scans, folders, monkeypatch
):
    monkeypatch.setattr(setup_import, "bringing_in", lambda: True)

    answer = _save(client, ("1", "movie", folders["films"]))

    assert (answer.status_code, answer.json()["error"]) == (409, "busy")
    assert _stored(conn) == (None, {})


def test_an_import_that_starts_while_plex_is_asked_keeps_the_libraries_as_they_are(
    client, conn, scans, folders, monkeypatch
):
    job = setup_import._Job(username="bea", kind="plex")

    class Meanwhile(_Plex):
        def get_libraries(self, *, counts=False):
            setup_import._jobs["another"] = job
            return super().get_libraries(counts=counts)

    monkeypatch.setattr(setup_import, "_jobs", {})
    monkeypatch.setattr(setup_libraries, "build_plex_from_db", lambda *_: Meanwhile(folders))

    answer = _save(client, ("1", "movie", folders["films"]))

    assert (answer.status_code, answer.json()["error"]) == (409, "busy")
    assert _stored(conn) == (None, {})


def test_no_import_starts_while_the_libraries_are_written_and_one_may_after(
    client, conn, scans, folders, monkeypatch
):
    during = []
    save = adopt_run.save_libraries

    def saving(*args, **kwargs):
        during.append(setup_import.bringing_in())
        return save(*args, **kwargs)

    monkeypatch.setattr(adopt_run, "save_libraries", saving)

    assert _save(client, ("1", "movie", folders["films"])).status_code == 200
    assert during == [True] and not setup_import.bringing_in()


def test_saving_asks_for_the_password_again(client, conn, scans, folders):
    conn.execute("DELETE FROM reauth_tickets")
    conn.commit()

    answer = _save(client, ("1", "movie", folders["films"]))

    assert (answer.status_code, answer.json()["error"]) == (403, "reauth_required")
    assert _stored(conn) == (None, {})


def test_a_plex_that_cannot_be_read_is_said_without_its_token(client, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    def off(*_):
        raise ConnectionError("http://plex.example/?X-Plex-Token=token-9f3a")

    monkeypatch.setattr(setup_libraries, "build_plex_from_db", off)

    answer = client.get("/api/setup/libraries")

    assert (answer.status_code, answer.json()["error"]) == (502, "plex_unread")
    assert "token-9f3a" not in answer.text + caplog.text


def test_a_show_library_named_for_anime_is_offered_as_anime(client, scans, monkeypatch, folders):
    class Anime(_Plex):
        def get_libraries(self, *, counts=False):
            return [{"id": "4", "type": "show", "title": "Anime", "folders": [folders["telly"]]}]

    monkeypatch.setattr(setup_libraries, "build_plex_from_db", lambda *_: Anime(folders))

    (offered,) = client.get("/api/setup/libraries").json()["libraries"]

    assert (offered["kind"], offered["folder"], offered["seen"]) == (
        "anime",
        folders["telly"],
        True,
    )


@pytest.fixture
def hung(monkeypatch, folders):
    """A disk that does not answer: every look at a folder waits until the test has ended."""
    release = threading.Event()
    real = os.path.isdir

    def isdir(path):
        if str(path) in folders.values():
            release.wait(5)
        return real(path)

    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(os.path, "isdir", isdir)
    quality_files._disk_reads.reset()
    yield
    release.set()
    quality_files._disk_reads.reset()


def test_a_disk_that_does_not_answer_holds_up_neither_the_list_nor_the_save(
    client, conn, scans, folders, hung
):
    offered = client.get("/api/setup/libraries").json()["libraries"]
    refused = _save(client, ("1", "movie", folders["films"])).json()

    assert offered[0]["seen"] is False
    assert (refused["error"], refused["at"]) == ("not_a_folder", "1")
    assert _stored(conn) == (None, {})


def test_libraries_are_refused_before_plex_is_connected(client):
    answer = client.get("/api/setup/libraries")

    assert (answer.status_code, answer.json()["error"]) == (409, "no_plex")
