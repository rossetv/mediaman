"""What mediaman is busy with, as the download engine and its own tables tell it."""

from __future__ import annotations

import logging
import time
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from mediaman.domain.downloads.space import NO_ROOM_WORDS
from mediaman.domain.engine import current, failures
from mediaman.domain.engine.api import (
    DAILY_LIMIT,
    DiskUse,
    EngineError,
    EpisodeRef,
    Health,
    Landing,
    Release,
    TitleKey,
)
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.problems import Problem
from mediaman.domain.eviction import removed
from mediaman.domain.eviction import run as eviction_run
from mediaman.domain.eviction.disks import LibraryDisk, remember_disks
from mediaman.domain.eviction.incoming import foresee_engine
from mediaman.domain.library import activity
from mediaman.domain.library.activity import _work

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = date(2026, 1, 1)
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)


@pytest.fixture(autouse=True)
def _gate(monkeypatch):
    monkeypatch.setattr(current, "_published", [None])


@pytest.fixture(autouse=True)
def _fresh_read(monkeypatch):
    monkeypatch.setattr(activity, "_engine_read", None)
    monkeypatch.setattr(activity, "_engine_error", "")


@pytest.fixture
def clock(monkeypatch):
    now = [1_000.0]
    monkeypatch.setattr(activity, "time", SimpleNamespace(monotonic=lambda: now[0], time=time.time))
    return now


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST, PAST]})
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    return engine


@pytest.mark.parametrize(
    ("mode", "said"),
    [("off", current.DOWNLOADS_OFF), ("shadow", current.DOWNLOADS_OFF), ("on", current.STARTING)],
)
def test_without_a_running_engine_the_one_care_line_says_why(mode, said, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)

    work = _work(conn)

    assert work["care"] == [{"line": said, "needs_you": False}]
    assert work["searching"] == {}


def test_searches_are_counted_by_what_is_searched_for(conn, fake):
    fake.add_title(FILM)
    fake.add_title(SHOW)
    work = _work(conn)
    assert work["searching"] == {"movies": 1, "shows": 1}
    assert work["care"] == []


def test_what_the_engine_cannot_do_and_a_stuck_download_are_for_an_admin(conn, fake):
    fake.add_title(SHOW)
    release = Release(
        SHOW, "g", 1, "Indexer A", "Salt.Road.S01", "WEBDL-1080p", 1_000, 2,
        episodes=(EpisodeRef(1, 1), EpisodeRef(1, 2)),
    )  # fmt: skip
    fake.offer(release)
    fake.hold(fake.grab(release), "no space")
    fake.set_trouble("timed out")

    work = _work(conn)

    lines = [c["line"] for c in work["care"]]
    assert any("timed out" in line for line in lines)
    assert any("Salt Road needs attention" in line and "no space" in line for line in lines)
    assert all(c["needs_you"] for c in work["care"])


def test_a_download_waiting_for_room_that_is_on_its_way_needs_nobody(conn, fake, monkeypatch):
    for key, name in ((SHOW, "Salt.Road.S01E01"), (FILM, "Paper.Lanterns")):
        fake.add_title(key)
        episodes = (EpisodeRef(1, 1),) if key == SHOW else ()
        release = Release(
            key, name, 1, "Indexer A", name, "WEBDL-1080p", 1_000, 2, episodes=episodes
        )
        fake.offer(release)
        fake.hold(fake.grab(release), "no_room: 9 bytes needed, 1 free")
    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, for_title, for_key, updated_at)"
        " VALUES ('/media', 'making_room', 'Salt Road', 'tv:601', '2026-03-10')"
    )
    conn.commit()
    # A running engine also names each held download among its problems.
    held = ("Salt.Road.S01E01 is held: The library disk is full",)
    monkeypatch.setattr(failures, "held_problems", lambda conn: held)
    monkeypatch.setattr(fake, "health", lambda: Health(held))

    lines = [c["line"] for c in _work(conn)["care"]]

    assert lines == [f"Paper Lanterns needs attention: {NO_ROOM_WORDS}"]


def _count_reads(fake, monkeypatch):
    reads = []
    health, queue = fake.health, fake.queue
    monkeypatch.setattr(fake, "health", lambda: reads.append("health") or health())
    monkeypatch.setattr(fake, "queue", lambda: reads.append("queue") or queue())
    return reads


def test_polls_within_a_few_seconds_share_one_read_of_the_engine(conn, fake, clock, monkeypatch):
    fake.add_title(FILM)
    reads = _count_reads(fake, monkeypatch)

    first = _work(conn)
    clock[0] += 2
    second = _work(conn)

    assert reads == ["health", "queue"]
    assert second["searching"] == first["searching"] == {"movies": 1}


def test_the_engine_is_read_again_once_the_shared_read_is_old(conn, fake, clock, monkeypatch):
    reads = _count_reads(fake, monkeypatch)
    _work(conn)
    clock[0] += 30
    fake.add_title(SHOW)
    assert _work(conn)["searching"] == {"shows": 1}
    assert reads == ["health", "queue"] * 2


