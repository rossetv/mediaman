"""Stopping the use of a disk: what moves, what is evicted, and when it is called empty."""

from __future__ import annotations

import errno
import json

import pytest

from mediaman.domain.disks import emptying, moves
from mediaman.domain.engine import current
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.transfer import Failed, Failure
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.search.space import Rooms
from mediaman.domain.eviction import disks as eviction_disks
from mediaman.domain.mail import disks as mail
from mediaman.platform import db as database
from mediaman.shared.time import now_utc
from tests.helpers.factories import insert_media_item, insert_settings
from tests.helpers.fake_plex import SERVER, TOKEN
from tests.unit.domain.disks.test_moves import FILM, SHOW, Rig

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
            disk = "archive" if "/archive/" in folder else "media"
            held = sum(f.stat().st_size for f in (self.rig.top / disk).rglob("*.mkv"))
            return self.free[disk] - (held if disk == "archive" else 0) + 20 * GB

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
        self.stays: dict[str, list[str]] = {}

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
    assert emptying.left(emptied.conn, emptied.rig.disks["media"]) == (
        [f"{SHOW}, Season 1"],
        [],
        [],
    )
    assert emptied.row()["state"] == "emptying"
    # The disk's own error is counted against it.
    assert "EIO" in emptied.row()["errors"]


def test_a_subtitle_that_cannot_be_read_stays_and_the_film_moves(emptied, monkeypatch):
    film = emptied.film("Night Ferry", 1, day="01-01")
    subtitle = film.with_suffix(".en.srt")
    subtitle.write_text("words")
    _fails_to_read(monkeypatch, ".srt")
    emptied.stop()

    emptied.minutes()

    assert not film.exists() and emptied.moved("Night Ferry").exists()
    assert subtitle.read_text() == "words"
    assert emptying.left(emptied.conn, emptied.rig.disks["media"]) == (["Night Ferry"], [], [])
    assert emptied.row()["state"] == "emptying"
    # All that can move has, so the disk can go, and the one mail names what stays.
    assert ("unplug", "media") in emptied.sent
    assert list(emptied.stays.values()) == [["Night Ferry"]]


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
    left = emptying.left(emptied.conn, emptied.rig.disks["media"])
    assert left == ([], [], ["films/Garden party.mkv"])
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
    assert emptying.left(emptied.conn, emptied.rig.disks["media"])[2] == [
        "films/Night Ferry/extra.mkv"
    ]


def test_a_video_left_in_a_library_folder_keeps_the_disk_from_being_empty(emptied):
    stray = emptied.rig.path("media", "films", "not on record.mkv")
    stray.write_bytes(b"x")
    emptied.stop()

    emptied.minutes(2)
    assert emptied.row()["state"] == "emptying"
    stray.unlink()
    emptied.minutes(1)

    assert emptied.row()["state"] == "empty"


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


def test_a_title_plex_would_list_twice_is_left_and_named(emptied):
    _listed_twice(emptied)
    emptied.stop()

    emptied.minutes(2)

    assert emptying.left(emptied.conn, emptied.rig.disks["media"]) == ([], [FILM], [])
    assert emptied.row()["state"] == "emptying"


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
    bad = [{"from": str(season / f"{SHOW} S01E02.mkv"), "made": False}]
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
    emptied.free["archive"] = 0

    emptied.minutes(3)

    assert emptying.left(emptied.conn, emptied.rig.disks["media"])[1] == [FILM]
    assert emptied.sent == []
