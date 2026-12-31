"""The libraries on the setup page: what Plex offers, and keeping the ones that are on."""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from plexapi.exceptions import Unauthorized

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.reauth import grant_recent_reauth
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine import config_store, quality_files
from mediaman.domain.engine.library import on_disk, presence, store
from mediaman.domain.setup import adopt_run
from mediaman.platform.storage import disk_reads
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes import setup as setup_routes
from mediaman.web.routes import setup_import, setup_libraries
from mediaman.web.routes.settings.api import service_answers
from tests.helpers.factories import insert_settings

FIXTURES = json.loads(
    (Path(__file__).parent / "js" / "setup_fixtures.json").read_text(encoding="utf-8")
)
NOW = "2026-01-01T00:00:00+00:00"


class _Plex:
    """Plex with a film library, a show library and music, whose folders are *folders*."""

    def __init__(self, folders, machine="attic-id"):
        names = {"friendlyName": "Attic Box", "machineIdentifier": machine}
        names["identity"] = lambda _: type("Identity", (), {"machineIdentifier": machine})()
        self.server = type("Server", (), names)()
        self.folders = folders

    def get_libraries(self, *, counts=False):
        listed = [
            {"id": "1", "type": "movie", "title": "Films", "folders": [self.folders["films"]]},
            {
                "id": "2",
                "type": "show",
                "title": "Telly",
                "folders": [self.folders.get("plex_telly", "/data/telly")],
            },
            {"id": "3", "type": "artist", "title": "Music", "folders": ["/data/music"]},
        ]
        if counts:
            for section in listed:
                section["count"] = 12
        return listed


def _serves(monkeypatch, plex):
    monkeypatch.setattr(setup_libraries, "plex_connector", lambda *_: lambda: plex)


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
    _serves(monkeypatch, _Plex(folders))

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
    _serves(monkeypatch, Meanwhile(folders))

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

    monkeypatch.setattr(setup_libraries, "plex_connector", lambda *_: off)

    answer = client.get("/api/setup/libraries")

    assert (answer.status_code, answer.json()["error"]) == (502, "plex_unread")
    assert "token-9f3a" not in answer.text + caplog.text


def test_a_show_library_named_for_anime_is_offered_as_anime(client, scans, monkeypatch, folders):
    class Anime(_Plex):
        def get_libraries(self, *, counts=False):
            return [{"id": "4", "type": "show", "title": "Anime", "folders": [folders["telly"]]}]

    _serves(monkeypatch, Anime(folders))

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
    assert (refused["error"], refused["at"]) == ("disk_silent", "1")
    assert _stored(conn) == (None, {})


def test_libraries_are_refused_before_plex_is_connected(client):
    answer = client.get("/api/setup/libraries")

    assert (answer.status_code, answer.json()["error"]) == (409, "no_plex")


def _switch(monkeypatch, films):
    _serves(monkeypatch, _Plex({"films": films}, machine="shed-id"))


def test_looking_at_another_servers_libraries_offers_nothing_of_the_old_and_erases_nothing(
    client, conn, scans, folders, monkeypatch
):
    _save(client, ("1", "movie", folders["films"]), ("2", "anime", folders["telly"]))
    thresholds = json.dumps({"1": {"path": folders["films"], "threshold": 90}})
    insert_settings(
        conn, disk_thresholds=thresholds, plex_url="http://plex.example", plex_token="t"
    )
    before = _stored(conn)
    _switch(monkeypatch, "/srv/films")

    got = client.get("/api/setup/libraries").json()

    assert got["other_server"] is True
    assert [(x["kind"], x["folder"], x["on"]) for x in got["libraries"]] == [
        ("movie", "/srv/films", True),
        ("tv", "/data/telly", True),
    ]
    assert _stored(conn) == before
    assert conn.execute("SELECT 1 FROM settings WHERE key = 'disk_thresholds'").fetchone()
    assert client.get("/api/setup/state").json()["plex"]["state"] == "no_libraries"


def test_the_old_servers_choices_go_only_when_the_person_saves_after_being_told(
    client, conn, scans, folders, monkeypatch
):
    _save(client, ("1", "movie", folders["films"]), ("2", "tv", folders["telly"]))
    thresholds = json.dumps({"1": {"path": folders["films"], "threshold": 90}})
    insert_settings(conn, disk_thresholds=thresholds, setup_source="plex")
    before = _stored(conn)
    _switch(monkeypatch, folders["films"])

    told = _save(client, ("1", "movie", folders["films"]))

    assert (told.status_code, told.json()["error"]) == (409, "other_server")
    assert _stored(conn) == before
    assert _save(client, ("1", "movie", folders["films"])).status_code == 200
    assert _stored(conn) == (["1"], {"1": folders["films"]})
    left = dict(conn.execute("SELECT key, value FROM settings").fetchall())
    assert "disk_thresholds" not in left
    assert (left["setup_source"], left["setup_plex_server"]) == ("plex_pending", "shed-id")
    assert "other_server" not in client.get("/api/setup/libraries").json()


def test_the_person_is_told_again_when_another_server_comes_back_after_the_right_one(
    client, conn, scans, folders, monkeypatch
):
    films = ("1", "movie", folders["films"])
    _save(client, films)
    _switch(monkeypatch, folders["films"])
    assert _save(client, films).json()["error"] == "other_server"
    _serves(monkeypatch, _Plex(folders))
    client.get("/api/setup/libraries")  # the right server answers again
    _switch(monkeypatch, folders["films"])

    again = _save(client, films)

    assert (again.status_code, again.json()["error"]) == (409, "other_server")


