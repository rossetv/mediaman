"""NZBGet set right by itself, against a stand-in for its settings file and queue."""

from __future__ import annotations

import os
import shutil
import sqlite3
from dataclasses import replace

import pytest

from mediaman.domain.engine import (
    config_store,
    health_check,
    nzbget_right,
    problems,
    read_cache,
    state,
)
from mediaman.domain.engine.clients import nzbget_setup
from mediaman.domain.engine.decide.search_state import claim_next, enqueue, waiting_units
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab.grabber import WaitingFull
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.config import SavedClient
from mediaman.platform.db import get_db, init_db, set_connection
from mediaman.shared.time import now_utc
from tests.unit.domain.engine.clients.test_nzbget_setup import (
    CONFIG,
    StandInNzbget,
    _Clock,
    _renames,
)

KEY = "k" * 64
NOW = "2026-01-01T12:00:00+00:00"
MISSING = problems.Problem(
    "category_missing", "warn", "file", "library", "Add it in NZBGet.", kinds=("tv",)
)
RENAMES = problems.Problem("nzbget_renames", "warn", "get", "nzbget", "It renames.")


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(nzbget_setup, "time", fake)
    monkeypatch.setattr(nzbget_right, "time", fake)
    return fake


def _room(monkeypatch, free: int) -> None:
    usage = shutil.disk_usage("/")._replace(free=free)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: usage)


@pytest.fixture
def conn(tmp_path, monkeypatch, clock):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(nzbget_setup, "_unsettled", None)
    for name, value in (
        ("_stand", None), ("_wait", (0.0, 0.0)), ("_done", ("", 0.0)), ("_vain", (None, 0)),
        ("_asked", False), ("_stale", False),
    ):  # fmt: skip
        monkeypatch.setattr(nzbget_right, name, value)
    nzbget_right._seen.clear()
    monkeypatch.setattr(nzbget_right, "_key", ())
    _room(monkeypatch, 10**12)
    read_cache.forget_all()
    connection = init_db(str(tmp_path / "mediaman.db"))
    set_connection(connection)
    (tmp_path / "tv").mkdir()
    folder = store.add_root_folder(connection, "tv", str(tmp_path / "tv"), now=NOW)
    config_store.set_library_settings(connection, "1", kind="tv", root_folder_id=folder)
    config_store.add_client(
        connection, KEY, kind="nzbget", name="NZBGet",
        url="http://nzbget.example.invalid:6789", username="nzbget", password="pw",
    )  # fmt: skip
    yield connection
    connection.close()


@pytest.fixture
def nzbget(conn, fake_http, fake_response):
    return StandInNzbget(fake_http, fake_response)


def _library(conn, tmp_path, kind: str, at: str) -> None:
    (tmp_path / at).mkdir(parents=True, exist_ok=True)
    folder = store.add_root_folder(conn, kind, str(tmp_path / at), now=NOW)
    config_store.set_library_settings(conn, f"p-{kind}", kind=kind, root_folder_id=folder)


def _held_search(conn) -> Unit:
    """A film pressed for, found and not sent."""
    film = store.add_movie(conn, tmdb_id=1, title="Harbour Lights", now=NOW)
    enqueue(conn, Unit("movie", film, None), "press", NOW)
    _ends_unsent(conn)
    return Unit("movie", film, None)


def _ends_unsent(conn) -> None:
    job = claim_next(conn, NOW)
    state.finish_search_job(conn, job["id"], "client_busy", NOW)


def _look(**how) -> None:
    read_cache.forget_all()  # as after the minute it is kept
    nzbget_right.look(KEY, **how)
    nzbget_right._thread.join(20)


def _changes(nzbget) -> list[str]:
    return [m for m in nzbget.methods if m in ("saveconfig", "reload")]


def _stood() -> str:
    return nzbget_right._stand.code


def _busy(nzbget) -> None:
    nzbget.queue.append({"NZBID": 1, "Status": "DOWNLOADING"})


def test_an_nzbget_that_is_right_is_never_written_to_and_not_asked_twice(conn, nzbget):
    nzbget.file = CONFIG + b"\nCategory2.Name=mm-tv\nCategory2.DestDir=/srv/tv\n"
    nzbget._running = nzbget._start()
    _look()
    asked = list(nzbget.methods)
    assert asked and nzbget_right.holds() is None

    _look()

    assert nzbget.methods == asked
    _look(asked=True)
    assert _changes(nzbget) == []


