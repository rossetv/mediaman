"""What an admin has removed to make room for a title is what they were shown, and never more:
passes over real files, with free space read from what those files take up."""

from __future__ import annotations

import contextlib
import json
import os
import random
import threading
from concurrent.futures import Future
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediaman.domain.downloads import space
from mediaman.domain.downloads.space import Space
from mediaman.domain.engine.api import NO_ROOM as ROOM_WORDS
from mediaman.domain.engine.api import QueueItem, QueueStatus, TitleKey
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing import watcher
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.search import wishes
from mediaman.domain.eviction import orders, press, removing, run
from mediaman.domain.eviction.config import EvictionConfig
from mediaman.domain.eviction.copies import CopyResult
from mediaman.domain.eviction.disks import NO_ANSWER
from mediaman.domain.eviction.orders import read_orders, reserves
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.eviction.removed import note_removal
from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction
from tests.helpers.factories import insert_media_item, insert_settings
from tests.helpers.fake_plex import SERVER, FakePlex
from tests.unit.domain.eviction.test_room_for_downloads import (  # noqa: F401 - fixtures
    ISO,
    KEEP,
    NO_ROOM,
    NOW,
    UNIT,
    _better,
    keep_forever,
    search,
    tracks,
    world,
    write,
)


def settings(home, **values: str) -> None:
    for key, value in values.items():
        home.conn.execute("UPDATE settings SET value = ? WHERE key = ?", (value, key))
    home.conn.commit()


@pytest.fixture
def home(world, monkeypatch):  # noqa: F811
    """The disks with eviction switched off, and the queue as the engine itself tells it."""
    settings(world, eviction_mode="off")
    parts = RuntimeParts(
        mode="on", connect=lambda: world.conn, runner=SimpleNamespace(waited_for=frozenset),
        grabber=None, watcher=None,
        workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    live = LiveEngine(parts, clock=lambda: world.now)
    monkeypatch.setattr(world.engine, "queue", live.queue)
    monkeypatch.setattr(press, "library_disks", lambda conn: run.library_disks(conn))
    # The world's clock, for whoever asks what room is kept.
    monkeypatch.setattr(orders, "now_utc", lambda: world.now)
    monkeypatch.setattr(space, "library_disks", lambda conn: run.library_disks(conn))
    monkeypatch.setattr(press, "check_now", lambda conn, media_id: CopyResult(True))
    return world


def held(home, ref: str = "Amber", units: int = 8) -> TitleKey:
    """A finished download of so many units there is no room for. To be copied it takes one more
    to spare."""
    home.download(ref, units, copied=True)
    home.imports(ref, [units], error=NO_ROOM)
    ((number,),) = home.conn.execute(
        "SELECT m.tmdb_id FROM engine_movies m JOIN engine_grabs g ON g.title_id = m.id"
        " WHERE g.tracking_id = ?",
        (ref,),
    ).fetchall()
    return TitleKey("movie", number)


def show(home, key: TitleKey, *refs: str, searched: bool = False) -> press.Shown:
    return press.work_out(
        home.conn,
        key,
        refs,
        searched=searched,
        read_sessions=lambda: [],
        read_libraries=lambda: home.plex,
        now=home.now,
    )


def names(shown: press.Shown) -> list[str]:
    return [one.id for share in shown.shares for _, one in share.titles]


def order(home, key: TitleKey, *refs: str, searched: bool = False) -> list[str]:
    """Has what is shown removed; its titles, by id."""
    shown = show(home, key, *refs, searched=searched)
    press.place(home.conn, shown, by="sam", now=home.now)
    return names(shown)


def gone(home) -> set[str]:
    """The titles whose video is no longer there."""
    return {
        f"old{n}"
        for n in range(1, home.titles + 1)
        if not any((lib / f"Old {n}" / "film.mkv").exists() for lib in (home.library, home.second))
    }


def told(home):
    """The one order there is."""
    (found,) = read_orders(home.conn)
    return found


def refused(home, key: TitleKey, *refs: str) -> str:
    with pytest.raises(press.Refused) as caught:
        show(home, key, *refs)
    return caught.value.code


def season(home, show_name: str, number: int, units: int, days: int = 800) -> Path:
    """A season of *show_name*, of one file in a folder of its own."""
    path = home.library / show_name / f"Season {number}" / "e1.mkv"
    write(path, units)
    key = f"{show_name}-{number}"
    insert_media_item(
        home.conn, id=key, plex_rating_key=key, plex_library_id=1, media_type="tv_season",
        title=show_name, show_title=show_name, show_rating_key=show_name, season_number=number,
        added_at=(NOW - timedelta(days=days)).isoformat(), file_path=str(path.parent),
        file_size_bytes=units * UNIT,
    )  # fmt: skip
    tracks(home.conn, key, path)
    home.engine.know_show(900, show_name, tvdb_id=9000, seasons={1: [NOW.date()], 2: [NOW.date()]})
    home.engine.add_title(TitleKey("tv", 900))
    home.conn.execute("UPDATE media_items SET tmdb_id = 900 WHERE id = ?", (key,))
    home.conn.commit()
    return path


def being_replaced(home, media_id: str) -> None:
    home.conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id, step,"
        " pressed_at, updated_at) VALUES (?, 'sam', 'x', ?, 'radarr', 1, 'downloading', ?, ?)",
        (media_id, media_id, ISO, ISO),
    )
    home.conn.commit()


# --- what is shown ---------------------------------------------------------------------------


def test_what_was_shown_goes_and_nothing_else_with_eviction_off(home):
    for _ in range(6):
        home.title(3)
    home.set_free(1)
    key = held(home)

    # 9 are needed at once and 1 is free.
    shown = order(home, key, "Amber")
    assert shown == ["old1", "old2", "old3"]
    assert gone(home) == set()

    home.run_pass()
    home.run_pass()
    assert gone(home) == set(shown)
    assert home.free() == 10 * UNIT
    found = told(home)
    assert (found.is_open, found.said, set(found.gone), found.need) == (False, "", set(shown), 0)
    asked, evicted = (
        home.conn.execute(
            "SELECT COUNT(*), MAX(detail) FROM audit_log WHERE action = ?", (action,)
        ).fetchone()
        for action in ("room_asked", "evicted")
    )
    assert tuple(asked) == (1, "for:Amber") and tuple(evicted) == (3, "for:Amber")
    assert home._evicted(str(home.library)) == 9, "it counts in the day's total"


def test_showing_what_would_go_changes_nothing(home):
    home.title(9)
    home.set_free(1)
    key = held(home)
    before = list(home.conn.iterdump())

    assert names(show(home, key, "Amber")) == ["old1"]
    assert list(home.conn.iterdump()) == before
    assert gone(home) == set()


def test_no_title_is_shown_that_the_others_make_needless(home):
    for units in (1, 2, 9, 5):
        home.title(units)
    home.set_free(1)
    assert order(home, held(home), "Amber") == ["old3"]