def test_a_poll_cannot_change_the_care_lines_the_next_one_gets(conn, fake, clock):
    fake.set_trouble("timed out")
    _work(conn)["care"].clear()
    assert _work(conn)["care"] != []


def test_an_engine_that_keeps_failing_is_logged_once_and_again_when_the_error_changes(
    conn, fake, clock, monkeypatch, caplog
):
    said = ["disk gone"]

    def broken():
        raise EngineError(said[0])

    monkeypatch.setattr(fake, "health", broken)
    with caplog.at_level(logging.WARNING, logger=activity.logger.name):
        for _ in range(4):
            assert _work(conn)["care"] == []
            clock[0] += 20
        assert len(caplog.records) == 1
        said[0] = "disk full"
        _work(conn)
        _work(conn)
    assert len(caplog.records) == 2


def test_a_used_up_daily_limit_is_told_as_needing_nobody(conn, fake, monkeypatch):
    line = DAILY_LIMIT.format(name="Indexer A", what="searches")
    monkeypatch.setattr(fake, "health", lambda: Health((line,)))

    assert _work(conn)["care"] == [{"line": line, "needs_you": False}]


def test_a_line_that_sends_a_person_to_quality_and_files_leads_there(conn, fake, monkeypatch):
    said = "The file of Tide may be another film. Say in Settings, under Quality & Files, what is."
    monkeypatch.setattr(fake, "health", lambda: Health((said, "Indexer A refused its key.")))

    assert [line.get("to") for line in _work(conn)["care"]] == ["/?you=settings/files", None]


def test_a_problem_that_passes_by_itself_needs_nobody(conn, fake, monkeypatch):
    waiting = Problem("indexer_down", "wait", "find", "indexer", "Indexer A is away for now.")
    stuck = Problem("indexer_key", "warn", "find", "indexer", "Indexer B refused its key.")
    # Waits, and only a person ends it.
    rows = Problem("not_moved_over", "wait", "file", "engine", "Rows are not moved over.")
    checking = Problem("folder_checking", "warn", "file", "folder", "Still checking a folder.")
    said = (waiting, stuck, rows, checking)
    health = Health(tuple(p.text for p in said), said)
    monkeypatch.setattr(fake, "health", lambda: health)

    assert [line["needs_you"] for line in _work(conn)["care"]] == [False, True, True, False]


def _eviction(conn, kind, *, mode="on", need=10, title="Salt Road", key="tv:601"):
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('eviction_mode', ?, 0, '2026-03-10')",
        (mode,),
    )
    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, for_title, for_key, need_bytes,"
        " updated_at) VALUES ('/media', ?, ?, ?, ?, '2026-03-10')",
        (kind, title, key, need),
    )
    conn.commit()


_KEPT = "/?all=library&type=kept"


@pytest.mark.parametrize(
    ("kind", "need", "line", "needs_you", "to"),
    [
        ("making_room", 10, "Making room for Salt Road", False, None),
        ("waiting", 10, "Salt Road is waiting for space", True, _KEPT),
        ("limit", 10, "Salt Road is held by today’s eviction limit", False, None),
        ("limit", 10**13, "Salt Road is held by today’s eviction limit", True, "/storage"),
        ("stopped", None, "Eviction has stopped on /media", True, "/storage"),
        ("untrusted", None, "Eviction has stopped on /media", True, "/storage"),
    ],
)
def test_what_eviction_is_at_is_listed_and_a_row_that_needs_an_admin_leads_to_where_it_is_done(
    kind, need, line, needs_you, to, conn, fake
):
    _eviction(conn, kind, need=need)

    [said] = _work(conn)["care"]

    assert (said["line"], said["needs_you"], said.get("to")) == (line, needs_you, to)
    # What is done by hand is said with where.
    assert kind != "waiting" or "Kept" in said["why"]


@pytest.mark.parametrize("disk", ["/media", "client"])
def test_making_room_that_waits_for_the_client_says_so_and_not_that_titles_go(conn, fake, disk):
    _eviction(conn, "making_room")
    conn.execute(
        "UPDATE eviction_notices SET detail = ?, disk_key = ?", (removed.CLIENT_SILENT, disk)
    )
    conn.commit()

    [said] = _work(conn)["care"]

    assert said["line"] == "Making room waits for NZBGet to answer" and not said["needs_you"]
    assert "Evicting" not in said["why"]


def test_a_notice_left_from_before_eviction_was_switched_off_is_not_listed(conn, fake):
    _eviction(conn, "stopped", mode="off")

    assert _work(conn)["care"] == []


def test_a_download_the_disk_waits_for_an_admin_over_is_said_once(conn, fake):
    fake.add_title(FILM)
    release = Release(FILM, "g", 1, "Indexer A", "Paper.Lanterns", "WEBDL-1080p", 1_000, 2)
    fake.offer(release)
    fake.hold(fake.grab(release), "no_room: 9 bytes needed, 1 free")
    _eviction(conn, "waiting", title="Paper Lanterns", key="movie:501")

    lines = [c["line"] for c in _work(conn)["care"]]

    assert lines == ["Paper Lanterns is waiting for space"]