def test_what_is_missing_is_set_once_and_said_as_done(conn, nzbget):
    _renames(nzbget)

    for _ in range(3):
        _look(asked=True)

    assert _changes(nzbget) == ["saveconfig", "reload"]
    assert nzbget_right.holds() is None
    assert nzbget_right.done() == (
        "Added mediaman’s categories to NZBGet. Switched off NZBGet’s renaming of unpacked files."
    )


def test_a_library_added_later_gets_its_category(conn, nzbget, tmp_path):
    _look()
    (tmp_path / "films").mkdir()
    folder = store.add_root_folder(conn, "movie", str(tmp_path / "films"), now=NOW)
    config_store.set_library_settings(conn, "2", kind="movie", root_folder_id=folder)

    _look()

    assert b"Name=mm-movies\n" in nzbget.file
    assert _changes(nzbget) == ["saveconfig", "reload"] * 2


def test_a_folder_written_before_nzbgets_own_name_was_told_is_put_right(conn, nzbget, tmp_path):
    _look()
    assert f"DestDir={tmp_path}/tv/".encode() in nzbget.file

    config_store.add_path_mapping(conn, 1, "/data/tv", str(tmp_path / "tv"))
    _look()

    assert b"DestDir=/data/tv/.mediaman-incoming/mm-tv\n" in nzbget.file
    assert _changes(nzbget) == ["saveconfig", "reload"] * 2
    # One a person has set since is theirs.
    nzbget.file = nzbget.file.replace(b"/data/tv/.mediaman-incoming", b"/theirs")
    nzbget._running = nzbget._start()
    config_store.add_path_mapping(conn, 1, "/shows", str(tmp_path / "tv"))
    _look()
    assert _changes(nzbget) == ["saveconfig", "reload"] * 2


def test_once_right_nothing_is_asked_or_searched_again_for_what_nzbget_said_before(conn, nzbget):
    _renames(nzbget)
    health_check.find(conn, KEY, [], mode="on", now=now_utc())  # kept, for a page that cannot wait
    _look()
    film = store.add_movie(conn, tmdb_id=1, title="Harbour Lights", now=NOW)
    job = enqueue(conn, Unit("movie", film, None), "press", NOW)
    claim_next(conn, NOW)
    state.finish_search_job(conn, job, "client_busy", NOW)
    asked = list(nzbget.methods)

    for _ in range(3):
        _look()

    assert nzbget.methods == asked
    assert waiting_units(conn) == set()


@pytest.mark.parametrize("name", [b"MM-TV", b"mm-tv"])
def test_a_home_that_downloads_goes_on_while_its_nzbget_waits_or_refuses(
    conn, nzbget, tmp_path, name
):
    """It has a category for its shows, in whatever capitals, and lacks one for its films."""
    (tmp_path / "films").mkdir()
    folder = store.add_root_folder(conn, "movie", str(tmp_path / "films"), now=NOW)
    config_store.set_library_settings(conn, "2", kind="movie", root_folder_id=folder)
    nzbget.file = CONFIG + b"\nCategory2.Name=" + name + b"\nCategory2.DestDir=/srv/tv\n"
    _renames(nzbget)
    _busy(nzbget)

    # The one for its shows is there for NZBGet, which does not mind the capitals.
    found = health_check.find(conn, KEY, [], mode="on", now=now_utc()).problems
    assert [p.kinds for p in found if p.code == "category_missing"] == [("movie",)]
    _look()
    assert nzbget_right.holds() is None
    [told] = nzbget_right.told([RENAMES], "on")
    assert (told.level, told.what) == ("wait", None)
    nzbget.queue.clear()
    nzbget.read_only = True
    _look()
    assert nzbget_right.holds() is None
    # "stop" is only for an NZBGet with no category of ours, to which nothing is sent.
    films = replace(MISSING, kinds=("movie",), level="stop")
    [told] = nzbget_right.told([films], "on")
    assert (told.level, told.what) == ("warn", "nzbget_refused")