def test_seasons_go_from_the_last_and_none_from_the_middle_of_a_show(home):
    season(home, "Salt Road", 1, 6)
    season(home, "Salt Road", 2, 3)
    home.title(1)
    home.set_free(1)
    # Season 1 alone would do for the last 5, but season 2 may not stay without it.
    assert names(show(home, held(home, units=5), "Amber")) == ["Salt Road-2", "Salt Road-1"]
    home.title(3)
    keep_forever(home.conn, "Salt Road-2")
    home.set_free(2)
    assert names(show(home, held(home, "Birch", 4), "Birch")) == ["old2"]


@pytest.mark.parametrize(
    "why",
    [
        "kept",
        "playing",
        "replaced",
        "downloading",
        "new",
        "linked",
        "other disk",
        "outside",
        "cannot be deleted",
    ],
)
def test_a_title_that_may_not_go_is_never_shown(home, why, monkeypatch, tmp_path):
    first = home.title(9, home.second if why == "other disk" else None)
    home.title(9)
    if why == "kept":
        keep_forever(home.conn, "old1")
    elif why == "playing":
        home.playing = frozenset({"old1"})
    elif why == "replaced":
        being_replaced(home, "old1")
    elif why == "downloading":
        queue = home.engine.queue
        its = QueueItem("x", TitleKey("movie", 1), "Old 1", QueueStatus.DOWNLOADING)
        monkeypatch.setattr(home.engine, "queue", lambda: [*queue(), its])
    elif why == "new":
        home.conn.execute("UPDATE media_items SET added_at = ? WHERE id = 'old1'", (ISO,))
    elif why == "linked":
        os.link(first, home.library / "link.mkv")
    elif why == "cannot be deleted":
        first.parent.chmod(0o555)
    elif why == "outside":
        monkeypatch.setenv(
            "MEDIAMAN_DELETE_ROOTS", ":".join([str(home.library / "Old 2"), str(home.second)])
        )
    home.conn.commit()
    home.set_free(1)
    key = held(home)

    if why == "outside":
        # Nothing but the inside of that one folder may be deleted from: its file may.
        assert names(show(home, key, "Amber")) == ["old2"]
        return
    try:
        assert order(home, key, "Amber") == ["old2"]
        home.run_pass()
        assert gone(home) == {"old2"}
    finally:
        first.parent.chmod(0o755)


def test_nothing_is_shown_where_all_that_may_go_is_not_enough(home):
    home.title(3)
    home.title(3)
    home.set_free(1)
    key = held(home)
    with pytest.raises(press.Refused) as caught:
        show(home, key, "Amber")
    assert (caught.value.code, caught.value.need, caught.value.frees) == (
        "not_enough",
        8 * UNIT,
        6 * UNIT,
    )


def test_nothing_is_shown_for_a_download_that_may_be_another_titles(home):
    home.title(9)
    home.set_free(1)
    key = held(home)
    home.conn.execute("UPDATE engine_grabs SET unsure = 1")
    home.conn.commit()
    assert refused(home, key, "Amber") == "not_sure"


def test_nothing_is_shown_where_there_is_room_or_it_is_on_its_way(home):
    home.title(9)
    home.title(9)
    home.set_free(9)
    key = held(home)
    assert refused(home, key, "Amber") == "room_now"

    # A file deleted a moment ago, whose space the disk has not given back.
    home.set_free(1)
    note_removal(home.conn, str(home.library / "gone.mkv"), 8 * UNIT, at=home.now)
    assert refused(home, key, "Amber") == "room_now"
    home.now += timedelta(minutes=11)
    assert names(show(home, key, "Amber")) == ["old1"]


def test_a_better_copy_nobody_asked_for_gives_up_its_room_before_a_title_is_shown(home):
    home.title(9)
    _better(home, "Better", 8)
    key = held(home, units=4)
    home.set_free(5)

    assert refused(home, key, "Amber") == "room_now"
    states = home.conn.execute("SELECT state FROM engine_grabs WHERE tracking_id = 'Better'")
    assert states.fetchone()[0] == "downloading", "looking stops nothing"


def test_what_a_stopped_download_still_has_there_is_counted_as_on_its_way(home, monkeypatch):
    settings(home, eviction_mode="on")
    monkeypatch.setattr(run, "left_today", lambda *a: 0)
    monkeypatch.setattr(
        run, "read_eviction_config", lambda conn: EvictionConfig("on", 1, 8, True, False)
    )
    monkeypatch.setattr(press, "read_eviction_config", run.read_eviction_config)
    for _ in range(4):
        home.title(4)
    home.download("Birch", 6)
    write(home.folder("Birch") / "film.mkv", 5)
    home.run_pass()
    home.set_free(1)
    key = held(home)
    home.to("Birch", "cancelled")
    home.run_pass()

    # 8 and the 1 that stays free, for the 1 that is free. One title is enough once the 5 of
    # Birch are there, and none is shown before.
    assert refused(home, key, "Amber") == "busy"
    home.taken_out["Birch"] = "refused"
    home.run_pass()
    assert names(show(home, key, "Amber")) == ["old1", "old2"]


def test_what_waits_for_a_disk_long_away_is_not_counted_as_leaving(home, monkeypatch):
    cfg = EvictionConfig("on", 10, 8, True, False)
    monkeypatch.setattr(run, "read_eviction_config", lambda conn: cfg)
    monkeypatch.setattr(press, "read_eviction_config", lambda conn: cfg)
    monkeypatch.setattr(run, "left_today", lambda *a: 0)
    for _ in range(4):
        home.title(5)
    home.download("Birch", 6, library=home.second)
    write(home.folder("Birch") / "film.mkv", 5)
    home.set_free(1)
    key = held(home)
    dead = replace(home.library_disk(home.second), trusted=False, reason=NO_ANSWER)
    monkeypatch.setattr(run, "library_disks", lambda c: [home.library_disk(home.library), dead])

    # 8, and the 10 that stay free, for the 1 that is free and the 5 of Birch, which go as soon
    # as it moves on to its own disk.
    assert len(names(show(home, key, "Amber"))) == 3
    for hours in range(26):
        run.remember_disks(home.conn, run.library_disks(home.conn), NOW + timedelta(hours=hours))
    home.now += timedelta(hours=25)
    shown = order(home, key, "Amber")
    assert len(shown) == 4
    home.run_pass()
    assert gone(home) == set(shown)


def test_another_download_under_way_there_is_left_the_room_it_still_needs(home):
    for _ in range(4):
        home.title(4)
    home.download("Birch", 6)
    home.set_free(7)
    key = held(home, units=4)

    # 7 are free: 6 for Birch and 4 for this.
    assert names(show(home, key, "Amber")) == ["old1"]


def test_nothing_is_shown_while_plex_cannot_list_its_libraries(home):
    home.title(9)
    home.set_free(1)
    key = held(home)
    home.plex = {}
    assert refused(home, key, "Amber") == "plex_unread"


