"""Stopping the use of a disk: what moves, what is evicted, and when it is called empty."""

from __future__ import annotations

import errno
import json
import re
import shutil
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from mediaman.domain.disks import emptying, moves
from mediaman.domain.engine import current
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.transfer import Failed, Failure
from mediaman.domain.engine.library import parted, presence, store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.search.space import Rooms
from mediaman.domain.eviction import disks as eviction_disks
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.mail import disks as mail
from mediaman.platform import db as database
from mediaman.platform.storage import deletion as storage
from mediaman.platform.storage import disk_reads
from mediaman.shared.time import now_utc
from tests.helpers.factories import insert_media_item, insert_settings
from tests.helpers.fake_plex import SERVER, TOKEN
from tests.unit.domain.disks.test_moves import FILM, SHOW, Rig, _part_of_a_season

GB = 1 << 30
KEY = "k" * 64


class Emptied:
    """Media to be emptied onto Archive, with the real eviction and download engine's store."""

    def __init__(self, conn, tmp_path, monkeypatch) -> None:
        real_spare = moves._spare
        self.rig = Rig(conn, tmp_path, monkeypatch)
        self.conn = conn
        monkeypatch.setattr(moves, "_spare", real_spare)
        #: The room each disk has for titles beyond its keep-free amount.
        self.free = {"media": 1 << 40, "archive": 1 << 40}

        def left_on(rooms, folder):
            disk = folder.split("/disks/")[1].split("/")[0]
            held = sum(f.stat().st_size for f in (self.rig.top / disk).rglob("*.mkv"))
            return self.free[disk] - (0 if disk == "media" else held) + 20 * GB

        monkeypatch.setattr(Rooms, "left_on", left_on)
        # Both lie on one device here.
        monkeypatch.setattr(
            eviction_disks,
            "_one_disk",
            lambda a, b, table: a.real.split("/disks/")[1][:3] == b.real.split("/disks/")[1][:3],
        )
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        database.set_connection(conn)
        parts = RuntimeParts(
            connect=database.get_db, runner=None, grabber=None, watcher=None,  # type: ignore[arg-type]
            client_for=lambda: None, mapper=PathMapper([]), slots={},
        )  # fmt: skip
        monkeypatch.setattr(current, "_published", [LiveEngine(parts, clock=now_utc)])
        insert_settings(
            conn,
            plex_url=SERVER,
            plex_token=TOKEN,
            plex_libraries='["1", "2"]',
            keep_free_gb="20",
            eviction_mode="off",
            evict_only_recoverable="false",
        )
        self.sent: list[tuple[str, str]] = []
        #: By *once*, as the mail goes once for each, what it says stays.
        self.stays: dict[str, list[tuple[list[str], str]]] = {}

        def send(conn, key, what, name, *, once, stays=(), **_):
            self.sent.append((what, name))
            self.stays.setdefault(once, list(stays))

        monkeypatch.setattr(mail, "send", send)

    def stop(self, **kwargs) -> None:
        emptying.stop_using(self.conn, self.rig.disks["media"], **kwargs)

    def would(self) -> emptying.Would:
        return emptying.would(self.conn, self.rig.disks["media"])

    def minutes(self, count: int = 12) -> None:
        for _ in range(count):
            self.rig.run()
            emptying.carry_on(self.conn, KEY, now=now_utc())

    def left(self) -> dict[str, list[str]]:
        """What the page is told stays, by reason."""
        found = emptying.left(self.conn, self.rig.disks["media"])
        assert all(why.said.endswith(".") for why in found.stays)
        return {why.code: why.names for why in found.stays}

    def rest_moved(self) -> bool:
        return emptying.left(self.conn, self.rig.disks["media"]).rest_moved

    def row(self):
        return self.conn.execute(
            "SELECT * FROM engine_disks WHERE id = ?", (self.rig.disks["media"],)
        ).fetchone()

    def film(self, name: str, number: int, *, day: str):
        self.rig.film(name=name, tmdb=number, item=f"m{number}", added=f"2026-{day}T12:00:00+00:00")
        return self.rig.path("media", "films", name, f"{name}.mkv")

    def moved(self, name: str):
        return self.rig.path("archive", "films", name, f"{name}.mkv")

    def keep(self, item: str) -> None:
        self.conn.execute(
            "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, token,"
            " delete_status) VALUES (?, 'protected_forever', '2026-01-01T00:00:00+00:00', ?,"
            " 'pending')",
            (item, item),
        )
        self.conn.commit()


@pytest.fixture
def emptied(conn, tmp_path, monkeypatch):
    return Emptied(conn, tmp_path, monkeypatch)


def test_a_disk_is_emptied_onto_the_other_and_then_called_empty_once(emptied):
    film = emptied.film("Night Ferry", 1, day="01-05")
    emptied.rig.show()

    assert emptied.would()[:4] == (True, 0, 0, True)
    emptied.stop()
    emptied.minutes()

    assert not film.exists() and emptied.moved("Night Ferry").exists()
    assert emptied.rig.path("archive", "tv", SHOW, "Season 1", f"{SHOW} S01E01.mkv").exists()
    assert emptied.row()["state"] == "empty"
    assert ("unplug", "media") in emptied.sent
    emptying.use_again(emptied.conn, emptied.rig.disks["media"])
    assert emptied.row()["state"] == "in_use"


def test_too_little_room_is_said_first_and_only_that_answer_gives_leave(emptied):
    oldest = emptied.film("Orbit Nine", 1, day="01-01")
    kept = emptied.film("Long Winter", 2, day="02-01")
    newest = emptied.film("Night Ferry", 3, day="03-01")
    emptied.keep("m2")
    # Room for two of the three.
    emptied.free["archive"] = newest.stat().st_size + kept.stat().st_size

    found = emptied.would()
    assert (found.fits, found.evicts, found.kept_fit) == (False, 1, True)
    assert found.short_bytes > 0
    for kwargs in ({}, {"evict": True, "seen": "another answer"}):
        with pytest.raises(emptying.Refused) as refused:
            emptied.stop(**kwargs)
        assert refused.value.code == "no_room"
    assert (emptied.row()["state"], emptied.row()["leave"]) == ("in_use", None)
    assert emptied.conn.execute("SELECT COUNT(*) FROM engine_moves").fetchone()[0] == 0

    emptied.stop(evict=True, seen=found.seen)
    assert json.loads(emptied.row()["leave"]) == ["m1"]
    emptied.minutes()

    assert not oldest.exists() and not emptied.moved("Orbit Nine").exists()
    assert emptied.moved("Long Winter").exists() and emptied.moved("Night Ferry").exists()
    assert emptied.row()["state"] == "empty"
    assert emptied.row()["leave"] is None