def _known(folder="/media", *, label="Films", trusted=True):
    return LibraryDisk(folder, ("1",), (folder,), 100, 1, trusted, label=label)


def test_a_stopped_disk_is_named_as_the_storage_tab_names_it(conn, fake):
    remember_disks(conn, [_known()])
    _eviction(conn, "stopped", need=None)

    assert [c["line"] for c in _work(conn)["care"]] == ["Eviction has stopped on Films"]


def test_only_a_download_whose_room_an_admin_can_put_right_needs_them(conn, fake):
    pooled = LibraryDisk("/media/tv", ("1",), ("/media/tv",), 100, 50, True, pooled=True)
    unread = LibraryDisk("/media/old", ("2",), ("/media/old",), 0, 0, False, "no answer")
    folders = {
        "Paper Lanterns": "/elsewhere",
        "Heron Lake": "/media/old",
        "Salt Road": "/media/tv",
        "Kestrel Point": "/media/tv",
    }
    landings = tuple(Landing(t, FILM, t, f"{f}/{t}", 10) for t, f in folders.items())
    uses = {t: (DiskUse(f, 10),) for t, f in folders.items()}
    report = foresee_engine({"/": landings}, [pooled, unread], uses)
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('eviction_mode', 'on', 0, '2026-03-10')"
    )
    eviction_run._note_cannot_tell(conn, report.cannot_tell)

    care = _work(conn)["care"]
    said = [(c["line"], c["needs_you"], c.get("to")) for c in care]

    # A reason reads as a sentence of its own, and fits one title or several.
    assert all(c["why"][0].isupper() and " it " not in f" {c['why']} " for c in care)
    # The titles a line only counts are opened on the Storage tab, which lists each.
    assert [c.get("more") for c in care] == [None, None, ["See all 2", "/storage"]]
    libraries = "/settings#setg-libraries"
    assert said == [
        ("mediaman can’t tell if Paper Lanterns fits", True, libraries),
        ("mediaman can’t tell if Heron Lake fits", True, libraries),
        ("mediaman can’t tell if Salt Road and 1 more fit", False, None),
    ]


def test_a_poll_names_and_judges_each_disk_without_reading_one(conn, fake, monkeypatch):
    def read(conn):
        raise AssertionError("a poll read the disks")

    monkeypatch.setattr("mediaman.domain.downloads.space.library_disks", read)
    remember_disks(conn, [_known(label="TV"), _known("/library/movies")])
    fake.add_title(FILM)
    release = Release(FILM, "g", 1, "Indexer A", "Paper.Lanterns", "WEBDL-1080p", 1_000, 2)
    fake.offer(release)
    fake.hold(fake.grab(release), "no_room: 9 bytes needed, 1 free")
    _eviction(conn, "stopped", need=None)

    lines = [c["line"] for c in _work(conn)["care"]]

    # The held film waits for room on its own disk, so only the other disk's line is said.
    assert lines == ["Eviction has stopped on TV"]


def test_a_stopped_disk_that_can_no_longer_be_read_sends_nobody_to_check_it_again(conn, fake):
    remember_disks(conn, [_known(trusted=False)])
    _eviction(conn, "stopped", need=None)

    [said] = _work(conn)["care"]

    assert "Check the disk again" not in said["why"] and "trust" in said["why"]


def test_a_daily_limit_used_up_with_nothing_held_is_listed_as_the_storage_tab_shows_it(
    conn, fake, monkeypatch
):
    monkeypatch.setattr("mediaman.domain.downloads.space.now_utc", lambda: NOW, raising=False)
    remember_disks(conn, [_known()])
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('eviction_mode', 'on', 0, '2026-03-10')"
    )
    conn.execute(
        "INSERT INTO eviction_days (disk_key, day, evicted_bytes) VALUES ('/media', ?, ?)",
        (NOW.date().isoformat(), 250 << 30),
    )
    conn.commit()

    said = [(c["line"], c["needs_you"]) for c in _work(conn)["care"]]

    assert said == [("Today’s eviction limit is reached", False)]


def test_films_not_out_yet_are_neither_named_nor_counted(conn, fake, monkeypatch):
    monkeypatch.setattr(activity, "now_utc", lambda: NOW, raising=False)
    fake.know_movie(502, "Cold Harbour", year=2026, release_date=date(2026, 4, 1))
    fake.know_movie(503, "Far Orchard", year=2027)
    for tmdb_id in (FILM.tmdb_id, 502, 503):
        fake.add_title(TitleKey("movie", tmdb_id))

    work = _work(conn)

    assert work["searching"] == {"movies": 1}
    assert [t["title"] for t in work["searching_titles"]] == ["Paper Lanterns"]