def test_nothing_is_shown_until_the_client_says_what_it_still_has(home, monkeypatch):
    home.title(9)
    home.set_free(1)
    key = held(home)
    known = [False]
    monkeypatch.setattr(home.engine, "client_known", lambda: known[0])

    assert refused(home, key, "Amber") == "disk_unknown"

    known[0] = True
    order(home, key, "Amber")
    known[0] = False
    home.run_pass()
    assert gone(home) == set()
    known[0] = True
    home.run_pass()
    assert gone(home) == {"old1"}


# --- between the press and the pass ----------------------------------------------------------


def _touch(home, what: str) -> None:
    """Something happens to old1 once it was shown."""
    path = home.library / "Old 1" / "film.mkv"
    conn = home.conn
    if what == "kept":
        keep_forever(conn, "old1")
    elif what == "playing":
        home.playing = frozenset({"old1"})
    elif what == "begun":
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('mia','x',?)",
            (ISO,),
        )
        conn.execute(
            "INSERT INTO watch_progress (username, rating_key, media_item_id, position_s,"
            " updated_at) VALUES ('mia', 'old1', 'old1', 60, ?)",
            (ISO,),
        )
    elif what == "watched":
        conn.execute("UPDATE media_items SET last_watched_at = ? WHERE id = 'old1'", (ISO,))
    elif what == "another file":
        path.unlink()
        write(path, 4)
        write(path.with_name("new.mkv"), 1)
        path.with_name("new.mkv").unlink()
    elif what == "grown":
        write(path, 1)
        tracks(conn, "old1", path)
    elif what == "smaller":
        path.write_bytes(b"x" * UNIT)
    elif what == "moved":
        path.rename(path.with_name("other.mkv"))
        tracks(conn, "old1", path.with_name("other.mkv"))
    elif what == "linked":
        os.link(path, home.library / "link.mkv")
    elif what == "gone from the library":
        conn.execute("DELETE FROM media_items WHERE id = 'old1'")
    elif what == "being replaced":
        being_replaced(home, "old1")
    conn.commit()


@pytest.mark.parametrize(
    "what",
    [
        "kept", "playing", "begun", "watched", "another file", "grown", "smaller", "moved",
        "linked", "gone from the library", "being replaced",
    ],
)  # fmt: skip
def test_a_title_no_longer_as_it_was_shown_stays_and_none_takes_its_place(home, what):
    for _ in range(5):
        home.title(4)
    home.set_free(1)
    shown = order(home, held(home), "Amber")
    assert shown == ["old1", "old2"]
    there = set(home.library.rglob("*.mkv"))
    _touch(home, what)
    home.set_free(1)

    home.run_pass()
    home.run_pass()
    # The other alone would not make the room, so it does not go for nothing.
    assert {path for path in there if path.exists()} >= there - {
        home.library / "Old 1" / "film.mkv"
    }
    found = told(home)
    assert (found.said, found.gone, found.need) == ("stayed", (), 8 * UNIT)
    assert [name for name, _ in found.kept_back] == ["Old 1"]


def test_a_title_whose_dates_stop_being_readable_is_told_in_those_words(home):
    for _ in range(5):
        home.title(4)
    home.set_free(1)
    order(home, held(home), "Amber")
    home.conn.execute("UPDATE media_items SET added_at = 'garbage' WHERE id = 'old1'")
    home.conn.commit()

    home.run_pass()
    home.run_pass()

    assert told(home).kept_back == (("Old 1", "has dates that can’t be read"),)


def test_a_title_kept_while_another_goes_stays_and_the_row_says_what_is_missing(home, monkeypatch):
    for _ in range(5):
        home.title(4)
    home.set_free(1)
    order(home, held(home), "Amber")
    evict = run._Pass.evict

    def keeping(self, candidate, detail, disk):
        freed = evict(self, candidate, detail, disk)
        keep_forever(home.conn, "old2")
        return freed

    monkeypatch.setattr(run._Pass, "evict", keeping)
    home.run_pass()
    home.run_pass()

    assert gone(home) == {"old1"}
    found = told(home)
    assert (found.said, found.gone, found.freed, found.need) == (
        "stayed",
        ("old1",),
        4 * UNIT,
        4 * UNIT,
    )
    assert found.kept_back == (("Old 2", "was kept meanwhile"),)


def test_none_goes_beside_one_that_can_no_longer_be_deleted(home):
    home.title(4)
    other = home.title(4)
    home.set_free(1)
    order(home, held(home), "Amber")
    other.parent.chmod(0o555)
    try:
        home.run_pass()
    finally:
        other.parent.chmod(0o755)
    assert gone(home) == set()
    assert told(home).kept_back == (("Old 2", "can’t be deleted now"),)


def test_fewer_go_when_less_is_needed_by_then(home):
    for _ in range(3):
        home.title(4)
    home.set_free(1)
    assert order(home, held(home), "Amber") == ["old1", "old2"]
    home.set_free(5)

    home.run_pass()
    home.run_pass()
    assert len(gone(home)) == 1
    assert told(home).said == ""


def test_no_other_goes_when_more_is_needed_by_then(home):
    for _ in range(5):
        home.title(4)
    home.set_free(3)
    assert order(home, held(home), "Amber") == ["old1", "old2"]
    home.set_free(0)

    home.run_pass()
    assert gone(home) == set()
    assert (told(home).said, told(home).need) == ("stayed", 9 * UNIT)


@pytest.mark.parametrize("why", ["cancelled", "goes on by itself"])
def test_nothing_goes_for_a_download_that_no_longer_waits(home, why):
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    home.to("Amber", "cancelled" if why == "cancelled" else "importing")

    home.run_pass()
    assert gone(home) == set()
    assert read_orders(home.conn) == []


def test_a_title_no_copy_of_which_is_found_stays(home, monkeypatch):
    settings(home, evict_only_recoverable="true")
    for _ in range(3):
        home.title(9)
    home.set_free(1)
    monkeypatch.setattr(press, "check_now", lambda conn, media_id: CopyResult(False, "none_found"))
    shown = show(home, held(home), "Amber")
    assert [one.status for share in shown.shares for one, _ in share.titles] == ["unchecked"]
    press.place(home.conn, shown, by="sam", now=home.now)

    home.run_pass()
    assert gone(home) == set()
    assert told(home).kept_back[0][0] == "Old 1"


def test_a_title_kept_while_a_copy_of_it_is_looked_for_stays(home, monkeypatch):
    settings(home, evict_only_recoverable="true")
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")

    def keeping(conn, media_id):
        keep_forever(conn, media_id)
        return CopyResult(True)

    monkeypatch.setattr(press, "check_now", keeping)
    home.run_pass()
    assert gone(home) == set()
    assert told(home).kept_back == (("Old 1", "was kept meanwhile"),)


def test_two_seasons_of_a_show_both_go_as_shown(home):
    season(home, "Salt Road", 1, 5)
    season(home, "Salt Road", 2, 5)
    home.set_free(1)
    assert order(home, held(home), "Amber") == ["Salt Road-2", "Salt Road-1"]

    home.run_pass()
    assert not list(home.library.glob("Salt Road/**/*.mkv"))
    assert told(home).said == ""