def test_what_is_asked_for_during_a_change_is_sent_after_it(conn, nzbget):
    nzbget.file = CONFIG + b"\nCategory2.Name=mm-tv\nCategory2.DestDir=/srv/tv\n"
    _renames(nzbget)
    _busy(nzbget)
    _look()  # it waits, and downloads go on
    nzbget.queue.clear()
    film = store.add_movie(conn, tmdb_id=1, title="Harbour Lights", now=NOW)
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    seen = []

    def asked_for() -> None:
        seen.append(nzbget_right.holds())
        with sqlite3.connect(path) as other:
            other.execute(
                "INSERT INTO engine_search_jobs (kind, title_id, reason, created_at, started_at,"
                " finished_at, outcome) VALUES ('movie', ?, 'press', ?, ?, ?, 'client_busy')",
                (film, NOW, NOW, NOW),
            )

    nzbget.after("saveconfig", asked_for)
    _look()

    assert seen[0]
    assert waiting_units(conn) == {Unit("movie", film, None)}


def test_a_folder_told_later_is_written_once_nzbget_takes_it(conn, nzbget, clock, tmp_path):
    _look()
    config_store.add_path_mapping(conn, 1, "/data/tv", str(tmp_path / "tv"))
    nzbget.read_only = True
    _look()
    assert _stood() == "nzbget_refused"

    nzbget.read_only = False
    clock.sleep(60)
    nzbget.after("saveconfig", lambda: _busy(nzbget))  # so that the restart has to wait
    _look()
    assert _stood() == "nzbget_restart"
    assert _changes(nzbget).count("reload") == 1

    nzbget.queue.clear()
    _look()

    assert _stood() == ""
    assert _changes(nzbget)[-2:] == ["saveconfig", "reload"]
    assert dict(nzbget._running)[b"Category2.DestDir"] == b"/data/tv/.mediaman-incoming/mm-tv"


@pytest.mark.parametrize("taken_back", [True, False])
def test_a_name_mistyped_and_then_corrected_leaves_nothing_behind(
    conn, nzbget, tmp_path, taken_back
):
    """Neither for the library it was told of, nor for the one beside it."""
    (tmp_path / "films").mkdir()
    folder = store.add_root_folder(conn, "movie", str(tmp_path / "films"), now=NOW)
    config_store.set_library_settings(conn, "2", kind="movie", root_folder_id=folder)
    wrong = config_store.add_path_mapping(conn, 1, "/dat/tv", str(tmp_path / "tv"))
    _look()
    assert nzbget.file.count(b"DestDir=/dat/") == 2

    if taken_back:
        config_store.remove_path_mapping(conn, wrong)
        _look()  # nothing says how NZBGet names them: left as they are
        assert nzbget.file.count(b"DestDir=/dat/") == 2
    config_store.add_path_mapping(conn, 1, "/data/tv", str(tmp_path / "tv"))
    _look()

    assert b"DestDir=/dat/" not in nzbget.file
    assert nzbget.file.count(b"DestDir=/data/") == 2
    # What NZBGet files there is found here as well.
    mapper = SavedClient(lambda: conn, KEY).setup().mapper
    assert mapper.map("/data/films/x.mkv") == f"{tmp_path}/films/x.mkv"
    assert len(config_store.list_path_mappings(conn, 1)) == (1 if taken_back else 2)


def test_categories_added_by_hand_end_the_hold_and_send_what_was_held(conn, nzbget):
    nzbget.read_only = True
    _look()
    assert nzbget_right.holds()
    film = store.add_movie(conn, tmdb_id=1, title="Harbour Lights", now=NOW)
    job = enqueue(conn, Unit("movie", film, None), "press", NOW)
    claim_next(conn, NOW)
    state.finish_search_job(conn, job, "client_busy", NOW)

    _renames(nzbget)  # which it goes on refusing
    nzbget.file += b"\nCategory2.Name=mm-tv\nCategory2.DestDir=/srv/tv\n"
    nzbget.restart()
    _look()

    assert nzbget_right.holds() is None
    assert waiting_units(conn) == {Unit("movie", film, None)}