def test_no_title_goes_without_leave_however_little_room_there_is(emptied):
    first = emptied.film("Orbit Nine", 1, day="01-01")
    second = emptied.film("Night Ferry", 2, day="02-01")
    emptied.stop()
    emptied.free["archive"] = 0

    emptied.minutes(4)

    assert first.exists() and second.exists()
    assert emptied.row()["state"] == "emptying"


def test_a_title_kept_since_leave_was_given_is_moved_and_another_is_evicted(emptied):
    # Three films of one size, with room for one of them when leave is given.
    kept_later = emptied.film("Orbit Nine", 1, day="01-01")
    leaved = emptied.film("Orbit Four", 2, day="02-01")
    newest = emptied.film("Orbit Five", 3, day="03-01")
    size = newest.stat().st_size
    emptied.free["archive"] = size
    emptied.stop(evict=True, seen=emptied.would().seen)
    emptied.keep("m1")
    emptied.free["archive"] = 2 * size

    emptied.minutes()

    assert emptied.moved("Orbit Nine").exists() and emptied.moved("Orbit Five").exists()
    assert not leaved.exists() and not emptied.moved("Orbit Four").exists()
    assert not kept_later.exists()
    assert emptied.row()["state"] == "empty"


def test_kept_titles_that_do_not_fit_refuse_the_emptying(emptied):
    emptied.film("Orbit Nine", 1, day="01-01")
    emptied.keep("m1")
    emptied.free["archive"] = 0

    assert emptied.would().kept_fit is False
    with pytest.raises(emptying.Refused) as refused:
        emptied.stop(evict=True, seen=emptied.would().seen)
    assert refused.value.code == "kept_dont_fit"


def test_the_last_disk_and_one_that_is_away_are_refused(emptied):
    conn, media = emptied.conn, emptied.rig.disks["media"]
    conn.execute("UPDATE engine_disks SET away_since = '2026-01-01' WHERE id = ?", (media,))
    with pytest.raises(emptying.Refused) as away:
        emptied.stop()
    conn.execute("UPDATE engine_disks SET state = 'gone' WHERE id != ?", (media,))
    with pytest.raises(emptying.Refused) as last:
        emptied.stop()

    assert (away.value.code, last.value.code) == ("away", "last_disk")


def test_keeping_on_ends_the_move_under_way_and_the_leave(emptied):
    film = emptied.film("Night Ferry", 1, day="01-01")
    emptied.stop()
    emptying.carry_on(emptied.conn, KEY, now=now_utc())

    emptying.keep_using(emptied.conn, emptied.rig.disks["media"])
    emptied.minutes(3)

    assert film.exists() and not emptied.moved("Night Ferry").exists()
    assert (emptied.row()["state"], emptied.row()["leave"]) == ("in_use", None)
    states = [r["state"] for r in emptied.conn.execute("SELECT state FROM engine_moves")]
    assert states == ["cancelled"]


def _fails_to_read(monkeypatch, name):
    real = moves.copy_whole

    def one_fails(source, target, **kwargs):
        if name in source:
            return Failed(Failure.IO_ERROR, "read error", errno.EIO, "source")
        return real(source, target, **kwargs)

    monkeypatch.setattr(moves, "copy_whole", one_fails)


def test_one_episode_that_cannot_be_read_holds_no_other_back_and_is_named(emptied, monkeypatch):
    film = emptied.film("Night Ferry", 1, day="01-01")
    emptied.rig.show()
    _fails_to_read(monkeypatch, "S01E02")
    emptied.stop()

    emptied.minutes()

    season = emptied.rig.path("media", "tv", SHOW, "Season 1")
    moved = emptied.rig.path("archive", "tv", SHOW, "Season 1")
    assert not film.exists()
    assert not (season / f"{SHOW} S01E01.mkv").exists()
    assert (moved / f"{SHOW} S01E01.mkv").exists()
    assert (season / f"{SHOW} S01E02.mkv").exists()
    assert not (moved / f"{SHOW} S01E02.mkv").exists()
    assert emptied.left() == {"again": [f"{SHOW}, Season 1, Episode 2"]}
    assert emptied.row()["state"] == "emptying"
    # The disk's own error is counted against it.
    assert "EIO" in emptied.row()["errors"]


def test_a_film_that_cannot_be_read_is_named_once_and_said_to_come_while_it_does(
    emptied, monkeypatch
):
    film = emptied.film("Night Ferry", 1, day="01-01")
    for name in ("Night Ferry.en.srt", "poster.jpg", "Trailers/teaser.mkv"):
        (film.parent / name).parent.mkdir(exist_ok=True)
        (film.parent / name).write_bytes(b"x")
    _fails_to_read(monkeypatch, "Night Ferry.mkv")
    emptied.stop()

    emptied.minutes()

    assert emptied.left() == {"again": ["Night Ferry"]} and emptied.rest_moved()
    emptied.conn.execute("UPDATE engine_movies SET evicted_at = '2026-03-02', monitored = 0")
    emptied.conn.commit()
    assert emptied.left() == {"old_copy": ["Night Ferry"]}


def test_a_film_that_cannot_be_read_is_said_to_come_again_from_the_start(emptied, monkeypatch):
    emptied.film("Night Ferry", 1, day="01-01")
    _fails_to_read(monkeypatch, "Night Ferry")
    emptied.stop()
    emptying.carry_on(emptied.conn, KEY, now=now_utc())

    emptied.rig.run()

    assert emptied.left() == {"again": ["Night Ferry"]} and not emptied.rest_moved()
    emptying.carry_on(emptied.conn, KEY, now=now_utc())
    assert emptied.left() == {"again": ["Night Ferry"]} and emptied.rest_moved()


def test_a_film_nobody_follows_is_not_lost_where_mediaman_stops_halfway(emptied, monkeypatch):
    emptied.film("Night Ferry", 1, day="01-01")
    emptied.conn.execute("UPDATE engine_movies SET monitored = 0")
    emptied.conn.commit()
    _fails_to_read(monkeypatch, "Night Ferry")
    emptied.stop()
    emptying.carry_on(emptied.conn, KEY, now=now_utc())
    emptied.rig.run()
    real = emptying.write_transaction

    @contextmanager
    def stopping(conn):
        with real(conn):
            yield
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(emptying, "write_transaction", stopping)
        with pytest.raises(KeyboardInterrupt):
            emptying.carry_on(emptied.conn, KEY, now=now_utc())
    emptied.minutes(2)

    assert emptied.left() == {"again": ["Night Ferry"]}