# --- what goes wrong ---------------------------------------------------------------------------


@pytest.mark.parametrize("killed", ["before the first file goes", "just after"])
def test_a_restart_in_the_middle_removes_nothing_more_than_was_needed(home, monkeypatch, killed):
    for _ in range(6):
        home.title(4)
    home.set_free(1)
    shown = order(home, held(home), "Amber")
    execute = run._Pass.execute

    def dies(self, only, disk):
        if killed == "just after":
            execute(self, only, disk)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(run._Pass, "execute", dies)
        with pytest.raises(KeyboardInterrupt):
            home.run_pass()
    assert len(gone(home)) == (1 if killed == "just after" else 0)

    home.run_pass()
    # What went last before a restart is taken to be on its way for a while.
    home.now += timedelta(minutes=11)
    home.run_pass()
    home.run_pass()
    assert gone(home) == set(shown)
    found = told(home)
    assert (found.said, sorted(found.gone), found.freed) == ("", sorted(shown), 8 * UNIT)


def test_a_restart_as_a_title_that_is_kept_since_was_to_go_leaves_it(home, monkeypatch):
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")

    def dies(self, only, disk):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(run._Pass, "execute", dies)
        with pytest.raises(KeyboardInterrupt):
            home.run_pass()
    keep_forever(home.conn, "old1")

    home.run_pass()
    assert gone(home) == set()
    assert told(home).said == "stayed"


@pytest.mark.parametrize("mode", ["off", "on"])
def test_space_that_comes_late_costs_no_other_title(home, monkeypatch, mode):
    settings(home, eviction_mode=mode)
    for _ in range(8):
        home.title(12)
    home.set_free(1)
    shown = order(home, held(home), "Amber")
    evict = run._Pass.evict

    def late(self, candidate, detail, disk):
        freed = evict(self, candidate, detail, disk)
        home.ghosts[home.library] += freed or 0
        return freed

    monkeypatch.setattr(run._Pass, "evict", late)
    for _ in range(4):
        home.run_pass()
        home.now += timedelta(minutes=1)
    assert gone(home) == set(shown) and len(shown) == 1
    assert told(home).is_open and told(home).need > 0, "the room is not there yet"

    home.ghosts[home.library] = 0
    home.run_pass()
    assert gone(home) == set(shown)
    assert (told(home).is_open, told(home).said) == (False, "")


def test_nothing_more_goes_where_the_space_never_comes(home, monkeypatch):
    for _ in range(8):
        home.title(5)
    home.set_free(1)
    order(home, held(home), "Amber")
    free = home.free()
    monkeypatch.setattr(run, "_free_now", lambda path: free)
    for _ in range(30):
        home.run_pass()
        home.now += timedelta(minutes=1)

    assert len(gone(home)) == 1
    assert told(home).said == "stayed"
    assert home.notice(str(home.library))[0] == "stopped"


def test_an_order_waits_for_plex_ten_minutes_and_then_ends_with_nothing_removed(home, monkeypatch):
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    monkeypatch.setattr(
        run, "playing_now", lambda conn, read: PlayingNow(frozenset(), frozenset(), False)
    )
    home.run_pass()
    assert told(home).is_open
    home.now += timedelta(minutes=10)
    home.run_pass()

    assert gone(home) == set()
    assert (told(home).is_open, told(home).said) == (False, "plex")
    assert refused(home, TitleKey("movie", 1001), "Amber") == "plex_unread"


def test_an_order_waits_while_plex_is_another_server_and_then_says_so(home, monkeypatch):
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    FakePlex().install(monkeypatch)
    insert_settings(home.conn, plex_url=SERVER, plex_token="t", setup_plex_server="attic-id")
    home.run_pass()
    assert (told(home).is_open, told(home).waits) == (True, "plex")
    home.now += timedelta(minutes=10)
    home.run_pass()

    assert gone(home) == set()
    assert (told(home).is_open, told(home).said) == (False, "plex")
    # Nothing is offered that could not go.
    assert refused(home, TitleKey("movie", 1001), "Amber") == "plex_unread"


@pytest.mark.parametrize("how", ["away", "hangs"])
def test_an_order_for_a_disk_that_does_not_answer_ends_with_nothing_removed(home, monkeypatch, how):
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    if how == "away":
        dead = replace(home.library_disk(home.library), trusted=False, reason=NO_ANSWER)
        monkeypatch.setattr(run, "library_disks", lambda conn: [dead])
    else:
        monkeypatch.setattr(run, "_free_now", lambda path: None)
    home.run_pass()
    assert told(home).is_open
    home.now += timedelta(minutes=10)
    home.run_pass()

    assert gone(home) == set()
    assert (told(home).is_open, told(home).said) == (False, "disk")


def test_a_title_its_disk_hangs_on_is_told_as_gone_once_the_disk_answers(home, monkeypatch):
    home.title(9)
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    answers, unlink = threading.Event(), os.unlink

    def hangs(path, **where):
        answers.wait(5)
        unlink(path, **where)

    monkeypatch.setattr(removing, "ANSWERS_WITHIN", 0.2)
    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", hangs)
        home.run_pass()
        home.run_pass()
        assert (told(home).is_open, told(home).gone, gone(home)) == (True, (), set())
        answers.set()
        for thread in threading.enumerate():
            if thread.name == "disk-removal":
                thread.join(5)
    # What went as the disk hung may be on its way for a while.
    for _ in range(3):
        home.now += timedelta(minutes=6)
        home.run_pass()

    assert gone(home) == {"old1"}
    assert (told(home).is_open, told(home).said, told(home).gone) == (False, "", ("old1",))


def test_a_title_whose_files_do_not_answer_stays(home, monkeypatch):
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    monkeypatch.setattr(press, "stamps_now", lambda disk, paths: None)
    home.run_pass()
    assert gone(home) == set()
    assert told(home).said == "stayed"


def test_nothing_goes_while_the_engine_is_off_nor_long_after_the_press(home, monkeypatch):
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    home.run_pass()
    assert gone(home) == set()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    home.now += timedelta(hours=1)
    home.run_pass()
    assert gone(home) == set()
    assert (told(home).is_open, told(home).said, told(home).need) == (False, "late", 8 * UNIT)


def test_the_hour_of_an_order_counts_from_the_last_title_that_went(home, monkeypatch):
    for _ in range(3):
        home.title(4)
    home.set_free(1)
    order(home, held(home), "Amber")
    home.now += timedelta(minutes=50)
    execute = run._Pass.execute

    def dies(self, only, disk):
        execute(self, only, disk)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(run._Pass, "execute", dies)
        with pytest.raises(KeyboardInterrupt):
            home.run_pass()
    # The next pass finds that it went, and waits for its space.
    home.run_pass()
    assert gone(home) == {"old1"}
    home.now += timedelta(minutes=30)
    home.run_pass()
    assert gone(home) == {"old1", "old2"}
    assert told(home).said == ""