def test_a_corrected_folder_is_written_though_another_library_cannot_be_named(
    conn, nzbget, tmp_path
):
    wrong = config_store.add_path_mapping(conn, 1, "/dat/tv", str(tmp_path / "tv"))
    _look()
    config_store.remove_path_mapping(conn, wrong)
    _library(conn, tmp_path, "movie", "usb/films")
    config_store.add_path_mapping(conn, 1, "/data/tv", str(tmp_path / "tv"))

    _look()

    assert nzbget.file.count(b"DestDir=/data/tv/.mediaman-incoming/mm-tv\n") == 1
    assert b"mm-movies" not in nzbget.file


def test_a_disk_that_does_not_answer_has_nothing_written_or_kept_on_a_guess(
    conn, nzbget, tmp_path, monkeypatch
):
    _library(conn, tmp_path, "movie", "films")
    theirs = b"/films2/.mediaman-incoming/mm-movies"
    nzbget.file = CONFIG + b"\nCategory2.Name=mm-movies\nCategory2.DestDir=" + theirs + b"\n"
    nzbget._running = nzbget._start()
    config_store.add_path_mapping(conn, 1, "/data/tv", str(tmp_path / "tv"))
    saved = SavedClient(lambda: conn, KEY)
    with monkeypatch.context() as silent:
        silent.setattr(nzbget_setup._real, "read_all", lambda paths, _read: dict.fromkeys(paths))
        _look()
        assert saved.setup().mapper.map("/data/films/x.mkv") == "/data/films/x.mkv"

    assert _changes(nzbget) == []
    assert saved.setup().mapper.map("/data/films/x.mkv") == f"{tmp_path}/films/x.mkv"


def test_two_libraries_whose_categories_differ_in_case_alone_share_one(conn, nzbget, tmp_path):
    _library(conn, tmp_path, "anime", "anime")
    config_store.update_client(conn, KEY, 1, category_tv="TV", category_anime="tv")
    config_store.add_path_mapping(conn, 1, "/data/tv", str(tmp_path / "tv"))

    for _ in range(4):
        _look(asked=True)

    assert _changes(nzbget) == ["saveconfig", "reload"]
    assert b"DestDir=/data/tv/.mediaman-incoming/TV\n" in nzbget.file


def test_what_nzbget_is_started_with_is_not_restarted_over_again_and_again(conn, nzbget, clock):
    nzbget.file = CONFIG + b"\nCategory2.Name=mm-tv\nCategory2.DestDir=/srv/tv\n"
    nzbget.start_options = {b"RenameAfterUnpack": b"yes"}
    nzbget._running = nzbget._start()

    for _ in range(5):
        _look()
        clock.sleep(10_000)

    assert _changes(nzbget) == ["saveconfig", "reload"]
    [told] = nzbget_right.told([RENAMES], "on")
    assert (told.level, told.what) == ("warn", "nzbget_in_vain")
    _look(asked=True)
    assert _changes(nzbget)[2:] == ["reload"]


def test_a_change_undone_each_time_is_not_made_a_third_time(conn, nzbget):
    for _ in range(5):
        _look()
        nzbget.file = CONFIG
        nzbget.restart()
        found = health_check.find(conn, KEY, [], mode="on", now=now_utc())  # a page is opened
        assert "category_missing" in {p.code for p in found.problems}

    assert _changes(nzbget) == ["saveconfig", "reload"] * 2
    assert _stood() == "nzbget_in_vain"


def test_what_was_held_is_searched_for_once_however_often_the_page_is_read(conn, nzbget):
    nzbget.read_only = True
    _look()
    unit = _held_search(conn)
    health_check.find(conn, KEY, [], mode="on", now=now_utc())  # the read the page keeps
    nzbget.file += b"\nCategory2.Name=mm-tv\nCategory2.DestDir=/srv/tv\n"
    nzbget.restart()
    nzbget_right.look(KEY)
    nzbget_right._thread.join(20)
    assert waiting_units(conn) == {unit}
    _ends_unsent(conn)

    for _ in range(3):
        health_check.find(conn, KEY, [], mode="on", now=now_utc())
        nzbget_right.look(KEY)
        nzbget_right._thread.join(20)

    assert waiting_units(conn) == set()


NOT_THERE = "No such file or directory"