def test_titles_are_linked_to_the_new_servers_libraries_by_folder_or_keep_their_own_rules(
    client, conn, scans, folders, monkeypatch
):
    _save(client, ("1", "movie", folders["films"]), ("2", "tv", folders["telly"]))
    rules = {s["plex_library_id"]: s for s in config_store.list_library_settings(conn)}
    film = store.add_movie(
        conn, tmdb_id=1, title="Harbour Lights", now=NOW, plex_library_id="1",
        root_folder_id=rules["1"]["root_folder_id"], path="Harbour Lights",
    )  # fmt: skip
    show = store.add_series(
        conn, tmdb_id=2, title="Dockside", now=NOW, plex_library_id="2",
        root_folder_id=rules["2"]["root_folder_id"], path="Dockside",
    )  # fmt: skip
    # The new server numbers its film library 2, and has no TV library here.
    plex = _Plex(folders, machine="shed-id")
    listed = [{"id": "2", "type": "movie", "title": "Films", "folders": [folders["films"]]}]
    plex.get_libraries = lambda *, counts=False: listed
    _serves(monkeypatch, plex)

    _save(client, ("2", "movie", folders["films"]))
    assert _save(client, ("2", "movie", folders["films"])).status_code == 200

    movie, series = store.get_movie(conn, film), store.get_series(conn, show)
    assert (movie["plex_library_id"], movie["profile_id"]) == ("2", None)
    assert series["plex_library_id"] is None
    assert series["profile_id"] == rules["2"]["profile_id"]


def test_a_folder_on_a_disk_that_cannot_be_listed_does_not_hold_up_the_save(
    client, conn, scans, folders, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    release = threading.Event()
    real = os.scandir

    def scandir(path="."):
        if str(path) == folders["films"]:
            release.wait(5)
        return real(path)

    monkeypatch.setattr(on_disk, "SAVE_SECONDS", 0.2, raising=False)
    monkeypatch.setattr(os, "scandir", scandir)
    started = time.monotonic()

    answer = _save(client, ("1", "movie", folders["films"]), ("2", "tv", folders["telly"]))

    took = time.monotonic() - started
    release.set()
    assert (answer.json()["error"], answer.json()["at"]) == ("disk_silent", "1") and took < 3
    assert _stored(conn) == (None, {})


def test_a_plex_that_never_answers_holds_the_page_for_one_deadline(client, conn, monkeypatch):
    release = threading.Event()

    class Silent:
        def __init__(self, *_):
            release.wait(5)

    insert_settings(conn, plex_url="http://plex.example", plex_token="t")
    monkeypatch.setattr("mediaman.domain.library.metadata.plex.PlexClient", Silent)
    monkeypatch.setattr(setup_libraries, "_PLEX_SECONDS", 0.1, raising=False)
    started = time.monotonic()

    answer = client.get("/api/setup/libraries?counts=1")

    took = time.monotonic() - started
    release.set()
    assert (answer.status_code, answer.json()["error"]) == (502, "plex_unread")
    assert took < 3


def test_an_empty_folder_the_engine_looked_at_before_is_used_once_setup_saves_it(
    client, conn, scans, folders, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    store.add_root_folder(conn, "tv", folders["telly"], "2026-01-01T12:00:00+00:00")
    presence.note_seen(conn, lambda _: False)

    _save(client, ("2", "tv", folders["telly"]))

    assert presence.away(conn) == []


def test_empty_folders_saved_are_used_at_once_and_told_of_in_one_line(
    client, conn, scans, folders, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")

    answer = _save(client, ("1", "movie", folders["films"]), ("2", "tv", folders["telly"]))

    assert answer.json()["said"] == ["Your library folders are empty now. New titles go there."]
    assert (Path(folders["films"]) / ".mediaman-root").is_file()
    assert (Path(folders["telly"]) / ".mediaman-root").is_file()
    assert presence.away(conn) == []


def test_reading_the_libraries_is_kept_as_a_test_of_plex(
    client, conn, scans, secret_key, monkeypatch
):
    insert_settings(conn, plex_libraries=json.dumps(["1"]))
    client.get("/api/setup/libraries")
    kept = service_answers(conn, secret_key)["plex"]
    assert (kept["ok"], kept["name"], kept["due"]) == (True, "Attic Box", False)
    assert kept["libraries"] == [{"name": "Films", "on": True, "seen": True}]

    def refuses():
        raise Unauthorized("(401) unauthorized; made-up-token")

    monkeypatch.setattr(setup_libraries, "plex_connector", lambda *_: refuses)
    answer = client.get("/api/setup/libraries")
    kept = service_answers(conn, secret_key)["plex"]
    assert answer.json()["error"] == "plex_refused"
    assert (kept["ok"], kept["error"]) == (False, "auth_failed")
    assert "made-up-token" not in json.dumps(kept) + answer.text


def _adding(monkeypatch):
    """Stand in for the module that gives a ticked library its folders; the list holds the ids."""
    added: list[str] = []
    stand_in = SimpleNamespace(library_added=lambda _conn, library_id: added.append(library_id))
    monkeypatch.setitem(sys.modules, "mediaman.domain.disks.adding", stand_in)
    return added


def test_only_a_library_ticked_just_now_is_given_its_folders(client, scans, folders, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    added = _adding(monkeypatch)

    _save(client, ("1", "movie", folders["films"]))
    _save(client, ("1", "movie", folders["films"]), ("2", "tv", folders["telly"]))

    assert added == ["1", "2"]
