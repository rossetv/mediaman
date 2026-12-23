"""What mediaman deleted is gone while Plex still lists it, until its file is there again."""

from __future__ import annotations

import json
import shutil
from datetime import timedelta

import pytest
import requests

from mediaman.platform.db import init_db
from mediaman.shared.audit import log_audit
from tests.helpers.factories import insert_settings
from tests.unit.domain.library.scanner.test_sync_incremental import (
    OLD,
    T0,
    _ids,
    _movie,
    _Plex,
    _season,
    _sync,
)


@pytest.fixture
def home(tmp_path, freezer):
    """A film and a season beside other titles, each library in a folder of its own."""
    freezer.move_to(T0)
    conn = init_db(str(tmp_path / "m.db"))
    folders = {"1": tmp_path / "films", "2": tmp_path / "tv"}
    insert_settings(
        conn, disk_thresholds=json.dumps({k: {"path": str(v)} for k, v in folders.items()})
    )
    films = [_movie(key) for key in ("m1", *(f"f{n}" for n in range(6)))]
    seasons = [_season(show, 1, 2) for show in "ABCDEFG"]
    for item in (*films, *seasons):
        show = item.get("show_rating_key")
        folder = folders["2"] / show / "Season 1" if show else folders["1"] / item["title"]
        folder.mkdir(parents=True)
        item["file_path"] = str(folder)
        item["tracked_files"] = [
            {"path": str(folder / entry["path"].rsplit("/", 1)[-1]), "size": 5}
            for entry in item["tracked_files"]
        ]
        for episode, entry in zip(item.get("episodes", ()), item["tracked_files"], strict=False):
            episode["path"] = entry["path"]
    home = _Home(conn, _Plex(films, seasons), folders, freezer)
    home.put(*films, *seasons)
    return home


class _Home:
    def __init__(self, conn, plex, folders, freezer):
        self.conn, self.plex, self.folders, self.freezer = conn, plex, folders, freezer
        self.gone = [plex.films[0], plex.seasons[0]]

    def put(self, *items):
        for item in items:
            for entry in item["tracked_files"]:
                open(entry["path"], "w").close()

    def delete(self, *, stored=False):
        """Delete the film m1 and season A1, whose folders stay, empty; *stored*: a sync that ran
        across it wrote their rows again."""
        for item in self.gone:
            shutil.rmtree(item["file_path"])
            (self.folders["1"] / "Film m1").mkdir(exist_ok=True)
            (self.folders["2"] / "A" / "Season 1").mkdir(parents=True, exist_ok=True)
        for key in ("m1", "A1"):
            log_audit(self.conn, key, "deleted", "Deleted")
            if not stored:
                self.conn.execute("DELETE FROM media_items WHERE id = ?", (key,))
        self.conn.commit()

    def fetch_again(self):
        """Put another release of each in its place; Plex gives it under the key it had."""
        for item in self.gone:
            for entry in item["tracked_files"]:
                entry["path"] = entry["path"].replace(".mkv", ".Another.Release.mkv")
            for episode, entry in zip(
                item.get("episodes", ()), item["tracked_files"], strict=False
            ):
                episode["path"] = entry["path"]
        self.put(*self.gone)

    def sync(self, minutes=1):
        self.freezer.tick(timedelta(minutes=minutes))
        _sync(self.conn, self.plex)
        return _ids(self.conn) & {"m1", "A1"}


@pytest.mark.parametrize("stored", [False, True], ids=["not stored", "stored by a sync meanwhile"])
def test_what_was_deleted_stays_away_until_its_file_is_back(home, stored):
    assert home.sync() == {"m1", "A1"}
    home.delete(stored=stored)

    assert home.sync() == set()
    assert home.sync(minutes=10) == set()

    # Put there again, by whomever: Plex lists it by the same key.
    home.put(*home.gone)
    assert home.sync() == {"m1", "A1"}


@pytest.mark.parametrize("left", ["nothing", "the title's own folder"])
def test_a_library_folder_that_holds_nothing_else_proves_nothing(home, left):
    home.sync()
    home.delete(stored=True)
    for folder, own in ((home.folders["1"], "Film m1"), (home.folders["2"], "A")):
        for each in folder.iterdir():
            if left == "nothing" or each.name != own:
                shutil.rmtree(each)

    assert home.sync() == {"m1", "A1"}


