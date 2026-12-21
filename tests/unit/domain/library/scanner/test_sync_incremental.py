"""A library sync reads only what changed in Plex, and stores what a full one would."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from plexapi.exceptions import BadRequest

from mediaman.domain.library.scanner import engine as engine_module
from mediaman.domain.library.scanner._sync_library import MARKS_KEY, mark_replaced
from mediaman.domain.library.scanner.engine import ScanEngine
from mediaman.platform.db import init_db
from mediaman.web.repository.watch_progress import save_progress
from tests.helpers.plex_library import PlexLibraryReads

T0 = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)
OLD = T0 - timedelta(days=400)
# Enough titles that a removal is not taken for a Plex that answered short.
_MORE_FILMS = [f"f{n}" for n in range(6)]
_MORE_SHOWS = ["E", "F", "G", "H", "I", "J"]
_TABLES = (
    "media_items",
    "scheduled_actions",
    "pruned_keeps",
    "pruned_watches",
    "pruned_show_seasons",
)


def _movie(key, title=None, updated=OLD, tmdb_id=None):
    return {
        "plex_rating_key": key,
        "title": title or f"Film {key}",
        "added_at": OLD,
        "updated_at": updated,
        "file_path": f"/media/films/{key}.mkv",
        "file_size_bytes": 10,
        "poster_path": "",
        "tracked_files": [{"path": f"/media/films/{key}.mkv", "size": 10}],
        "tmdb_id": tmdb_id,
    }


def _season(show, number, episodes, added=OLD):
    key = f"{show}{number}"
    folder = f"/media/tv/{show}/Season {number}"
    return {
        "plex_rating_key": key,
        "title": f"Show {show}",
        "show_title": f"Show {show}",
        "season_number": number,
        "added_at": added,
        "updated_at": OLD,
        "file_path": folder,
        "file_size_bytes": 5 * episodes,
        "poster_path": "",
        "episode_count": episodes,
        "episodes": [
            {"key": f"{key}e{n}", "number": n, "path": f"{folder}/E{n}.mkv"}
            for n in range(1, episodes + 1)
        ],
        "show_rating_key": show,
        "is_anime": False,
        "year": None,
        "tmdb_id": None,
        "tvdb_id": None,
        "tracked_files": [
            {"path": f"{folder}/E{n}.mkv", "size": 5} for n in range(1, episodes + 1)
        ],
    }


class _Plex(PlexLibraryReads):
    """A films library "1" and a shows library "2"; *plays* holds when each key was watched."""

    def __init__(self, films, seasons, plays=None):
        self.films, self.seasons, self.plays = films, seasons, dict(plays or {})
        self.reads: list[list[str]] = []
        self.listed_films = 0

    def get_movie_items(self, library_id):
        return list(self.films) if library_id == "1" else []

    def get_show_seasons(self, library_id):
        return list(self.seasons) if library_id == "2" else []

    def get_watch_history(self, key):
        return [{"viewed_at": self.plays[key]}] if key in self.plays else []

    get_season_watch_history = get_watch_history

    def list_movie_keys(self, library_id):
        self.listed_films += 1
        return super().list_movie_keys(library_id)

    def read_movies(self, library_id, keys):
        self.reads.append(list(keys))
        return super().read_movies(library_id, keys)

    def read_shows(self, library_id, keys):
        self.reads.append(list(keys))
        return super().read_shows(library_id, keys)


def _sync(conn, plex, *, full=False, **engine):
    return ScanEngine(
        conn=conn,
        plex_client=plex,
        library_ids=["1", "2"],
        library_types={"1": "movie", "2": "show"},
        library_titles={"1": "Films", "2": "TV"},
        secret_key="k",
        **engine,
    ).sync_library(full=full)


def _rows(conn):
    return {
        table: sorted(tuple(row) for row in conn.execute(f"SELECT * FROM {table}"))
        for table in _TABLES
    }


def _ids(conn):
    return {row[0] for row in conn.execute("SELECT id FROM media_items")}


def _unchanged():
    # m6 and m7 are two copies of one film.
    films = [_movie(key) for key in _MORE_FILMS] + [_movie(k, tmdb_id=77) for k in ("m6", "m7")]
    return films, [_season(show, 1, 1) for show in _MORE_SHOWS]


def _library_before():
    films, seasons = _unchanged()
    films += [_movie(key) for key in ("m1", "m2", "m3", "m5")]
    seasons += [_season("A", 1, 2), _season("A", 2, 3), _season("B", 1, 1), _season("D", 1, 0)]
    return films, seasons


def _change(plex, now):
    """Add, change and remove a film, a show and an episode, and watch a film and a season."""
    films, seasons = _unchanged()
    plex.films = [
        *films,
        _movie("m1"),
        _movie("m2", title="Film m2, recut", updated=now),
        _movie("m5"),
        {**_movie("m4"), "added_at": now},
    ]
    plex.seasons = [
        *seasons,
        _season("A", 1, 3, added=now),  # an episode added
        _season("A", 2, 2),  # an episode removed
        _season("C", 1, 2, added=now),  # a show added; show B removed
        _season("D", 1, 0),
    ]
    plex.plays = {"m1": now, "A2": now, "m6": now}


@pytest.fixture
def two_libraries(tmp_path, freezer):
    """The same Plex synced in full into two databases, then changed."""
    freezer.move_to(T0)
    conns = [init_db(str(tmp_path / f"{name}.db")) for name in ("incremental", "full")]
    plexes = [_Plex(*_library_before()) for _ in conns]
    for conn, plex in zip(conns, plexes, strict=True):
        _sync(conn, plex)
    freezer.tick(timedelta(minutes=30))
    for plex in plexes:
        _change(plex, datetime.now(UTC))
        plex.reads.clear()
    freezer.tick(timedelta(minutes=30))
    yield conns, plexes
    for conn in conns:
        conn.close()


def test_an_incremental_sync_stores_what_a_full_one_does(two_libraries):
    (incremental, full), (plex, full_plex) = two_libraries
    full.execute("DELETE FROM settings WHERE key = ?", (MARKS_KEY,))
    full.commit()

    _sync(incremental, plex)
    _sync(full, full_plex)

    assert _rows(incremental) == _rows(full)
    assert not {"m5", "m7", "D"} & {key for page in plex.reads for key in page}


def test_what_plex_removed_is_gone_and_what_it_added_is_there_after_the_next_sync(
    two_libraries,
):
    (conn, _), (plex, _) = two_libraries

    _sync(conn, plex)

    more = {*_MORE_FILMS, "m6", "m7", *(f"{show}1" for show in _MORE_SHOWS)}
    assert _ids(conn) == {"m1", "m2", "m4", "m5", "A1", "A2", "C1", "D1", *more}
    counts = dict(conn.execute("SELECT id, episode_count FROM media_items WHERE id LIKE 'A%'"))
    assert counts == {"A1": 3, "A2": 2}


def test_a_sync_after_one_that_changed_nothing_reads_no_title_and_lists_no_film(tmp_path, freezer):
    freezer.move_to(T0)
    conn = init_db(str(tmp_path / "db"))
    plex = _Plex(*_library_before(), plays={"m1": OLD})
    _sync(conn, plex)
    plex.reads.clear()
    plex.listed_films = 0
    freezer.tick(timedelta(minutes=1))

    summary = _sync(conn, plex)

    assert (plex.reads, plex.listed_films, summary["removed"]) == ([], 0, 0)


@pytest.fixture
def synced(tmp_path, freezer):
    freezer.move_to(T0)
    conn = init_db(str(tmp_path / "db"))
    plex = _Plex(*_library_before())
    _sync(conn, plex)
    plex.reads.clear()
    yield conn, plex
    conn.close()


def _read(plex):
    return {key for page in plex.reads for key in page}


def test_a_library_is_read_whole_again_a_day_after_it_last_was(synced, freezer):
    conn, plex = synced
    freezer.tick(timedelta(hours=23))
    _sync(conn, plex)
    assert _read(plex) == set()

    freezer.tick(timedelta(hours=1))
    _sync(conn, plex)

    everything = {"m1", "m2", "m3", "m5", "m6", "m7", "A", "B", "D", *_MORE_FILMS, *_MORE_SHOWS}
    assert _read(plex) == everything


def test_a_sync_asked_for_in_full_reads_every_library_whole_at_once(synced, freezer):
    conn, plex = synced
    freezer.tick(timedelta(minutes=1))
    _sync(conn, plex)
    assert _read(plex) == set()

    _sync(conn, plex, full=True)

    everything = {"m1", "m2", "m3", "m5", "m6", "m7", "A", "B", "D", *_MORE_FILMS, *_MORE_SHOWS}
    assert _read(plex) == everything


def test_a_library_plex_holds_another_under_the_same_id_is_read_whole(synced, freezer):
    conn, plex = synced
    freezer.tick(timedelta(minutes=1))

    _sync(conn, plex, library_uuids={"1": "made-again"})

    assert _read(plex) == {"m1", "m2", "m3", "m5", "m6", "m7", *_MORE_FILMS}


def test_a_library_is_read_whole_when_plex_refuses_the_filter_on_changes(synced, freezer):
    conn, plex = synced
    plex.changed_keys = MagicMock(side_effect=BadRequest("(400) bad_request"))
    freezer.tick(timedelta(minutes=1))

    _sync(conn, plex)

    everything = {"m1", "m2", "m3", "m5", "m6", "m7", "A", "B", "D", *_MORE_FILMS, *_MORE_SHOWS}
    assert _read(plex) == everything


def _since(conn, library_id):
    stored = conn.execute("SELECT value FROM settings WHERE key = ?", (MARKS_KEY,)).fetchone()
    return json.loads(stored[0])[library_id]["since"]


def test_a_change_made_while_plex_withheld_the_watch_history_is_read_once_it_gives_it(
    synced, freezer
):
    conn, plex = synced
    freezer.tick(timedelta(minutes=10))
    plex.films = [_movie("m1"), _movie("m2", title="Recut", updated=datetime.now(UTC))]
    plex.films += [_movie("m3"), _movie("m5"), *_unchanged()[0]]
    plex.get_watch_history = MagicMock(side_effect=requests.ConnectionError("Plex went away"))
    since = _since(conn, "1")
    freezer.tick(timedelta(minutes=10))
    _sync(conn, plex)
    assert _since(conn, "1") == since

    del plex.get_watch_history
    freezer.tick(timedelta(minutes=10))
    _sync(conn, plex)

    assert conn.execute("SELECT title FROM media_items WHERE id = 'm2'").fetchone()[0] == "Recut"


def test_a_title_that_failed_to_store_is_read_again_next_time(synced, freezer, monkeypatch):
    conn, plex = synced
    freezer.tick(timedelta(minutes=10))
    plex.films = [_movie("m1"), _movie("m2", title="Recut", updated=datetime.now(UTC))]
    plex.films += [_movie("m3"), _movie("m5"), *_unchanged()[0]]
    upsert = engine_module._phase_upsert_item

    def fails_once(conn, f, *args):
        monkeypatch.setattr(engine_module, "_phase_upsert_item", upsert)
        raise ValueError("bad record")

    monkeypatch.setattr(engine_module, "_phase_upsert_item", fails_once)
    freezer.tick(timedelta(minutes=10))
    assert _sync(conn, plex)["errors"] == 1

    freezer.tick(timedelta(hours=1))
    _sync(conn, plex)

    assert conn.execute("SELECT title FROM media_items WHERE id = 'm2'").fetchone()[0] == "Recut"


class _UndatedPlex(_Plex):
    """A Plex that dates no change: what changed shows only in what it lists."""

    def changed_keys(self, library_id, *, shows, since):
        return set()


def test_an_episode_plex_dropped_without_dating_it_is_gone_after_the_next_sync(tmp_path, freezer):
    freezer.move_to(T0)
    conn = init_db(str(tmp_path / "db"))
    plex = _UndatedPlex(*_library_before())
    _sync(conn, plex)
    plex.seasons = [_season("A", 2, 2) if s["plex_rating_key"] == "A2" else s for s in plex.seasons]
    freezer.tick(timedelta(minutes=1))

    _sync(conn, plex)

    assert conn.execute("SELECT episode_count FROM media_items WHERE id = 'A2'").fetchone()[0] == 2


def _last_watched(conn, key):
    row = conn.execute("SELECT last_watched_at FROM media_items WHERE id = ?", (key,)).fetchone()
    return row[0]


def test_a_film_played_in_mediaman_since_the_last_sync_is_watched_after_the_next(synced, freezer):
    conn, plex = synced
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at, role)"
        " VALUES ('aoife', '', '2026-01-01T00:00:00+00:00', 'viewer')"
    )
    freezer.tick(timedelta(minutes=10))
    played = datetime.now(UTC)
    save_progress(
        conn,
        username="aoife",
        rating_key="m5",
        media_item_id="m5",
        show_rating_key=None,
        position_s=6000.0,
        duration_s=6000.0,
        played_s=6000.0,
        now=played,
    )
    freezer.tick(timedelta(minutes=10))

    _sync(conn, plex)

    assert _last_watched(conn, "m5") == played.isoformat()


def test_a_film_part_watched_on_plex_since_the_last_sync_is_watched_after_the_next(synced, freezer):
    conn, plex = synced
    freezer.tick(timedelta(minutes=10))
    played = datetime.now(UTC)
    on_deck = SimpleNamespace(type="movie", ratingKey="m5", viewOffset=60_000, lastViewedAt=played)
    plex.server = MagicMock(**{"library.sectionByID.return_value.onDeck.return_value": [on_deck]})
    freezer.tick(timedelta(minutes=10))

    _sync(conn, plex)

    assert _last_watched(conn, "m5") == played.isoformat()


def test_a_film_plex_did_not_give_when_asked_is_asked_for_again_next_time(synced, freezer):
    conn, plex = synced
    freezer.tick(timedelta(minutes=10))
    plex.films = [_movie("m2", title="Recut", updated=datetime.now(UTC))] + [
        f for f in plex.films if f["plex_rating_key"] != "m2"
    ]
    read_movies = plex.read_movies
    plex.read_movies = lambda library_id, keys: [
        m for m in read_movies(library_id, keys) if m["plex_rating_key"] != "m2"
    ]
    freezer.tick(timedelta(minutes=10))
    _sync(conn, plex)
    del plex.read_movies

    freezer.tick(timedelta(hours=1))
    _sync(conn, plex)

    assert conn.execute("SELECT title FROM media_items WHERE id = 'm2'").fetchone()[0] == "Recut"


def test_an_episode_plex_replaced_without_dating_it_is_stored_after_the_next_sync(
    tmp_path, freezer
):
    freezer.move_to(T0)
    conn = init_db(str(tmp_path / "db"))
    plex = _UndatedPlex(*_library_before())
    _sync(conn, plex)
    replaced = _season("A", 2, 3)
    replaced["episodes"][2] = {**replaced["episodes"][2], "key": "A2e3-again"}
    plex.seasons = [replaced if s["plex_rating_key"] == "A2" else s for s in plex.seasons]
    freezer.tick(timedelta(minutes=1))

    _sync(conn, plex)

    stored = conn.execute("SELECT episode_keys FROM media_items WHERE id = 'A2'").fetchone()[0]
    assert "A2e3-again" in stored


def test_a_film_removed_from_plex_is_gone_even_when_another_film_waits_to_be_stored(
    synced, freezer, monkeypatch
):
    conn, plex = synced
    plex.films = [*plex.films, _movie("y1")]
    upsert = engine_module._phase_upsert_item

    def fails_once(conn, f, *args):
        monkeypatch.setattr(engine_module, "_phase_upsert_item", upsert)
        raise ValueError("bad record")

    monkeypatch.setattr(engine_module, "_phase_upsert_item", fails_once)
    freezer.tick(timedelta(minutes=10))
    assert _sync(conn, plex)["errors"] == 1
    plex.films = [f for f in plex.films if f["plex_rating_key"] != "m1"]
    freezer.tick(timedelta(minutes=10))

    _sync(conn, plex)

    ids = _ids(conn)
    assert "m1" not in ids
    assert "y1" in ids


@pytest.fixture
def undated(synced):
    """The synced libraries, whose Plex now dates no change."""
    conn, plex = synced
    plex.__class__ = _UndatedPlex
    return conn, plex


def _replace_file(plex, key, size):
    """Plex now holds a bigger file for film or season *key*, and dates nothing as changed."""
    for item in plex.films + plex.seasons:
        if item["plex_rating_key"] == key:
            item["file_size_bytes"] = size


def _size(conn, key):
    return conn.execute("SELECT file_size_bytes FROM media_items WHERE id = ?", (key,)).fetchone()[
        0
    ]


def _mark(conn, **ids):
    mark_replaced(conn, show=ids.pop("show", False), tvdb_id=None, library_id=None, **ids)
    conn.commit()


def test_a_replaced_title_is_found_in_its_library_named_as_text(synced):
    conn, _ = synced
    conn.execute("UPDATE media_items SET tmdb_id = 55 WHERE id = 'm3'")
    found = [
        mark_replaced(conn, show=False, tmdb_id=55, tvdb_id=None, library_id=library)
        for library in ("1", "2", "abc")
    ]
    assert found == [1, 0, 0]


def test_a_film_whose_file_was_replaced_is_read_on_the_next_sync_though_plex_dated_no_change(
    undated, freezer
):
    conn, plex = undated
    conn.execute("UPDATE media_items SET tmdb_id = 55 WHERE id = 'm3'")
    _replace_file(plex, "m3", 999)
    _replace_file(plex, "m5", 999)
    _mark(conn, tmdb_id=55)
    freezer.tick(timedelta(minutes=11))

    _sync(conn, plex)

    assert (_read(plex), _size(conn, "m3"), _size(conn, "m5")) == ({"m3"}, 999, 10)


def test_a_show_whose_file_was_replaced_is_read_on_the_next_sync_though_plex_dated_no_change(
    undated, freezer
):
    conn, plex = undated
    conn.execute("UPDATE media_items SET tmdb_id = 66 WHERE show_rating_key = 'A'")
    _replace_file(plex, "A1", 999)
    _replace_file(plex, "B1", 999)
    _mark(conn, tmdb_id=66, show=True)
    freezer.tick(timedelta(minutes=11))

    _sync(conn, plex)

    assert (_read(plex), _size(conn, "A1"), _size(conn, "B1")) == ({"A"}, 999, 5)


def test_a_replaced_file_is_read_once_and_not_before_plex_has_had_time_to_scan(undated, freezer):
    conn, plex = undated
    conn.execute("UPDATE media_items SET tmdb_id = 55 WHERE id = 'm3'")
    _mark(conn, tmdb_id=55)
    freezer.tick(timedelta(minutes=2))
    _sync(conn, plex)
    assert _read(plex) == set()

    freezer.tick(timedelta(minutes=10))
    _sync(conn, plex)
    assert _read(plex) == {"m3"}

    plex.reads.clear()
    freezer.tick(timedelta(minutes=1))
    _sync(conn, plex)
    assert _read(plex) == set()


def test_a_replaced_file_marked_while_a_sync_ran_is_still_marked_after_it(undated, freezer):
    conn, plex = undated
    conn.execute("UPDATE media_items SET tmdb_id = 55 WHERE id = 'm3'")
    _mark(conn, tmdb_id=55)
    freezer.tick(timedelta(minutes=11))
    read_movies = plex.read_movies

    def read_and_mark(library_id, keys):
        freezer.tick(timedelta(seconds=30))
        _mark(conn, tmdb_id=55)
        return read_movies(library_id, keys)

    plex.read_movies = read_and_mark
    _sync(conn, plex)
    del plex.read_movies
    plex.reads.clear()

    freezer.tick(timedelta(minutes=11))
    _sync(conn, plex)

    assert _read(plex) == {"m3"}
