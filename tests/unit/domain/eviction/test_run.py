"""The evictor's pass: when it evicts, how much, and what stops it."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain.disks import claims
from mediaman.domain.downloads.space import Space
from mediaman.domain.engine import api as engine_api
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, TitleKey
from mediaman.domain.engine.library import presence, store
from mediaman.domain.engine.live import unwritten
from mediaman.domain.engine.search import space
from mediaman.domain.eviction import across, playing, preview, removed, run
from mediaman.domain.eviction.config import EvictionConfig
from mediaman.domain.eviction.copies import CopyResult
from mediaman.domain.eviction.disks import NO_ANSWER, LibraryDisk, known_disks
from mediaman.domain.eviction.incoming import (
    Incoming,
    IncomingReport,
    Landing,
    foresee_engine,
)
from mediaman.domain.eviction.line import GB
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.shared.arr_move import applying_an_import
from tests.helpers.factories import insert_media_item, insert_settings
from tests.helpers.fake_engine import FakeEngine
from tests.helpers.fake_plex import SERVER, FakePlex

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
#: When the space of what went is no longer waited for.
AFTER = NOW + timedelta(minutes=10)
# The time files are deleted at: that of the pass that runs.
_clock = [NOW]


class FakeDisk:
    """A disk whose free space is *base* plus what the titles' files freed by going."""

    def __init__(self, root, base: int) -> None:
        self.root = root
        self.base = base
        self.files: dict[str, int] = {}
        self.rises = True
        self.readable = True
        self.trusted = True
        self.engine = FakeEngine(now=NOW)

    def free(self, folder: str) -> int | None:
        if not self.readable:
            return None
        if not self.rises:
            return self.base
        return self.base + sum(
            size for path, size in self.files.items() if not os.path.exists(path)
        )

    def library(self) -> LibraryDisk:
        return LibraryDisk(
            str(self.root), ("1",), (str(self.root),), 1000 * GB, self.base, self.trusted
        )


@pytest.fixture
def media(tmp_path, monkeypatch):
    root = tmp_path / "media"
    root.mkdir()
    # The delete root must have content, or the removal takes it for an unplugged disk.
    (root / "keep.txt").write_text("x")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(root))
    return root


@pytest.fixture
def disk(conn, media, monkeypatch):
    fake = FakeDisk(media, 15 * GB)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake.engine])
    monkeypatch.setattr(run, "library_disks", lambda conn: [fake.library()])
    monkeypatch.setattr(run, "_free_now", fake.free)
    monkeypatch.setattr(removed, "now_utc", lambda: _clock[0])
    _clock[0] = NOW
    _incoming(monkeypatch)
    insert_settings(
        conn,
        plex_libraries='["1"]',
        keep_free_gb="20",
        eviction_mode="on",
        evict_only_recoverable="false",
    )
    return fake


@pytest.fixture(autouse=True)
def _first_pass_in_full(monkeypatch):
    monkeypatch.setattr(run, "_last_in_full", None)
    monkeypatch.setattr(run, "_turned_down", None)


def _mode(conn, mode: str) -> None:
    conn.execute("UPDATE settings SET value = ? WHERE key = 'eviction_mode'", (mode,))
    conn.commit()


def _incoming(monkeypatch, disk_key=None, *landings: Landing, cannot=()):
    named = tuple(
        replace(landing, download_id=landing.download_id or f"dl{n}", at_once=landing.bytes)
        for n, landing in enumerate(landings)
    )
    report = IncomingReport({disk_key: Incoming(named)} if named else {}, tuple(cannot))
    monkeypatch.setattr(run, "foresee_engine", lambda *_: report)


def _movie(
    conn, disk: FakeDisk, key: str, *, days_untouched: int, size_gb: int = 10, **fields
) -> str:
    folder = disk.root / key
    folder.mkdir()
    path = folder / f"{key}.mkv"
    with open(path, "wb") as f:
        f.truncate(size_gb * GB)
    disk.files[str(path)] = size_gb * GB
    insert_media_item(
        conn,
        id=key,
        plex_rating_key=key,
        added_at=(NOW - timedelta(days=days_untouched)).isoformat(),
        file_path=str(path),
        file_size_bytes=size_gb * GB,
        **{"title": key, **fields},
    )
    tmdb_id = len(disk.files)
    disk.engine.know_movie(tmdb_id, key, year=2020)
    disk.engine.add_title(TitleKey("movie", tmdb_id))
    conn.execute(
        "UPDATE media_items SET tmdb_id = ?, tracked_files = ? WHERE id = ?",
        (tmdb_id, json.dumps([{"path": str(path), "size": size_gb * GB}]), key),
    )
    conn.commit()
    return str(path)


def _pass(conn, sessions=lambda: [], libraries=lambda: {"1": "movie"}, wait_seconds=0.0, now=NOW):
    _clock[0] = now
    return run.run_eviction(
        conn,
        "secret",
        now=now,
        read_sessions=sessions,
        read_libraries=libraries,
        wait_seconds=wait_seconds,
    )


def _audits(conn, action=None):
    rows = conn.execute(
        "SELECT media_item_id, action, detail FROM audit_log ORDER BY id"
    ).fetchall()
    return [tuple(r) for r in rows if action is None or r["action"] == action]


def _notice(conn, key):
    row = conn.execute("SELECT * FROM eviction_notices WHERE disk_key = ?", (key,)).fetchone()
    return dict(row) if row else None


def test_titles_go_longest_untouched_first_and_stop_at_the_one_that_meets_the_need(conn, disk):
    disk.base = 5 * GB
    oldest = _movie(conn, disk, "oldest", days_untouched=300)
    older = _movie(conn, disk, "older", days_untouched=200)
    newer = _movie(conn, disk, "newer", days_untouched=100)

    _pass(conn)

    # 5 GB free of 20 needed: the first 10 GB title leaves 5 short, the second meets it.
    assert not os.path.exists(oldest) and not os.path.exists(older)
    assert os.path.exists(newer)
    keep_free = f"keep_free:{disk.root}"
    assert [a for a in _audits(conn) if a[1] in ("evicted", "deleted")] == [
        ("oldest", "evicted", keep_free),
        ("older", "evicted", keep_free),
    ]
    assert conn.execute("SELECT COUNT(*) FROM deleted_media").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0
    day = conn.execute("SELECT evicted_bytes FROM eviction_days").fetchone()[0]
    assert day == 20 * GB
    assert _notice(conn, str(disk.root)) is None


def test_a_pass_takes_nothing_while_an_import_is_being_applied(conn, disk):
    disk.base = 5 * GB
    film = _movie(conn, disk, "film", days_untouched=300)

    with applying_an_import():
        _pass(conn)
        stayed = os.path.exists(film)
    _pass(conn)

    assert stayed and not os.path.exists(film)


def test_a_keep_that_has_run_out_protects_nothing_though_no_sweep_removed_its_row(conn, disk):
    disk.base = 15 * GB
    lapsed = _movie(conn, disk, "lapsed", days_untouched=300)
    standing = _movie(conn, disk, "standing", days_untouched=200)
    for media_id, days in (("lapsed", -1), ("standing", 3)):
        conn.execute(
            "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, execute_at) "
            "VALUES (?, 'snoozed', 'x', ?)",
            (media_id, (NOW + timedelta(days=days)).isoformat()),
        )
    conn.commit()

    _pass(conn)

    assert not os.path.exists(lapsed)
    assert os.path.exists(standing)


def test_an_eviction_a_crash_cut_off_is_booked_by_the_next_pass(conn, disk):
    from mediaman.domain.library.scanner.deletions import recover_stuck_deletions
    from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction

    disk.base = 25 * GB
    path = _movie(conn, disk, "film", days_untouched=900)
    action_id = schedule_eviction(conn, "film", "for:Brightwater", NOW.isoformat())
    os.unlink(path)
    conn.execute(
        "UPDATE scheduled_actions SET delete_status = 'deleting', removed_files = ? WHERE id = ?",
        (json.dumps({"paths": [path], "bytes": 10 * GB}), action_id),
    )
    conn.commit()
    # As at start: the row goes back to pending for a pass to book.
    recover_stuck_deletions(conn, book=False)

    _pass(conn)

    assert _audits(conn, "evicted") == [("film", "evicted", "for:Brightwater")]
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0


def _playing(rating_key: str) -> PlexSession:
    return PlexSession(rating_key=rating_key)


def test_an_eviction_lined_up_but_never_begun_is_dropped_not_carried_out(conn, disk):
    from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction

    disk.base = 900 * GB
    film = _movie(conn, disk, "film", days_untouched=900)
    # A crash between lining the eviction up and dropping it left its row behind.
    schedule_eviction(conn, "film", "keep_free:x", NOW.isoformat())
    conn.commit()

    _pass(conn, sessions=lambda: [_playing("film")])

    assert os.path.exists(film)
    assert _audits(conn, "evicted") == []
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0


def test_an_eviction_a_crash_left_part_done_is_finished_and_counted_against_today(conn, disk):
    from mediaman.domain.library.scanner.deletions import recover_stuck_deletions
    from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction

    disk.base = 900 * GB
    gone = _movie(conn, disk, "film", days_untouched=900, size_gb=4)
    left = disk.root / "film" / "film.part2.mkv"
    with open(left, "wb") as f:
        f.truncate(6 * GB)
    tracked = [{"path": gone, "size": 4 * GB}, {"path": str(left), "size": 6 * GB}]
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = 'film'", (json.dumps(tracked),)
    )
    action_id = schedule_eviction(conn, "film", "keep_free:x", NOW.isoformat())
    os.unlink(gone)
    conn.execute(
        "UPDATE scheduled_actions SET delete_status = 'deleting', removed_files = ? WHERE id = ?",
        (json.dumps({"paths": [gone], "bytes": 4 * GB}), action_id),
    )
    conn.commit()
    recover_stuck_deletions(conn, book=False)

    _pass(conn)

    assert not os.path.exists(left)
    assert [a[1] for a in _audits(conn, "evicted")] == ["evicted"]
    day = conn.execute("SELECT disk_key, evicted_bytes FROM eviction_days").fetchone()
    assert tuple(day) == (str(disk.root), 6 * GB)