def test_a_title_fetched_again_under_its_key_stays_while_its_file_is_replaced(home, monkeypatch):
    home.sync()
    home.delete()
    home.put(*home.gone)
    home.freezer.tick(timedelta(hours=1))
    for item in home.gone:
        item["added_at"] = OLD + timedelta(days=500)
    assert home.sync() == {"m1", "A1"}
    for item in home.gone:
        shutil.rmtree(item["file_path"])

    assert home.sync() == {"m1", "A1"}


@pytest.mark.parametrize("stored", [False, True], ids=["not stored", "stored by a sync meanwhile"])
@pytest.mark.parametrize("between", [0, 3], ids=["at once", "after syncs"])
def test_a_title_fetched_again_as_another_file_is_back_under_its_old_key(home, stored, between):
    home.sync()
    home.delete(stored=stored)
    for _ in range(between):
        assert home.sync() == set()

    home.fetch_again()

    home.sync()
    assert home.sync() == {"m1", "A1"}
    # The weekly read of everything, and the quiet minutes after it.
    assert home.sync(minutes=8 * 24 * 60) == {"m1", "A1"}
    assert home.sync() == {"m1", "A1"}


def test_only_what_was_deleted_is_read_again_while_plex_still_lists_it(home):
    home.sync()
    home.delete()
    home.sync()
    home.plex.reads.clear()

    assert home.sync() == set()

    assert sorted({key for keys in home.plex.reads for key in keys}) == ["A", "m1"]


def _many_deleted(home, count):
    """*count* films deleted long ago, all in Plex's trash still."""
    films = []
    for n in range(count):
        film = _movie(f"g{n}")
        folder = home.folders["1"] / film["title"]
        film["file_path"] = str(folder)
        film["tracked_files"] = [{"path": str(folder / f"g{n}.mkv"), "size": 5}]
        log_audit(home.conn, f"g{n}", "deleted", "Deleted")
        films.append(film)
    home.conn.commit()
    home.plex.films += films
    return films


def test_a_pile_of_deleted_titles_is_asked_about_a_page_at_a_time_and_none_for_ever(home):
    home.sync()
    films = _many_deleted(home, 250)
    home.sync()
    asked = []
    for _ in range(3):
        home.plex.reads.clear()
        home.sync()
        keys = [key for page in home.plex.reads for key in page if key.startswith("g")]
        assert 0 < len(keys) <= 100
        asked += keys
    assert len(set(asked)) == 250

    back = films[140]
    (home.folders["1"] / back["title"]).mkdir()
    home.put(back)
    for _ in range(3):
        home.sync()

    assert {key for key in _ids(home.conn) if key.startswith("g")} == {"g140"}


def test_a_deleted_title_plex_dates_a_change_of_is_asked_about_at_once(home):
    home.sync()
    films = _many_deleted(home, 250)
    home.sync()
    for n in (20, 120, 220):
        (home.folders["1"] / films[n]["title"]).mkdir()
        home.put(films[n])
        films[n]["updated_at"] = T0 + timedelta(minutes=2)

    home.sync()

    assert {key for key in _ids(home.conn) if key.startswith("g")} == {"g20", "g120", "g220"}


def test_a_new_film_comes_in_though_plex_does_not_say_what_became_of_the_deleted(home, monkeypatch):
    home.sync()
    home.delete()
    read = home.plex.read_movies

    def refuses(library_id, keys):
        if "m1" in keys:
            raise requests.ReadTimeout("too slow")
        return read(library_id, keys)

    monkeypatch.setattr(home.plex, "read_movies", refuses)
    home.plex.films.append(_movie("n1"))

    assert home.sync() == set()

    assert "n1" in _ids(home.conn)


def test_a_film_removed_in_plex_goes_at_once_beside_one_in_its_trash(home):
    home.sync()
    home.delete()
    home.sync()
    home.plex.films = [film for film in home.plex.films if film["plex_rating_key"] != "f3"]

    home.sync()

    assert "f3" not in _ids(home.conn) and "f2" in _ids(home.conn)


def test_films_in_plex_s_trash_do_not_have_all_of_it_listed_each_minute(home):
    home.sync()
    home.delete()
    home.sync()
    before = home.plex.listed_films

    home.sync()

    assert home.plex.listed_films == before