def test_what_goes_at_a_press_is_told_as_that_admins_doing(home, monkeypatch):
    for _ in range(3):
        home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    home.run_pass()
    settings(home, eviction_mode="on")
    home.capacity[home.library] -= 9 * UNIT
    home.conn.execute("DELETE FROM eviction_meta WHERE key LIKE 'removed:%'")
    home.conn.commit()
    home.run_pass()
    rows = home.conn.execute(
        "SELECT media_item_id, actor FROM audit_log WHERE action = 'evicted' ORDER BY id"
    ).fetchall()
    # What the evictor takes by its own rules is nobody's.
    assert [tuple(row) for row in rows][:2] == [("old1", "sam"), ("old2", None)]


def test_a_better_copy_that_would_stop_is_named_with_what_would_go(home):
    home.title(9)
    home.title(9)
    key = held(home)
    home.set_free(1)
    assert show(home, key, "Amber").stops == []
    _better(home, "Better", 10)
    home.set_free(1)
    assert show(home, key, "Amber").stops == ["Better"]


def test_an_order_that_cannot_be_read_removes_nothing(home):
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    home.conn.execute("UPDATE eviction_meta SET value = '{\"at\": 5}' WHERE key LIKE 'ordered:%'")
    home.conn.commit()
    home.run_pass()
    assert gone(home) == set()


def test_with_eviction_off_a_title_left_half_removed_by_another_eviction_is_not_touched(home):
    home.half_evicted(3)
    home.playing = frozenset()
    home.ghosts[home.library] = 0
    home.now += timedelta(minutes=30)
    schedule_eviction(home.conn, "old1", "keep_free:x", ISO)
    home.title(9)
    left = home.library / "Old 1" / "extra.mkv"
    home.set_free(1)
    assert order(home, held(home), "Amber") == ["old2"]

    home.run_pass()
    assert gone(home) == {"old1", "old2"} and left.exists()


def test_a_title_begun_but_whole_at_a_restart_stays_when_it_was_watched_since(home):
    home.title(4)
    home.title(4)
    home.set_free(1)
    order(home, held(home), "Amber")
    schedule_eviction(home.conn, "old1", "for:Amber", ISO)
    home.conn.execute(
        "UPDATE scheduled_actions SET removed_files = ?", (json.dumps({"paths": [], "bytes": 0}),)
    )
    home.conn.execute("UPDATE media_items SET last_watched_at = ? WHERE id = 'old1'", (ISO,))
    home.conn.commit()

    home.run_pass()
    assert gone(home) == set()
    assert told(home).kept_back == (("Old 1", "was watched meanwhile"),)


def test_nothing_goes_from_a_disk_eviction_has_stopped_on_since(home):
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    home.conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, detail, updated_at)"
        " VALUES (?, 'stopped', 'no_rise', ?)",
        (str(home.library), ISO),
    )
    home.conn.commit()
    home.run_pass()
    assert gone(home) == set()
    assert (told(home).said, told(home).kept_back[0][0]) == ("stayed", "Old 1")


def test_a_title_a_file_of_which_would_not_go_is_finished_by_a_later_pass(home, monkeypatch):
    path = home.title(9)
    extra = path.with_name("extra.mkv")
    write(extra, 1)
    tracks(home.conn, "old1", path, extra)
    home.set_free(1)
    order(home, held(home), "Amber")
    unlink = os.unlink

    def stuck(name, **where):
        if str(name).endswith("extra.mkv"):
            raise OSError("in use")
        unlink(name, **where)

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", stuck)
        home.run_pass()
    assert (path.exists(), extra.exists()) == (False, True)
    assert (told(home).is_open, told(home).said) == (False, "")

    home.run_pass()
    assert not extra.exists()


def test_nothing_is_read_while_eviction_is_off_and_no_order_is_open(home, monkeypatch):
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    home.run_pass()

    def read(conn):
        raise AssertionError("the disks were read")

    monkeypatch.setattr(run, "library_disks", read)
    home.run_pass()


# --- with eviction on, and for what was only found ------------------------------------------------


def test_with_eviction_on_a_press_goes_past_the_days_limit_and_counts_in_it(home, monkeypatch):
    settings(home, eviction_mode="on", daily_limit_on="true")
    monkeypatch.setattr(run, "left_today", lambda *a: 0)
    for _ in range(9):
        home.title(4)
    home.set_free(1)
    key = held(home)
    home.run_pass()
    assert gone(home) == set()

    # 8 for the film, one of them to spare as it is copied, and 2 that must stay free.
    shown = order(home, key, "Amber")
    assert len(shown) == 3
    home.run_pass()
    home.run_pass()
    assert gone(home) == set(shown)
    assert home._evicted(str(home.library)) == 12


def test_a_press_is_carried_out_though_the_last_pass_had_nothing_to_do(home, monkeypatch):
    settings(home, eviction_mode="on", daily_limit_on="true")
    monkeypatch.setattr(run, "left_today", lambda *a: 0)
    for _ in range(3):
        home.title(9)
    home.set_free(KEEP + 1)
    key = held(home)
    home.run_pass()
    order(home, key, "Amber")

    # Not run_pass, which forgets that a full pass was made just now.
    run.run_eviction(
        home.conn,
        "secret",
        now=home.now,
        read_sessions=lambda: [],
        read_libraries=lambda: home.plex,
    )
    assert gone(home) == {"old1"}


def test_a_film_too_big_for_the_space_free_is_looked_for_again_once_its_room_is_made(
    home,
    search,  # noqa: F811
):
    for _ in range(12):
        home.title()
    home.set_free(KEEP + 1)
    assert search(10) == "no_space"
    assert wishes.search_again(home.conn, home.now) == 0
    film = TitleKey("movie", 77)

    shown = order(home, film, searched=True)
    home.run_pass()
    assert len(shown) == 7 and gone(home) == set(shown)
    assert wishes.search_again(home.conn, home.now) == 1


# --- a download that needs room on two disks ---------------------------------------------------


@pytest.fixture
def both(home, search):  # noqa: F811
    """A film found of 10, downloaded to one library disk and kept on another, each with 1 free
    and two titles of 6: both of them are needed on each."""
    film = home.conn.execute("SELECT id FROM engine_movies WHERE tmdb_id = 77").fetchone()[0]
    home.conn.execute(
        "UPDATE engine_movies SET root_folder_id = ? WHERE id = ?", (home.root[home.second], film)
    )
    home.conn.commit()
    for library in (home.library, home.library, home.second, home.second):
        home.title(6, library)
    for library in (home.library, home.second):
        home.set_free(1, library)
    assert search(10) == "no_space"
    return home


FOUND = TitleKey("movie", 77)