def _left_part_done(conn, disk):
    """Line up the film's eviction as a crash left it: one file gone, the other still on disk."""
    from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction

    gone = _movie(conn, disk, "film", days_untouched=900, size_gb=4)
    left = disk.root / "film" / "film.part2.mkv"
    with open(left, "wb") as f:
        f.truncate(6 * GB)
    tracked = [{"path": gone, "size": 4 * GB}, {"path": str(left), "size": 6 * GB}]
    conn.execute(
        "UPDATE media_items SET tracked_files = ? WHERE id = 'film'", (json.dumps(tracked),)
    )
    action_id = schedule_eviction(conn, "film", "keep_free:x", NOW.isoformat())
    os.unlink(gone)
    conn.execute(
        "UPDATE scheduled_actions SET delete_status = 'pending', removed_files = ? WHERE id = ?",
        (json.dumps({"paths": [gone], "bytes": 4 * GB}), action_id),
    )
    conn.commit()
    return left


def test_a_half_done_eviction_waits_while_its_title_plays_and_is_finished_once_it_stops(conn, disk):
    disk.base = 900 * GB
    left = _left_part_done(conn, disk)

    _pass(conn, sessions=lambda: [_playing("film")])

    assert os.path.exists(left)
    assert _audits(conn, "evicted") == []
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 1

    _pass(conn)

    assert not os.path.exists(left)
    assert [a[1] for a in _audits(conn, "evicted")] == ["evicted"]


def test_a_half_done_eviction_is_not_finished_when_what_plays_cannot_be_read(conn, disk):
    disk.base = 900 * GB
    left = _left_part_done(conn, disk)

    def unreadable():
        raise ConnectionError("plex down")

    _pass(conn, sessions=unreadable)

    assert os.path.exists(left)
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 1


def _left_begun(conn) -> None:
    """Line up the film's eviction as a crash left it: begun, its files all still on disk."""
    from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction

    action_id = schedule_eviction(conn, "film", "keep_free:x", NOW.isoformat())
    record = {"paths": [], "bytes": 0, "sizes": {}, "left": None}
    conn.execute(
        "UPDATE scheduled_actions SET delete_status = 'pending', removed_files = ? WHERE id = ?",
        (json.dumps(record), action_id),
    )
    conn.commit()


def test_a_left_over_eviction_with_its_files_on_disk_is_dropped_once_no_room_is_needed(conn, disk):
    disk.base = 900 * GB
    film = _movie(conn, disk, "film", days_untouched=900)
    _left_begun(conn)

    _pass(conn)

    assert os.path.exists(film)
    assert _audits(conn, "evicted") == []
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0


def test_a_left_over_eviction_with_its_files_on_disk_is_dropped_while_its_title_plays(conn, disk):
    disk.base = 5 * GB
    film = _movie(conn, disk, "film", days_untouched=900)
    _left_begun(conn)

    _pass(conn, sessions=lambda: [_playing("film")])

    assert os.path.exists(film)
    assert _audits(conn, "evicted") == []
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 0


def test_a_left_over_eviction_with_its_files_on_disk_is_finished_while_room_is_needed(conn, disk):
    disk.base = 15 * GB
    film = _movie(conn, disk, "film", days_untouched=900)
    _left_begun(conn)

    _pass(conn)

    assert not os.path.exists(film)
    assert [a[1] for a in _audits(conn, "evicted")] == ["evicted"]


def test_a_left_over_eviction_with_its_files_on_disk_waits_for_space_just_freed_there(conn, disk):
    disk.base = 15 * GB
    film = _movie(conn, disk, "film", days_untouched=900)
    _left_begun(conn)
    removed.note_removal(conn, str(disk.root / "gone.mkv"), 5 * GB)

    _pass(conn, now=NOW + timedelta(minutes=1))

    assert os.path.exists(film)


def _searches(monkeypatch) -> list[str]:
    checked = EvictionConfig("on", 20, 250, True, True)
    monkeypatch.setattr(run, "read_eviction_config", lambda conn: checked)
    monkeypatch.setattr(run, "check_ahead", lambda *a, **k: {})
    asked: list[str] = []

    def check_now(conn, media_item_id):
        asked.append(media_item_id)
        return CopyResult(True, None)

    monkeypatch.setattr(run, "check_now", check_now)
    return asked


def _down():
    raise ConnectionError("Plex is down")


@pytest.mark.parametrize(
    "libraries", [_down, lambda: {"1": "artist"}], ids=["unreadable", "not_films_or_shows"]
)
def test_a_disk_whose_titles_would_all_be_held_reads_no_sessions_and_searches_nothing(
    conn, disk, monkeypatch, libraries
):
    asked = _searches(monkeypatch)
    disk.base = 0
    for n in range(3):
        _movie(conn, disk, f"film{n}", days_untouched=300 - n)
    reads = []

    def sessions():
        reads.append(1)
        return []

    _pass(conn, sessions=sessions, libraries=libraries)

    # The one read is the pass's own, before any disk is looked at.
    assert len(reads) == 1
    assert asked == []


def test_a_title_that_starts_playing_after_the_line_was_read_is_not_evicted(conn, disk):
    disk.base = 5 * GB
    oldest = _movie(conn, disk, "oldest", days_untouched=300)
    older = _movie(conn, disk, "older", days_untouched=200)
    newer = _movie(conn, disk, "newer", days_untouched=100)
    reads = []

    def oldest_starts_after_the_first_read():
        reads.append(1)
        return [] if len(reads) == 1 else [_playing("oldest")]

    _pass(conn, sessions=oldest_starts_after_the_first_read)

    assert os.path.exists(oldest)
    assert not os.path.exists(older) and not os.path.exists(newer)


def test_a_film_playing_on_mediamans_own_player_is_not_evicted(conn, disk, monkeypatch):
    disk.base = 5 * GB
    film = _movie(conn, disk, "film", days_untouched=300)

    class _Players:
        def playing_keys(self):
            return {"film"}

    monkeypatch.setattr(playing, "get_players", lambda: _Players())

    _pass(conn)

    assert os.path.exists(film)


def test_a_pass_remembers_the_disks_it_read_for_a_page_that_must_not_read_them(conn, disk):
    _pass(conn)

    assert [(d.disk_key, d.trusted) for d in known_disks(conn)] == [(str(disk.root), True)]


def test_nothing_is_evicted_while_the_disk_has_what_it_needs(conn, disk):
    disk.base = 25 * GB
    film = _movie(conn, disk, "film", days_untouched=900)

    _pass(conn)

    assert os.path.exists(film)
    assert _audits(conn, "evicted") == []


def test_room_is_made_for_a_download_and_booked_as_for_it(conn, disk, monkeypatch):
    disk.base = 20 * GB
    _incoming(monkeypatch, str(disk.root), Landing("Brightwater \u00b7 Season 2", 15 * GB))
    first = _movie(conn, disk, "first", days_untouched=300)
    second = _movie(conn, disk, "second", days_untouched=200)
    third = _movie(conn, disk, "third", days_untouched=100)

    _pass(conn)

    assert not os.path.exists(first) and not os.path.exists(second)
    assert os.path.exists(third)
    assert {a[2] for a in _audits(conn, "evicted")} == {"for:Brightwater \u00b7 Season 2"}


def test_what_is_there_of_a_title_makes_no_room_for_the_rest_of_it(conn, disk, monkeypatch):
    disk.base = 20 * GB
    seasons = [_season(conn, disk, "dock", n) for n in (1, 2)]
    film = _movie(conn, disk, "film", days_untouched=100)
    rest = engine_api.Landing("wish", TitleKey("tv", 9004), "dock", f"{disk.root}/dock", 8 * GB)
    monkeypatch.setattr(disk.engine, "wishes", lambda _lines: ((rest, ()),))
    _incoming(monkeypatch, str(disk.root), Landing("dock", 8 * GB, "wish", wish=True))

    _pass(conn)

    assert all(os.path.exists(path) for path in seasons)
    assert not os.path.exists(film)


def test_a_disk_whose_free_space_does_not_rise_loses_nothing_more(conn, disk):
    disk.rises = False
    first = _movie(conn, disk, "first", days_untouched=300)
    second = _movie(conn, disk, "second", days_untouched=200)

    _pass(conn)
    _pass(conn, now=AFTER - timedelta(seconds=1))
    assert _notice(conn, str(disk.root))["kind"] == "making_room"
    _pass(conn, now=AFTER)
    _pass(conn, now=AFTER + timedelta(days=2))

    assert not os.path.exists(first)
    assert os.path.exists(second)
    assert _notice(conn, str(disk.root))["kind"] == "stopped"
    assert _audits(conn, "eviction_stopped") == [
        (f"_disk:{disk.root}", "eviction_stopped", "no_rise")
    ]


@pytest.mark.parametrize(
    ("fields", "named"),
    [
        (
            {
                "media_type": "season",
                "show_title": "Dockside",
                "season_number": 2,
                "title": "Season 2",
            },
            "Dockside \u00b7 Season 2",
        ),
        ({"media_type": "movie", "title": "Harbour Lights"}, "Harbour Lights"),
    ],
)
def test_the_stopped_notice_names_a_season_with_its_show(conn, disk, fields, named):
    disk.rises = False
    _movie(conn, disk, "first", days_untouched=300, **fields)

    _pass(conn)
    _pass(conn, now=AFTER)

    notice = _notice(conn, str(disk.root))
    assert (notice["kind"], notice["for_title"]) == ("stopped", named)


@pytest.mark.parametrize("mode", ["off", "trial"])
def test_a_stopped_disk_stays_stopped_through_a_mode_change(conn, disk, mode):
    disk.rises = False
    _movie(conn, disk, "first", days_untouched=300)
    second = _movie(conn, disk, "second", days_untouched=200)
    _pass(conn)
    _pass(conn, now=AFTER)

    _mode(conn, mode)
    _pass(conn, now=AFTER)
    _mode(conn, "on")
    _pass(conn, now=AFTER)

    assert os.path.exists(second)
    assert _notice(conn, str(disk.root))["kind"] == "stopped"


def test_an_untrusted_disk_loses_nothing_and_is_told_once(conn, disk, monkeypatch):
    film = _movie(conn, disk, "film", days_untouched=900)
    unplugged = LibraryDisk(str(disk.root), ("1",), (str(disk.root),), 0, 0, False, "empty")
    monkeypatch.setattr(run, "library_disks", lambda conn: [unplugged])

    _pass(conn)
    _pass(conn)

    assert os.path.exists(film)
    assert _notice(conn, str(disk.root))["kind"] == "untrusted"
    assert _audits(conn, "eviction_stopped") == [
        (f"_disk:{disk.root}", "eviction_stopped", "untrusted")
    ]


def test_a_disk_that_misses_one_deadline_loses_nothing_and_raises_no_alarm(conn, disk, monkeypatch):
    film = _movie(conn, disk, "film", days_untouched=900)
    asleep = LibraryDisk(str(disk.root), ("1",), (str(disk.root),), 0, 0, False, NO_ANSWER)
    monkeypatch.setattr(run, "library_disks", lambda conn: [asleep])

    _pass(conn)

    assert os.path.exists(film)
    assert _notice(conn, str(disk.root)) is None
    assert _audits(conn, "eviction_stopped") == []