def test_a_disk_that_lets_nothing_be_deleted_moves_what_fits_and_evicts_nothing(emptied):
    films = [emptied.film(name, n, day="01-01") for n, name in enumerate(("Orbit", "Kite"), 1)]
    emptied.free["archive"] = films[0].stat().st_size
    assert emptied.would().evicts == 1

    films[0].parent.chmod(0o555)
    assert (emptied.would().evicts, emptied.would().kept_fit) == (1, True)
    films[1].parent.chmod(0o555)
    found = emptied.would()
    emptied.free["archive"] = 0
    none = emptied.would()
    for film in films:
        film.parent.chmod(0o755)

    assert (found.fits, found.evicts, found.kept_fit, found.stays) == (False, 0, True, 1)
    assert (none.evicts, none.kept_fit, none.stays) == (0, False, 2)


def test_only_titles_with_no_other_file_are_counted(emptied, monkeypatch):
    for number, name in enumerate(("Night Ferry", "Orbit Nine", "Glass Hill"), 1):
        film = emptied.film(name, number, day="01-01")
        (film.parent / "poster.jpg").write_bytes(b"x")
        there = emptied.moved(name).parent
        there.mkdir()
        (there / "poster.jpg").write_bytes(b"another")
    emptied.moved("Glass Hill").write_bytes(b"another film")
    emptied.stop()

    emptied.minutes()

    [why] = emptying.left(emptied.conn, emptied.rig.disks["media"]).stays
    assert why.names == [
        "Glass Hill",
        "films/Night Ferry/poster.jpg",
        "films/Orbit Nine/poster.jpg",
    ]
    assert why.titles == 1


def test_a_subtitle_that_cannot_be_read_stays_and_the_film_moves(emptied, monkeypatch):
    film = emptied.film("Night Ferry", 1, day="01-01")
    subtitle = film.with_suffix(".en.srt")
    subtitle.write_text("words")
    _fails_to_read(monkeypatch, ".srt")
    emptied.stop()

    emptied.minutes()

    assert not film.exists() and emptied.moved("Night Ferry").exists()
    assert subtitle.read_text() == "words"
    assert emptied.left() == {"unread": ["Night Ferry"]}
    assert emptied.row()["state"] == "emptying"
    # All that can move has, so the disk can go, and the one mail names what stays.
    assert ("unplug", "media") in emptied.sent
    [[(names, said)]] = emptied.stays.values()
    assert names == ["Night Ferry"] and "can’t be read" in said


def test_what_lies_in_a_titles_own_folder_goes_with_it(emptied):
    film = emptied.film("Night Ferry", 1, day="01-01")
    trailer = film.parent / "Trailers" / "teaser.mkv"
    trailer.parent.mkdir()
    trailer.write_bytes(b"trailer")
    trailer.with_suffix(".en.srt").write_text("words")
    stray = emptied.rig.path("media", "films", "Garden party.mkv")
    stray.write_bytes(b"x")
    emptied.stop()

    emptied.minutes()

    there = emptied.moved("Night Ferry").parent / "Trailers"
    assert (there / "teaser.mkv").read_bytes() == b"trailer"
    assert (there / "teaser.en.srt").read_text() == "words"
    assert not trailer.parent.exists()
    assert emptied.left() == {"unknown": ["films/Garden party.mkv"]}
    assert emptied.row()["state"] == "emptying"


def test_a_folder_with_another_title_in_it_gives_up_no_extra(emptied):
    film = emptied.film("Night Ferry", 1, day="01-01")
    extra = film.parent / "extra.mkv"
    extra.write_bytes(b"x")
    insert_media_item(
        emptied.conn, id="other", media_type="movie", plex_rating_key="o", file_path=str(extra)
    )
    emptied.stop()

    emptied.minutes()

    assert extra.exists() and emptied.moved("Night Ferry").exists()
    assert emptied.left() == {"unknown": ["films/Night Ferry/extra.mkv"]}


def test_a_video_left_in_a_library_folder_keeps_the_disk_from_being_empty(emptied):
    stray = emptied.rig.path("media", "films", "not on record.mkv")
    stray.write_bytes(b"x")
    emptied.stop()

    emptied.minutes(2)
    assert emptied.row()["state"] == "emptying"
    stray.unlink()
    emptied.minutes(1)

    assert emptied.row()["state"] == "empty"


def test_a_disk_is_not_empty_while_something_that_is_not_the_systems_lies_on_it(emptied):
    films = emptied.rig.path("media", "films")
    for name in (".DS_Store", "Thumbs.db", ".nfs0000a1", ".mediaman-write-probe-1"):
        (films / name).write_bytes(b"x")
    long_gone = films / "Long Winter"
    (long_gone / "Subs").mkdir(parents=True)
    for name in ("poster.jpg", "movie.nfo", "Subs/English.srt"):
        (long_gone / name).write_bytes(b"x")
    emptied.stop()

    emptied.minutes(2)
    # Once, and not by each of its files.
    assert emptied.left() == {"unknown": ["films/Long Winter"]}
    assert emptied.row()["state"] == "emptying"
    shutil.rmtree(long_gone)
    emptied.minutes(1)

    assert emptied.row()["state"] == "empty"


def test_side_files_that_stay_are_named_by_their_episode_or_their_path(emptied, monkeypatch):
    film = emptied.film("Night Ferry", 1, day="01-01")
    emptied.rig.show()
    season = emptied.rig.path("media", "tv", SHOW, "Season 1")
    (season / f"{SHOW} S01E01.English.srt").write_text("words")
    (season / f"{SHOW} S01E02.en.srt").write_text("words")
    (film.parent / "poster.jpg").write_bytes(b"x")
    there = emptied.moved("Night Ferry").parent
    there.mkdir()
    (there / "poster.jpg").write_bytes(b"another")
    _fails_to_read(monkeypatch, "S01E01.English.srt")
    emptied.stop()

    emptied.minutes()

    assert not film.exists() and not (season / f"{SHOW} S01E01.mkv").exists()
    assert emptied.left() == {
        "unread": [f"{SHOW}, Season 1, Episode 1"],
        "target_exists": ["films/Night Ferry/poster.jpg"],
    }
    assert emptied.rest_moved() and emptied.row()["state"] == "emptying"