def test_nzbget_is_asked_for_a_folder_once_and_never_in_a_home_that_is_right(
    conn, nzbget, tmp_path
):
    _look()
    _library(conn, tmp_path, "movie", "films")
    for _ in range(3):
        _look()
        _look(asked=True)

    assert nzbget.tested == [
        f"{tmp_path}/tv/.mediaman-incoming/mm-tv",
        f"{tmp_path}/films/.mediaman-incoming/mm-movies",
    ]
    assert (tmp_path / "films/.mediaman-incoming/mm-movies").is_dir()


def test_an_nzbget_without_our_folder_is_not_given_it_and_a_person_is_asked_its_name(
    conn, nzbget, tmp_path
):
    _library(conn, tmp_path, "movie", "films")
    _renames(nzbget)
    nzbget.why_not = lambda folder: "" if folder.startswith("/data/") else NOT_THERE

    for _ in range(3):
        _look()

    assert len(nzbget.tested) == 2  # and one question for both
    assert b"mm-" not in nzbget.file and b"RenameAfterUnpack=no\n" in nzbget.file
    [told] = nzbget_right.told([MISSING], "on")
    assert (told.level, told.what, told.path) == ("stop", "nzbget_blind", f"{tmp_path}/films")
    assert nzbget_right.holds()

    config_store.add_path_mapping(conn, 1, "/data/films", f"{tmp_path}/films")
    _look()

    assert nzbget.file.count(b"DestDir=/data/") == 2
    assert nzbget_right.holds() is None


@pytest.mark.parametrize(
    ("why", "code"), [("Permission denied", "nzbget_shut"), ("Something else", "")]
)
def test_only_a_folder_nzbget_surely_cannot_use_is_kept_from_it(conn, nzbget, why, code):
    nzbget.why_not = lambda _folder: why

    _look()

    assert _stood() == code
    assert (b"mm-tv" in nzbget.file) is not bool(code)


def test_nzbget_tests_no_disk_that_is_nearly_full_nor_while_it_is_busy(conn, nzbget, monkeypatch):
    _busy(nzbget)
    _look()
    assert (nzbget.tested, _stood()) == ([], "nzbget_busy")
    nzbget.queue.clear()
    _room(monkeypatch, 10**9)

    _look()

    assert nzbget.tested == []
    assert b"mm-tv" in nzbget.file


def test_a_library_with_an_accent_in_its_name_is_found_by_nzbget(conn, nzbget, tmp_path):
    (tmp_path / "Séries").mkdir()
    conn.execute("UPDATE engine_root_folders SET path = ?", (f"{tmp_path}/Séries",))
    conn.commit()
    nzbget.why_not = lambda folder: "" if os.path.isdir(folder) else NOT_THERE

    _look()

    assert nzbget_right.holds() is None
    assert f"DestDir={tmp_path}/Séries/.mediaman-incoming/mm-tv\n".encode() in nzbget.file


def test_a_category_added_by_hand_and_not_loaded_needs_the_restart_alone(conn, nzbget):
    nzbget.file = CONFIG + b"\nCategory2.Name=mm-tv\nCategory2.DestDir=/srv/tv\n"
    nzbget.why_not = lambda _folder: NOT_THERE

    _look()

    assert (nzbget.tested, _changes(nzbget)) == ([], ["reload"])
    assert nzbget_right.holds() is None


def test_a_disk_silent_while_the_folder_is_made_ends_the_look(conn, nzbget, monkeypatch):
    with monkeypatch.context() as silent:
        silent.setattr(nzbget_setup, "make_incoming", lambda *_args: (None, False))
        _look()
    assert (nzbget.tested, _changes(nzbget)) == ([], [])

    _look()

    assert _changes(nzbget) == ["saveconfig", "reload"]


@pytest.mark.parametrize("why", [NOT_THERE, "Permission denied"])
def test_a_folder_nzbget_cannot_use_is_asked_about_again_ever_more_seldom(conn, nzbget, clock, why):
    nzbget.why_not = lambda _folder: why
    for _ in range(100):
        _look()
        clock.sleep(5)
    assert len(nzbget.tested) == 5
    for _ in range(200):
        _look()
        clock.sleep(1800)
    asked = len(nzbget.tested)
    clock.sleep(3600)  # however long it has said no
    _look()
    assert len(nzbget.tested) == asked + 1

    nzbget.why_not = lambda _folder: ""
    clock.sleep(3600)
    _look()

    assert b"mm-tv" in nzbget.file


