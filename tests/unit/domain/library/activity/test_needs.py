"""What Activity says needs an admin, what goes on right now, and the verdict over both."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from mediaman.domain.downloads import titles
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
from mediaman.domain.library.activity import needs

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = date(2026, 1, 1)
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)
ALL_OK = {"plex": "ok", "nzbget": "ok", "docker": "ok"}


@pytest.fixture(autouse=True)
def _fresh_read(monkeypatch):
    monkeypatch.setattr(needs, "_held", None)
    monkeypatch.setattr(needs, "_error", "")
    monkeypatch.setattr(current, "_published", [None])


@pytest.fixture
def clock(monkeypatch):
    now = [1_000.0]
    monkeypatch.setattr(needs.time, "monotonic", lambda: now[0])
    return now


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    engine.know_movie(502, "Heron Lake", year=2024)
    engine.know_movie(503, "Kestrel Point", year=2024)
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [PAST, PAST]})
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    return engine


def say(conn, *, sources=ALL_OK, rate=None, watching=0):
    titles.forget_built()
    needs.forget()
    return needs.say(conn, "k" * 64, sources=sources, rate=rate, watching=watching)


def grab(fake, key, name="Paper Lanterns"):
    fake.add_title(key)
    episodes = (EpisodeRef(1, 1),) if key.kind == "tv" else ()
    release = Release(key, name, 1, "Indexer A", name, "WEBDL-1080p", 1_000, 2, episodes=episodes)
    fake.offer(release)
    return fake.grab(release)


def problem(code, level="warn", about="indexer", **more):
    return Problem(code, level, "find", about, f"{code} {more.get('name', '')}", **more)


def healthy(monkeypatch, fake, *found, lines=()):
    said = Health((*(p.text for p in found), *lines), found)
    monkeypatch.setattr(fake, "health", lambda: said)


def ids(entries):
    return [e["id"] for e in entries]


def test_the_same_cause_is_one_entry_with_a_count_and_the_names(conn, fake, monkeypatch):
    healthy(
        monkeypatch,
        fake,
        *(problem("indexer_down", "wait", id=n, name=f"Indexer {n}") for n in range(7)),
    )

    said = say(conn)

    [entry] = said["needs"]
    assert (entry["count"], entry["title"]) == (7, "7 indexers aren’t answering")
    assert entry["why"] == "Indexer 0, Indexer 1 and 5 more"
    assert (entry["button"]["label"], entry["to"]) == ("Check them", "settings/downloading")
    assert len(entry["problems"]) == 7
    assert said["verdict"]["title"] == "One thing needs you"


def test_one_problem_is_left_for_the_settings_words_to_say(conn, fake, monkeypatch):
    conn.execute(
        "INSERT INTO engine_indexers (id, name, base_url, api_key, added_at)"
        " VALUES (3, 'Indexer A', 'https://indexer.example', 'sealed', '2026-03-01')"
    )
    conn.commit()
    since = NOW - timedelta(hours=1)
    healthy(monkeypatch, fake, problem("indexer_key", id=3, name="Indexer A", since=since))

    said = say(conn)

    [entry] = said["needs"]
    assert entry["title"] is None and entry["button"] == {"label": "Enter it", "act": "go"}
    assert entry["problems"][0]["code"] == "indexer_key"
    assert entry["problems"][0]["since"] == since.isoformat()
    [indexer] = said["settings"]["indexers"]
    assert (indexer["name"], indexer["has_key"], "api_key" in indexer) == ("Indexer A", True, False)


@pytest.mark.parametrize(
    ("code", "what", "button"),
    [
        ("nzbget_down", None, {"label": "Try again", "act": "retry"}),
        ("nzbget_paused", None, {"label": "Resume", "act": "resume"}),
        # A resume does not end a pause of what follows a download.
        ("nzbget_paused", "post", {"label": "Check it", "act": "go"}),
        ("not_started", None, None),
    ],
)
def test_a_button_acts_on_the_spot_only_where_that_works(
    code, what, button, conn, fake, monkeypatch
):
    healthy(monkeypatch, fake, problem(code, "stop", "nzbget", what=what))

    assert say(conn)["needs"][0]["button"] == button


def test_what_passes_by_itself_is_under_right_now_without_a_button(conn, fake, monkeypatch):
    healthy(
        monkeypatch,
        fake,
        problem("indexer_used_up", "stop", id=1, name="Indexer A"),
        problem("folder_checking", "warn", "folder"),
        problem("nzbget_second", "wait", "nzbget"),
        lines=(DAILY_LIMIT.format(name="Indexer B", what="searches"),),
    )

    said = say(conn)

    assert said["needs"] == []
    assert [(e["kind"], e["button"]) for e in said["now"]] == [
        ("problem", None),
        ("problem", None),
        ("line", None),
    ]
    assert said["verdict"]["title"] == "All is well"
    assert needs.something_needs_you(conn) is False


def test_a_sentence_of_the_engines_is_split_and_leads_where_it_is_mended(conn, fake, monkeypatch):
    healthy(
        monkeypatch,
        fake,
        lines=(
            "One file of Dr. Sable may be another film. Say in Settings, under Quality & Files,"
            " what is to be done.",
        ),
    )

    [entry] = say(conn)["needs"]

    assert entry["title"] == "One file of Dr. Sable may be another film"
    assert entry["why"].startswith("Say in Settings")
    assert entry["to"] == "settings/files"


def test_stuck_downloads_are_one_entry_that_opens_downloads(conn, fake):
    fake.hold(grab(fake, FILM), "the file is damaged")
    fake.hold(grab(fake, TitleKey("movie", 502), "Heron Lake"), "the file is damaged")

    said = say(conn)

    [entry] = said["needs"]
    assert entry["title"] == "2 downloads are stuck"
    assert sorted(entry["names"]) == ["Heron Lake", "Paper Lanterns"]
    assert (entry["to"], entry["button"]["label"]) == ("downloads", "See them")
    # Said once: a stuck title is not also on its way.
    assert said["now"] == []


def test_one_stuck_download_is_named_with_its_reason(conn, fake):
    fake.hold(grab(fake, FILM), "the file is damaged")

    [entry] = say(conn)["needs"]

    assert entry["title"] == "Paper Lanterns is stuck"
    assert "damaged" in entry["why"]


def test_the_downloading_line_counts_and_names_what_the_downloads_list_has(conn, fake):
    fake.progress(grab(fake, TitleKey("movie", 502), "Heron Lake"), 500, bytes_per_second=5)
    grab(fake, FILM)  # queued
    fake.add_title(TitleKey("movie", 503))  # looked for

    said = say(conn, rate=34_000_000.0)

    downloading, looking = said["now"]
    assert downloading["title"] == "Downloading 2 titles"
    # What moves is named first.
    assert downloading["names"] == ["Heron Lake", "Paper Lanterns"]
    assert (downloading["rate"], downloading["live"]) == (34_000_000.0, True)
    assert looking["title"] == "Looking for Kestrel Point"


def test_nothing_is_said_to_move_or_wait_while_nzbget_does_not_answer(conn, fake):
    grab(fake, FILM)

    said = say(conn, sources={**ALL_OK, "nzbget": "down"})

    assert said["now"] == []
    assert said["verdict"] == {
        "title": "Can’t see everything",
        "line": "NZBGet isn’t answering.",
        "ok": False,
    }


@pytest.mark.parametrize(
    ("sources", "watching", "title"),
    [
        (ALL_OK, 0, "All quiet"),
        (ALL_OK, 1, "All is well"),
        ({**ALL_OK, "plex": "down"}, 0, "Can’t see everything"),
    ],
)
def test_the_verdict_claims_no_more_than_was_seen(sources, watching, title, conn, fake):
    said = say(conn, sources=sources, watching=watching)

    assert said["verdict"]["title"] == title
    assert ids(said["now"]) == (["plex_away"] if sources["plex"] == "down" else [])


@pytest.mark.parametrize(("mode", "entry"), [("off", "off"), ("on", "starting")])
def test_without_a_running_engine_one_entry_says_why(mode, entry, conn, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)

    said = say(conn)

    assert said["needs"] == []
    assert ids(said["now"]) == [entry]
    assert needs.something_needs_you(conn) is False


def test_an_engine_that_cannot_be_read_is_not_said_to_be_well(conn, fake, monkeypatch, caplog):
    wrong = ["disk gone"]

    def broken():
        raise EngineError(wrong[0])

    def logged():
        return [r for r in caplog.records if r.name == needs.logger.name]

    monkeypatch.setattr(fake, "health", broken)
    with caplog.at_level(logging.WARNING, logger=needs.logger.name):
        for _ in range(3):
            assert say(conn)["verdict"]["title"] == "Can’t see everything"
        assert needs.something_needs_you(conn) is None
        assert len(logged()) == 1
        wrong[0] = "disk full"
        say(conn)
    assert len(logged()) == 2


def _count_health(fake, monkeypatch):
    reads = []
    health = fake.health
    monkeypatch.setattr(fake, "health", lambda: reads.append(1) or health())
    return reads


def test_after_a_press_on_nzbget_health_is_read_anew(conn, fake, clock, monkeypatch):
    reads = _count_health(fake, monkeypatch)
    needs.something_needs_you(conn)

    activity.nzbget_changed()
    needs.something_needs_you(conn)

    assert len(reads) == 2


def test_the_dot_reads_health_far_less_often_than_the_open_tab(conn, fake, clock, monkeypatch):
    reads = _count_health(fake, monkeypatch)
    for _ in range(20):
        needs.something_needs_you(conn)
        clock[0] += 2
    assert len(reads) == 1
    clock[0] += 60
    needs.something_needs_you(conn)
    assert len(reads) == 2


@pytest.mark.parametrize(
    ("code", "dot"), [("indexer_key", True), ("nzbget_down", False), ("nzbget_paused", False)]
)
def test_the_dot_is_for_what_the_header_does_not_already_tell(code, dot, conn, fake, monkeypatch):
    healthy(monkeypatch, fake, problem(code, "stop"))

    assert needs.something_needs_you(conn) is dot


def test_a_dot_that_cannot_be_worked_out_is_unknown_and_not_an_error(conn, fake, monkeypatch):
    def broken():
        raise ValueError("a torn row")

    monkeypatch.setattr(fake, "health", broken)

    assert needs.something_needs_you(conn) is None


def test_a_running_scan_is_told_as_going_on(conn, fake, monkeypatch):
    monkeypatch.setattr(needs, "is_scan_running", lambda conn: True)

    assert ids(say(conn)["now"]) == ["scan"]


# ── Eviction's disks ──


def _eviction(conn, kind, *, mode="on", need=10, title="Salt Road", key="tv:601", disk="/media"):
    conn.execute(
        "INSERT OR IGNORE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('eviction_mode', ?, 0, '2026-03-10')",
        (mode,),
    )
    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, for_title, for_key, need_bytes,"
        " updated_at) VALUES (?, ?, ?, ?, ?, '2026-03-10')",
        (disk, kind, title, key, need),
    )
    conn.commit()


_KEPT = "/?all=library&type=kept"


@pytest.mark.parametrize(
    ("kind", "need", "title", "needs_you", "to"),
    [
        ("making_room", 10, "Making room for Salt Road", False, None),
        ("waiting", 10, "Salt Road is waiting for space", True, _KEPT),
        ("limit", 10, "Salt Road is held by today’s eviction limit", False, None),
        ("limit", 10**13, "Salt Road is held by today’s eviction limit", True, "/storage"),
        ("stopped", None, "Eviction has stopped on /media", True, "/storage"),
        ("untrusted", None, "Eviction has stopped on /media", True, "/storage"),
    ],
)
def test_what_eviction_is_at_leads_to_where_an_admin_does_it(
    kind, need, title, needs_you, to, conn, fake
):
    _eviction(conn, kind, need=need)

    said = say(conn)

    [entry] = said["needs" if needs_you else "now"]
    assert (entry["title"], entry["to"]) == (title, to)
    assert bool(entry["button"]) is needs_you
    # What is done by hand is said with where.
    assert kind != "waiting" or "Kept" in entry["why"]


def test_several_disks_stopped_are_one_entry(conn, fake):
    _eviction(conn, "stopped", need=None)
    _eviction(conn, "stopped", need=None, disk="/other")

    [entry] = say(conn)["needs"]

    assert (entry["title"], entry["count"]) == ("Eviction has stopped on 2 disks", 2)
    assert entry["names"] == ["/media", "/other"]


@pytest.mark.parametrize("disk", ["/media", "client"])
def test_making_room_that_waits_for_the_client_says_so_and_not_that_titles_go(conn, fake, disk):
    _eviction(conn, "making_room", disk=disk)
    conn.execute("UPDATE eviction_notices SET detail = ?", (removed.CLIENT_SILENT,))
    conn.commit()

    [entry] = say(conn)["now"]

    assert entry["title"] == "Making room waits for NZBGet to answer"
    assert "Evicting" not in entry["why"] and "live" not in entry


def test_a_notice_left_from_before_eviction_was_switched_off_is_not_listed(conn, fake):
    _eviction(conn, "stopped", mode="off")

    said = say(conn)

    assert said["needs"] == said["now"] == []


def test_a_download_the_disk_already_asks_about_is_not_also_stuck(conn, fake, monkeypatch):
    fake.hold(grab(fake, FILM), "no_room: 9 bytes needed, 1 free")
    _eviction(conn, "waiting", title="Paper Lanterns", key="movie:501")
    # A running engine also names each held download among its problems.
    held = ("Paper.Lanterns is held: The library disk is full",)
    monkeypatch.setattr(failures, "held_problems", lambda conn: held)
    monkeypatch.setattr(fake, "health", lambda: Health(held))

    assert [e["title"] for e in say(conn)["needs"]] == ["Paper Lanterns is waiting for space"]


def _known(folder="/media", *, label="Films", trusted=True):
    return LibraryDisk(folder, ("1",), (folder,), 100, 1, trusted, label=label)


def test_a_stopped_disk_that_can_no_longer_be_read_sends_nobody_to_check_it_again(conn, fake):
    remember_disks(conn, [_known(trusted=False)])
    _eviction(conn, "stopped", need=None)

    [entry] = say(conn)["needs"]

    assert entry["title"] == "Eviction has stopped on Films"
    assert "Check the disk again" not in entry["why"] and "trust" in entry["why"]


def test_only_a_disk_an_admin_can_put_right_needs_them(conn, fake):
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

    said = say(conn)

    assert [(e["title"], e["to"]) for e in said["needs"]] == [
        ("mediaman can’t tell if Paper Lanterns fits", "/settings#setg-libraries"),
        ("mediaman can’t tell if Heron Lake fits", "/settings#setg-libraries"),
    ]
    [alone] = said["now"]
    assert alone["title"] == "mediaman can’t tell if Salt Road and 1 more fit"
    assert alone["more"] == {"label": "See all 2", "to": "/storage"}


def test_a_poll_judges_each_disk_without_reading_one(conn, fake, monkeypatch):
    def read(conn):
        raise AssertionError("a poll read the disks")

    monkeypatch.setattr("mediaman.domain.downloads.space.library_disks", read)
    remember_disks(conn, [_known(label="TV")])
    _eviction(conn, "stopped", need=None)

    assert [e["title"] for e in say(conn)["needs"]] == ["Eviction has stopped on TV"]


def test_problems_that_stop_downloading_come_before_what_is_stuck(conn, fake, monkeypatch):
    fake.hold(grab(fake, FILM), "the file is damaged")
    stops = problem("nzbget_down", "stop", "nzbget")
    warns = replace(problem("may_not_delete", "warn", "folder"), path="/media")
    healthy(monkeypatch, fake, stops, warns)

    assert ids(say(conn)["needs"]) == ["nzbget_down", "stuck", "may_not_delete"]