def test_an_episode_that_cannot_be_read_keeps_its_subtitle(emptied, monkeypatch):
    emptied.rig.show()
    season = emptied.rig.path("media", "tv", SHOW, "Season 1")
    for name in ("S01E01.English.srt", "S01E02.English.srt"):
        (season / f"{SHOW} {name}").write_text("words")
    _fails_to_read(monkeypatch, "S01E02.mkv")
    emptied.stop()

    emptied.minutes()

    moved = emptied.rig.path("archive", "tv", SHOW, "Season 1")
    assert sorted(f.name for f in season.iterdir()) == [
        f"{SHOW} S01E02.English.srt",
        f"{SHOW} S01E02.mkv",
    ]
    assert (moved / f"{SHOW} S01E01.English.srt").exists()
    assert not (moved / f"{SHOW} S01E02.English.srt").exists()
    assert emptied.left() == {"again": [f"{SHOW}, Season 1, Episode 2"]}


def test_a_shows_poster_is_told_by_the_seasons_that_stay(emptied, monkeypatch):
    emptied.rig.show()
    _part_of_a_season(emptied.rig, 2)
    (emptied.rig.path("media", "tv", SHOW) / "poster.jpg").write_bytes(b"x")
    _fails_to_read(monkeypatch, ".mkv")
    emptied.stop()

    emptied.minutes()

    assert list(emptied.left()) == ["again"] and emptied.rest_moved()


def _undeletable(monkeypatch, *names):
    """No file with one of *names* in its path can be deleted, as on a disk turned read-only."""
    real = storage._unlink_regular_file

    def refuse(path, *args, **kwargs):
        if any(name in str(path) for name in names):
            raise OSError(errno.EROFS, "Read-only file system", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(storage, "_unlink_regular_file", refuse)


def test_a_poster_that_stayed_behind_two_seasons_is_named_once(emptied, monkeypatch):
    emptied.rig.show()
    _part_of_a_season(emptied.rig, 2)
    show = emptied.rig.path("media", "tv", SHOW)
    (show / "poster.jpg").write_bytes(b"x")
    there = emptied.rig.path("archive", "tv", SHOW, "poster.jpg")
    there.parent.mkdir()
    there.write_bytes(b"another")
    emptied.stop()
    with monkeypatch.context() as patch:
        _undeletable(patch, "S01E0")
        emptied.minutes()

    emptied.minutes()

    assert not list(show.rglob("*.mkv"))
    assert emptied.left() == {"target_exists": [f"tv/{SHOW}/poster.jpg"]}


def _listed_twice(emptied):
    """A title that was not moved because Plex would list it as another one."""
    file = emptied.rig.path("media", "films", FILM, "a.mkv")
    file.parent.mkdir(parents=True)
    file.write_bytes(b"x")
    movie = store.add_movie(
        emptied.conn,
        tmdb_id=7,
        title=FILM,
        now="2026-01-01",
        root_folder_id=emptied.rig.roots["media", "movie"],
        path=FILM,
    )
    store.add_movie_file(emptied.conn, movie, "a.mkv", "2026-01-01", size_bytes=1)
    emptied.conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, error, files,"
        " asked_at, updated_at) VALUES ('movie', ?, ?, ?, 'asked', 'failed', 'other_item', '[]',"
        " '2026-01-01', '2026-01-01')",
        (movie, emptied.rig.disks["media"], emptied.rig.disks["archive"]),
    )


def test_only_the_titles_leave_was_given_for_are_evicted(emptied):
    leaved = emptied.film("Orbit Nine", 1, day="02-01")
    newer = emptied.film("Night Ferry", 2, day="03-01")
    emptied.free["archive"] = newer.stat().st_size
    emptied.stop(evict=True, seen=emptied.would().seen)
    # Longer untouched than the one leave was given for.
    elder = emptied.film("Long Winter", 3, day="01-01")
    emptied.free["archive"] = 0

    emptied.minutes(8)

    assert not leaved.exists()
    assert elder.exists() and newer.exists()


def test_what_can_still_be_read_of_a_season_is_tried_again(emptied):
    emptied.rig.show()
    emptied.stop()
    season = emptied.rig.path("media", "tv", SHOW, "Season 1")
    bad = [{"from": str(season / f"{SHOW} S01E02.mkv"), "file_id": 2, "made": False}]
    # As left by a move that went on without it and then did not end.
    emptied.conn.execute(
        "INSERT INTO engine_moves (kind, title_id, season, from_disk, to_disk, why, state, error,"
        " files, asked_at, updated_at) VALUES ('tv', 1, 1, ?, ?, 'emptying', 'failed', 'unread',"
        " ?, ?, ?)",
        (
            emptied.rig.disks["media"],
            emptied.rig.disks["archive"],
            json.dumps(bad),
            now_utc().isoformat(),
            now_utc().isoformat(),
        ),
    )

    emptied.minutes()

    assert emptied.rig.path("archive", "tv", SHOW, "Season 1", f"{SHOW} S01E01.mkv").exists()


def test_nothing_is_said_to_be_movable_off_while_a_title_still_waits(emptied):
    _listed_twice(emptied)
    emptied.film("Night Ferry", 1, day="01-01")
    emptied.stop()
    # Somebody watches it, so it may still go.
    emptied.rig.sessions.append(PlexSession(rating_key=_key(emptied, "m1")))

    emptied.minutes(3)

    assert emptied.left() == {"other_item": [FILM]}
    assert not emptied.rest_moved() and emptied.sent == []


def _key(emptied, item):
    return emptied.conn.execute(
        "SELECT plex_rating_key FROM media_items WHERE id = ?", (item,)
    ).fetchone()[0]


# Each reason something can stay: what makes it so, and what is then named.


def _fails(failure):
    def arrange(emptied, monkeypatch):
        real = moves.copy_whole
        monkeypatch.setattr(
            moves,
            "copy_whole",
            lambda source, target, **kwargs: (
                Failed(failure, "failed", None, "target")
                if "Night Ferry" in source
                else real(source, target, **kwargs)
            ),
        )

    return arrange


def _taken_place(emptied, monkeypatch):
    there = emptied.moved("Night Ferry")
    there.parent.mkdir(parents=True)
    there.write_bytes(b"another film")


def _unread(emptied, monkeypatch):
    _fails_to_read(monkeypatch, "Night Ferry")


