"""What setup tells an admin, read from the database as an install leaves it."""

from __future__ import annotations

import json
import os
from datetime import timedelta

import pytest

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.engine import config_store
from mediaman.domain.engine.importing.run import mark_root
from mediaman.domain.engine.library import presence, store
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.domain.setup import state
from mediaman.shared.time import now_utc
from tests.helpers.factories import insert_media_item, insert_settings

NOW = "2026-01-01T12:00:00+00:00"


@pytest.fixture(autouse=True)
def _no_delete_roots(monkeypatch):
    monkeypatch.delenv("MEDIAMAN_DELETE_ROOTS", raising=False)


def _plex(conn, *ticked):
    insert_settings(
        conn,
        plex_url="http://plex.example:32400",
        plex_token="sealed",
        plex_libraries=json.dumps(list(ticked)),
    )


def _library(conn, library, kind, folder):
    """A library mediaman files into *folder*; the folder need not be on this disk."""
    root = next((r["id"] for r in store.list_root_folders(conn) if r["path"] == folder), None)
    if root is None:
        root = store.add_root_folder(conn, kind, folder, NOW)
    config_store.set_library_settings(conn, library, kind=kind, root_folder_id=root)


def _came_over(conn, app, *, finished=True):
    kind = {"sonarr": "series", "radarr": "movie"}[app]
    conn.execute("INSERT INTO arr_id_map VALUES (?, ?, 1, 1)", (app, kind))
    if not finished:
        line = f'actor=amy ip=- {{"apps": ["{app}"]}}'
        conn.execute(
            "INSERT INTO audit_log (media_item_id, action, detail, created_at, actor)"
            " VALUES ('', 'sec:migrate.arr_started', ?, ?, 'amy')",
            (line, NOW),
        )
    conn.commit()


def _arr_saved(conn, app):
    insert_settings(conn, **{f"{app}_url": "http://arr.example", f"{app}_api_key": "sealed"})


def _read(conn, source=None):
    return state.read_state(conn, "amy", source)


def _nothing(conn):
    pass


def _ticked_nothing(conn):
    _plex(conn)


def _no_folder_yet(conn):
    _plex(conn, "1", "2")


def _one_folder(conn):
    _plex(conn, "1", "2")
    _library(conn, "1", "movie", "/media/films")


def _moved(conn):
    _one_folder(conn)
    _came_over(conn, "sonarr")
    _came_over(conn, "radarr")


def _moved_halfway(conn):
    _one_folder(conn)
    _came_over(conn, "sonarr", finished=False)


@pytest.mark.parametrize(
    ("install", "source", "plex", "library"),
    [
        (_nothing, None, "none", ("ask", [])),
        (_ticked_nothing, None, "no_libraries", ("ask", [])),
        (_no_folder_yet, None, "no_folders", ("ask", [])),
        (_one_folder, None, "ok", ("ask", [])),
        (_one_folder, "empty", "ok", ("empty", [])),
        (_one_folder, "plex", "ok", ("plex", [])),
        (_one_folder, "plex_pending", "ok", ("reading", [])),
        (_moved, "arr", "ok", ("arr", ["sonarr", "radarr"])),
        (_moved_halfway, None, "ok", ("partly", [])),
    ],
)
def test_an_install_set_up_halfway_is_shown_as_far_as_it_got(conn, install, source, plex, library):
    install(conn)

    got = _read(conn, source)

    assert got["plex"]["state"] == plex
    assert (got["library"]["state"], got["library"]["apps"]) == library


@pytest.mark.parametrize(
    ("install", "source", "due"),
    [
        (_nothing, None, False),
        (_no_folder_yet, None, False),
        (_one_folder, None, True),
        (_moved_halfway, None, True),
        (_one_folder, "plex_pending", True),
        (_one_folder, "plex", False),
        (_one_folder, "empty", False),
        (_moved, "arr", False),
    ],
)
def test_finishing_reads_plex_only_where_the_library_is_not_known(conn, install, source, due):
    install(conn)

    assert state.reading_due(conn, source) is due


def test_one_app_brought_over_still_leaves_plex_to_be_read(conn):
    _one_folder(conn)
    _came_over(conn, "radarr")

    assert state.reading_due(conn, "arr") is True


