"""The engine's files that Plex holds under another title's id, as an admin is told of them."""

from __future__ import annotations

import pytest

from mediaman.domain.engine import config_store
from mediaman.domain.engine.library import plex_match, store
from mediaman.domain.library.scanner.repository.media_items import upsert_media_item
from tests.helpers.factories import insert_settings

NOW = "2026-03-01T12:00:00+00:00"
OLDER, NEWER = (7001, 9001), (7002, 9002)


@pytest.fixture
def root(conn):
    return store.add_root_folder(conn, "tv", "/tv", NOW)


def _show(conn, root, ids, year, folder, files=("one.mkv", "two.mkv")):
    show = store.add_series(
        conn, tmdb_id=ids[0], tvdb_id=ids[1], title="Harbour Lights", now=NOW, year=year,
        root_folder_id=root, path=folder,
    )  # fmt: skip
    for number, name in enumerate(files, 1):
        episode = store.add_episode(conn, show, 1, number)
        store.add_episode_file(conn, episode, f"Season 1/{name}", NOW)
    return [f"/tv/{folder}/Season 1/{name}" for name in files]


def _scanned(conn, ids, paths, *, key="200", year=2020):
    """What a scan stores of a season Plex lists with these files, under a show of these ids."""
    upsert_media_item(
        conn,
        item={
            "plex_rating_key": key, "title": "Harbour Lights", "show_title": "Harbour Lights",
            "season_number": 1, "show_rating_key": f"{key}0", "year": year,
            "tmdb_id": ids[0], "tvdb_id": ids[1], "file_path": paths[0].rsplit("/", 1)[0],
            "tracked_files": [{"path": p, "size": 1} for p in paths],
        },
        library_id="1", media_type="tv", import_date=NOW,
    )  # fmt: skip
    conn.commit()


def _found(conn):
    return [(m.ours, m.theirs) for m in plex_match.mismatches(conn)]


def test_a_show_plex_takes_for_another_is_found_until_plex_has_it_right(conn, root):
    files = _show(conn, root, OLDER, 2001, "Harbour Lights")
    _scanned(conn, NEWER, files[:1])
    _scanned(conn, NEWER, files[1:], key="201")

    assert set(_found(conn)) == {("Harbour Lights (2001)", "Harbour Lights (2020)")}

    _scanned(conn, OLDER, files[:1], year=2001)
    _scanned(conn, OLDER, files[1:], key="201", year=2001)
    assert _found(conn) == []


def test_a_show_mixed_into_another_that_has_its_own_files_is_told(conn, root):
    older = _show(conn, root, OLDER, 2001, "Harbour Lights")
    newer = _show(conn, root, NEWER, 2020, "Harbour Lights (2020) {tmdb-7002}")
    _scanned(conn, NEWER, [*newer, *older])

    assert _found(conn) == [("Harbour Lights (2001)", "Harbour Lights (2020)")]


@pytest.mark.parametrize(
    "ids",
    [(None, None), (None, 9001), (7001, None), (7777, 9001), (7001, 9999)],
    ids=["none", "an old agent's", "TMDB's alone", "one source moved it", "the other did"],
)
def test_ids_that_are_missing_or_agree_in_one_source_are_not_told(conn, root, ids):
    _scanned(conn, ids, _show(conn, root, OLDER, 2001, "Harbour Lights"))

    assert _found(conn) == []


def test_a_file_both_shows_are_said_to_have_is_not_told(conn, root):
    files = _show(conn, root, OLDER, 2001, "Harbour Lights")
    _show(conn, root, NEWER, 2020, "Harbour Lights")
    _scanned(conn, NEWER, files)

    assert _found(conn) == []


def test_a_season_plex_no_longer_lists_is_not_told(conn, root):
    _scanned(conn, NEWER, _show(conn, root, OLDER, 2001, "Harbour Lights"))
    conn.execute("UPDATE media_items SET unlisted = 1")

    assert _found(conn) == []


def test_a_film_plex_takes_for_another_is_told(conn):
    films = store.add_root_folder(conn, "movie", "/films", NOW)
    film = store.add_movie(
        conn, tmdb_id=31, title="Élan", now=NOW, year=1999, root_folder_id=films, path="Élan (1999)"
    )
    store.add_movie_file(conn, film, "Élan 1999.mkv", NOW)
    path = "/films/Élan (1999)/Élan 1999.mkv"
    upsert_media_item(
        conn,
        item={
            "plex_rating_key": "300", "title": "Elan", "year": 2019, "tmdb_id": 32,
            "file_path": path, "tracked_files": [{"path": path, "size": 1}],
        },
        library_id="2", media_type="movie", import_date=NOW,
    )  # fmt: skip

    assert _found(conn) == [("Élan (1999)", "Elan (2019)")]


def test_a_show_plex_takes_for_another_is_found_where_plex_names_the_folder_its_own_way(conn, root):
    files = _show(conn, root, OLDER, 2001, "Harbour Lights")
    config_store.set_library_settings(conn, "1", kind="tv", root_folder_id=root)
    insert_settings(conn, setup_plex_locations='{"1": ["/data/shows"]}')
    _scanned(conn, NEWER, [path.replace("/tv/", "/data/shows/") for path in files])

    [found] = plex_match.mismatches(conn)

    assert sorted(found.files) == files
    # Plex names the file it plays its own way too.
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("UPDATE engine_episode_files SET imported_from_grab_id = 1")
    assert plex_match.plays_another_title(
        conn, "200", "/data/shows/Harbour Lights/Season 1/one.mkv"
    )


def test_a_file_on_another_disk_than_its_shows_is_told(conn, root):
    other = store.add_root_folder(conn, "tv", "/flash/tv", NOW)
    _show(conn, root, OLDER, 2001, "Harbour Lights", files=("one.mkv",))
    conn.execute("UPDATE engine_episode_files SET root_folder_id = ?", (other,))
    _scanned(conn, NEWER, ["/flash/tv/Harbour Lights/Season 1/one.mkv"])

    assert _found(conn) == [("Harbour Lights (2001)", "Harbour Lights (2020)")]