def _a_link(emptied, monkeypatch):
    file = emptied.rig.path("media", "films", "Night Ferry", "Night Ferry.mkv")
    file.rename(emptied.rig.top / "elsewhere.mkv")
    file.symlink_to(emptied.rig.top / "elsewhere.mkv")


def _no_leave(emptied, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(emptied.rig.top / "archive"))


def _kept_took_the_room(emptied, monkeypatch):
    """Leave was given for Orbit Nine, which is kept since, and there is room for one of them."""
    emptied.keep("m2")
    emptied.free["archive"] = (
        emptied.rig.path("media", "films", "Orbit Nine", "Orbit Nine.mkv").stat().st_size
    )


def _no_disk_takes_it(emptied, monkeypatch):
    emptied.conn.execute(
        "DELETE FROM engine_root_folders WHERE id = ?", (emptied.rig.roots["archive", "movie"],)
    )
    emptied.conn.commit()


def _earlier(error, days, from_disk):
    """Its move failed *days* ago, off *from_disk*."""

    def arrange(emptied, monkeypatch):
        at = (now_utc() - timedelta(days=days)).isoformat()
        emptied.conn.execute(
            "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, error,"
            " files, asked_at, updated_at) SELECT 'movie', id, ?, ?, 'room', 'failed', ?, '[]',"
            " ?, ? FROM engine_movies WHERE title = 'Night Ferry'",
            (emptied.rig.disks[from_disk], emptied.rig.disks["archive"], error, at, at),
        )
        emptied.conn.commit()

    return arrange


def _two_days_into_it(error):
    """The disk has been emptied for a week, and its move failed two days ago."""

    def arrange(emptied, monkeypatch):
        began = (now_utc() - timedelta(days=7)).isoformat()
        emptied.conn.execute(
            "UPDATE engine_disks SET emptying_at = ? WHERE state = 'emptying'", (began,)
        )
        _earlier(error, 2, "media")(emptied, monkeypatch)

    return arrange


def _second_copy(emptied, monkeypatch):
    file = emptied.conn.execute(
        "SELECT f.id FROM engine_movie_files f JOIN engine_movies m ON m.file_id = f.id"
        " WHERE m.title = 'Night Ferry'"
    ).fetchone()[0]
    parted.remember_copy(emptied.conn, "movie", file, emptied.rig.roots["archive", "movie"])


def _old_copy(emptied, monkeypatch):
    """The film has another file now, and this one is still there."""
    emptied.conn.execute("UPDATE engine_movies SET file_id = NULL WHERE title = 'Night Ferry'")
    emptied.conn.commit()


def _closed_folder(emptied, monkeypatch):
    emptied.rig.path("media", "films", "lost+found").mkdir(mode=0)


@pytest.mark.parametrize(
    ("arrange", "code", "names"),
    [
        (_unread, "again", ["Night Ferry"]),
        (_earlier("other_item", 30, "archive"), "other_item", ["Night Ferry"]),
        (_two_days_into_it("unlisted"), "unlisted", ["Night Ferry"]),
        (_taken_place, "target_exists", ["Night Ferry"]),
        (_fails(Failure.PERMISSION_DENIED), "permission", ["Night Ferry"]),
        (_fails(Failure.IO_ERROR), "copy_failed", ["Night Ferry"]),
        (_a_link, "not_a_file", ["Night Ferry"]),
        (_no_leave, "no_leave", ["Night Ferry", "Orbit Nine"]),
        (_kept_took_the_room, "no_room", ["Night Ferry"]),
        (_no_disk_takes_it, "no_place", ["Night Ferry", "Orbit Nine"]),
        (_second_copy, "two_copies", ["Night Ferry"]),
        (_old_copy, "old_copy", ["films/Night Ferry/Night Ferry.mkv"]),
        (_closed_folder, "folder", ["films/lost+found"]),
    ],
)
def test_all_that_stays_is_named_with_its_reason_and_the_disk_may_then_go(
    emptied, monkeypatch, arrange, code, names
):
    films = {
        name: emptied.film(name, number, day="01-01").stat().st_size
        for number, name in enumerate(("Night Ferry", "Orbit Nine"), 1)
    }
    emptied.stop()
    arrange(emptied, monkeypatch)

    emptied.minutes(8)

    assert emptied.left() == {code: names}
    assert emptied.rest_moved() and emptied.row()["state"] == "emptying"
    no_room = sum(films[name] for name in names) if code in ("no_room", "no_place") else 0
    assert emptying.left(emptied.conn, emptied.rig.disks["media"]).no_room_bytes == no_room
    assert emptied.sent[0] == ("unplug", "media")
    assert [n for names, _ in next(iter(emptied.stays.values())) for n in names] == names
    assert emptied.moved("Orbit Nine").exists() is ("Orbit Nine" not in names)
    closed = emptied.rig.path("media", "films", "lost+found")
    if closed.exists():
        closed.chmod(0o700)


def test_every_way_a_move_can_fail_has_words_of_its_own():
    source = Path(moves.__file__).read_text()
    codes = set(re.findall(r'_End\("failed", "(\w+)"', source))
    codes |= set(moves._WHY_FAILED.values()) | {"unread", "file_changed"}
    codes |= set(moves._MAY_STAY) - {"waiting_for_plex"}

    assert {"unread", "target_exists", "delete_failed", "unlisted"} <= codes
    assert codes <= set(emptying._WHY)


def test_a_file_deleted_by_hand_is_not_on_the_disk(emptied):
    emptied.film("Night Ferry", 1, day="01-01").unlink()
    emptied.rig.show()
    emptied.rig.path("media", "tv", SHOW, "Season 1", f"{SHOW} S01E01.mkv").unlink()
    emptied.stop()

    emptied.minutes()

    assert emptied.row()["state"] == "empty"
    assert emptied.rig.path("archive", "tv", SHOW, "Season 1", f"{SHOW} S01E02.mkv").exists()


@pytest.mark.parametrize("waits", ["watched", "not listed"])
def test_a_title_that_waits_lets_the_others_by_and_goes_later(emptied, monkeypatch, waits):
    # The larger one goes first.
    films = [
        emptied.film("The Long Night Ferry", 1, day="01-01"),
        emptied.film("Orbit", 2, day="02-01"),
    ]
    emptied.free["archive"] = sum(film.stat().st_size for film in films)
    key = _key(emptied, "m1")
    real = moves._shows
    if waits == "watched":
        emptied.rig.sessions.append(PlexSession(rating_key=key))
    else:
        monkeypatch.setattr(moves, "_shows", lambda c, p, k, *a: k != key and real(c, p, k, *a))
        monkeypatch.setattr(moves, "_second_item", lambda *a: False)
    emptied.stop()

    emptied.minutes(6)
    assert emptied.moved("Orbit").exists()
    assert emptied.rig.path("media", "films", "The Long Night Ferry").exists()
    # Its copy has taken the room, which is no reason for it to stay.
    assert emptied.left() == {}
    assert not emptied.rest_moved() and emptied.sent == []

    emptied.rig.sessions.clear()
    monkeypatch.setattr(moves, "_shows", real)
    emptied.minutes(4)
    assert emptied.row()["state"] == "empty"


