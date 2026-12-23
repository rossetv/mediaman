"""What Activity says needs an admin, what goes on right now, and the verdict over both."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from mediaman.domain.downloads import titles
from mediaman.domain.engine import current, failures, news_server
from mediaman.domain.engine.api import (
    CLIENT_NOT_ANSWERING,
    CLIENT_PAUSED,
    DAILY_LIMIT,
    Asks,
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
from mediaman.domain.library.activity import needs

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
PAST = date(2026, 1, 1)
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)
ALL_OK = {"plex": "ok", "nzbget": "ok", "docker": "ok"}


@pytest.fixture(autouse=True)
def _gate(monkeypatch):
    monkeypatch.setattr(current, "_published", [None])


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
    return needs.say(conn, "k" * 64, sources=sources, rate=rate, watching=watching)


def dot(conn):
    return needs.something_needs_you(conn, "k" * 64)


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
    assert dot(conn) is False


def test_a_sentence_of_the_engines_is_split_and_leads_where_it_is_mended(conn, fake, monkeypatch):
    healthy(
        monkeypatch,
        fake,
        lines=(
            "The file of Dr. Sable (1998) may be another film. "
            "Say what to do in Settings, under Quality & Files.",
            "The library could not be read.",
        ),
    )

    [entry, no_page] = say(conn)["needs"]

    assert entry["title"] == "The file of Dr. Sable (1998) may be another film"
    assert entry["why"].startswith("Say what to do")
    assert entry["to"] == "settings/files"
    assert entry["whole"] is True
    assert (no_page["to"], no_page["button"]) == (None, None)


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


@pytest.mark.parametrize(
    ("found", "nzbget"),
    [
        (None, "down"),  # the reading misses NZBGet before health does
        (("nzbget_down", "stop", CLIENT_NOT_ANSWERING), "down"),
        (("nzbget_paused", "stop", CLIENT_PAUSED), "ok"),
        (("nzbget_news_server", "stop", news_server.PROBLEM), "ok"),
    ],
)
def test_what_cannot_move_is_on_hold_and_never_downloading(found, nzbget, conn, fake, monkeypatch):
    # The engine goes on saying "downloading" of what it handed over.
    fake.progress(grab(fake, FILM), 500, bytes_per_second=5)
    if found:
        code, level, text = found
        healthy(monkeypatch, fake, Problem(code, level, "get", "nzbget", text))

    [entry] = say(conn, sources={**ALL_OK, "nzbget": nzbget}, rate=5.0)["now"]

    assert (entry["kind"], entry["title"]) == ("on_hold", "Paper Lanterns is on hold")
    assert "live" not in entry and "rate" not in entry


def test_a_miss_of_nzbgets_with_nothing_on_its_way_is_still_said(conn, fake):
    said = say(conn, sources={**ALL_OK, "nzbget": "down"})

    assert said["verdict"] == {
        "title": "Can’t see everything",
        "line": "NZBGet isn’t answering.",
        "ok": False,
    }


def test_a_title_a_disk_entry_says_is_waiting_is_not_also_in_the_downloading_line(conn, fake):
    fake.progress(grab(fake, TitleKey("movie", 502), "Heron Lake"), 500, bytes_per_second=5)
    grab(fake, FILM)
    _eviction(conn, "limit", title="Paper Lanterns", key="movie:501")

    downloading, disk = say(conn)["now"]

    assert downloading["names"] == ["Heron Lake"]
    assert disk["title"] == "Paper Lanterns is held by today’s eviction limit"


def test_two_empty_library_folders_are_not_said_to_be_out_of_reach(conn, fake, monkeypatch):
    empty = [
        problem("library_away", "stop", "folder", path=path, asks=Asks(folder, "settings/files"))
        for path, folder in (("/media/tv", "TV"), ("/media/films", "films"))
    ]
    healthy(monkeypatch, fake, *empty)

    [entry] = say(conn)["needs"]

    assert entry["title"] == "2 library folders are empty"
    assert entry["why"] == "Say whether their disks are connected."
    assert entry["to"] == "settings/files"


def test_an_empty_folder_and_one_that_is_gone_are_two_causes(conn, fake, monkeypatch):
    healthy(
        monkeypatch,
        fake,
        problem("library_away", "stop", "folder", path="/media/tv"),
        problem("library_away", "stop", "folder", path="/m", asks=Asks("films", "settings/files")),
    )

    assert [e["count"] for e in say(conn)["needs"]] == [1, 1]


def test_rows_not_moved_over_offer_the_reason_and_not_a_move(conn, fake, monkeypatch):
    healthy(monkeypatch, fake, problem("not_moved_over", "wait", "engine"))

    [entry] = say(conn)["needs"]

    assert entry["button"] == {"label": "See why", "act": "go"}
    assert entry["whole"] is True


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
    assert dot(conn) is False


def test_an_engine_that_cannot_be_read_is_not_said_to_be_well(conn, fake, monkeypatch):
    def broken():
        raise EngineError("disk gone")

    monkeypatch.setattr(fake, "health", broken)
    assert say(conn)["verdict"]["title"] == "Can’t see everything"
    assert dot(conn) is None


def test_one_look_at_activity_and_the_dot_cost_one_health_check(conn, fake, monkeypatch):
    # Held as it is when the app runs; other tests have it built anew at each ask.
    monkeypatch.setattr(titles, "HOLD_S", 60.0)
    reads = []
    health = fake.health
    monkeypatch.setattr(fake, "health", lambda: reads.append(1) or health())

    say(conn)
    dot(conn)

    assert len(reads) == 1


def test_a_mend_clears_the_dot_with_the_next_build(conn, fake, monkeypatch):
    monkeypatch.setattr(titles, "HOLD_S", 60.0)
    healthy(monkeypatch, fake, problem("indexer_key"))
    assert dot(conn) is True
    healthy(monkeypatch, fake)

    titles.forget_built()  # as the few seconds a build is held pass

    assert dot(conn) is False


@pytest.mark.parametrize(
    ("code", "shown"), [("indexer_key", True), ("nzbget_down", False), ("nzbget_paused", False)]
)
def test_the_dot_is_for_what_the_header_does_not_already_tell(code, shown, conn, fake, monkeypatch):
    healthy(monkeypatch, fake, problem(code, "stop"))

    assert dot(conn) is shown


def test_a_dot_that_cannot_be_worked_out_is_unknown_and_not_an_error(conn, fake, monkeypatch):
    def broken():
        raise ValueError("a torn row")

    monkeypatch.setattr(fake, "health", broken)

    assert dot(conn) is None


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
# What two lines of a phone's row hold beside its button.
_FITS = 40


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
    # What is done by hand is said with where, briefly enough to be read on a phone.
    assert kind != "waiting" or "Kept" in entry["why"]
    assert len(entry["why"]) <= _FITS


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


@pytest.mark.parametrize("key", ["movie:501", None], ids=["by key", "by name"])
@pytest.mark.parametrize("kind", ["waiting", "limit", "making_room"])
def test_a_title_a_disk_waits_for_is_not_said_to_be_downloading_as_well(conn, fake, kind, key):
    grab(fake, FILM)
    fake.progress(grab(fake, TitleKey("movie", 502), "Heron Lake"), 400)
    _eviction(conn, kind, title="Paper Lanterns", key=key, need=1000)

    said = say(conn)

    [disk] = [e for e in said["needs"] + said["now"] if e["kind"] == "disk"]
    assert "Paper Lanterns" in disk["title"]
    [way] = [e for e in said["now"] if e["id"] == "downloading"]
    assert way["names"] == ["Heron Lake"]


def test_titles_whose_room_cannot_be_told_stand_in_that_line_alone(conn, fake):
    for key, name in ((FILM, "Paper Lanterns"), (TitleKey("movie", 502), "Heron Lake")):
        fake.progress(grab(fake, key, name), 400)
    held = [
        {"title": name, "reason": "its disk is not known", "admin_fixes": True, "key": key}
        for name, key in (("Paper Lanterns", "movie:501"), ("Heron Lake", "movie:502"))
    ]
    _eviction(conn, "cannot_tell", title="Paper Lanterns", key=None)
    conn.execute("UPDATE eviction_notices SET held = ?", (json.dumps(held),))
    conn.commit()

    said = say(conn)

    # They go ahead all the same, and the speed is of them.
    disk, way = said["needs"] + said["now"]
    assert disk["kind"] == "disk"
    assert (way["title"], way["names"]) == ("2 titles are downloading", [])


def _part(fake, number):
    release = Release(
        SHOW, f"E{number}", 1, "Indexer A", f"E{number}", "WEBDL-1080p", 1_000, 2,
        episodes=(EpisodeRef(1, number),),
    )  # fmt: skip
    fake.offer(release)
    return fake.grab(release)


def test_a_show_that_waits_for_a_word_and_downloads_as_well_says_both(conn, fake):
    fake.add_title(SHOW)
    fake.fail_in_doubt(_part(fake, 1), "a.mkv", "its name says another country")
    fake.progress(_part(fake, 2), 500, bytes_per_second=5)

    said = say(conn, rate=5.0)

    [asks] = said["needs"]
    assert asks["title"] == "A copy of Salt Road may be another title’s"
    [way] = said["now"]
    # Named in one line only: the other tells that it moves, and how fast.
    assert (way["title"], way["names"], way["rate"]) == ("1 title is downloading", [], 5.0)


def test_a_title_stuck_for_something_else_is_not_asked_about_by_the_disk_as_well(conn, fake):
    fake.hold(grab(fake, FILM), "the file is damaged")
    _eviction(conn, "waiting", title="Paper Lanterns", key="movie:501")

    assert ids(say(conn)["needs"]) == ["stuck"]


@pytest.mark.parametrize("moves", [True, False])
def test_it_is_not_quiet_while_a_better_copy_comes(conn, fake, moves):
    fake.finish(grab(fake, FILM))
    better = Release(FILM, "B", 1, "Indexer A", "B", "WEBDL-2160p", 1_000, 2)
    ref = fake._start(better, replace_existing=True)
    if moves:
        fake.progress(ref, 500, bytes_per_second=5)

    said = say(conn)

    assert said["verdict"]["title"] == "All is well"
    assert ids(said["now"]) == (["downloading"] if moves else [])


def test_why_not_everything_came_over_leads_to_where_the_rest_is_brought_in(
    conn, fake, monkeypatch
):
    healthy(monkeypatch, fake, problem("not_moved_over", "wait", "engine"))

    [entry] = say(conn)["needs"]

    assert (entry["button"]["label"], entry["to"]) == ("See why", "settings/overview")