def test_a_silent_disk_has_no_other_library_tested_again_and_again(
    conn, nzbget, tmp_path, monkeypatch
):
    _library(conn, tmp_path, "movie", "films")
    make = nzbget_setup.make_incoming
    monkeypatch.setattr(
        nzbget_setup,
        "make_incoming",
        lambda conn, path: (None, False) if "/tv/" in path else make(conn, path),
    )

    for _ in range(4):
        _look()

    assert len(nzbget.tested) == 1
    assert _changes(nzbget) == []


def test_looks_that_end_at_a_silent_disk_search_for_nothing_again(
    conn, nzbget, tmp_path, monkeypatch
):
    _look()
    _library(conn, tmp_path, "movie", "films")
    monkeypatch.setattr(nzbget_right, "_stand", None)  # as mediaman starts
    monkeypatch.setattr(nzbget_setup, "make_incoming", lambda _conn, _path: (None, False))
    _held_search(conn)

    for _ in range(3):
        _look()

        assert waiting_units(conn) == set()


def test_a_folder_the_settings_file_cannot_hold_keeps_out_that_library_alone(
    conn, nzbget, tmp_path
):
    _library(conn, tmp_path, "movie", "films \U0001f3ac")

    _look()

    assert b"mm-tv" in nzbget.file and b"mm-movies" not in nzbget.file
    assert _stood() == "nzbget_refused"
    assert "films \U0001f3ac" in nzbget_right._stand.text


def test_a_library_nzbget_does_not_see_stops_no_other(conn, nzbget, tmp_path):
    _library(conn, tmp_path, "movie", "films")
    nzbget.why_not = lambda folder: NOT_THERE if "/films/" in folder else ""

    _look()

    assert b"mm-tv" in nzbget.file and b"mm-movies" not in nzbget.file
    assert (_stood(), nzbget_right.holds()) == ("nzbget_blind", None)


def test_a_new_nzbget_is_sent_nothing_while_its_disks_are_tested(conn, nzbget):
    held = []
    nzbget.why_not = lambda _folder: held.append(nzbget_right.holds()) or ""

    _look()

    assert held and all(held)


def test_a_name_told_while_nzbget_is_looked_at_is_taken_up_at_once(conn, nzbget, tmp_path):
    client = config_store.list_clients(conn, KEY)[0]["id"]
    config_store.add_path_mapping(conn, client, "/wrong", str(tmp_path / "tv"))

    def tested(folder):
        if not folder.startswith("/wrong"):
            return ""
        config_store.add_path_mapping(get_db(), client, "/shows", str(tmp_path / "tv"))
        nzbget_right.look(KEY, asked=True)
        return NOT_THERE

    nzbget.why_not = tested

    _look()

    assert b"DestDir=/shows/.mediaman-incoming/mm-tv" in nzbget.file
    assert len(nzbget.tested) == 2


def test_a_home_that_downloads_is_not_held_by_a_folder_nzbget_does_not_have(conn, nzbget, tmp_path):
    _look()
    _library(conn, tmp_path, "movie", "films")
    nzbget.why_not = lambda _folder: NOT_THERE

    _look()

    assert _stood() == "nzbget_blind"
    assert nzbget_right.holds() is None


def test_a_download_waits_until_nzbget_is_right_and_then_goes_on_with_no_press(conn, nzbget):
    saved = SavedClient(lambda: conn, KEY)
    assert saved.send_to()  # not known yet
    _busy(nzbget)
    _look()
    with pytest.raises(WaitingFull, match="current downloads"):
        saved.send_to()
    assert _changes(nzbget) == []
    film = store.add_movie(conn, tmdb_id=1, title="Harbour Lights", now=NOW)
    job = enqueue(conn, Unit("movie", film, None), "press", NOW)
    claim_next(conn, NOW)
    state.finish_search_job(conn, job, "client_busy", NOW)

    nzbget.queue.clear()
    _look()

    assert saved.send_to()
    assert waiting_units(conn) == {Unit("movie", film, None)}