def test_a_disk_that_does_not_answer_two_passes_running_is_told_once(conn, disk, monkeypatch):
    film = _movie(conn, disk, "film", days_untouched=900)
    asleep = LibraryDisk(str(disk.root), ("1",), (str(disk.root),), 0, 0, False, NO_ANSWER)
    monkeypatch.setattr(run, "library_disks", lambda conn: [asleep])

    _pass(conn)
    _pass(conn)
    _pass(conn)

    assert os.path.exists(film)
    assert _notice(conn, str(disk.root))["kind"] == "untrusted"
    assert _audits(conn, "eviction_stopped") == [
        (f"_disk:{disk.root}", "eviction_stopped", "untrusted")
    ]


def test_an_untrusted_folder_with_no_title_in_it_raises_no_alarm(conn, disk, monkeypatch):
    empty = LibraryDisk(str(disk.root), ("1",), (str(disk.root),), 0, 0, False, "empty")
    monkeypatch.setattr(run, "library_disks", lambda conn: [empty])

    _pass(conn)
    _pass(conn)

    assert _notice(conn, str(disk.root)) is None
    assert _audits(conn) == []


def test_a_folder_trusted_again_says_eviction_goes_on_under_its_own_name(conn, disk, monkeypatch):
    disk.base = 100 * GB
    sub = disk.root / "anime"
    sub.mkdir()
    insert_media_item(conn, id="show", plex_rating_key="show", file_path=str(sub / "Show"))
    alone = LibraryDisk(str(sub), ("4",), (str(sub),), 0, 0, False, "empty")
    monkeypatch.setattr(run, "library_disks", lambda conn: [alone])
    _pass(conn)
    grouped = LibraryDisk(
        str(disk.root), ("1", "4"), (str(disk.root), str(sub)), 1000 * GB, disk.base, True
    )
    monkeypatch.setattr(run, "library_disks", lambda conn: [grouped])

    _pass(conn)
    _pass(conn)

    assert _notice(conn, str(sub)) is None
    assert _audits(conn, "eviction_resumed") == [(f"_disk:{sub}", "eviction_resumed", "trusted")]


def test_a_stopped_disk_stays_stopped_through_a_spell_it_cannot_be_trusted(conn, disk, monkeypatch):
    disk.rises = False
    _movie(conn, disk, "first", days_untouched=300)
    second = _movie(conn, disk, "second", days_untouched=200)
    _pass(conn)
    _pass(conn, now=AFTER)
    unplugged = LibraryDisk(str(disk.root), ("1",), (str(disk.root),), 0, 0, False, "empty")
    monkeypatch.setattr(run, "library_disks", lambda conn: [unplugged])
    _pass(conn, now=AFTER)
    monkeypatch.setattr(run, "library_disks", lambda conn: [disk.library()])

    _pass(conn, now=AFTER)

    assert os.path.exists(second)
    assert _notice(conn, str(disk.root))["kind"] == "stopped"


def test_a_disk_that_cannot_be_read_now_loses_nothing(conn, disk):
    disk.readable = False
    film = _movie(conn, disk, "film", days_untouched=900)

    _pass(conn)
    _pass(conn)

    assert os.path.exists(film)
    assert _notice(conn, str(disk.root))["kind"] == "untrusted"


def test_a_disk_listed_but_not_read_three_passes_running_is_told_once_and_never_resumed(conn, disk):
    disk.readable = False
    _movie(conn, disk, "film", days_untouched=900)

    _pass(conn)
    _pass(conn)
    _pass(conn)

    assert _audits(conn, "eviction_stopped") == [
        (f"_disk:{disk.root}", "eviction_stopped", "untrusted")
    ]
    assert _audits(conn, "eviction_resumed") == []


def test_a_disk_read_again_after_it_was_told_untrusted_says_eviction_goes_on(conn, disk):
    disk.readable = False
    _movie(conn, disk, "film", days_untouched=900)
    _pass(conn)
    _pass(conn)
    disk.readable = True

    _pass(conn)

    assert _audits(conn, "eviction_resumed") == [
        (f"_disk:{disk.root}", "eviction_resumed", "trusted")
    ]
    assert _notice(conn, str(disk.root)) is None


def test_a_disk_that_misses_one_read_raises_no_alarm(conn, disk):
    film = _movie(conn, disk, "film", days_untouched=900)
    disk.readable = False
    _pass(conn)
    disk.readable = True

    _pass(conn)

    assert not os.path.exists(film)
    assert _audits(conn, "eviction_stopped") == []
    assert _audits(conn, "eviction_resumed") == []


def test_a_title_whose_disk_misses_the_read_after_it_went_counts_once(conn, disk, monkeypatch):
    film = _movie(conn, disk, "film", days_untouched=300)
    missed: list[str] = []

    def free(folder):
        if not os.path.exists(film) and not missed:
            missed.append(folder)
            return None
        return disk.free(folder)

    monkeypatch.setattr(run, "_free_now", free)

    _pass(conn)
    _pass(conn, now=NOW + timedelta(minutes=1))

    assert missed and not os.path.exists(film)
    assert conn.execute("SELECT evicted_bytes FROM eviction_days").fetchone()[0] == 10 * GB


def test_a_disk_that_misses_its_read_before_an_eviction_raises_no_alarm(conn, disk, monkeypatch):
    _movie(conn, disk, "film", days_untouched=900)
    reads = iter([15 * GB, None])
    monkeypatch.setattr(run, "_free_now", lambda folder: next(reads, 15 * GB))

    _pass(conn)

    assert _audits(conn, "eviction_stopped") == []


def test_a_download_over_todays_limit_waits_until_more_is_allowed(conn, disk, monkeypatch):
    insert_settings(conn, daily_limit_gb="10")
    disk.base = 20 * GB
    _incoming(monkeypatch, str(disk.root), Landing("The Hollow Archive", 15 * GB))
    first = _movie(conn, disk, "first", days_untouched=300)
    second = _movie(conn, disk, "second", days_untouched=200)

    _pass(conn)

    assert os.path.exists(first) and os.path.exists(second)
    notice = _notice(conn, str(disk.root))
    assert (notice["kind"], notice["for_title"], notice["need_bytes"]) == (
        "limit",
        "The Hollow Archive",
        15 * GB,
    )
    assert len(_audits(conn, "eviction_limit")) == 1

    assert run.allow_more_today(conn, str(disk.root), NOW) == 10 * GB
    _pass(conn)

    assert not os.path.exists(first) and not os.path.exists(second)
    assert _notice(conn, str(disk.root)) is None
    assert len(_audits(conn, "eviction_allowed")) == 1


@pytest.mark.parametrize("step", ["_plan", "_tell"])
@pytest.mark.parametrize(
    ("room_for", "size_gb", "stay"), [("a download", 10, 0), ("keep-free", 15, 1)]
)
def test_more_allowed_while_a_pass_runs_leaves_no_limit_notice_and_the_next_pass_goes_on(
    conn, disk, monkeypatch, step, room_for, size_gb, stay
):
    insert_settings(conn, daily_limit_gb="10")
    key = str(disk.root)
    if room_for == "a download":
        disk.base = 20 * GB
        _incoming(monkeypatch, key, Landing("The Hollow Archive", 15 * GB))
    films = [
        _movie(conn, disk, f"film-{n}", days_untouched=300 - n, size_gb=size_gb) for n in range(2)
    ]
    real = getattr(run, step)
    presses = [key]

    def pressed(*args):
        """Allowed once, after what is left today was read or once the notice was written."""
        if step == "_plan" and presses:
            assert run.allow_more_today(conn, presses.pop(), NOW)
        done = real(*args)
        if presses:
            assert run.allow_more_today(conn, presses.pop(), NOW)
        return done

    monkeypatch.setattr(run, step, pressed)

    _pass(conn)

    # what goes in a pass is what the limit let go as it began
    assert all(map(os.path.exists, films))
    assert _notice(conn, key) is None
    _pass(conn, now=NOW + timedelta(minutes=1))
    assert sum(map(os.path.exists, films)) == stay


def test_each_allow_adds_one_more_daily_limit_to_today_only(conn, disk):
    insert_settings(conn, daily_limit_gb="10")

    run.allow_more_today(conn, "/m", NOW)
    run.allow_more_today(conn, "/m", NOW)
    run.allow_more_today(conn, "/m", NOW + timedelta(days=1))

    rows = conn.execute("SELECT day, allowed_bytes FROM eviction_days ORDER BY day").fetchall()
    assert [tuple(r) for r in rows] == [("2026-06-01", 20 * GB), ("2026-06-02", 10 * GB)]


def test_an_evicted_title_is_counted_on_the_day_of_the_scan_time_zone(conn, disk, utc_process):
    insert_settings(conn, scan_timezone="America/New_York")
    _movie(conn, disk, "film", days_untouched=900)

    # 02:00 UTC on 2 June is still 1 June in New York.
    run.run_eviction(
        conn,
        "secret",
        now=datetime(2026, 6, 2, 2, 0, tzinfo=UTC),
        read_sessions=lambda: [],
        read_libraries=lambda: {"1": "movie"},
    )

    assert [r[0] for r in conn.execute("SELECT day FROM eviction_days")] == ["2026-06-01"]


def test_keep_free_alone_stops_at_todays_limit(conn, disk):
    insert_settings(conn, daily_limit_gb="10")
    disk.base = 0
    first = _movie(conn, disk, "first", days_untouched=300)
    second = _movie(conn, disk, "second", days_untouched=200)

    _pass(conn)

    assert not os.path.exists(first)
    assert os.path.exists(second)
    assert _notice(conn, str(disk.root))["kind"] == "limit"


def test_with_the_limit_off_the_need_is_met_whatever_it_costs(conn, disk):
    insert_settings(conn, daily_limit_gb="10", daily_limit_on="false")
    disk.base = 0
    first = _movie(conn, disk, "first", days_untouched=300)
    second = _movie(conn, disk, "second", days_untouched=200)

    _pass(conn)

    assert not os.path.exists(first) and not os.path.exists(second)


def test_a_waiting_season_is_named_with_its_show_in_the_notice_and_the_detail(
    conn, disk, monkeypatch
):
    named = "Dockside \u00b7 Season 2"
    _incoming(monkeypatch, str(disk.root), Landing(named, 100 * GB))
    _movie(conn, disk, "first", days_untouched=300)

    _pass(conn)

    assert _notice(conn, str(disk.root))["for_title"] == named
    assert _audits(conn, "eviction_waiting")[0][2] == f"for:{named}"