def test_a_download_through_two_disks_has_room_made_on_both(both):
    assert set(order(both, FOUND, searched=True)) == {"old1", "old2", "old3", "old4"}
    both.run_pass()
    both.run_pass()
    assert gone(both) == {"old1", "old2", "old3", "old4"}
    assert [(one.is_open, one.said) for one in read_orders(both.conn)] == [(False, "")] * 2
    assert wishes.search_again(both.conn, both.now) == 1


@pytest.mark.parametrize("last", ["old2", "old4"])
def test_nothing_is_shown_where_one_of_two_disks_falls_short(both, last):
    keep_forever(both.conn, last)
    with pytest.raises(press.Refused) as caught:
        show(both, FOUND, searched=True)
    assert caught.value.code == "not_enough"


@pytest.mark.parametrize("last", ["old2", "old4"])
def test_nothing_goes_from_either_disk_once_one_of_them_falls_short(both, last):
    order(both, FOUND, searched=True)
    keep_forever(both.conn, last)
    both.run_pass()
    both.run_pass()

    assert gone(both) == set()
    found = read_orders(both.conn)
    assert [one.said for one in found] == ["stayed", "stayed"]
    kept_back = [each for one in found for each in one.kept_back]
    assert kept_back == [(f"Old {last[-1]}", "was kept meanwhile")]


@pytest.mark.parametrize("full", ["library", "second"])
def test_nothing_goes_when_the_disk_that_had_room_has_none_by_then(both, full):
    other = both.second if full == "library" else both.library
    both.set_free(20, getattr(both, full))
    shown = order(both, FOUND, searched=True)
    assert len(shown) == 2 and len(read_orders(both.conn)) == 1
    both.set_free(1, getattr(both, full))

    both.run_pass()
    both.run_pass()
    assert gone(both) == set()
    (found,) = read_orders(both.conn)
    assert (found.disk, found.said) == (str(other), "stayed")
    assert found.need == 19 * UNIT, "what is missing on both"


def test_nothing_more_goes_from_either_disk_once_one_falls_short_midway(both, monkeypatch):
    order(both, FOUND, searched=True)
    evict = run._Pass.evict

    def keeping(self, candidate, detail, disk):
        freed = evict(self, candidate, detail, disk)
        keep_forever(both.conn, "old4")
        return freed

    monkeypatch.setattr(run._Pass, "evict", keeping)
    both.run_pass()
    both.run_pass()
    assert len(gone(both)) == 1
    assert [one.said for one in read_orders(both.conn)] == ["stayed", "stayed"]


@pytest.mark.parametrize("away", ["library", "second"])
def test_nothing_goes_from_a_disk_while_the_other_does_not_answer(both, monkeypatch, away):
    order(both, FOUND, searched=True)
    disks = [both.library_disk(both.library), both.library_disk(both.second)]
    dead = str(getattr(both, away))
    monkeypatch.setattr(
        run,
        "library_disks",
        lambda conn: [
            replace(one, trusted=False, reason=NO_ANSWER) if one.disk_key == dead else one
            for one in disks
        ],
    )
    both.run_pass()
    assert gone(both) == set()
    assert all(one.is_open for one in read_orders(both.conn))
    both.now += timedelta(minutes=10)
    both.run_pass()
    assert gone(both) == set()
    assert [one.said for one in read_orders(both.conn)] == ["disk", "disk"]


@pytest.mark.parametrize("away", ["library", "second"])
def test_nothing_is_shown_while_one_of_two_disks_does_not_answer(both, monkeypatch, away):
    disks = [both.library_disk(both.library), both.library_disk(both.second)]
    dead = str(getattr(both, away))
    monkeypatch.setattr(
        run,
        "library_disks",
        lambda conn: [
            replace(one, trusted=False, reason=NO_ANSWER) if one.disk_key == dead else one
            for one in disks
        ],
    )
    with pytest.raises(press.Refused) as caught:
        show(both, FOUND, searched=True)
    assert caught.value.code == "disk_unknown"


def test_a_title_kept_while_copies_for_the_other_disk_are_looked_for_holds_both(both, monkeypatch):
    settings(both, evict_only_recoverable="true")
    order(both, FOUND, searched=True)

    def keeping(conn, media_id):
        if media_id in ("old3", "old4"):
            keep_forever(conn, "old2")
        return CopyResult(True)

    monkeypatch.setattr(press, "check_now", keeping)
    both.run_pass()
    assert gone(both) == set()


def test_what_became_of_both_disks_is_told_together(both, monkeypatch):
    order(both, FOUND, searched=True)
    evict = run._Pass.evict

    def failing(self, candidate, detail, disk):
        freed = evict(self, candidate, detail, disk)
        monkeypatch.setattr(
            run, "playing_now", lambda conn, read: PlayingNow(frozenset(), frozenset(), False)
        )
        return freed

    monkeypatch.setattr(run._Pass, "evict", failing)
    both.run_pass()
    both.now += timedelta(minutes=10)
    both.run_pass()
    assert len(gone(both)) == 1

    said = Space(both.conn, both.engine).room(FOUND, "Glass Harbour", "x")
    # Not that Plex kept anything from going: one title went.
    assert (said["said"], len(said["gone"]), said["freed"]) == ("stayed", 1, 6 * UNIT)
    # The one is short of 3 more, and the other of the 10 it was.
    assert said["need"] == 13 * UNIT


# --- space that is late, or is back and still counted as on its way ------------------------------


@pytest.mark.parametrize("cut", ["a restart", "Plex silent once"])
def test_space_that_is_back_is_not_counted_twice_for_a_disk_beside_another(both, monkeypatch, cut):
    order(both, FOUND, searched=True)
    evict = run._Pass.evict
    with monkeypatch.context() as patch:

        def then(self, candidate, detail, disk):
            freed = evict(self, candidate, detail, disk)
            if cut == "a restart":
                raise KeyboardInterrupt
            silent = PlayingNow(frozenset(), frozenset(), False)
            patch.setattr(run, "playing_now", lambda conn, read: silent)
            return freed

        patch.setattr(run._Pass, "evict", then)
        with contextlib.suppress(KeyboardInterrupt):
            both.run_pass()
    both.conn.rollback()
    assert gone(both) == {"old1"}
    keep_forever(both.conn, "old2")
    for _ in range(15):
        both.now += timedelta(minutes=1)
        both.run_pass()

    assert gone(both) == {"old1"}
    assert [one.said for one in read_orders(both.conn)] == ["stayed", "stayed"]


def test_no_title_goes_on_one_disk_until_the_space_is_there_on_the_other(both, monkeypatch):
    order(both, FOUND, searched=True)
    evict = run._Pass.evict

    def late(self, candidate, detail, disk):
        freed = evict(self, candidate, detail, disk)
        if candidate.media_item_id in ("old1", "old2"):
            both.ghosts[both.library] += freed or 0
        return freed

    monkeypatch.setattr(run._Pass, "evict", late)
    for _ in range(3):
        both.run_pass()
        both.now += timedelta(minutes=1)
    assert gone(both) == {"old1"}
    for _ in range(25):
        both.ghosts[both.library] = 0
        both.run_pass()
        both.now += timedelta(minutes=1)
    assert gone(both) == {"old1", "old2", "old3", "old4"}