def _leave_for_one(emptied):
    """Leave given for Orbit Nine alone, with no room left for it."""
    film = emptied.film("Orbit Nine", 1, day="01-01")
    emptied.free["archive"] = 0
    emptied.stop(evict=True, seen=emptied.would().seen)
    assert json.loads(emptied.row()["leave"]) == ["m1"]
    return film


def test_nothing_is_evicted_while_another_disk_is_away(emptied):
    film = _leave_for_one(emptied)
    garage = emptied.conn.execute(
        "INSERT INTO engine_disks (name, path, shared, state, added_at, away_since)"
        " VALUES ('garage', '/disks/garage', 1, 'in_use', 'x', '2026-01-01')"
    ).lastrowid
    emptied.conn.commit()

    emptied.minutes(3)
    assert film.exists() and emptied.sent == []
    emptied.conn.execute("UPDATE engine_disks SET away_since = NULL WHERE id = ?", (garage,))
    emptied.minutes(3)

    assert not film.exists()


def test_keeping_the_disk_ends_the_leave_to_evict(emptied):
    film = _leave_for_one(emptied)

    emptying.keep_using(emptied.conn, emptied.rig.disks["media"])

    assert emptied.row()["leave"] is None
    emptied.minutes(3)
    assert film.exists()


def _download_on_its_way(emptied):
    emptied.conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state,"
        " state_since, created_at, updated_at, root_folder_id)"
        " VALUES ('t', 'movie', 1, 'r', 'asked', 'sending', 'x', 'x', 'x', ?)",
        (emptied.rig.roots["media", "movie"],),
    )
    return "UPDATE engine_grabs SET state = 'imported'"


def _move_on_its_way(emptied):
    emptied.conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, error, files,"
        " asked_at) VALUES ('movie', 99, ?, ?, 'asked', 'copying', 'disk_away', '[]', 'x')",
        (emptied.rig.disks["archive"], emptied.rig.disks["media"]),
    )
    return "UPDATE engine_moves SET state = 'cancelled'"


@pytest.mark.parametrize("coming", [_download_on_its_way, _move_on_its_way])
def test_a_disk_something_is_on_its_way_to_is_not_called_empty(emptied, coming):
    emptied.stop()
    over = coming(emptied)
    emptied.conn.commit()

    emptying.carry_on(emptied.conn, KEY, now=now_utc())
    assert emptied.row()["state"] == "emptying"
    emptied.conn.execute(over)
    emptied.conn.commit()
    emptying.carry_on(emptied.conn, KEY, now=now_utc())

    assert emptied.row()["state"] == "empty"


def test_nothing_is_said_or_queued_while_the_disk_is_away(emptied):
    emptied.film("Night Ferry", 1, day="01-01")
    emptied.stop()
    emptied.conn.execute(
        "UPDATE engine_disks SET away_since = '2026-01-01' WHERE id = ?",
        (emptied.rig.disks["media"],),
    )
    emptied.conn.commit()

    emptying.carry_on(emptied.conn, KEY, now=now_utc())

    assert emptied.conn.execute("SELECT COUNT(*) FROM engine_moves").fetchone()[0] == 0
    assert emptied.left() == {} and not emptied.rest_moved()


def test_a_disk_pulled_as_it_is_read_is_not_called_empty(emptied, monkeypatch):
    emptied.film("Night Ferry", 1, day="01-01")
    emptied.stop()
    real = emptying._found

    def pulled(conn, disk):
        (emptied.rig.top / "media").rename(emptied.rig.top.parent / "pulled")
        return real(conn, disk)

    monkeypatch.setattr(emptying, "_found", pulled)

    emptying.carry_on(emptied.conn, KEY, now=now_utc())

    assert emptied.row()["state"] == "emptying"


def test_keeping_the_disk_as_a_move_is_queued_ends_that_move(emptied, monkeypatch):
    emptied.film("Night Ferry", 1, day="01-01")
    emptied.stop()
    real = moves.queue

    def kept_meanwhile(conn, *args):
        emptying.keep_using(conn, emptied.rig.disks["media"])
        return real(conn, *args)

    monkeypatch.setattr(moves, "queue", kept_meanwhile)
    emptying.carry_on(emptied.conn, KEY, now=now_utc())

    states = [r["state"] for r in emptied.conn.execute("SELECT state FROM engine_moves")]
    assert states == ["cancelled"]


def test_a_queued_move_that_found_no_room_is_chosen_again(emptied):
    emptied.film("Night Ferry", 1, day="01-01")
    emptied.stop()
    emptying.carry_on(emptied.conn, KEY, now=now_utc())
    room, emptied.free["archive"] = emptied.free["archive"], 0
    emptied.rig.run()
    emptied.free["archive"] = room

    emptying.carry_on(emptied.conn, KEY, now=now_utc())

    states = [r["state"] for r in emptied.conn.execute("SELECT state FROM engine_moves")]
    assert states == ["cancelled", "queued"]


def test_a_title_too_large_with_its_subtitles_is_named_and_goes_once_there_is_room(emptied):
    film = emptied.film("Night Ferry", 1, day="01-01")
    film.with_suffix(".en.srt").write_text("words" * 100)
    emptied.free["archive"] = film.stat().st_size
    emptied.stop()

    emptied.minutes(3)
    assert emptied.left() == {"no_room": ["Night Ferry"]} and emptied.rest_moved()
    assert emptied.conn.execute("SELECT COUNT(*) FROM engine_moves").fetchone()[0] == 1
    emptied.free["archive"] = 1 << 40
    emptied.minutes(3)

    assert emptied.moved("Night Ferry").exists() and emptied.row()["state"] == "empty"


