"""The folders of a Plex library follow the disks, and the person's own stay theirs."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from mediaman.domain.disks import adding, plex_folders
from mediaman.domain.engine.library import plex_folders as mapping
from mediaman.domain.engine.library import store
from mediaman.domain.library.metadata.plex import PlexClient
from tests.helpers.factories import insert_settings
from tests.helpers.fake_plex import SERVER, TOKEN, FakeMediaPlex

NOW = "2026-03-01T12:00:00+00:00"


@pytest.fixture(autouse=True)
def _nothing_said(monkeypatch):
    monkeypatch.setattr(plex_folders, "_said", set())


@pytest.fixture
def plex(monkeypatch) -> FakeMediaPlex:
    return FakeMediaPlex().install(monkeypatch)


@pytest.fixture
def client(plex) -> PlexClient:
    return PlexClient(SERVER, TOKEN)


def _disk(conn, tmp_path: Path, name: str, *, state="in_use", plex_path=None, library="1") -> str:
    folder = tmp_path / name / "films"
    folder.mkdir(parents=True)
    root = store.add_root_folder(conn, "movie", str(folder), NOW)
    disk = conn.execute(
        "INSERT INTO engine_disks (name, path, state, shared, added_at) VALUES (?, ?, ?, 1, ?)",
        (name, str(folder.parent), state, NOW),
    ).lastrowid
    conn.execute(
        "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = ?, plex_path = ?"
        " WHERE id = ?",
        (disk, library, plex_path, root),
    )
    conn.commit()
    return str(folder)


def _set_state(conn, name, state):
    conn.execute("UPDATE engine_disks SET state = ? WHERE name = ?", (state, name))
    conn.commit()


def _trash_due(conn) -> bool:
    return bool(conn.execute("SELECT 1 FROM engine_meta WHERE key = 'disks:trash:1'").fetchone())


def test_a_folder_of_a_new_disk_is_added_and_scanned_beside_the_persons_own(
    conn, client, plex, tmp_path
):
    new = str(tmp_path / "Archive" / "films")
    _disk(conn, tmp_path, "Archive", state="adding", plex_path=new)
    plex.add_section("1", "movie", ["/elsewhere/mine"])

    plex_folders.settle(conn, client)

    assert plex.sections["1"].folders == ["/elsewhere/mine", new]
    scans = conn.execute("SELECT section_id, folder FROM engine_plex_scans").fetchall()
    assert [tuple(row) for row in scans] == [("1", new)]


def test_a_disk_being_added_that_is_held_is_left_to_the_next_time(conn, client, plex, tmp_path):
    new = str(tmp_path / "Archive" / "films")
    _disk(conn, tmp_path, "Archive", state="adding", plex_path=new)
    plex.add_section("1", "movie", ["/elsewhere/mine"])
    (disk_id,) = conn.execute("SELECT id FROM engine_disks").fetchone()
    held, done = threading.Event(), threading.Event()

    def step_under_way():
        with adding.disk_locks[disk_id]:
            held.set()
            done.wait(5)

    other = threading.Thread(target=step_under_way)
    other.start()
    held.wait(5)
    plex_folders.settle(conn, client)
    done.set()
    other.join(5)

    assert plex.sections["1"].folders == ["/elsewhere/mine"]
    plex_folders.settle(conn, client)
    assert plex.sections["1"].folders == ["/elsewhere/mine", new]


def test_a_gone_disks_folder_is_left_out_and_goes_back_as_it_was(conn, client, plex, tmp_path):
    media = _disk(conn, tmp_path, "Media")
    archive = _disk(conn, tmp_path, "Archive")
    plex.add_section("1", "movie", ["/elsewhere/mine", media, archive])
    _set_state(conn, "Archive", "gone")

    plex_folders.settle(conn, client)

    assert plex.sections["1"].folders == ["/elsewhere/mine", media]
    assert _trash_due(conn)
    _set_state(conn, "Archive", "in_use")
    plex_folders.settle(conn, client)
    assert plex.sections["1"].folders == ["/elsewhere/mine", media, archive]


def test_a_gone_folder_that_plex_names_its_own_way_is_left_out(conn, client, plex, tmp_path):
    media = _disk(conn, tmp_path, "Media")
    archive = _disk(conn, tmp_path, "Archive", state="gone")
    theirs = ["/data/media", "/data/archive"]
    plex.add_section("1", "movie", theirs)
    decided = mapping.Decision(mapping.Library(), tuple(zip(theirs, (media, archive), strict=True)))
    insert_settings(
        conn,
        setup_plex_locations=json.dumps({"1": theirs}),
        plex_folders_decided=json.dumps(mapping.written({"1": decided})),
    )

    plex_folders.settle(conn, client)

    assert plex.sections["1"].folders == ["/data/media"]
    kept = conn.execute("SELECT plex_path FROM engine_root_folders WHERE path = ?", (archive,))
    assert kept.fetchone()[0] == "/data/archive"


def test_a_library_is_never_left_without_a_folder(conn, client, plex, tmp_path, caplog):
    archive = _disk(conn, tmp_path, "Archive", state="gone")
    plex.add_section("1", "movie", [archive])

    plex_folders.settle(conn, client)

    assert plex.sections["1"].folders == [archive]
    assert "not changed" not in caplog.text


def test_a_plex_that_refuses_is_asked_again_and_said_once(conn, client, plex, tmp_path, caplog):
    new = _disk(conn, tmp_path, "Garage", plex_path="/data/garage", library="1")
    plex.add_section("1", "movie", [new])
    plex.answers["PUT", f"{SERVER}/library/sections/1"] = (500, "")

    plex_folders.settle(conn, client)
    plex_folders.settle(conn, client)

    assert len([r for r in caplog.records if "library 1 not changed" in r.message]) == 1
    del plex.answers["PUT", f"{SERVER}/library/sections/1"]
    plex_folders.settle(conn, client)
    assert plex.sections["1"].folders == [new, "/data/garage"]
