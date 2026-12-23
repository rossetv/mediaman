"""A video somebody else deleted from a connected disk is no longer held, and is not fetched
again; what an absent disk, a rename or work under way looks like changes nothing."""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.importing.run import mark_root
from mediaman.domain.engine.library import gone, on_disk, presence, store, wanted
from mediaman.domain.engine.live import reads
from tests.helpers.factories import insert_media_item, insert_scheduled_action

NOW = datetime.fromisoformat("2026-03-01T12:00:00+00:00")
ISO = NOW.isoformat()
FILMS = 40


def _below(file_row, profile):
    return True


class Home:
    """A film library and a TV library, with every recorded file on the disk."""

    def __init__(self, conn, tmp_path) -> None:
        self.conn = conn
        self.films, self.tv = tmp_path / "films", tmp_path / "tv"
        roots = {}
        for kind, folder in (("movie", self.films), ("tv", self.tv)):
            folder.mkdir()
            roots[kind] = store.add_root_folder(conn, kind, str(folder), ISO)
        self.movie_ids = {}
        for n in range(1, FILMS + 1):
            name = f"Film {n}"
            self.movie_ids[n] = store.add_movie(
                conn, tmdb_id=n, title=name, now=ISO, root_folder_id=roots["movie"], path=name
            )
            store.add_movie_file(
                conn, self.movie_ids[n], f"{name}.mkv", ISO, quality_resolution=480
            )
            self._write(self.film(n))
        self.show = store.add_series(
            conn, tmdb_id=500, title="Example Show", now=ISO, root_folder_id=roots["tv"],
            path="Example Show",
        )  # fmt: skip
        self.list_episodes(30)
        for row in store.list_episodes(conn, self.show):
            path = self.episode(row["episode_number"])
            store.add_episode_file(
                conn, row["id"], f"Season 01/{path.name}", ISO, quality_resolution=480
            )
            self._write(path)
        conn.commit()

    @staticmethod
    def _write(path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"video")

    def film(self, n: int):
        return self.films / f"Film {n}" / f"Film {n}.mkv"

    def episode(self, n: int):
        return self.tv / "Example Show" / "Season 01" / f"Example Show S01E{n:02}.mkv"

    def list_episodes(self, count: int) -> None:
        """The source lists the first season as *count* episodes long."""
        store.refresh_episodes(
            self.conn,
            self.show,
            [
                {"tmdb_episode_id": 1000 + n, "season_number": 1, "episode_number": n}
                for n in range(1, count + 1)
            ],
            ISO,
        )

    def held(self) -> set[int]:
        rows = self.conn.execute("SELECT tmdb_id FROM engine_movies WHERE file_id IS NOT NULL")
        return {r[0] for r in rows}

    def held_episodes(self) -> set[int]:
        rows = store.list_episodes(self.conn, self.show)
        return {r["episode_number"] for r in rows if r["file_id"] is not None}

    def look(self, *after: timedelta) -> None:
        """Look now, and again after each of these times."""
        at = NOW
        for wait in (timedelta(0), *after):
            at += wait
            gone.look_over(self.conn, at)


HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
ALL = set(range(1, FILMS + 1))


@pytest.fixture
def home(conn, tmp_path):
    return Home(conn, tmp_path)


def test_a_deleted_film_is_no_longer_held_nor_fetched_again(home, caplog):
    home.film(7).unlink()

    with caplog.at_level(logging.INFO, logger=gone.__name__):
        home.look(HOUR)

    assert home.held() == ALL - {7}
    assert {r["tmdb_id"] for r in wanted.wanted_movies(home.conn, _below)} == ALL - {7}
    assert store.get_movie(home.conn, home.movie_ids[7])["evicted_at"] is None
    assert reads.files_of(home.conn, TitleKey("movie", 7)) == ()
    assert [r.getMessage().count("Film 7") for r in caplog.records] == [1]


def test_a_film_deleted_with_its_folder_is_no_longer_held(home):
    home.film(7).unlink()
    home.film(7).parent.rmdir()
    home.look(HOUR)
    assert home.held() == ALL - {7}


def test_one_look_is_not_enough_and_one_soon_after_does_not_count(home):
    home.film(7).unlink()
    home.look(timedelta(minutes=5))
    assert home.held() == ALL


def test_a_file_that_is_back_at_the_second_look_stays_held(home):
    home.film(7).rename(home.films / "away.mkv")
    home.look()
    (home.films / "away.mkv").rename(home.film(7))
    gone.look_over(home.conn, NOW + HOUR)
    home.film(7).unlink()
    # What an earlier look missed and a later one found does not count against it.
    gone.look_over(home.conn, NOW + HOUR + DAY)
    assert home.held() == ALL