def test_the_library_and_the_disks_are_read_as_often_for_many_titles_as_for_few(
    emptied, monkeypatch
):
    looks = []
    real = presence._away
    monkeypatch.setattr(presence, "_away", lambda *a: looks.append(1) or real(*a))

    def cost(work):
        asked: list[str] = []
        looks.clear()
        emptied.conn.set_trace_callback(asked.append)
        work()
        emptied.conn.set_trace_callback(None)
        return len(asked), len(looks)

    def costs():
        media = emptied.rig.disks["media"]
        with_extras = cost(emptied.would)
        emptied.conn.execute(
            "UPDATE engine_disks SET state = 'emptying', emptying_at = '2026-01-01' WHERE id = ?",
            (media,),
        )
        found = with_extras, cost(lambda: emptying.left(emptied.conn, media))
        emptied.conn.execute("UPDATE engine_disks SET state = 'in_use' WHERE id = ?", (media,))
        return found

    def films(numbers):
        for number in numbers:
            film = emptied.film(f"Orbit {number}", number, day="01-01")
            (film.parent / "trailer.mkv").write_bytes(b"x")
            (film.parent / "poster.jpg").write_bytes(b"x")

    films(range(1, 3))
    few = costs()
    films(range(3, 12))

    assert costs() == few


def test_two_disks_stopped_are_not_both_promised_the_same_room(emptied):
    conn, rig = emptied.conn, emptied.rig
    rig.queue(("movie", rig.film(name="Orbit Nine", tmdb=1, item="m1"), None))
    rig.run()
    second = emptied.film("Night Ferry", 2, day="02-01")
    garage = conn.execute(
        "INSERT INTO engine_disks (name, path, shared, state, added_at)"
        " VALUES ('garage', ?, 1, 'in_use', 'x')",
        (str(rig.top / "garage"),),
    ).lastrowid
    (rig.top / "garage/films").mkdir(parents=True)
    (rig.top / "garage/films/.mediaman-root").write_text("")
    root = store.add_root_folder(conn, "movie", str(rig.top / "garage/films"), "x")
    conn.execute(
        "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = '1' WHERE id = ?",
        (garage, root),
    )
    conn.commit()
    # Room on the third disk for either film, and nowhere else.
    emptied.free.update(
        media=0, archive=emptied.moved("Orbit Nine").stat().st_size, garage=second.stat().st_size
    )
    emptying.stop_using(conn, rig.disks["archive"])

    assert emptied.would().fits is False


def test_a_silent_plex_is_asked_once_however_many_titles_have_leave(emptied, monkeypatch):
    for number in range(1, 4):
        emptied.film(f"Orbit {number}", number, day="01-01")
    emptied.free["archive"] = 0
    emptied.stop(evict=True, seen=emptied.would().seen)
    asked: list[int] = []

    def silent(conn, key):
        asked.append(1)
        raise OSError("no answer")

    monkeypatch.setattr(emptying, "plex_sessions", silent)

    emptying.carry_on(emptied.conn, KEY, now=now_utc())

    assert len(asked) == 1


def test_where_nothing_may_be_evicted_no_kept_title_is_blamed(emptied, monkeypatch):
    emptied.film("Orbit Nine", 1, day="01-01")
    emptied.free["archive"] = 0
    monkeypatch.setattr(emptying, "library_still_in_arr", lambda: True)

    assert emptied.would().may_evict is False
    with pytest.raises(emptying.Refused) as refused:
        emptied.stop()
    assert refused.value.code == "no_space"


def test_a_disk_that_hangs_as_it_is_read_holds_nothing_up(emptied, monkeypatch):
    emptied.film("Night Ferry", 1, day="01-01")
    emptied.stop()
    release = threading.Event()
    monkeypatch.setattr(moves, "files_in", lambda *args: [release.wait(20)][1:])
    monkeypatch.setattr(disk_reads, "_PATIENT_SECONDS", 0.05)
    started = time.monotonic()

    emptying.carry_on(emptied.conn, KEY, now=now_utc())
    took = time.monotonic() - started
    release.set()

    assert took < 5
    assert (emptied.row()["state"], emptied.sent) == ("emptying", [])


def _slow_walk(monkeypatch):
    """Have the disk take longer to read than anybody waits; what ends that reading."""
    release = threading.Event()
    real = moves.files_in

    def slow(*args):
        release.wait(20)
        yield from real(*args)

    monkeypatch.setattr(moves, "files_in", slow)

    def end():
        monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.0)
        release.set()
        while emptying._walks._running:
            time.sleep(0.001)
        monkeypatch.undo()

    return end


def test_a_disk_that_is_always_slow_to_read_is_emptied_by_what_a_late_answer_told(
    emptied, monkeypatch
):
    emptied.film("Night Ferry", 1, day="01-01")
    emptied.stop()
    with monkeypatch.context() as patch:
        patch.setattr(disk_reads, "_PATIENT_SECONDS", 0.05)
        end = _slow_walk(patch)
        emptying.carry_on(emptied.conn, KEY, now=now_utc())
        assert emptied.conn.execute("SELECT COUNT(*) FROM engine_moves").fetchone()[0] == 0
        end()

    # It answers no sooner than before.
    monkeypatch.setattr(emptying._walks, "_run", lambda *args: None)
    emptying.carry_on(emptied.conn, KEY, now=now_utc())

    assert emptied.conn.execute("SELECT COUNT(*) FROM engine_moves").fetchone()[0] == 1


def test_what_has_moved_since_a_late_answer_is_not_named_as_staying(emptied, monkeypatch):
    film = emptied.film("Night Ferry", 1, day="01-01")
    emptied.stop()
    (film.parent / "poster.jpg").write_bytes(b"x")
    seen = {str(film)}, {str(film.parent): ["poster.jpg"]}, []
    monkeypatch.setattr(emptying, "_walked", lambda disk: seen)

    emptied.minutes()

    assert not film.exists() and emptied.row()["state"] == "empty"


def test_titles_with_leave_wait_while_the_disk_has_no_reading_to_trust(emptied, monkeypatch):
    film = _leave_for_one(emptied)
    real = emptying.library_disks
    with monkeypatch.context() as patch:
        patch.setattr(
            emptying, "library_disks", lambda c: [replace(d, trusted=False) for d in real(c)]
        )
        emptied.minutes(2)
        assert film.exists() and emptied.sent == [] and emptied.left() == {}

    emptied.minutes(2)

    assert not film.exists() and emptied.row()["state"] == "empty"


def _delete_folder(folder):
    shutil.rmtree(folder)


def _close_folder(folder):
    folder.chmod(0)