def test_a_download_reclaimable_space_cannot_cover_waits_and_keep_free_is_still_kept(
    conn, disk, monkeypatch
):
    _incoming(monkeypatch, str(disk.root), Landing("Too Big", 100 * GB))
    first = _movie(conn, disk, "first", days_untouched=300)
    second = _movie(conn, disk, "second", days_untouched=200)

    _pass(conn)

    # Keep-free alone needed 5 GB: one title; nothing more for the download.
    assert not os.path.exists(first)
    assert os.path.exists(second)
    notice = _notice(conn, str(disk.root))
    assert (notice["kind"], notice["for_title"]) == ("waiting", "Too Big")
    # 20 GB keep-free and 100 GB for it, against the 25 GB free once the title went.
    assert notice["need_bytes"] == 120 * GB - 25 * GB
    assert _audits(conn, "eviction_waiting") == [
        (f"_disk:{disk.root}", "eviction_waiting", "for:Too Big")
    ]


def test_a_mode_saved_as_a_trial_run_removes_nothing_and_records_nothing(conn, disk):
    _mode(conn, "trial")
    oldest = _movie(conn, disk, "oldest", days_untouched=300)

    _pass(conn)

    assert os.path.exists(oldest)
    assert _audits(conn, "evicted_trial") == []
    assert _audits(conn, "evicted") == []


def test_off_does_nothing_and_clears_the_notices(conn, disk):
    _mode(conn, "off")
    conn.execute("INSERT INTO eviction_notices (disk_key, kind) VALUES ('/x', 'waiting')")
    film = _movie(conn, disk, "film", days_untouched=900)

    _pass(conn)

    assert os.path.exists(film)
    assert conn.execute("SELECT COUNT(*) FROM eviction_notices").fetchone()[0] == 0


def test_with_no_mode_stored_eviction_is_off_and_nothing_is_deleted(conn, disk):
    conn.execute("DELETE FROM settings WHERE key = 'eviction_mode'")
    film = _movie(conn, disk, "film", days_untouched=900)

    _pass(conn)

    assert os.path.exists(film)
    assert _audits(conn, "evicted") == []


def test_nothing_is_evicted_when_plex_cannot_say_what_plays_at_the_moment(conn, disk):
    film = _movie(conn, disk, "film", days_untouched=900)
    reads = []

    def down_after_the_first_read():
        reads.append(1)
        if len(reads) > 1:
            raise ConnectionError("Plex is down")
        return []

    _pass(conn, sessions=down_after_the_first_read)

    assert len(reads) == 2
    assert os.path.exists(film)


def test_a_title_with_no_copy_to_be_found_stays_and_the_next_goes(conn, disk, monkeypatch):
    checked = EvictionConfig("on", 20, 250, True, True)
    monkeypatch.setattr(run, "read_eviction_config", lambda conn: checked)
    monkeypatch.setattr(run, "check_ahead", lambda *a, **k: {})
    asked = []

    def check_now(conn, media_item_id):
        asked.append(media_item_id)
        return CopyResult(
            media_item_id != "lost", None if media_item_id != "lost" else "none_found"
        )

    monkeypatch.setattr(run, "check_now", check_now)
    lost = _movie(conn, disk, "lost", days_untouched=300)
    found = _movie(conn, disk, "found", days_untouched=200)

    _pass(conn)

    assert asked == ["lost", "found"]
    assert os.path.exists(lost)
    assert not os.path.exists(found)


def test_downloads_whose_disk_cannot_be_told_are_noticed(conn, disk, monkeypatch):
    from mediaman.domain.eviction.incoming import CannotTell

    _incoming(monkeypatch, cannot=[CannotTell("Pooled", "two disks look alike")])
    disk.base = 25 * GB

    _pass(conn)

    notice = _notice(conn, run.CANNOT_TELL_KEY)
    assert (notice["kind"], notice["for_title"]) == ("cannot_tell", "Pooled")


def test_a_pass_does_not_start_while_another_or_a_library_sync_runs(conn, disk):
    film = _movie(conn, disk, "film", days_untouched=900)

    with run.PASS_LOCK:
        assert _pass(conn) is False

    assert os.path.exists(film)


def test_a_pass_told_to_wait_takes_its_turn_once_a_library_sync_ends(conn, disk):
    film = _movie(conn, disk, "film", days_untouched=900)
    run.PASS_LOCK.acquire()
    threading.Timer(0.05, run.PASS_LOCK.release).start()

    assert _pass(conn, wait_seconds=5) is True

    assert not os.path.exists(film)


def test_a_pass_told_to_wait_gives_up_once_the_wait_is_over(conn, disk):
    film = _movie(conn, disk, "film", days_untouched=900)

    with run.PASS_LOCK:
        assert _pass(conn, wait_seconds=0.01) is False

    assert os.path.exists(film)


def test_a_pass_runs_during_a_scans_follow_ups(conn, disk):
    from mediaman.platform.db import start_scan_run

    film = _movie(conn, disk, "film", days_untouched=900)
    # The scan's run is open, but it has stored its titles and let go of the lock.
    start_scan_run(conn)

    assert _pass(conn) is True
    assert not os.path.exists(film)


def test_a_pass_waits_while_a_scan_stores_and_prunes_titles(conn, disk, monkeypatch):
    from mediaman.domain.library.scanner import engine

    film = _movie(conn, disk, "film", days_untouched=900)
    during: list[bool] = []

    def store(self, summary):
        during.append(_pass(conn))
        return {}

    monkeypatch.setattr(engine.ScanEngine, "_scan_all_libraries", store)
    monkeypatch.setattr(engine.ScanEngine, "_cleanup_orphans_per_library", lambda *a: None)
    monkeypatch.setattr(engine.ScanEngine, "_run_post_scan_followups", lambda self: None)
    scan = engine.ScanEngine.__new__(engine.ScanEngine)
    scan._import_dates = type("Dates", (), {"ensure_loaded": lambda self: None})()
    scan.run_scan()

    assert during == [False]
    assert os.path.exists(film)


def test_daily_counts_older_than_a_month_are_dropped(conn, disk):
    disk.base = 25 * GB
    conn.execute(
        "INSERT INTO eviction_days (disk_key, day, evicted_bytes) VALUES ('/m', '2026-04-01', 1),"
        " ('/m', '2026-05-20', 1)"
    )
    conn.commit()

    _pass(conn)

    days = [r[0] for r in conn.execute("SELECT day FROM eviction_days")]
    assert days == ["2026-05-20"]


def _with_a_twin_in(conn, library: int) -> None:
    """Another stored title, of *library* and a file of its own, with the film's TMDB id."""
    insert_media_item(
        conn,
        id="twin",
        title="film",
        plex_rating_key="twin",
        plex_library_id=library,
        file_path="/elsewhere/twin.mkv",
    )
    conn.execute("UPDATE media_items SET tmdb_id = 603 WHERE id IN ('film', 'twin')")
    conn.commit()


def test_a_title_of_a_library_plex_does_not_list_is_not_evicted(conn, disk):
    film = _movie(conn, disk, "film", days_untouched=900)

    _pass(conn, libraries=lambda: {"2": "movie"})

    assert os.path.exists(film)
    assert _audits(conn, "evicted") == []


def test_a_title_of_a_library_plex_lists_as_neither_films_nor_shows_is_not_evicted(conn, disk):
    film = _movie(conn, disk, "film", days_untouched=900)

    _pass(conn, libraries=lambda: {"1": "artist"})

    assert os.path.exists(film)


def test_nothing_is_evicted_when_the_libraries_cannot_be_read(conn, disk):
    film = _movie(conn, disk, "film", days_untouched=900)

    def down():
        raise ConnectionError("Plex is down")

    _pass(conn, libraries=down)
    _pass(conn, libraries=lambda: {})

    assert os.path.exists(film)
    assert _audits(conn, "evicted") == []


def test_a_title_that_may_be_one_of_a_gone_library_is_not_evicted(conn, disk):
    film = _movie(conn, disk, "film", days_untouched=900)
    _with_a_twin_in(conn, 9)

    _pass(conn)

    assert os.path.exists(film)
    assert _audits(conn, "evicted") == []


def test_a_title_whose_twin_is_in_a_listed_library_is_evicted(conn, disk):
    film = _movie(conn, disk, "film", days_untouched=900)
    _with_a_twin_in(conn, 1)

    _pass(conn)

    assert not os.path.exists(film)


def test_a_title_is_not_evicted_while_the_engine_cannot_give_its_file_dates(
    conn, disk, monkeypatch
):
    read, asked = disk.engine.imported_at, []

    def down_at_first():
        asked.append(1)
        if len(asked) == 1:
            raise EngineError("the engine did not answer")
        return read()

    monkeypatch.setattr(disk.engine, "imported_at", down_at_first)
    film = _movie(conn, disk, "film", days_untouched=900)

    _pass(conn)

    assert os.path.exists(film)
    assert _audits(conn, "evicted") == []


def test_an_eviction_a_crash_cut_off_waits_for_the_same_guards(conn, disk):
    from mediaman.domain.library.scanner.deletions import recover_stuck_deletions
    from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction

    disk.base = 25 * GB
    path = _movie(conn, disk, "film", days_untouched=900)
    action_id = schedule_eviction(conn, "film", "for:Brightwater", NOW.isoformat())
    os.unlink(path)
    conn.execute(
        "UPDATE scheduled_actions SET delete_status = 'deleting', removed_files = ? WHERE id = ?",
        (json.dumps({"paths": [path], "bytes": 10 * GB}), action_id),
    )
    conn.commit()
    recover_stuck_deletions(conn, book=False)

    _pass(conn, libraries=lambda: {})

    assert _audits(conn, "evicted") == []
    assert conn.execute("SELECT COUNT(*) FROM scheduled_actions").fetchone()[0] == 1


def test_a_lapsed_keep_is_swept_at_the_start_of_each_pass_and_a_standing_one_stays(conn, disk):
    disk.base = 25 * GB
    _movie(conn, disk, "lapsed", days_untouched=300)
    _movie(conn, disk, "standing", days_untouched=200)
    for media_id, days in (("lapsed", -1), ("standing", 3)):
        conn.execute(
            "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, execute_at) "
            "VALUES (?, 'snoozed', 'x', ?)",
            (media_id, (NOW + timedelta(days=days)).isoformat()),
        )
    conn.commit()

    _pass(conn)

    kept = [r[0] for r in conn.execute("SELECT media_item_id FROM scheduled_actions")]
    assert kept == ["standing"]