@pytest.mark.parametrize("minutes", [0, 4, 11])
def test_nothing_is_shown_that_is_enough_only_with_space_that_may_be_back(home, minutes):
    for _ in range(12):
        home.title(4)
    home.set_free(1)
    birch, amber = held(home, "Birch", 20), held(home)
    order(home, amber, "Amber")
    home.run_pass()
    home.now += timedelta(minutes=minutes)
    # 21 are needed and 9 are free, 8 of them of what has just gone.
    if minutes < 10:
        assert refused(home, birch, "Birch") == "busy"
    else:
        assert len(names(show(home, birch, "Birch"))) == 3


# --- whose room it is ----------------------------------------------------------------------------


@pytest.fixture
def imports(home, monkeypatch):
    """A round of the download watcher, over a client that has finished every download: it imports
    what it hands over. Returns what was imported so far."""
    done: list[str] = []
    monkeypatch.setattr(watcher, "ROOM_MARGIN", UNIT)
    monkeypatch.setattr(
        watcher.os,
        "statvfs",
        lambda path: SimpleNamespace(f_bavail=home.free(path), f_frsize=1),
    )

    class Client:
        def queue(self):
            return []

        def history(self):
            return [
                DownloadJob(
                    client_id=str(grab), tracking_id=ref, name=f"{ref}.1080p-GRP",
                    status=JobStatus.COMPLETED, category="mm-films", total_bytes=1,
                    remaining_bytes=0, in_history=True,
                    output_path=str(home.outside / f"{ref}.1080p-GRP"),
                )
                for ref, grab in home.downloads.items()
            ]  # fmt: skip

        def inter_dir(self):
            return ""

    def hand_over(job, local):
        ref = job.tracking_id
        units = (home.outside / f"{ref}.1080p-GRP" / "0.mkv").stat().st_size // UNIT
        write(home.library / ref / f"{ref} 0.mkv", units)
        home.to(ref, "imported")
        done.append(ref)
        return Future()

    def once() -> list[str]:
        # A new watcher, as after a restart: nothing it held in memory says whose the room is.
        home.conn.execute("UPDATE engine_grabs SET our_fault = 1")
        home.conn.commit()
        watcher.Watcher(
            lambda: home.conn, Client, PathMapper([]), hand_over, clock=home.now.timestamp
        )._retry_no_room(home.conn, None)
        return done

    return once


@pytest.mark.parametrize("when", ["once it is made", "as it is made"])
def test_the_room_made_for_one_download_goes_to_no_other(home, imports, monkeypatch, when):
    for _ in range(6):
        home.title(4)
    home.set_free(1)
    held(home, "Birch", 4)
    order(home, held(home), "Amber")
    if when == "as it is made":
        evict = run._Pass.evict

        def then(self, candidate, detail, disk):
            freed = evict(self, candidate, detail, disk)
            imports()
            return freed

        monkeypatch.setattr(run._Pass, "evict", then)
    home.run_pass()
    assert imports() == ["Amber"]
    assert gone(home) == {"old1", "old2"}


@pytest.mark.parametrize("why", ["it was never taken", "nobody carries the order out"])
def test_room_kept_for_a_download_is_another_ones_after_a_while(home, imports, why):
    for _ in range(3):
        home.title(4)
    home.set_free(1)
    held(home, "Birch", 4)
    order(home, held(home), "Amber")
    if why == "it was never taken":
        home.run_pass()
        # Amber cannot take it: its files are gone.
        home.conn.execute("DELETE FROM engine_import_steps WHERE source_path LIKE '%Amber%'")
        home.conn.commit()
    else:
        home.set_free(5)
    assert imports() == []
    home.now += timedelta(minutes=6 if why == "it was never taken" else 60)
    assert imports() == ["Birch"]


@pytest.mark.parametrize("passed", [True, False], ids=["once made", "before any pass"])
def test_room_made_on_one_disk_holds_up_no_import_on_another(home, imports, passed):
    home.title(9)
    home.set_free(1)
    home.set_free(5, home.second)
    home.download("Birch", 4, copied=True, library=home.second)
    home.imports("Birch", [4], into=home.second / "Birch", error=NO_ROOM)
    order(home, held(home), "Amber")
    if passed:
        home.run_pass()
    home.conn.execute("DELETE FROM engine_import_steps WHERE source_path LIKE '%Amber%'")
    home.conn.commit()
    assert imports() == ["Birch"]


def _as_for_another_film(home) -> None:
    """The order is for a release of another film than the one that is searched for."""
    home.conn.execute(
        "UPDATE eviction_meta SET value ="
        """ replace(replace(value, '"wish-', '"other-'), '"movie:77"', '"movie:78"')"""
        " WHERE key LIKE 'ordered:%'"
    )
    home.conn.commit()


def test_the_room_made_for_a_film_found_is_not_searched_for_another(home, search):  # noqa: F811
    for _ in range(3):
        home.title(4)
    home.set_free(1)
    assert search(6) == "no_space"
    order(home, FOUND, searched=True)
    home.run_pass()
    _as_for_another_film(home)
    assert wishes.search_again(home.conn, home.now) == 0
    home.now += timedelta(minutes=6)
    assert wishes.search_again(home.conn, home.now) == 1


# "press" is what a person asking for a film starts, "backlog" what goes on by itself.
@pytest.mark.parametrize("reason", ["press", "backlog"])
@pytest.mark.parametrize("made_for", ["a film found", "a film held"])
def test_no_search_or_request_takes_the_room_made_for_another(
    home,
    search,  # noqa: F811
    reason,
    made_for,
):
    for _ in range(3):
        home.title(4)
    home.set_free(1)
    if made_for == "a film found":
        assert search(6) == "no_space"
        order(home, FOUND, searched=True)
        home.run_pass()
        _as_for_another_film(home)
    else:
        # 9 are free then: 8 for it, and the 1 to spare it is copied with.
        order(home, held(home), "Amber")
        home.run_pass()
    went = gone(home)
    assert home.free() == 9 * UNIT

    size = 4 if made_for == "a film found" else 1
    assert search(size, reason) == "no_space"
    waits = [q.attention for q in home.engine.queue() if q.key == FOUND]
    assert waits == [ROOM_WORDS], "it says that it waits for room"
    home.run_pass()
    assert gone(home) == went, "nothing goes for it by itself"
    home.now += timedelta(minutes=6)
    if made_for == "a film found":
        assert wishes.search_again(home.conn, home.now) == 1


def test_the_room_made_for_a_film_is_there_for_its_own_search(home, search):  # noqa: F811
    for _ in range(3):
        home.title(4)
    home.set_free(1)
    assert search(6) == "no_space"
    order(home, FOUND, searched=True)
    home.run_pass()
    assert wishes.search_again(home.conn, home.now) == 1
    assert search(6) == "grabbed"
    # Once it is on its way its own bytes are counted, and what was kept for it no more.
    assert reserves(home.conn, home.now) == []