def test_a_refused_save_is_said_and_tried_again_ever_more_seldom(conn, nzbget, clock):
    nzbget.read_only = True
    for _ in range(100):
        _look()
        clock.sleep(5)
    assert nzbget.methods.count("saveconfig") == 5
    assert "nzbget.conf" in (nzbget_right.holds() or "")
    [told] = nzbget_right.told([MISSING, RENAMES], "on")
    assert (told.code, told.level, told.what) == ("category_missing", "stop", "nzbget_refused")

    nzbget.read_only = False
    clock.sleep(500)
    _look()

    assert nzbget_right.holds() is None
    assert b"Name=mm-tv\n" in nzbget.file


def test_only_a_library_whose_folder_nzbget_surely_names_so_gets_its_category(
    conn, nzbget, tmp_path
):
    disks = tmp_path / "one", tmp_path / "two"
    for number, (kind, disk) in enumerate((("movie", disks[0]), ("anime", disks[1])), start=2):
        (disk / kind).mkdir(parents=True)
        folder = store.add_root_folder(conn, kind, str(disk / kind), now=NOW)
        config_store.set_library_settings(conn, str(number), kind=kind, root_folder_id=folder)
    # Known from what was told of another folder on the first disk alone.
    config_store.add_path_mapping(conn, 1, "/data/tv", f"{disks[0]}/tv")
    config_store.add_path_mapping(conn, 1, "/shows", str(tmp_path / "tv"))
    _renames(nzbget)

    _look()

    assert b"DestDir=/data/movie/.mediaman-incoming/mm-movies\n" in nzbget.file
    assert b"mm-anime" not in nzbget.file and b"RenameAfterUnpack=no\n" in nzbget.file
    missing = replace(MISSING, kinds=("anime",))
    [told] = nzbget_right.told([missing], "on")
    assert (told.level, told.what) == ("warn", "folder_unknown")
    assert f"{disks[1]}/anime" in told.text
    assert nzbget_right.holds() is None  # the other libraries go on
    # What was written is known here too, and never asked for.
    known = health_check.find(conn, KEY, [], mode="on", now=now_utc()).mappings
    assert ("/data/movie", f"{disks[0]}/movie") in known
    _look()
    assert _changes(nzbget) == ["saveconfig", "reload"]


def test_renaming_that_cannot_be_switched_off_holds_nothing_back(conn, nzbget):
    nzbget.file = CONFIG + b"\nCategory2.Name=mm-tv\nCategory2.DestDir=/srv/tv\n"
    _renames(nzbget)
    nzbget.read_only = True

    _look()

    assert nzbget_right.holds() is None
    [told] = nzbget_right.told([RENAMES], "on")
    assert (told.code, told.level) == ("nzbget_renames", "warn")
    assert "nzbget.conf" in told.text


def test_an_nzbget_restarting_for_it_is_not_told_as_gone(conn, nzbget, monkeypatch):
    down = problems.Problem("nzbget_down", "stop", "get", "nzbget", "No answer.")
    seen = []

    def restart(_client, _wanted, begin, **_more):
        begin()
        seen.append(nzbget_right.told([down], "on"))
        return nzbget_setup.Needs()

    monkeypatch.setattr(nzbget_setup, "set_right", restart)
    _look()

    # The next look finds it broken off by a fault of ours: nothing is being set any more.
    monkeypatch.setattr(nzbget_setup, "set_right", lambda *a, **_: a[2]() or 1 / 0)
    nzbget_right._stand = None
    _look()
    assert nzbget_right.told([down], "on") == [down]
    [[told]] = seen
    assert (told.code, told.level, told.what) == ("category_missing", "wait", "setting")


def test_a_category_of_a_folder_on_another_disk_is_given_back(conn, nzbget, tmp_path):
    (tmp_path / "garage").mkdir()
    root = store.add_root_folder(conn, "tv", str(tmp_path / "garage"), now=NOW)
    disk = conn.execute(
        "INSERT INTO engine_disks (name, path, shared, added_at) VALUES ('garage', ?, 1, ?)",
        (str(tmp_path / "garage"), NOW),
    ).lastrowid
    conn.execute(
        "UPDATE engine_root_folders SET disk_id = ?, category = 'mm-tv-garage' WHERE id = ?",
        (disk, root),
    )
    conn.commit()

    _look()

    assert b"=mm-tv-garage\n" in nzbget.file
    assert f"={tmp_path}/garage/.mediaman-incoming/mm-tv-garage\n".encode() in nzbget.file