def _facts(conn, action):
    rows = conn.execute(
        "SELECT a.media_item_id, f.disk_key, f.need_bytes, f.free_before_bytes,"
        " f.free_after_bytes, f.for_title FROM audit_log a"
        " LEFT JOIN eviction_facts f ON f.audit_id = a.id WHERE a.action = ? ORDER BY a.id",
        (action,),
    ).fetchall()
    return [tuple(r) for r in rows]


def test_each_eviction_records_the_disk_the_need_and_free_space_before_and_after(
    conn, disk, monkeypatch
):
    disk.base = 20 * GB
    _incoming(monkeypatch, str(disk.root), Landing("Brightwater", 15 * GB))
    _movie(conn, disk, "first", days_untouched=300)
    _movie(conn, disk, "second", days_untouched=200, size_gb=11)

    _pass(conn)

    key = str(disk.root)
    # 20 GB kept free and 15 GB for the download, against 20 GB free: 15 GB short at the start.
    assert _facts(conn, "evicted") == [
        ("first", key, 15 * GB, 20 * GB, 30 * GB, "Brightwater"),
        ("second", key, 15 * GB, 30 * GB, 41 * GB, "Brightwater"),
    ]


def test_an_eviction_to_keep_space_free_records_no_title_it_was_for(conn, disk):
    disk.base = 5 * GB
    _movie(conn, disk, "first", days_untouched=300, size_gb=20)

    _pass(conn)

    assert _facts(conn, "evicted") == [("first", str(disk.root), 15 * GB, 5 * GB, 25 * GB, None)]


def test_a_title_whose_eviction_freed_nothing_records_no_free_space_after(conn, disk):
    disk.rises = False
    _movie(conn, disk, "first", days_untouched=300)

    _pass(conn)

    assert _facts(conn, "evicted") == [("first", str(disk.root), 5 * GB, 15 * GB, None, None)]


def test_a_download_that_waits_records_how_much_it_needs(conn, disk, monkeypatch):
    _incoming(monkeypatch, str(disk.root), Landing("Too Big", 100 * GB))
    _movie(conn, disk, "first", days_untouched=300)
    _movie(conn, disk, "second", days_untouched=200)

    _pass(conn)

    [(_, _, need, _, _, title)] = _facts(conn, "eviction_waiting")
    assert (need, title) == (120 * GB - 25 * GB, "Too Big")


def test_checking_a_stopped_disk_again_lets_the_next_pass_evict_there(conn, disk):
    disk.rises = False
    _movie(conn, disk, "first", days_untouched=300)
    second = _movie(conn, disk, "second", days_untouched=200)
    _pass(conn)
    _pass(conn, now=AFTER)

    assert run.check_again(conn, str(disk.root), actor="admin") is not None
    _pass(conn, now=AFTER)

    assert not os.path.exists(second)
    resumed = conn.execute(
        "SELECT media_item_id, actor FROM audit_log WHERE action = 'eviction_resumed'"
    ).fetchall()
    assert [tuple(r) for r in resumed] == [(f"_disk:{disk.root}", "admin")]


def test_a_disk_that_has_not_stopped_is_not_checked_again(conn, disk):
    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind) VALUES (?, 'waiting')", (str(disk.root),)
    )
    conn.commit()

    assert run.check_again(conn, str(disk.root), actor="admin") is None
    assert _notice(conn, str(disk.root))["kind"] == "waiting"
    assert _audits(conn, "eviction_resumed") == []


def _stopped_with_download_waiting(conn, disk, monkeypatch):
    disk.base = 0
    disk.rises = False
    _incoming(monkeypatch, str(disk.root), Landing("Brightwater \u00b7 Season 2", 15 * GB))
    _movie(
        conn,
        disk,
        "first",
        days_untouched=300,
        media_type="season",
        show_title="Dockside",
        season_number=2,
    )
    _pass(conn)
    _pass(conn, now=AFTER)


def test_a_stopped_disk_records_the_downloads_waiting_on_it(conn, disk, monkeypatch):
    _stopped_with_download_waiting(conn, disk, monkeypatch)

    notice = _notice(conn, str(disk.root))
    assert notice["kind"] == "stopped"
    assert [h["title"] for h in json.loads(notice["held"])] == ["Brightwater \u00b7 Season 2"]


def test_the_stop_is_audited_with_the_title_whose_eviction_freed_nothing(conn, disk, monkeypatch):
    _stopped_with_download_waiting(conn, disk, monkeypatch)

    row = conn.execute(
        "SELECT f.evicted_title FROM eviction_facts f JOIN audit_log a ON a.id = f.audit_id"
        " WHERE a.action = 'eviction_stopped'"
    ).fetchone()
    assert row["evicted_title"] == "Dockside \u00b7 Season 2"


def test_checking_again_measures_how_far_free_space_rose_since_the_stop(conn, disk, monkeypatch):
    _stopped_with_download_waiting(conn, disk, monkeypatch)
    disk.base = 11 * GB

    checked = run.check_again(conn, str(disk.root))

    assert checked is not None and checked.rise_bytes == 11 * GB


@pytest.mark.parametrize("now", [0, None])
def test_checking_again_claims_no_rise_it_did_not_see(conn, disk, monkeypatch, now):
    _stopped_with_download_waiting(conn, disk, monkeypatch)
    disk.readable = now is not None

    checked = run.check_again(conn, str(disk.root))

    assert checked is not None and checked.rise_bytes is None


def _checked(monkeypatch, missing=(), on_check=lambda media_item_id: None) -> list[str]:
    """Only titles that can come back are evicted; *missing* have no copy to be found."""
    monkeypatch.setattr(
        run, "read_eviction_config", lambda conn: EvictionConfig("on", 20, 250, True, True)
    )
    monkeypatch.setattr(run, "check_ahead", lambda *a, **k: {})
    asked: list[str] = []

    def check_now(conn, media_item_id):
        asked.append(media_item_id)
        on_check(media_item_id)
        found = media_item_id not in missing
        return CopyResult(found, None if found else "none_found")

    monkeypatch.setattr(run, "check_now", check_now)
    return asked


def _season(conn, disk, show: str, number: int, **fields) -> str:
    key = TitleKey("tv", 9000 + len(show))
    disk.engine.know_show(
        key.tmdb_id, show, tvdb_id=key.tmdb_id, seasons={n: [None] for n in range(1, 10)}
    )
    disk.engine.add_title(key)
    path = _movie(
        conn,
        disk,
        f"{show}-s{number}",
        days_untouched=300,
        media_type="season",
        title=f"Season {number}",
        show_title=show,
        show_rating_key=show,
        season_number=number,
        **fields,
    )
    conn.execute("UPDATE media_items SET tmdb_id = ? WHERE file_path = ?", (key.tmdb_id, path))
    conn.commit()
    return path


def test_a_show_whose_last_season_stays_keeps_its_earlier_seasons(conn, disk, monkeypatch):
    _checked(monkeypatch, missing={"dock-s3"})
    disk.base = 5 * GB
    seasons = [_season(conn, disk, "dock", n) for n in (1, 2, 3)]
    film = _movie(conn, disk, "film", days_untouched=100)

    _pass(conn)

    assert all(os.path.exists(path) for path in seasons)
    assert not os.path.exists(film)


def test_nothing_is_evicted_for_a_download_the_titles_that_can_come_back_cannot_cover(
    conn, disk, monkeypatch
):
    asked = _checked(monkeypatch, missing={"c", "d"})
    disk.base = 20 * GB
    _incoming(monkeypatch, str(disk.root), Landing("Big One", 30 * GB))
    films = [_movie(conn, disk, key, days_untouched=300 - n) for n, key in enumerate("abcd")]

    _pass(conn)

    assert all(os.path.exists(path) for path in films)
    assert asked == ["a", "b", "c", "d"]
    notice = _notice(conn, str(disk.root))
    assert (notice["kind"], notice["for_title"]) == ("waiting", "Big One")
    assert notice["reclaimable_bytes"] == 20 * GB


def test_a_download_the_line_can_no_longer_cover_as_one_of_its_titles_plays_costs_none(
    conn, disk, monkeypatch
):
    disk.base = 20 * GB
    _incoming(monkeypatch, str(disk.root), Landing("Big One", 25 * GB))
    a = _movie(conn, disk, "a", days_untouched=300)
    b = _movie(conn, disk, "b", days_untouched=200)
    c = _movie(conn, disk, "c", days_untouched=100)
    reads = []

    def b_starts_after_the_first_read():
        reads.append(1)
        return [] if len(reads) == 1 else [_playing("b")]

    _pass(conn, sessions=b_starts_after_the_first_read)

    # With b playing, a and c cannot make the 25 GB that are short.
    assert os.path.exists(a) and os.path.exists(b) and os.path.exists(c)
    assert _notice(conn, str(disk.root))["for_title"] == "Big One"


def test_a_title_another_copy_was_asked_for_during_the_pass_is_not_evicted(conn, disk):
    disk.base = 5 * GB
    oldest = _movie(conn, disk, "oldest", days_untouched=300)
    older = _movie(conn, disk, "older", days_untouched=200)
    newer = _movie(conn, disk, "newer", days_untouched=100)
    reads = []

    def swap_pressed_after_the_first_read():
        reads.append(1)
        if len(reads) == 2:
            conn.execute(
                "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id,"
                " step, pressed_at, updated_at) VALUES ('oldest', 'a', 'n', 'oldest', 'radarr',"
                " 9, 'looking', 'x', 'x')"
            )
        return []

    _pass(conn, sessions=swap_pressed_after_the_first_read)

    assert os.path.exists(oldest)
    assert not os.path.exists(older) and not os.path.exists(newer)


def test_a_title_that_starts_playing_during_its_copy_check_is_not_evicted(conn, disk, monkeypatch):
    playing: list[PlexSession] = []
    _checked(
        monkeypatch,
        on_check=lambda key: playing.append(_playing(key)) if key == "oldest" else None,
    )
    disk.base = 15 * GB
    oldest = _movie(conn, disk, "oldest", days_untouched=300)
    newer = _movie(conn, disk, "newer", days_untouched=100)

    _pass(conn, sessions=lambda: list(playing))

    assert os.path.exists(oldest)
    assert not os.path.exists(newer)