def test_a_file_deleted_after_one_look_is_noticed_within_about_a_day(home):
    home.look()
    home.film(7).unlink()
    for hour in range(1, 27):
        gone.look_over(home.conn, NOW + hour * HOUR)
    assert home.held() == ALL - {7}


def test_with_nothing_missing_the_disk_is_read_once_a_day(home, monkeypatch):
    looks = []
    real = on_disk.look
    monkeypatch.setattr(on_disk, "look", lambda *a, **k: looks.append(a[0]) or real(*a, **k))
    for hour in range(24):
        gone.look_over(home.conn, NOW + hour * HOUR)
    assert sorted(looks) == [str(home.films), str(home.tv)]


# --- A disk that is away -------------------------------------------------


@pytest.mark.parametrize("left", ["nothing", "an empty folder", "a marker", "something else"])
def test_a_library_whose_disk_is_away_keeps_every_file(home, left):
    presence.note_seen(home.conn, mark_root)
    home.films.rename(home.films.with_name("unplugged"))
    if left != "nothing":
        home.films.mkdir()
    if left == "a marker":
        (home.films / presence.MARKER).touch()
    if left == "something else":
        (home.films / "lost+found").mkdir()
    home.episode(3).unlink()

    home.look(HOUR, DAY)

    assert home.held() == ALL
    # The other library's disk is there.
    assert 3 not in home.held_episodes()


def test_a_disk_that_goes_away_during_each_look_takes_nothing(home, monkeypatch):
    real, unplugged = os.lstat, home.films.with_name("unplugged")

    def unplugging(path, *args, **kwargs):
        if str(path) == str(home.film(FILMS)) and not unplugged.exists():
            home.films.rename(unplugged)
            home.films.mkdir()
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", unplugging)
    for after in (timedelta(0), DAY):
        gone.look_over(home.conn, NOW + after)
        home.films.rmdir()
        unplugged.rename(home.films)
    assert home.held() == ALL


def test_many_titles_missing_at_once_are_left_as_they_are(home):
    # Several disks may stand behind one folder: a few films of forty are under a tenth.
    for n in range(1, gone.MOST_TITLES + 2):
        home.film(n).unlink()
    # Enough films for that not to be a tenth of them.
    root = home.conn.execute("SELECT id FROM engine_root_folders WHERE kind = 'movie'").fetchone()
    for n in range(100, 160):
        movie = store.add_movie(
            home.conn, tmdb_id=n, title=f"Film {n}", now=ISO, root_folder_id=root[0],
            path=f"Film {n}",
        )  # fmt: skip
        store.add_movie_file(home.conn, movie, f"Film {n}.mkv", ISO)
        home._write(home.film(n))
    home.look(HOUR, DAY)
    assert set(range(1, gone.MOST_TITLES + 2)) <= home.held()


def test_a_large_part_of_a_librarys_files_missing_at_once_is_left_as_it_is(home):
    for n in range(1, 11):
        home.episode(n).unlink()
    home.look(HOUR, DAY)
    assert len(home.held_episodes()) == 30


@pytest.mark.parametrize("below", ["title", "folder in it"])
def test_a_file_behind_a_link_to_another_disk_stays_held(home, tmp_path, below):
    other = tmp_path / "other"
    other.mkdir()
    folder = home.film(7).parent
    if below == "folder in it":
        folder /= "Disc 1"
        home._write(folder / "film.mkv")
        home.film(7).unlink()
        home.conn.execute(
            "UPDATE engine_movie_files SET relative_path = 'Disc 1/film.mkv'"
            " WHERE relative_path = 'Film 7.mkv'"
        )
        home.conn.commit()
    folder.rename(other / "kept")
    folder.symlink_to(other / "kept")
    (other / "kept").rename(other / "unplugged")
    (other / "kept").mkdir()  # its mount point

    home.look(HOUR, DAY)

    assert home.held() == ALL


def test_a_disk_mounted_inside_the_library_that_is_away_takes_nothing(home, tmp_path):
    home.conn.execute("UPDATE engine_movies SET path = 'second/Film 7' WHERE tmdb_id = 7")
    home.conn.commit()
    (home.films / "second").mkdir()
    home.look(HOUR, DAY)
    assert home.held() == ALL


def test_a_disk_that_fails_or_refuses_a_read_takes_nothing(home, monkeypatch):
    real = os.lstat
    home.film(7).unlink()

    def failing(path, *args, **kwargs):
        if str(path) == str(home.film(8)):
            raise OSError(5, "Input/output error")
        if str(path) == str(home.episode(2)):
            raise PermissionError(13, "Permission denied")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", failing)
    home.look(HOUR, DAY)
    assert home.held() == ALL
    assert len(home.held_episodes()) == 30


