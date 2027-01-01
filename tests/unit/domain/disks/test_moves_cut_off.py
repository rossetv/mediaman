"""A move that is cut off: whatever happens, one whole copy of each file is left, mediaman and
Plex agree on where it is, and the move ends."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
import requests

from mediaman.domain.disks import absence, claims, moves, trash
from mediaman.domain.engine.library import parted, plex_paths, store
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.platform.db import write_transaction
from mediaman.platform.storage import deletion as storage
from mediaman.shared.time import now_utc
from tests.helpers.fake_plex import SERVER, Media
from tests.unit.domain.disks.test_moves import NOW, SHOW, Rig

DAY = timedelta(days=1, minutes=1)
_ACTIVE = ("queued", "copying", "copied", "switched")


class Cut(Rig):
    def __init__(self, conn, tmp_path, monkeypatch):
        super().__init__(conn, tmp_path, monkeypatch)
        self.monkeypatch = monkeypatch
        self.now = now_utc()
        monkeypatch.setattr(moves, "now_utc", lambda: self.now)
        monkeypatch.setattr(parted, "plex_sessions", lambda conn, key: [])
        monkeypatch.setattr(absence.mail, "send", lambda *args, **kwargs: None)

    def episode(self, disk, number):
        return self.path(disk, "tv", SHOW, "Season 1", f"{SHOW} S01E0{number}.mkv")

    def season(self):
        """A season of two episodes, the first with a subtitle, and the move of it."""
        series = self.show()
        self.episode("media", 1).with_suffix(".en.srt").write_text("words")
        return series, self.queue(("tv", series, 1))

    def until(self, state, move):
        """Carry the move on to *state* and no further."""
        with self.monkeypatch.context() as patch:
            patch.setattr(moves, "_watched", lambda *args: True)
            self.run()
        assert self.row(move)["state"] == "copied"
        if state == "switched":
            with write_transaction(self.conn):
                assert moves.switch(self.conn, move)

    def unplug(self, disk):
        (self.top / disk).rename(self.top.parent / f"away-{disk}")
        self.look()

    def plug(self, disk):
        (self.top.parent / f"away-{disk}").rename(self.top / disk)

    def gone(self, disk):
        absence.count_as_gone(self.conn, self.disks[disk], by="person")

    def look(self, after=timedelta(minutes=1)):
        self.now += after
        absence.look(self.conn, self.plex, self.now, secret_key="k")

    def tick(self, times=2):
        """Some minutes go by, in which Plex looks at its folders by itself."""
        for _ in range(times):
            self.look()
            self.run()
            for section in ("1", "2"):
                self.fake.scan(section)

    def days_go_by(self):
        for _ in range(3):
            self.look(DAY)
            self.tick()

    def active(self):
        return [
            (row["state"], row["error"])
            for row in self.conn.execute("SELECT state, error FROM engine_moves")
            if row["state"] in _ACTIVE
        ]

    def in_plex(self, file):
        item = self.fake.item_of(file)
        return [] if item is None else [m.file for m in item.media if not m.deleted]

    def silence(self):
        def refuse(method, where, query):
            if where.startswith(SERVER):
                raise requests.ConnectionError("no answer")

        self.fake.on_call = refuse

    def speak(self):
        self.fake.on_call = lambda method, where, query: None


@pytest.fixture
def rig(conn, tmp_path, monkeypatch):
    return Cut(conn, tmp_path, monkeypatch)


class _Crash(Exception):
    pass


def _cut_after(rig, count):
    """Have mediaman stop after *count* steps: what a move stores, and each file it deletes."""
    left = [count]

    def cutting(owner, name):
        real = getattr(owner, name)

        def stopping(*args, **kwargs):
            done = real(*args, **kwargs)
            left[0] -= 1
            if left[0] == 0:
                raise _Crash
            return done

        rig.monkeypatch.setattr(owner, name, stopping)

    cutting(moves, "_set")
    cutting(moves, "_step")
    cutting(storage, "_unlink_regular_file")


def _pulled(disk):
    def happens(rig):
        rig.unplug(disk)
        rig.tick()
        rig.plug(disk)

    return happens


def _gone(disk):
    def happens(rig):
        copies = [rig.episode("archive", n) for n in (1, 2)]
        rig.unplug(disk)
        rig.gone(disk)
        rig.tick()
        assert rig.active() == [] or disk == "archive"
        if disk == "media":
            # What was copied plays from the disk that is there.
            for copy, current in zip(copies, rig.current_path("tv"), strict=True):
                assert not copy.exists() or current == str(copy)
        rig.plug(disk)

    return happens


def _silent(rig):
    rig.silence()
    for _ in range(2):
        rig.look()
        rig.run()
    rig.speak()


def _changed(disk, suffix):
    def happens(rig):
        file = rig.episode(disk, 1).with_suffix(suffix)
        if file.exists():
            file.write_bytes(b"put right by hand")

    return happens


_HAPPENINGS = {
    "nothing": lambda rig: None,
    "the source is pulled": _pulled("media"),
    "the source is gone": _gone("media"),
    "the target is pulled": _pulled("archive"),
    "the target is gone": _gone("archive"),
    "plex is silent": _silent,
    "the original is changed": _changed("media", ".mkv"),
    "the copy is changed": _changed("archive", ".mkv"),
    "the subtitle is changed": _changed("media", ".en.srt"),
    "the copied subtitle is changed": _changed("archive", ".en.srt"),
}
# One more than a move of the season takes: the last is not cut off.
_LAST = 20


@pytest.mark.parametrize("what", _HAPPENINGS)
@pytest.mark.parametrize("cut", range(1, _LAST + 1))
def test_one_whole_copy_is_left_and_the_move_ends(rig, cut, what):
    rig.season()
    with rig.monkeypatch.context() as patch:
        rig.monkeypatch, kept = patch, rig.monkeypatch
        _cut_after(rig, cut)
        try:
            rig.run()
        except _Crash:
            crashed = True
        else:
            crashed = False
        rig.monkeypatch = kept
    assert crashed == (cut < _LAST)

    # A changed copy is all there is of a file only once its original has gone.
    by_hand = what != "the copy is changed" or not rig.episode("media", 1).exists()
    _HAPPENINGS[what](rig)
    rig.tick()
    rig.days_go_by()

    assert rig.active() == []
    assert claims.held(rig.conn, "tv", 1, 1) is None
    listed = {e["number"]: e["path"] for e in json.loads(rig.item("s1")["episode_keys"])}
    for number, current in enumerate(rig.current_path("tv"), 1):
        there = [f for d in ("media", "archive") if (f := rig.episode(d, number)).exists()]
        assert [str(f) for f in there] == [current]
        whole = [f"episode {number}".encode() * 100, *[b"put right by hand"] * by_hand]
        assert there[0].read_bytes() in whole
        assert rig.in_plex(there[0]) == [current] and listed[number] == current
    assert Path(rig.current_path("tv")[0]).with_suffix(".en.srt").exists()
    assert rig.conn.execute("SELECT COUNT(*) FROM engine_parted_files").fetchone()[0] == 0


def _half_deleted(rig, move):
    """The move of the season cut off with its first original gone and the second one busy."""
    rig.until("switched", move)
    real = storage._unlink_regular_file

    def busy(path, *args, **kwargs):
        if "S01E02" in str(path):
            raise OSError("busy")
        return real(path, *args, **kwargs)

    with rig.monkeypatch.context() as patch:
        patch.setattr(storage, "_unlink_regular_file", busy)
        rig.run()
    assert rig.row(move)["error"] == "delete_failed"
    assert not rig.episode("media", 1).exists() and rig.episode("media", 2).exists()


def test_the_original_goes_only_while_its_copy_is_whole(rig):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.until("switched", move)
    whole = rig.original().read_bytes()
    rig.copy().write_bytes(whole[:50])

    rig.tick()

    assert rig.original().read_bytes() == whole
    assert rig.current_path() == [str(rig.original())]


@pytest.mark.parametrize("state", ["copied", "switched"])
@pytest.mark.parametrize("lost", ["media", "archive"])
def test_one_copy_is_left_once_both_disks_are_back_from_being_away_together(rig, state, lost):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.until(state, move)
    rig.unplug("media")
    rig.unplug("archive")

    rig.gone(lost)
    rig.plug("archive" if lost == "media" else "media")
    rig.tick()
    [current] = rig.current_path()
    assert Path(current).exists() and lost not in Path(current).relative_to(rig.top).parts
    rig.plug(lost)
    rig.tick()
    rig.days_go_by()

    assert [str(f) for f in (rig.original(), rig.copy()) if f.exists()] == rig.current_path()
    assert rig.active() == []


def test_a_film_whose_original_is_away_outlives_the_target_that_is_taken_off(rig):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.until("switched", move)
    rig.unplug("media")
    rig.unplug("archive")
    rig.gone("archive")
    _taken_off(rig, "archive")

    rig.plug("media")
    rig.tick()

    assert rig.original().exists() and rig.current_path() == [str(rig.original())]


def test_a_target_gone_with_both_away_costs_no_original_that_is_left(rig):
    _, move = rig.season()
    _half_deleted(rig, move)
    rig.unplug("media")
    rig.unplug("archive")

    rig.gone("archive")
    rig.plug("media")
    rig.tick()
    assert rig.current_path("tv")[1] == str(rig.episode("media", 2))

    rig.plug("archive")
    rig.tick()
    rig.days_go_by()
    for number, current in enumerate(rig.current_path("tv"), 1):
        there = [f for d in ("media", "archive") if (f := rig.episode(d, number)).exists()]
        assert [str(f) for f in there] == [current]


def test_an_original_changed_after_others_went_is_given_back_alone(rig):
    _, move = rig.season()
    _half_deleted(rig, move)
    rig.episode("media", 2).write_bytes(b"retagged")

    rig.tick()

    assert rig.row(move)["state"] == "done"
    assert rig.current_path("tv") == [str(rig.episode("archive", 1)), str(rig.episode("media", 2))]
    assert rig.episode("archive", 1).exists() and not rig.episode("archive", 2).exists()
    assert rig.noted() == [str(rig.episode("archive", 1))]


def test_a_target_away_after_part_was_deleted_gives_back_what_is_still_there(rig):
    _, move = rig.season()
    _half_deleted(rig, move)

    rig.unplug("archive")
    rig.tick()

    assert rig.current_path("tv") == [str(rig.episode("archive", 1)), str(rig.episode("media", 2))]
    rig.plug("archive")
    rig.tick()
    assert rig.active() == []
    assert rig.current_path("tv") == [str(rig.episode("archive", n)) for n in (1, 2)]
    assert not rig.episode("media", 2).exists()


def test_a_copy_is_not_cleared_away_while_its_original_cannot_be_reached(rig):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.until("copied", move)
    rig.unplug("media")
    assert moves.cancel(rig.conn, move)

    rig.tick()
    assert rig.copy().exists()

    rig.plug("media")
    rig.tick()
    assert rig.original().exists() and not rig.copy().exists()


@pytest.mark.parametrize("when", ["before its disk was gone", "while its disk is there"])
def test_a_cancelled_move_leaves_the_copy_whose_original_is_lost(rig, when):
    movie = rig.film()
    rig.original().with_suffix(".en.srt").write_text("words")
    move = rig.queue(("movie", movie, None))
    rig.until("copied", move)
    if when == "while its disk is there":
        rig.original().unlink()
        assert moves.cancel(rig.conn, move)
    else:
        rig.unplug("media")
        assert moves.cancel(rig.conn, move)
        rig.gone("media")

    rig.tick()

    assert rig.copy().exists() and rig.copy().with_suffix(".en.srt").exists()
    assert rig.current_path() == [str(rig.copy())]
    assert rig.item()["file_path"] == str(rig.copy())
    assert rig.noted() == [str(rig.copy())]


def test_a_copy_goes_with_its_original_once_the_title_has_another_file(rig):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.until("copied", move)
    assert moves.cancel(rig.conn, move)
    better = rig.original().with_name("better.mkv")
    better.write_bytes(b"better")
    store.add_movie_file(rig.conn, movie, better.name, NOW, size_bytes=6)
    rig.original().unlink()

    rig.tick()

    assert not rig.copy().exists() and rig.current_path() == [str(better)]


def test_what_became_the_titles_file_is_not_cleared_away(rig):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.until("copied", move)
    assert moves.cancel(rig.conn, move)
    rig.conn.execute(
        "UPDATE engine_movie_files SET root_folder_id = ?, folder = ?",
        (rig.roots["archive", "movie"], rig.copy().parent.name),
    )
    rig.conn.commit()

    rig.run()

    assert rig.copy().exists()


def _taken_off(rig, disk):
    other = "archive" if disk == "media" else "media"
    rig.fake.set_folders("1", [str(rig.path(other, "films"))])
    rig.fake.set_folders("2", [str(rig.path(other, "tv"))])
    absence.take_off(rig.conn, rig.plex, rig.disks[disk])


def test_a_moved_film_keeps_its_subtitles_when_its_old_disk_is_taken_off(rig):
    movie = rig.film()
    rig.original().with_suffix(".en.srt").write_text("words")
    move = rig.queue(("movie", movie, None))
    rig.until("copied", move)
    rig.unplug("media")
    rig.gone("media")
    _taken_off(rig, "media")

    rig.tick()

    assert rig.row(move)["state"] == "done"
    assert rig.copy().exists() and rig.copy().with_suffix(".en.srt").exists()
    assert rig.current_path() == [str(rig.copy())]


@pytest.mark.parametrize("suffix", [".mkv", ".en.srt"])
def test_a_file_that_grew_before_it_was_copied_holds_nothing_up(rig, suffix):
    movie = rig.film()
    rig.original().with_suffix(".en.srt").write_text("words")
    move = rig.queue(("movie", movie, None))
    real = moves._copy

    def grown(*args):
        rig.original().with_suffix(suffix).write_bytes(b"longer than it was" * 200)
        rig.monkeypatch.setattr(moves, "_copy", real)
        return real(*args)

    rig.monkeypatch.setattr(moves, "_copy", grown)
    rig.tick()

    assert rig.row(move)["state"] == "done"
    assert rig.copy().with_suffix(suffix).read_bytes() == b"longer than it was" * 200


def test_a_move_with_no_original_left_ends_whatever_became_of_the_subtitle(rig):
    movie = rig.film()
    rig.original().with_suffix(".en.srt").write_text("words")
    move = rig.queue(("movie", movie, None))
    rig.until("switched", move)
    with rig.monkeypatch.context() as patch:
        patch.setattr(moves, "_tidy_and_scan", _refuse)
        rig.run()
    assert rig.row(move)["state"] == "switched" and not rig.original().exists()
    rig.copy().with_suffix(".en.srt").write_text("other words")

    rig.run()

    assert rig.row(move)["state"] == "done"


def _refuse(*args):
    raise requests.ConnectionError("no answer")


def test_a_gone_disk_holds_up_neither_the_title_nor_the_trash(rig, monkeypatch):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.until("switched", move)
    # Plex has the disks at a folder of its own.
    monkeypatch.setattr(
        plex_paths.ToPlex, "map", lambda self, path: path.replace(str(rig.top), "/plex")
    )

    rig.unplug("media")
    rig.gone("media")

    assert claims.held(rig.conn, "movie", movie, None) is None
    rig.conn.execute("UPDATE engine_plex_scans SET state = 'sent', sent_at = ?", (NOW,))
    rig.conn.commit()
    assert trash._may_empty(rig.conn)
    assert rig.noted() == [str(rig.copy()).replace(str(rig.top), "/plex")]


@pytest.mark.parametrize("state", ["copied", "switched"])
def test_a_key_plex_no_longer_has_is_read_again(rig, state):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.until(state, move)
    old = rig.fake.item_of(rig.original())
    del rig.fake.items[old.key]
    rig.fake.scan("1")
    assert rig.fake.item_of(rig.original()).key != old.key

    rig.run()

    assert rig.row(move)["state"] == "done"
    assert rig.in_plex(rig.copy()) == [str(rig.copy())]


def test_an_original_that_cannot_be_deleted_for_a_day_gets_the_title_back(rig):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.until("switched", move)
    original = str(rig.original())
    real = storage._unlink_regular_file

    def refused(path, *args, **kwargs):
        if str(path).endswith(original[-40:]) and "/media/" in str(path):
            raise PermissionError("not allowed")
        return real(path, *args, **kwargs)

    rig.monkeypatch.setattr(storage, "_unlink_regular_file", refused)
    rig.run()
    assert (rig.row(move)["state"], rig.row(move)["error"]) == ("switched", "delete_failed")

    rig.look(DAY)
    rig.tick()

    assert (rig.row(move)["state"], rig.row(move)["error"]) == ("failed", "delete_failed")
    assert rig.current_path() == [original] and not rig.copy().exists()


@pytest.mark.parametrize("why", ["plex would drop the title", "plex does not show the copy"])
def test_the_original_stays_until_plex_can_do_without_it(rig, why):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.until("switched", move)
    with rig.monkeypatch.context() as patch:
        if why == "plex would drop the title":
            patch.setattr(PlexClient, "trash_stays", lambda self: False)
        else:
            patch.setattr(rig.fake, "scan", lambda *args: None)
            item = rig.fake.item_of(rig.copy())
            item.media = [m for m in item.media if m.file != str(rig.copy())]
        rig.run()

    assert rig.row(move)["state"] == "switched" and rig.original().exists()


def test_an_episode_of_the_same_file_is_not_joined_to_the_other(rig):
    """A file of two episodes is listed by both, and Plex makes a new item of the first, which was
    matched by hand."""
    series = rig.show()
    first, second = (rig.episode("media", n) for n in (1, 2))
    one, two = rig.fake.item_of(first), rig.fake.item_of(second)
    second.unlink()
    two.media = [Media(9000, str(first), first.stat().st_size)]
    one.by_hand = True
    (file_id,) = rig.conn.execute("SELECT MIN(id) FROM engine_episode_files").fetchone()
    rig.conn.execute("UPDATE engine_episodes SET file_id = ?", (file_id,))
    rig.conn.execute("DELETE FROM engine_episode_files WHERE id != ?", (file_id,))
    rig.conn.execute(
        "UPDATE media_items SET tracked_files = ?, episode_keys = ?",
        (
            json.dumps([{"path": str(first)}]),
            json.dumps(
                [
                    {"key": i.key, "number": n, "path": str(first)}
                    for n, i in enumerate((one, two), 1)
                ]
            ),
        ),
    )
    rig.conn.commit()
    real = rig.fake.scan

    def scan(section, path=None):
        real(section, path)
        copy = rig.episode("archive", 1)
        if copy.exists() and str(copy) not in [m.file for m in two.media]:
            two.media.append(Media(9001, str(copy), copy.stat().st_size))

    rig.monkeypatch.setattr(rig.fake, "scan", scan)

    move = rig.queue(("tv", series, 1))
    rig.run()

    assert rig.row(move)["state"] == "done"
    assert set(rig.fake.items) == {one.key, two.key}
    assert all(str(rig.episode("archive", 1)) in [m.file for m in i.media] for i in (one, two))


def test_a_second_copy_stays_while_plex_would_drop_the_title(rig):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.until("switched", move)
    rig.unplug("media")
    rig.gone("media")
    rig.plug("media")
    rig.tick()
    with rig.monkeypatch.context() as patch:
        patch.setattr(PlexClient, "trash_stays", lambda self: False)
        rig.look(DAY)
    assert rig.original().exists() and rig.copy().exists()

    rig.look(DAY)

    assert not rig.original().exists() and rig.copy().exists()


def _with_trailer(rig):
    """A film with a trailer in its folder, its move, and the trailer's two places."""
    movie = rig.film()
    trailer = rig.original().with_name("trailer.mkv")
    trailer.write_bytes(b"trailer")
    return rig.queue(("movie", movie, None)), trailer, rig.copy().with_name("trailer.mkv")


def test_an_extra_stays_while_its_copy_is_not_whole(rig):
    move, trailer, copied = _with_trailer(rig)
    rig.until("switched", move)
    copied.write_bytes(b"")

    rig.tick()

    assert trailer.read_bytes() == b"trailer"
    assert not rig.original().exists()


def test_the_copy_of_an_extra_whose_original_is_lost_outlives_the_cancel(rig):
    move, trailer, copied = _with_trailer(rig)
    rig.until("copied", move)
    trailer.unlink()
    assert moves.cancel(rig.conn, move)

    rig.tick()

    assert copied.read_bytes() == b"trailer"
    assert not rig.copy().exists()


def test_a_title_that_had_gone_over_to_a_disk_now_gone_is_given_back(rig):
    movie = rig.film()
    move = rig.queue(("movie", movie, None))
    rig.until("switched", move)

    rig.unplug("archive")
    rig.gone("archive")

    assert rig.current_path() == [str(rig.original())]
    assert rig.item()["file_path"] == str(rig.original())
    assert rig.noted() == []