def test_two_downloads_waiting_on_one_disk_are_both_in_its_notice(conn, disk, monkeypatch):
    disk.base = 20 * GB
    _incoming(
        monkeypatch,
        str(disk.root),
        Landing("Big", 100 * GB, key="movie:1"),
        Landing("Big", 200 * GB, key="movie:2"),
    )
    _movie(conn, disk, "film", days_untouched=300)

    _pass(conn)

    notice = _notice(conn, str(disk.root))
    assert (notice["for_title"], notice["for_key"]) == ("Big", "movie:1")
    assert json.loads(notice["held"]) == [
        {"title": "Big", "key": "movie:2", "kind": "waiting", "need": 200 * GB}
    ]


def test_an_evictions_keep_free_amount_is_kept_through_a_later_change(conn, disk):
    disk.base = 15 * GB
    _movie(conn, disk, "film", days_untouched=300)

    _pass(conn)
    conn.execute("UPDATE settings SET value = '50' WHERE key = 'keep_free_gb'")
    conn.commit()

    row = conn.execute(
        "SELECT f.keep_free_bytes FROM eviction_facts f JOIN audit_log a ON a.id = f.audit_id"
        " WHERE a.action = 'evicted'"
    ).fetchone()
    assert row[0] == 20 * GB


def test_a_title_an_old_search_found_no_copy_of_is_checked_ahead_again(conn, disk, monkeypatch):
    _checked(monkeypatch)
    lines = []
    monkeypatch.setattr(run, "check_ahead", lambda conn, ahead, **k: lines.extend(ahead) or {})
    disk.base = 900 * GB
    _movie(conn, disk, "missed", days_untouched=300)
    _movie(conn, disk, "fresh-miss", days_untouched=200)
    for key, days in (("missed", 30), ("fresh-miss", 1)):
        conn.execute(
            "INSERT INTO copy_checks (media_item_id, checked_at, found, reason)"
            " VALUES (?, ?, 0, 'none_found')",
            (key, (NOW - timedelta(days=days)).isoformat()),
        )
    conn.commit()

    _pass(conn)

    assert lines == [["missed"]]


def test_space_that_comes_back_late_lets_eviction_go_on_by_itself(conn, disk):
    disk.base = 5 * GB
    first = _movie(conn, disk, "first", days_untouched=300)
    second = _movie(conn, disk, "second", days_untouched=200)
    third = _movie(conn, disk, "third", days_untouched=100)
    disk.rises = False
    _pass(conn)
    _pass(conn, now=AFTER)
    assert _notice(conn, str(disk.root))["kind"] == "stopped"

    disk.rises = True
    disk.base = 0
    _pass(conn, now=AFTER + timedelta(minutes=30))
    # It has to stay a while: other files come and go.
    assert _notice(conn, str(disk.root))["kind"] == "stopped"
    _pass(conn, now=AFTER + timedelta(minutes=36))

    assert not os.path.exists(first) and not os.path.exists(second)
    assert os.path.exists(third)
    assert _notice(conn, str(disk.root)) is None
    assert _audits(conn, "eviction_resumed") == [
        (f"_disk:{disk.root}", "eviction_resumed", "space_back")
    ]


@pytest.mark.parametrize("moved", [timedelta(hours=-3), timedelta(hours=3)])
def test_a_clock_moved_while_space_is_late_costs_no_title(conn, disk, moved):
    disk.rises = False
    _movie(conn, disk, "first", days_untouched=300)
    second = _movie(conn, disk, "second", days_untouched=200)
    _pass(conn)

    _pass(conn, now=NOW + moved)
    disk.rises = True
    _pass(conn, now=NOW + moved)
    _pass(conn, now=NOW + moved + timedelta(minutes=6))

    assert os.path.exists(second)
    assert _notice(conn, str(disk.root)) is None


def test_a_stopped_notice_survives_its_disk_missing_from_a_pass(conn, disk, monkeypatch):
    run._set_notice(conn, "/gone", "stopped", "no_rise", for_title="X")
    run._set_notice(conn, "/gone2", "waiting", "keep_free:/gone2")

    _pass(conn)

    assert _notice(conn, "/gone") is not None
    assert _notice(conn, "/gone2") is None


def test_titles_counted_to_cover_a_download_are_asked_afresh_before_any_goes_for_it(
    conn, disk, monkeypatch
):
    asked = _checked(monkeypatch, missing=("c", "d"))
    disk.base = 5 * GB
    _incoming(monkeypatch, str(disk.root), Landing("Big One", 25 * GB, "dl"))
    for n, key in enumerate("abcd"):
        _movie(conn, disk, key, days_untouched=400 - n)
        conn.execute(
            "INSERT INTO copy_checks (media_item_id, checked_at, found) VALUES (?, ?, 1)",
            (key, (NOW - timedelta(days=1)).isoformat()),
        )
    conn.commit()

    _pass(conn)

    assert asked[:4] == ["a", "b", "c", "d"]
    assert len(asked) == len(set(asked))
    assert not [a for a in _audits(conn, "evicted") if a[2].startswith("for:")]
    assert _notice(conn, str(disk.root))["for_title"] == "Big One"


def test_a_title_whose_links_cannot_be_read_when_its_turn_comes_is_not_evicted(
    conn, disk, monkeypatch
):
    disk.base = 5 * GB
    monkeypatch.setattr(run, "frees_now", lambda key, paths: None)
    film = _movie(conn, disk, "film", days_untouched=300)

    _pass(conn)

    assert os.path.exists(film)


def test_an_unplugged_library_on_a_disk_with_another_library_loses_nothing_and_is_told_once(
    conn, media, monkeypatch
):
    movies = media / "movies"
    movies.mkdir()
    (movies / "film.mkv").write_bytes(b"x")
    tv = media / "tv"
    tv.mkdir()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [FakeEngine(now=NOW)])
    insert_settings(conn, plex_libraries='["1", "2"]', keep_free_gb="0", eviction_mode="on")
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES ('disk_thresholds', ?, 'x')",
        (json.dumps({"1": {"path": str(movies)}, "2": {"path": str(tv)}}),),
    )
    insert_media_item(conn, id="show", plex_rating_key="show", file_path=str(tv / "Show"))
    conn.commit()

    _pass(conn)
    _pass(conn)

    assert _notice(conn, str(tv))["kind"] == "untrusted"
    assert _audits(conn, "eviction_stopped") == [(f"_disk:{tv}", "eviction_stopped", "untrusted")]
    assert not [a for a in _audits(conn) if a[0] == "show"]


LATER = NOW + timedelta(minutes=1)


def _just_passed(monkeypatch) -> None:
    """Make the evictor have made a full pass a minute before LATER."""
    monkeypatch.setattr(run, "_last_in_full", NOW)


def test_what_another_disks_limit_holds_is_listed_once_beside_what_that_disk_tells_itself(conn):
    run._set_notice(conn, "/disks/archive", "waiting", "for:Dune", need=GB, for_title="Dune")
    landing = Landing("Night Ferry", 10 * GB, "d", key="movie:4")
    a_pass = SimpleNamespace(
        conn=conn, held_there=[("/disks/archive", landing, 4 * GB)], quiet={}, allowed={}
    )

    run._tell_held_there(a_pass)
    run._tell_held_there(a_pass)

    [notice] = conn.execute("SELECT kind, for_title, held FROM eviction_notices").fetchall()
    assert (notice["kind"], notice["for_title"]) == ("waiting", "Dune")
    assert json.loads(notice["held"]) == [
        {"title": "Night Ferry", "key": "movie:4", "kind": "limit", "need": 4 * GB}
    ]


def _no_reads(monkeypatch) -> list[str]:
    """Make Plex's sessions and the titles' line fail the test if read; the names of any read."""
    read: list[str] = []

    def line(*args, **kwargs):
        read.append("line")
        return []

    monkeypatch.setattr(across, "line_for", line)
    return read


def _sessions_read():
    read: list[str] = []

    def sessions():
        read.append("sessions")
        return []

    return read, sessions


def test_a_pass_with_room_on_every_disk_and_nothing_to_do_reads_neither_plex_nor_the_titles(
    conn, disk, monkeypatch
):
    disk.base = 50 * GB
    _movie(conn, disk, "old", days_untouched=300)
    _pass(conn)  # the first pass of a run is made in full
    lines = _no_reads(monkeypatch)
    read, sessions = _sessions_read()

    assert _pass(conn, sessions=sessions, now=NOW + timedelta(minutes=1)) is True

    assert read == [] and lines == []


def test_a_pass_with_nothing_to_do_is_made_in_full_every_ten_minutes_all_the_same(
    conn, disk, monkeypatch
):
    disk.base = 50 * GB
    _pass(conn)
    lines = _no_reads(monkeypatch)
    read, sessions = _sessions_read()

    _pass(conn, sessions=sessions, now=NOW + timedelta(minutes=9))
    assert read == []
    _pass(conn, sessions=sessions, now=NOW + timedelta(minutes=10))

    assert read == ["sessions"] and lines == ["line"]


def test_a_disk_under_its_keep_free_space_is_read_in_full(conn, disk, monkeypatch):
    _just_passed(monkeypatch)
    disk.base = 15 * GB
    lines = _no_reads(monkeypatch)
    read, sessions = _sessions_read()

    _pass(conn, sessions=sessions, now=LATER)

    assert read == ["sessions"] and lines == ["line"]


@pytest.mark.parametrize(("size_gb", "in_full"), [(40, True), (30, False)])
def test_a_download_keeps_the_pass_in_full_only_while_the_disk_lacks_room_for_it(
    conn, disk, monkeypatch, size_gb, in_full
):
    _just_passed(monkeypatch)
    disk.base = 50 * GB
    _incoming(monkeypatch, str(disk.root), Landing("Dune", size_gb * GB, "d"))
    read, sessions = _sessions_read()

    _pass(conn, sessions=sessions, now=LATER)

    assert (read == ["sessions"]) is in_full


@pytest.mark.parametrize(("short_mb", "goes"), [(100, False), (400, True)])
def test_a_download_a_little_short_of_room_costs_no_title(conn, disk, monkeypatch, short_mb, goes):
    disk.base = 25 * GB - short_mb * 10**6
    _incoming(monkeypatch, str(disk.root), Landing("Dune", 5 * GB, "d"))
    film = _movie(conn, disk, "film", days_untouched=300)

    _pass(conn)

    assert os.path.exists(film) is not goes


def test_a_notice_is_cleared_by_the_first_pass_that_finds_room_on_the_disk(conn, disk, monkeypatch):
    _just_passed(monkeypatch)
    disk.base = 50 * GB
    run._set_notice(conn, str(disk.root), "waiting", "for:Dune", need=10 * GB, free=50 * GB)

    _pass(conn, now=LATER)

    assert _notice(conn, str(disk.root)) is None