def test_a_disk_that_hangs_is_given_up_on_and_the_other_library_is_looked_at(home, monkeypatch):
    real, answers = os.lstat, threading.Event()

    def hung(path, *args, **kwargs):
        if str(path).startswith(str(home.films)):
            answers.wait()
        return real(path, *args, **kwargs)

    home.film(7).unlink()
    home.episode(3).unlink()
    monkeypatch.setattr(os, "lstat", hung)
    monkeypatch.setattr(on_disk, "LOOK_SECONDS", 0.05)
    try:
        home.look(HOUR)
        assert home.held() == ALL
        assert 3 not in home.held_episodes()
    finally:
        answers.set()


# --- A file that is somewhere else ---------------------------------------


@pytest.mark.parametrize("to", ["Film 7 (2010).mkv", "Bonus Disc/Film 7.mkv", "Film 7.mp4"])
def test_a_file_renamed_or_moved_in_its_titles_folder_stays_held(home, to):
    target = home.film(7).parent / to
    target.parent.mkdir(exist_ok=True)
    home.film(7).rename(target)
    home.look(HOUR, DAY)
    assert home.held() == ALL


def test_a_file_whose_titles_folder_was_renamed_stays_held(home):
    home.film(7).parent.rename(home.films / "Film 7 (2010)")
    home.look(HOUR, DAY)
    assert home.held() == ALL


def test_a_trailer_left_behind_does_not_keep_a_deleted_film(home):
    home.film(7).unlink()
    home._write(home.film(7).with_name("Film 7-trailer.mkv"))
    home.look(HOUR)
    assert home.held() == ALL - {7}


# --- Work under way ------------------------------------------------------


def test_a_title_with_a_download_under_way_is_left_until_it_ends(home):
    home.film(7).unlink()
    grab = state.begin_grab(
        home.conn, tracking_id="t", kind="movie", title_id=home.movie_ids[7],
        release_title="Film.7.2010.1080p", origin="press", now=ISO, movie_id=home.movie_ids[7],
    )  # fmt: skip
    home.look(HOUR)
    assert home.held() == ALL
    state.set_grab_state(home.conn, grab, "failed", ISO)
    gone.look_over(home.conn, NOW + HOUR + DAY)
    assert home.held() == ALL - {7}


def test_a_title_mediaman_is_deleting_is_left_to_that(home):
    home.film(7).unlink()
    item = insert_media_item(home.conn, id="m7", file_path=str(home.film(7)))
    insert_scheduled_action(home.conn, media_item_id=item, delete_status="deleting")
    home.look(HOUR, DAY)
    assert home.held() == ALL


def test_a_file_replaced_between_the_looks_is_not_touched(home):
    home.film(7).unlink()
    home.look()
    new = store.add_movie_file(home.conn, home.movie_ids[7], "Film 7 new.mkv", ISO)
    home._write(home.film(7).with_name("Film 7 new.mkv"))
    gone.look_over(home.conn, NOW + HOUR)
    movie = store.get_movie(home.conn, home.movie_ids[7])
    assert (movie["file_id"], movie["monitored"]) == (new, 1)


def test_a_film_whose_wrong_file_was_deleted_is_still_looked_for(home):
    home.conn.execute(
        "UPDATE engine_movie_files SET other_show_state = 'again' WHERE relative_path = 'Film 7.mkv'"
    )
    home.conn.commit()
    home.film(7).unlink()
    home.look(HOUR)
    assert 7 in {r["tmdb_id"] for r in wanted.wanted_movies(home.conn, _below)}


# --- A followed show -----------------------------------------------------


@pytest.mark.parametrize("follow", ["all", "none"])
def test_a_deleted_episode_stays_away_and_the_next_one_is_still_wanted(home, follow):
    home.conn.execute("UPDATE engine_series SET monitor_new = ?", (follow,))
    home.conn.commit()
    home.episode(3).unlink()
    home.look(HOUR)

    home.list_episodes(31)
    home.list_episodes(32)

    wants = {
        r["episode_number"]
        for r in wanted.wanted_episodes(home.conn, lambda _file, _profile: False)
    }
    assert wants == {31, 32}
    assert home.held_episodes() == set(range(1, 31)) - {3}
    show = store.get_series(home.conn, home.show)
    assert (show["monitored"], show["monitor_new"]) == (1, follow)


def test_an_episode_got_again_then_stopped_by_a_person_ends_its_seasons_growth(home):
    home.conn.execute("UPDATE engine_series SET monitor_new = 'none'")
    home.conn.commit()
    home.episode(3).unlink()
    home.look(HOUR)
    wanted.set_episodes_wanted(home.conn, home.show, [(1, 3)], True)
    home.list_episodes(30)
    wanted.set_episodes_wanted(home.conn, home.show, [(1, 3)], False)
    home.list_episodes(31)
    assert wanted.wanted_episodes(home.conn, lambda _file, _profile: False) == []