def test_what_does_not_need_the_room_that_is_kept_is_fetched(home, search):  # noqa: F811
    for _ in range(3):
        home.title(4)
    home.set_free(1)
    order(home, held(home), "Amber")
    home.run_pass()
    home.set_free(12)
    assert search(3) == "grabbed"


@pytest.mark.parametrize("kept", [True, False])
def test_the_evictor_makes_no_room_for_what_is_kept(home, search, kept):  # noqa: F811
    for _ in range(9):
        home.title(4)
    home.set_free(1)
    order(home, held(home), "Amber")
    home.run_pass()
    settings(home, eviction_mode="on")
    # What went is back, and no longer taken to be on its way.
    home.conn.execute("DELETE FROM eviction_meta WHERE key LIKE 'removed:%'")
    home.conn.commit()
    assert search(3) == "no_space"
    if not kept:
        home.conn.execute("DELETE FROM eviction_meta WHERE key LIKE 'ordered:%'")
        home.conn.commit()
    home.run_pass()
    # 8 and 3, and the 2 that stay free, with 9 free: one title more, with the room kept or not.
    assert len(gone(home)) == 3


def test_no_better_copy_is_stopped_when_what_was_shown_is_no_longer_enough(home):
    home.title(9)
    _better(home, "Better", 3)
    key = held(home)
    home.set_free(1)
    order(home, key, "Amber")
    keep_forever(home.conn, "old1")
    home.run_pass()
    state = "SELECT state FROM engine_grabs WHERE tracking_id = 'Better'"
    assert home.conn.execute(state).fetchone()[0] == "downloading"


def test_a_better_copy_is_stopped_before_a_title_goes(home):
    home.title(9)
    home.title(9)
    _better(home, "Better", 10)
    key = held(home)
    home.set_free(1)
    # The 8 of this and the 10 of the better copy would take both.
    assert order(home, key, "Amber") == ["old1"]
    home.run_pass()
    state = "SELECT state FROM engine_grabs WHERE tracking_id = 'Better'"
    assert home.conn.execute(state).fetchone()[0] == "cancelled"
    assert gone(home) == {"old1"} and told(home).said == ""


@pytest.mark.parametrize("hours", [0, 2])
def test_a_title_half_gone_at_a_restart_is_finished_once_it_no_longer_plays(
    home, monkeypatch, hours
):
    path = home.title(9)
    extra = path.with_name("zz.mkv")
    write(extra, 1)
    tracks(home.conn, "old1", path, extra)
    home.set_free(1)
    order(home, held(home), "Amber")
    unlink = os.unlink

    def dies(name, **where):
        if str(name).endswith("zz.mkv"):
            raise KeyboardInterrupt
        unlink(name, **where)

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", dies)
        with pytest.raises(KeyboardInterrupt):
            home.run_pass()
    home.conn.rollback()
    assert (path.exists(), extra.exists()) == (False, True)

    home.playing = frozenset({"old1"})
    home.run_pass()
    assert told(home).gone == ("old1",) and extra.exists()
    # It is not lost with the order: a new one there leaves it to be finished all the same.
    home.now += timedelta(hours=hours, minutes=11)
    home.run_pass()
    home.title(9)
    home.set_free(1)
    order(home, held(home, "Birch"), "Birch")
    home.run_pass()
    assert extra.exists()
    home.playing = frozenset()
    home.now += timedelta(hours=2)
    home.run_pass()
    assert not extra.exists()
    assert home.conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0


def test_a_title_half_gone_is_finished_though_its_download_is_cancelled(home, monkeypatch):
    path = home.title(4)
    extra = path.with_name("zz.mkv")
    write(extra, 1)
    tracks(home.conn, "old1", path, extra)
    home.title(6)
    home.set_free(1)
    order(home, held(home), "Amber")
    unlink = os.unlink

    def dies(name, **where):
        if str(name).endswith("zz.mkv"):
            raise KeyboardInterrupt
        unlink(name, **where)

    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", dies)
        with pytest.raises(KeyboardInterrupt):
            home.run_pass()
    home.conn.rollback()
    home.playing = frozenset({"old1"})
    home.to("Amber", "cancelled")
    home.run_pass()
    home.playing = frozenset()
    home.run_pass()
    assert not extra.exists()
    assert gone(home) == {"old1"}


def test_nothing_goes_while_nothing_tells_what_the_download_still_writes(home, monkeypatch):
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    monkeypatch.setattr(home.engine, "still_to_write", lambda: {"Amber": None})
    home.run_pass()
    assert told(home).is_open
    home.now += timedelta(minutes=10)
    home.run_pass()
    assert (gone(home), told(home).said) == (set(), "client")


# --- whatever happens ----------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(12))
def test_what_goes_is_always_part_of_what_was_shown_and_no_more_than_was_needed(home, seed):
    dice = random.Random(seed)
    for _ in range(8):
        home.title(dice.randint(1, 5))
    home.set_free(dice.randint(0, 4))
    settings(home, eviction_mode="off")
    key = held(home, units=dice.randint(4, 9))
    try:
        shown = set(order(home, key, "Amber"))
    except press.Refused:
        return
    for _ in range(dice.randint(0, 2)):
        one = dice.randint(1, 8)
        deed = dice.choice(["keep", "play", "watch", "grow", "free", "fill"])
        path = home.library / f"Old {one}" / "film.mkv"
        if deed == "keep":
            keep_forever(home.conn, f"old{one}")
        elif deed == "play":
            home.playing |= {f"old{one}"}
        elif deed == "watch":
            home.conn.execute(
                "UPDATE media_items SET last_watched_at = ? WHERE id = ?", (ISO, f"old{one}")
            )
            home.conn.commit()
        elif deed == "grow":
            write(path, 1)
        elif deed == "free":
            home.capacity[home.library] += 2 * UNIT
        else:
            home.capacity[home.library] -= UNIT
    sizes = {n: (home.library / f"Old {n}" / "film.mkv").stat().st_size for n in range(1, 9)}
    asked = told(home)
    free = home.free()
    home.run_pass()
    home.run_pass()

    went = gone(home)
    assert went <= shown
    if went:
        assert asked.start > 0
        # Without any one of them the room would not be there.
        ((units,),) = home.conn.execute(
            "SELECT size_bytes FROM engine_grabs WHERE tracking_id = 'Amber'"
        ).fetchall()
        freed = [sizes[int(one.removeprefix("old"))] for one in went]
        assert free + sum(freed) - min(freed) < units + UNIT
        assert told(home).said == ""


def test_the_order_is_kept_as_text_any_version_can_pass_over(home):
    home.title(9)
    home.set_free(1)
    order(home, held(home), "Amber")
    ((key, value),) = home.conn.execute(
        "SELECT key, value FROM eviction_meta WHERE key LIKE 'ordered:%'"
    ).fetchall()
    assert key == f"ordered:{home.library}" and json.loads(value)["titles"][0]["id"] == "old1"