def test_a_download_that_cannot_be_told_gets_a_pass_in_full_at_once(conn, disk, monkeypatch):
    from mediaman.domain.eviction.incoming import CannotTell

    _just_passed(monkeypatch)
    disk.base = 50 * GB
    _incoming(monkeypatch, cannot=[CannotTell("Pooled", "two disks look alike")])

    _pass(conn, now=LATER)

    assert _notice(conn, run.CANNOT_TELL_KEY)["for_title"] == "Pooled"


def test_a_disk_that_cannot_be_trusted_keeps_the_pass_in_full_until_it_is_told_of(
    conn, disk, monkeypatch
):
    _movie(conn, disk, "first", days_untouched=300)
    _just_passed(monkeypatch)
    disk.base = 50 * GB
    disk.trusted = False
    read, sessions = _sessions_read()

    for minute in range(3):
        _pass(conn, sessions=sessions, now=LATER + timedelta(minutes=minute))

    assert read == ["sessions"]
    assert _notice(conn, str(disk.root))["kind"] == "untrusted"


def test_a_download_behind_a_title_bigger_than_the_daily_limit_is_not_told_as_waiting(
    conn, disk, monkeypatch
):
    insert_settings(conn, daily_limit_gb="10")
    _incoming(monkeypatch, str(disk.root), Landing("Big", GB, key="movie:9"))
    first = _movie(conn, disk, "first", days_untouched=300, size_gb=20)

    _pass(conn)

    assert os.path.exists(first)
    notice = _notice(conn, str(disk.root))
    # What the disk lacks, and beside it what is in the way of making that much.
    assert (notice["kind"], notice["need_bytes"], notice["next_bytes"]) == (
        "limit",
        5 * GB,
        20 * GB,
    )
    assert [(held["title"], held["need"]) for held in json.loads(notice["held"])] == [
        ("Big", 6 * GB)
    ]
    assert not Space(conn, disk.engine).waits(TitleKey("movie", 9), "ref")


@pytest.mark.parametrize(
    ("kept", "answers", "goes"),
    [
        ({"setup_plex_server": "srv-1"}, True, True),
        ({}, True, True),  # none noted yet: the first to answer is taken for it
        ({"setup_plex_server": "attic-id"}, True, False),
        ({"setup_plex_address": "http://attic.lan:32400"}, True, False),
        ({"setup_plex_server": "srv-1"}, False, False),
    ],
    ids=["the same server", "none noted", "another server", "moved before any answer", "silent"],
)
def test_nothing_is_deleted_unless_plex_is_the_server_the_libraries_were_chosen_on(
    conn, disk, monkeypatch, kept, answers, goes
):
    plex = FakePlex().install(monkeypatch)
    if not answers:
        plex.answers["GET", f"{SERVER}/identity"] = (500, "")
    insert_settings(conn, plex_url=SERVER, plex_token="t", **kept)
    disk.base = 15 * GB
    film = _movie(conn, disk, "film", days_untouched=300)

    _pass(conn)

    assert os.path.exists(film) is not goes


def test_an_untrusted_disk_is_told_though_plex_names_its_titles_elsewhere(conn, disk, monkeypatch):
    insert_media_item(conn, id="p", plex_library_id=1, file_path="/data/films/Film/film.mkv")
    insert_settings(conn, disk_thresholds=json.dumps({"1": {"path": str(disk.root)}}))
    unplugged = LibraryDisk(str(disk.root), ("1",), (str(disk.root),), 0, 0, False, "empty")
    monkeypatch.setattr(run, "library_disks", lambda conn: [unplugged])

    _pass(conn)

    assert _notice(conn, str(disk.root))["kind"] == "untrusted"


def _everything(conn, disk: FakeDisk) -> dict[str, list]:
    """All that passes removed and wrote down, the library's folder written ``D``."""

    def rows(sql):
        return [
            tuple(v.replace(str(disk.root), "D") if isinstance(v, str) else v for v in row)
            for row in conn.execute(sql)
        ]

    return {
        "gone": sorted(os.path.basename(p)[:-4] for p in disk.files if not os.path.exists(p)),
        "audit": rows("SELECT media_item_id, action, detail, actor FROM audit_log ORDER BY id"),
        "facts": rows(
            "SELECT a.media_item_id, f.need_bytes / 1073741824, f.free_before_bytes / 1073741824,"
            " f.free_after_bytes / 1073741824, f.for_title FROM eviction_facts f"
            " JOIN audit_log a ON a.id = f.audit_id ORDER BY a.id"
        ),
        "deleted": rows("SELECT title FROM deleted_media ORDER BY audit_id"),
        "days": rows("SELECT evicted_bytes / 1073741824, allowed_bytes FROM eviction_days"),
        "notices": rows(
            "SELECT kind, detail, for_title, need_bytes / 1073741824 FROM eviction_notices"
        ),
        "lined_up": rows(
            "SELECT media_item_id, action, delete_status FROM scheduled_actions ORDER BY id"
        ),
    }


def _library(conn, disk: FakeDisk) -> None:
    """Five films of 10 GB: the longest untouched plays now, the next is kept for good."""
    for key, days in (("playing", 400), ("kept", 350), ("oldest", 300), ("older", 200)):
        _movie(conn, disk, key, days_untouched=days)
    _movie(conn, disk, "newer", days_untouched=100)
    conn.execute(
        "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, token_used)"
        " VALUES ('kept', 'protected_forever', 'x', 1)"
    )
    conn.commit()


def _on_its_way(disk: FakeDisk, monkeypatch, *, wish: bool) -> None:
    """A 15 GB download for the library, or a release that waits for the room to be fetched."""
    folder = str(disk.root / "Brightwater")
    landing = engine_api.Landing("ref", TitleKey("movie", 99), "Brightwater", folder, 15 * GB)
    uses = (engine_api.DiskUse(folder, 15 * GB, at_once=15 * GB),)
    monkeypatch.setattr(run, "foresee_engine", foresee_engine)
    if wish:
        monkeypatch.setattr(disk.engine, "wishes", lambda _lines: ((landing, uses),))
    else:
        by_root = {str(disk.root): (landing,)}
        monkeypatch.setattr(disk.engine, "landing_by_disk", lambda: by_root)
        monkeypatch.setattr(disk.engine, "still_to_write", lambda: {"ref": uses})


_KEPT = ("kept", "protected_forever", "pending")


def _went(*titles: str, detail: str = "keep_free:D") -> list[tuple]:
    return [(title, "evicted", detail, None) for title in titles]


_ROOM_FOR_BRIGHTWATER = {
    "gone": ["oldest"],
    "audit": _went("oldest", detail="for:Brightwater"),
    "facts": [("oldest", 10, 25, 35, "Brightwater")],
    "deleted": [("oldest",)],
    "days": [(10, 0)],
    "notices": [],
    "lined_up": [_KEPT],
}
_NOTHING = {
    "gone": [],
    "audit": [],
    "facts": [],
    "deleted": [],
    "days": [],
    "notices": [],
    "lined_up": [_KEPT],
}


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        (
            "short",
            {
                "gone": ["older", "oldest"],
                "audit": _went("oldest", "older"),
                "facts": [("oldest", 15, 5, 15, None), ("older", 15, 15, 25, None)],
                "deleted": [("oldest",), ("older",)],
                "days": [(20, 0)],
                "notices": [],
                "lined_up": [_KEPT],
            },
        ),
        ("download", _ROOM_FOR_BRIGHTWATER),
        ("wish", _ROOM_FOR_BRIGHTWATER),
        (
            "limit",
            {
                "gone": ["oldest"],
                "audit": [*_went("oldest"), ("_disk:D", "eviction_limit", "keep_free:D", None)],
                "facts": [("oldest", 20, 0, 10, None), ("_disk:D", 10, None, None, None)],
                "deleted": [("oldest",)],
                "days": [(10, 0)],
                "notices": [("limit", "keep_free:D", None, 10)],
                "lined_up": [_KEPT],
            },
        ),
        (
            "away",
            _NOTHING
            | {
                "audit": [("_disk:D", "eviction_stopped", "untrusted", None)],
                "notices": [("untrusted", None, None, None)],
            },
        ),
        (
            "off",
            # The one gone file is the part the cut-off removal had already taken.
            _NOTHING
            | {"gone": ["film"], "lined_up": [_KEPT, ("film", "scheduled_deletion", "pending")]},
        ),
    ],
)
def test_a_pass_removes_and_records_exactly_this(conn, disk, monkeypatch, case, expected):
    disk.base = {"download": 25, "wish": 25, "limit": 0}.get(case, 5) * GB
    _library(conn, disk)
    if case in ("download", "wish"):
        _on_its_way(disk, monkeypatch, wish=case == "wish")
    if case == "limit":
        insert_settings(conn, daily_limit_gb="10")
    if case == "away":
        disk.trusted = False
    if case == "off":
        _mode(conn, "off")
        left = _left_part_done(conn, disk)
        disk.files[str(left)] = left.stat().st_size

    _pass(conn, sessions=lambda: [_playing("playing")])
    _pass(conn, sessions=lambda: [_playing("playing")], now=AFTER)

    assert _everything(conn, disk) == expected


class _Shared:
    """Films on two disks, Media and Archive, where 20 GB is kept free on each."""

    def __init__(self, conn, media: FakeDisk, archive, monkeypatch) -> None:
        self.conn, self.media, self.archive = conn, media, archive
        archive.mkdir()
        self.archive_free = 500 * GB
        self.away = False
        self.ids = {}
        for name, root in (("Media", media.root), ("Archive", archive)):
            self.ids[name] = conn.execute(
                "INSERT INTO engine_disks (name, path, shared, added_at) VALUES (?, ?, 1, 'x')",
                (name, str(root)),
            ).lastrowid
            root_id = store.add_root_folder(conn, "movie", str(root), "2026-01-01T00:00:00+00:00")
            conn.execute(
                "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = '1' WHERE id = ?",
                (self.ids[name], root_id),
            )
        self.wanted = self.engine_movie(99, "Wanted")

        def disks(conn):
            there = LibraryDisk(str(archive), ("1",), (str(archive),), 1000 * GB, 0, not self.away)
            return [
                replace(media.library(), disk_id=self.ids["Media"]),
                replace(there, free_bytes=self.archive_free, disk_id=self.ids["Archive"]),
            ]

        def free(folder):
            return self.archive_free if folder.startswith(str(archive)) else media.free(folder)

        monkeypatch.setattr(run, "library_disks", disks)
        monkeypatch.setattr(run, "_free_now", free)
        monkeypatch.setattr(unwritten, "free_on", free)
        monkeypatch.setattr(unwritten, "_usage", lambda path: (10**15, free(path)))
        monkeypatch.setattr(
            unwritten,
            "same_source",
            lambda one, two: one.startswith(str(archive)) == two.startswith(str(archive)),
        )
        monkeypatch.setattr(presence, "away", lambda conn: [str(archive)] if self.away else [])
        space._free_reads.reset()

    def engine_movie(self, tmdb_id: int, title: str) -> int:
        movie = store.add_movie(self.conn, tmdb_id=tmdb_id, title=title, now="2026-01-01T00:00:00")
        self.conn.execute("UPDATE engine_movies SET plex_library_id = '1' WHERE id = ?", (movie,))
        self.conn.commit()
        return movie

    def lands(self, monkeypatch, *, gb: int = 10, ref: str = "dl0", wish: bool = False) -> None:
        landing = Landing("Wanted", gb * GB, ref, "movie:99", wish=wish)
        _incoming(monkeypatch, str(self.media.root), landing)

    def grab(self, *, asked: bool) -> None:
        self.conn.execute(
            "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, asked,"
            " state_since, created_at, updated_at) VALUES ('dl0', 'movie', ?, 'Wanted', 'rss', ?,"
            " 'x', 'x', 'x')",
            (self.wanted, asked),
        )
        self.conn.commit()