def test_an_empty_library_folder_is_named_until_someone_says_its_disk_is_connected(
    conn, tmp_path, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    (tmp_path / "films").mkdir()
    _library(conn, "1", "movie", str(tmp_path / "films"))
    presence.note_seen(conn, mark_root)
    [root] = store.list_root_folders(conn)

    assert _read(conn)["asks"] == [{"id": root["id"], "path": root["path"], "warning": ""}]
    insert_media_item(conn, id="t", file_path=f"{root['path']}/Film/film.mkv")
    assert "Plex still lists 1 title in this folder" in _read(conn)["asks"][0]["warning"]
    presence.say_connected(conn, root["path"], mark_root)
    assert _read(conn)["asks"] == []


def test_a_library_that_was_used_and_is_now_empty_and_unmarked_is_asked_about_too(
    conn, tmp_path, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    show = tmp_path / "films" / "Film"
    show.mkdir(parents=True)
    _library(conn, "1", "movie", str(tmp_path / "films"))
    presence.note_seen(conn, mark_root)
    show.rmdir()
    (tmp_path / "films" / presence.MARKER).unlink()

    assert [a["path"] for a in _read(conn)["asks"]] == [str(tmp_path / "films")]


def test_neither_plex_nor_a_disk_is_asked(conn, monkeypatch):
    _moved(conn)
    _arr_saved(conn, "sonarr")

    def asked(*_args, **_kwargs):
        raise AssertionError("asked")

    monkeypatch.setattr(PlexClient, "__init__", asked)
    monkeypatch.setattr(os.path, "isdir", asked)

    assert _read(conn, "arr")["plex"]["state"] == "ok"


@pytest.mark.parametrize(
    ("folders", "roots", "told", "line"),
    [
        (("/media/films", "/media/tv"), None, "none", "/media/films:/media/tv"),
        (("/media/films", "/media/tv"), "/media/films", "some", "/media/films:/media/tv"),
        (("/media/films", "/media/tv/shows"), "/media/films:/media/tv", "ok", None),
        # A root nothing may be deleted under stops every deletion, so it is not kept.
        (("/media/films", "/media/tv"), "/media:/media/films", "none", "/media/films:/media/tv"),
        (("/media", "/films"), None, "cannot", None),
        (("/srv/a:b", "/media/tv"), None, "cannot", None),
    ],
)
def test_permission_to_delete_names_the_line_that_covers_every_library(
    conn, monkeypatch, folders, roots, told, line
):
    if roots:
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", roots)
    _plex(conn, "1", "2")
    for library, folder in zip(("1", "2"), folders, strict=True):
        _library(conn, library, "movie", folder)

    assert _read(conn)["delete"] == {
        "state": told,
        "line": line and f"MEDIAMAN_DELETE_ROOTS: {line}",
    }


def _asked(conn, username, tmdb_id, at, done=None):
    conn.execute(
        "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at, done_at)"
        " SELECT id, 'movie', ?, ?, ? FROM admin_users WHERE username = ?",
        (tmdb_id, at, done, username),
    )
    conn.commit()


def test_the_first_title_is_this_persons_oldest_still_coming_or_just_arrived(conn):
    for name in ("amy", "bob"):
        create_user(conn, name, "x", enforce_policy=False)
    for tmdb_id in (1, 2, 3, 4):
        store.add_movie(conn, tmdb_id=tmdb_id, title=f"Film {tmdb_id}", year=2019, now=NOW)
    long_ago = (now_utc() - timedelta(days=3)).isoformat()
    _asked(conn, "bob", 1, "2026-01-01T00:00:00+00:00")
    _asked(conn, "amy", 2, "2026-01-02T00:00:00+00:00", done=long_ago)
    _asked(conn, "amy", 3, "2026-01-03T00:00:00+00:00", done=now_utc().isoformat())
    _asked(conn, "amy", 4, "2026-01-04T00:00:00+00:00")

    assert _read(conn)["first"] == {
        "key": "movie-3",
        "kind": "movie",
        "title": "Film 3",
        "year": 2019,
        "poster_url": None,
    }


def test_the_old_apps_are_told_of_only_while_their_settings_are_saved(conn):
    _came_over(conn, "sonarr")
    assert _read(conn)["old"] is None

    _arr_saved(conn, "sonarr")
    assert _read(conn)["old"] == {"state": "left", "apps": ["sonarr"], "title": None}

    _arr_saved(conn, "radarr")
    assert _read(conn)["old"] == {"state": "in", "apps": ["radarr"], "title": None}


def test_a_swap_still_waiting_on_an_old_app_is_named(conn):
    _came_over(conn, "sonarr")
    _arr_saved(conn, "sonarr")
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id, step,"
        " download_id, pressed_at, updated_at)"
        " VALUES ('1', 'amy', 'Small Hours', '1', 'sonarr', 1, 'downloading', 'x', ?, ?)",
        (NOW, NOW),
    )
    conn.commit()

    assert _read(conn)["old"] == {"state": "swap", "apps": ["sonarr"], "title": "Small Hours"}


def test_email_and_address_are_told_once_they_would_work(conn):
    insert_settings(conn, mail_provider="smtp", smtp_from_address="mediaman@example.org")
    insert_settings(conn, overview_hidden=json.dumps(["delete", "nonsense"]))
    got = _read(conn)
    assert (got["email"], got["address"], got["hidden"]) == (None, None, ["delete"])

    insert_settings(conn, smtp_host="mail.example.org", base_url="http://media.example:8282")
    got = _read(conn)
    assert (got["email"], got["address"]) == (
        "mediaman@example.org",
        "http://media.example:8282",
    )


def test_the_library_says_whether_mediaman_holds_a_file_of_anything(conn):
    _one_folder(conn)
    assert _read(conn, "plex")["library"]["held"] is False

    movie = store.add_movie(conn, tmdb_id=1, title="Harbour Lights", now=NOW)
    assert _read(conn, "plex")["library"]["held"] is False
    store.add_movie_file(conn, movie, "Harbour Lights (2019)/film.mkv", NOW)

    assert _read(conn, "plex")["library"]["held"] is True


def test_the_library_counts_the_libraries_no_reading_has_held(conn):
    _one_folder(conn)
    assert _read(conn, "plex")["library"]["unread"] == 0

    insert_settings(conn, setup_read_libraries="[]")

    assert _read(conn, "plex")["library"]["unread"] == 1