@pytest.mark.parametrize("shut", [_delete_folder, _close_folder])
def test_a_library_folder_that_is_missing_or_closed_holds_up_nothing_in_the_others(emptied, shut):
    film = emptied.film("Orbit Nine", 1, day="01-01")
    emptied.free["archive"] = 0
    tv = emptied.rig.path("media", "tv")
    shut(tv)

    emptied.stop(evict=True, seen=emptied.would().seen)
    emptied.minutes(3)

    assert not film.exists()
    assert ("unplug", "media") in emptied.sent
    if tv.exists():
        assert emptied.left() == {"folder": ["tv"]}
        tv.chmod(0o755)


@pytest.mark.parametrize("leave", [True, False])
@pytest.mark.parametrize("moving", [True, False])
def test_a_season_in_a_folder_closed_for_good_is_waited_for_and_then_named(
    emptied, monkeypatch, leave, moving
):
    emptied.rig.show()
    film = emptied.film("Orbit Nine", 1, day="01-01")
    if leave:
        emptied.free["archive"] = 0
        emptied.stop(evict=True, seen=emptied.would().seen)
        assert len(json.loads(emptied.row()["leave"])) == 2
    else:
        emptied.stop()
        # Room for either by now, and not for both: a move that is given up holds none of it.
        season = emptied.rig.path("media", "tv", SHOW, "Season 1").iterdir()
        both = film.stat().st_size + sum(episode.stat().st_size for episode in season)
        emptied.free["archive"] = both - 1
    if moving:
        moves.queue(
            emptied.conn, ("tv", 1, 1), emptied.rig.disks["media"], emptied.rig.disks["archive"],
            "emptying",
        )  # fmt: skip
    tv = emptied.rig.path("media", "tv")
    tv.chmod(0)

    emptied.minutes(3)
    assert emptied.sent == [] and "unread" not in emptied.left()
    clock = [now_utc()]
    monkeypatch.setattr(emptying, "now_utc", lambda: clock[0])
    for _ in range(8):
        clock[0] += timedelta(minutes=9)
        emptied.minutes(1)
    emptied.minutes(4)
    named, moved_on = emptied.left(), emptied.rest_moved()
    tv.chmod(0o755)

    assert named == {"unread": [f"{SHOW}, Season 1"]} and moved_on
    assert not film.exists() and ("unplug", "media") in emptied.sent


def test_a_season_in_a_closed_folder_goes_once_it_is_open_again(emptied):
    emptied.rig.show()
    emptied.stop()
    tv = emptied.rig.path("media", "tv")
    tv.chmod(0)
    emptied.minutes(2)
    tv.chmod(0o755)

    emptied.minutes()

    assert emptied.row()["state"] == "empty"
    assert emptied.rig.path("archive", "tv", SHOW, "Season 1", f"{SHOW} S01E01.mkv").exists()


def test_a_title_that_fits_nowhere_costs_none_with_leave(emptied):
    small = emptied.film("Orbit Nine", 1, day="01-01")
    large = emptied.film("The Long Way to Night Ferry", 2, day="02-01")
    emptied.keep("m2")
    emptied.free["archive"] = large.stat().st_size
    emptied.stop(evict=True, seen=emptied.would().seen)
    assert json.loads(emptied.row()["leave"]) == ["m1"]
    # Something else took the room meanwhile.
    emptied.free["archive"] = small.stat().st_size

    emptied.minutes()

    assert emptied.moved("Orbit Nine").exists()
    assert emptied.left() == {"no_room": ["The Long Way to Night Ferry"]}


def test_a_title_with_leave_is_moved_once_all_that_is_left_fits(emptied):
    film = _leave_for_one(emptied)
    emptied.free["archive"] = 1 << 40

    emptied.minutes()

    assert not film.exists() and emptied.moved("Orbit Nine").exists()


def test_a_copy_plex_never_listed_stays_until_the_person_asks_again(emptied, monkeypatch):
    film = emptied.film("Night Ferry", 1, day="01-01")
    emptied.stop()
    clock = {"on": timedelta(0)}
    monkeypatch.setattr(moves, "now_utc", lambda: now_utc() + clock["on"])
    with monkeypatch.context() as patch:
        patch.setattr(type(emptied.rig.fake), "scan", lambda self, key, path=None: None)
        emptied.minutes(2)
        clock["on"] = timedelta(hours=25)
        emptied.minutes(2)
    assert emptied.left() == {"unlisted": ["Night Ferry"]} and emptied.rest_moved()

    clock["on"] = timedelta(hours=75)
    emptied.minutes(3)
    assert film.exists() and not emptied.moved("Night Ferry").exists()

    emptying.keep_using(emptied.conn, emptied.rig.disks["media"])
    emptied.stop()
    clock["on"] = timedelta(0)
    emptied.minutes()
    assert emptied.moved("Night Ferry").exists()


def test_a_film_does_not_stay_with_a_copy_plex_lists_no_more(emptied, monkeypatch):
    film = emptied.film("Night Ferry", 1, day="01-01")
    emptied.stop()
    with monkeypatch.context() as patch:
        _undeletable(patch, "Night Ferry")
        emptied.minutes(2)
    assert emptied.rig.current_path() == [str(emptied.moved("Night Ferry"))]

    monkeypatch.setattr(moves, "now_utc", lambda: now_utc() + timedelta(hours=25))
    monkeypatch.setattr(moves, "_plex_has_the_copy", lambda *args: False)
    emptied.minutes(2)

    assert emptied.rig.current_path() == [str(film)] and film.exists()
    assert emptied.left() == {"unlisted": ["Night Ferry"]}


def test_a_download_not_filed_yet_is_nothing_of_the_persons_that_stays(emptied):
    video = emptied.rig.path("media", "films", ".mediaman-incoming", "movies", "x", "x.mkv")
    video.parent.mkdir(parents=True)
    video.write_bytes(b"x")
    emptied.stop()

    emptied.minutes(2)

    assert emptied.row()["state"] == "empty"


def test_a_download_held_on_the_disk_is_named_and_the_disk_is_not_empty(emptied):
    emptied.film("Night Ferry", 1, day="01-01")
    emptied.stop()
    _download_on_its_way(emptied)
    emptied.conn.execute("UPDATE engine_grabs SET state = 'held'")
    emptied.conn.commit()

    emptied.minutes()

    assert emptied.moved("Night Ferry").exists()
    assert emptied.left() == {"download": ["Night Ferry"]}
    assert not emptied.rest_moved() and emptied.sent == []
    assert emptied.row()["state"] == "emptying"