@pytest.fixture
def shared(conn, disk, tmp_path, monkeypatch) -> _Shared:
    return _Shared(conn, disk, tmp_path / "archive", monkeypatch)


@pytest.mark.parametrize("archive_gb", [500, 0], ids=["room_elsewhere", "no_room_anywhere"])
def test_a_shared_disk_loses_no_title_only_to_keep_space_free(conn, disk, shared, archive_gb):
    disk.base = 5 * GB
    shared.archive_free = archive_gb * GB
    film = _movie(conn, disk, "film", days_untouched=300)

    _pass(conn)
    reads: list[int] = []
    _pass(conn, sessions=lambda: reads.append(1) or [], now=NOW + timedelta(minutes=1))

    assert os.path.exists(film)
    assert _notice(conn, str(disk.root)) is None
    # Nor is being short of it a reason to read every title again each minute.
    assert reads == []


def test_the_preview_of_more_to_keep_free_takes_nothing_from_a_shared_disk(
    conn, disk, shared, monkeypatch
):
    monkeypatch.setattr(preview, "library_disks", run.library_disks)
    disk.base = 20 * GB
    _movie(conn, disk, "film", days_untouched=300)

    found = preview.would_go(
        conn, {"keep_free_gb": 30}, secret_key="secret", now=NOW, read_sessions=lambda: []
    )

    assert (found.known, found.count) == (True, 0)


@pytest.mark.parametrize(
    ("archive_gb", "stays"),
    [(31, True), (29, False)],
    ids=["room_elsewhere", "no_room_elsewhere"],
)
def test_titles_go_for_a_release_not_fetched_only_when_no_disk_has_room_for_it(
    conn, disk, shared, monkeypatch, archive_gb, stays
):
    disk.base = 20 * GB
    shared.archive_free = archive_gb * GB
    shared.lands(monkeypatch, wish=True)
    film = _movie(conn, disk, "film", days_untouched=300)

    _pass(conn)

    assert os.path.exists(film) is stays


@pytest.mark.parametrize("kept", [False, True], ids=["title_goes", "told"])
def test_a_started_download_has_room_made_on_its_own_disk_though_another_has_room(
    conn, disk, shared, monkeypatch, kept
):
    disk.base = 20 * GB
    shared.grab(asked=False)
    shared.lands(monkeypatch)
    film = _movie(conn, disk, "film", days_untouched=300)
    if kept:
        conn.execute(
            "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, execute_at)"
            " VALUES ('film', 'snoozed', 'x', ?)",
            ((NOW + timedelta(days=3)).isoformat(),),
        )
        conn.commit()

    _pass(conn)

    assert os.path.exists(film) is kept
    if kept:
        assert _notice(conn, str(disk.root))["kind"] == "waiting"


def test_room_freed_on_another_disk_after_the_plan_stops_the_eviction(
    conn, disk, shared, monkeypatch
):
    disk.base = 20 * GB
    shared.archive_free = 0
    shared.lands(monkeypatch, wish=True)
    film = _movie(conn, disk, "film", days_untouched=300)
    reads = []

    def another_disk_is_freed_as_the_titles_are_looked_at():
        reads.append(1)
        if len(reads) > 1:
            shared.archive_free = 500 * GB
            space._free_reads.reset()
        return []

    _pass(conn, sessions=another_disk_is_freed_as_the_titles_are_looked_at)

    assert os.path.exists(film)


@pytest.mark.parametrize(("asked", "stays"), [(False, True), (True, False)])
def test_only_what_somebody_asked_for_evicts_while_a_disk_is_away(
    conn, disk, shared, monkeypatch, asked, stays
):
    disk.base = 20 * GB
    shared.away = True
    shared.grab(asked=asked)
    shared.lands(monkeypatch)
    film = _movie(conn, disk, "film", days_untouched=300)

    _pass(conn)

    assert os.path.exists(film) is stays


def _moving(conn, title_id: int) -> None:
    conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, files,"
        " bytes_total, bytes_done, asked_at, updated_at, tries)"
        " VALUES ('movie', ?, 1, 2, 'room', 'copying', '[]', 0, 0, 'x', 'x', 0)",
        (title_id,),
    )
    conn.commit()


@pytest.mark.parametrize("why", ["moving", "two_copies"])
def test_a_title_worked_on_or_with_two_copies_does_not_go(conn, disk, monkeypatch, why):
    disk.base = 15 * GB
    oldest = _movie(conn, disk, "oldest", days_untouched=300)
    newer = _movie(conn, disk, "newer", days_untouched=100)
    tmdb_id = conn.execute("SELECT tmdb_id FROM media_items WHERE id = 'oldest'").fetchone()[0]
    title = store.add_movie(conn, tmdb_id=tmdb_id, title="Oldest", now="2026-01-01T00:00:00")
    if why == "moving":
        _moving(conn, title)
    else:
        monkeypatch.setattr(claims, "two_copies", lambda conn, kind, title_id, s: title_id == title)

    _pass(conn)

    assert os.path.exists(oldest) and not os.path.exists(newer)


def _named(conn, disk, shared, ids, **kwargs):
    _clock[0] = NOW
    return run.evict_named(
        conn,
        ids,
        disk_id=shared.ids["Media"],
        secret_key="secret",
        now=NOW,
        read_libraries=lambda: {"1": "movie"},
        **{"read_sessions": lambda: [], **kwargs},
    )


@pytest.mark.parametrize("switch", ["on", "off"])
def test_an_emptying_evicts_what_was_named_whatever_the_switch_and_the_limit_say(
    conn, disk, shared, switch
):
    _mode(conn, switch)
    insert_settings(conn, daily_limit_gb="10")
    first = _movie(conn, disk, "first", days_untouched=300)
    second = _movie(conn, disk, "second", days_untouched=200)
    unnamed = _movie(conn, disk, "unnamed", days_untouched=100)

    assert _named(conn, disk, shared, ["first", "second"]) == ["first", "second"]

    assert not os.path.exists(first) and not os.path.exists(second)
    assert os.path.exists(unnamed)
    assert conn.execute("SELECT COUNT(*) FROM eviction_days").fetchone()[0] == 0


@pytest.mark.parametrize("why", ["kept", "playing", "no_copy", "moving"])
def test_an_emptying_leaves_what_may_not_be_evicted(conn, disk, shared, monkeypatch, why):
    film = _movie(conn, disk, "film", days_untouched=300)
    sessions = []
    if why == "kept":
        conn.execute(
            "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, token_used)"
            " VALUES ('film', 'protected_forever', 'x', 1)"
        )
    elif why == "playing":
        sessions = [_playing("film")]
    elif why == "no_copy":
        conn.execute("UPDATE settings SET value = 'true' WHERE key = 'evict_only_recoverable'")
        monkeypatch.setattr(run, "check_now", lambda conn, key: CopyResult(False, "none_found"))
    else:
        tmdb_id = conn.execute("SELECT tmdb_id FROM media_items WHERE id = 'film'").fetchone()[0]
        _moving(conn, shared.engine_movie(tmdb_id, "Film"))
    conn.commit()

    assert _named(conn, disk, shared, ["film"], read_sessions=lambda: sessions) == []

    assert os.path.exists(film)


def test_an_emptying_evicts_nothing_while_a_pass_runs(conn, disk, shared):
    film = _movie(conn, disk, "film", days_untouched=300)

    with run.PASS_LOCK:
        assert _named(conn, disk, shared, ["film"]) == []

    assert os.path.exists(film)


def _season_on_both(conn, disk, shared, monkeypatch) -> None:
    """A season of 6 GB on Media and 20 GB on Archive."""
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", f"{disk.root}:{shared.archive}")
    (shared.archive / "keep.txt").write_text("x")
    files = []
    for root, number, gb in ((disk.root, 1, 6), (shared.archive, 2, 20)):
        season = root / "show" / "Season 1"
        season.mkdir(parents=True)
        path = season / f"show.s01e0{number}.mkv"
        with open(path, "wb") as f:
            f.truncate(gb * GB)
        files.append({"path": str(path), "size": gb * GB})
    disk.files[files[0]["path"]] = 6 * GB
    insert_media_item(
        conn,
        id="season",
        plex_rating_key="season",
        title="Show",
        media_type="tv_season",
        show_rating_key="show",
        season_number=1,
        added_at=(NOW - timedelta(days=300)).isoformat(),
        file_path=str(disk.root / "show" / "Season 1"),
        file_size_bytes=26 * GB,
    )
    disk.engine.know_show(500, "Show", tvdb_id=501, year=2020, seasons={1: [None, None]})
    disk.engine.add_title(TitleKey("tv", 500))
    conn.execute(
        "UPDATE media_items SET tmdb_id = 500, tracked_files = ? WHERE id = 'season'",
        (json.dumps(files),),
    )
    conn.commit()


def test_a_season_on_two_disks_counts_on_each_for_what_it_had_there(
    conn, disk, shared, monkeypatch
):
    disk.base = 20 * GB
    shared.archive_free = 0
    shared.lands(monkeypatch, gb=6)
    _season_on_both(conn, disk, shared, monkeypatch)

    _pass(conn, libraries=lambda: {"1": "show"})
    _pass(conn, libraries=lambda: {"1": "show"}, now=AFTER)

    days = dict(conn.execute("SELECT disk_key, evicted_bytes FROM eviction_days"))
    assert days == {str(disk.root): 6 * GB, str(shared.archive): 20 * GB}
    assert _notice(conn, str(disk.root)) is None
