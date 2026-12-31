"""What the health check reads, and the problems it makes of it."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from mediaman.domain.engine import (
    config_store,
    health_check,
    news_server,
    problems,
    read_cache,
    state,
)
from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadAddressError,
    DownloadClientError,
    DownloadLoginError,
    DownloadSlowError,
)
from mediaman.domain.engine.clients.nzbget import NzbgetClient, NzbgetSettings
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import presence, store
from mediaman.domain.engine.live.config import DbStatusStore
from mediaman.platform.http import SSRFRefused
from mediaman.platform.storage import disk_reads
from tests.helpers.factories import insert_media_item, insert_settings

NOW = "2026-01-01T12:00:00+00:00"
NOON = datetime(2026, 1, 1, 12, tzinfo=UTC)
KEPT = NzbgetSettings(7, (), False)


@pytest.fixture(autouse=True)
def _nothing_remembered():
    read_cache.forget_all()


@pytest.fixture
def media(tmp_path):
    root = tmp_path.resolve() / "media"
    (root / "movies").mkdir(parents=True)
    (root / "elsewhere").mkdir()
    return root


@pytest.fixture
def nzbget(monkeypatch):
    """An NZBGet that answers; a test changes how."""
    monkeypatch.setattr(NzbgetClient, "pauses", lambda self: (False, False))
    monkeypatch.setattr(NzbgetClient, "settings", lambda self: KEPT)
    return monkeypatch


def _find(conn, secret_key, delete_roots=()):
    return health_check.find(conn, secret_key, list(delete_roots), mode="on", now=NOON)


def _problem(conn, secret_key, code, delete_roots=()):
    [problem] = [p for p in _find(conn, secret_key, delete_roots).problems if p.code == code]
    return problem


def _codes(conn, secret_key):
    return [p.code for p in _find(conn, secret_key).problems]


def _nzbget(conn, secret_key, name="Box", enabled=True):
    return config_store.add_client(
        conn, secret_key, kind="nzbget", name=name, url="http://nzbget.example:6789",
        password="pw", enabled=enabled,
    )  # fmt: skip


def _known_codes(conn, secret_key):
    """The problems the read that asks nothing tells of."""
    found = health_check.find(conn, secret_key, [], mode="on", now=NOON, probe=False)
    return [p.code for p in found.problems]


@pytest.mark.parametrize(
    "kept",
    [{"answer": "silent", "added_later": 1}, {"answer": "silent"}, {"news": True}],
    ids=["a field more", "fields fewer", "no answer"],
)
def test_a_kept_answer_of_another_version_is_as_none_kept(conn, secret_key, kept):
    client = _nzbget(conn, secret_key)
    login = config_store.changed_at(conn, "client", client, "login_changed")
    health_check.keep(conn, f"client_answer:{client}", json.dumps({**kept, "login": login}))

    assert not {"nzbget_never", "nzbget_down"} & set(_known_codes(conn, secret_key))


def test_an_answer_that_cannot_be_written_costs_the_read_nothing_and_is_kept_by_the_next(
    conn, secret_key, nzbget, caplog
):
    _nzbget(conn, secret_key)
    nzbget.setattr(NzbgetClient, "settings", lambda self: NzbgetSettings(0, (), False))
    conn.execute("PRAGMA query_only = ON")
    try:
        for _ in range(2):
            assert "nzbget_no_history" in _codes(conn, secret_key)
    finally:
        conn.execute("PRAGMA query_only = OFF")

    assert len([r for r in caplog.records if "not_kept" in r.getMessage()]) == 1
    assert "nzbget_no_history" not in _known_codes(conn, secret_key)
    _codes(conn, secret_key)
    assert "nzbget_no_history" in _known_codes(conn, secret_key)


def test_a_read_does_not_wait_for_another_writer_to_keep_an_answer(
    conn, secret_key, db_path, nzbget
):
    _nzbget(conn, secret_key)
    conn.execute("PRAGMA busy_timeout = 8000")
    other = sqlite3.connect(db_path)
    other.execute("BEGIN IMMEDIATE")
    began = time.monotonic()
    try:
        _codes(conn, secret_key)
    finally:
        other.rollback()
        other.close()

    assert time.monotonic() - began < 4
    # The wait of every other write is as it was.
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 8000
    _codes(conn, secret_key)


def test_an_unfinished_setup_names_each_thing_lacking(conn, secret_key, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    assert _codes(conn, secret_key) == ["no_nzbget", "no_folders", "no_indexer", "no_tmdb"]


def test_missing_folders_say_whether_plex_is_there_to_choose_them_from(conn, secret_key):
    assert _problem(conn, secret_key, "no_folders").what == "plex"

    insert_settings(conn, plex_url="http://plex.example", plex_token="t", encrypted=0)

    assert _problem(conn, secret_key, "no_folders").what is None


def test_a_news_server_that_gives_nothing_stops_downloads_until_it_does_again(
    conn, secret_key, nzbget
):
    _nzbget(conn, secret_key)
    news_server.stalled(conn, now=NOW)

    problem = _problem(conn, secret_key, "nzbget_news_server")

    assert (problem.level, problem.text) == ("stop", news_server.PROBLEM)
    news_server.got_through(conn, now=NOW)
    assert "nzbget_news_server" not in _codes(conn, secret_key)


@pytest.mark.parametrize(
    ("theirs", "codes"),
    [("mm-films", ["folder_unseen"]), ("mm-other", ["category_missing"])],
    ids=["other capitals", "really missing"],
)
def test_a_category_is_looked_up_whatever_its_capital_letters(
    conn, secret_key, media, nzbget, theirs, codes
):
    _films(conn, media)
    config_store.add_client(
        conn, secret_key, kind="nzbget", name="Box", url="http://nzbget.example:6789",
        password="pw", category_movie="MM-Films",
    )  # fmt: skip
    away = str(media.parent / "not-mounted")
    categories = (ClientCategory(theirs, away),)
    nzbget.setattr(NzbgetClient, "settings", lambda self: KEPT._replace(categories=categories))

    found = _find(conn, secret_key, [str(media)])

    assert [p.code for p in found.problems if p.code not in ("no_indexer", "no_tmdb")] == codes
    assert found.libraries[0].category == "MM-Films"
    if theirs == "mm-films":
        assert [p.path for p in found.problems if p.code == "folder_unseen"] == [away]


def test_an_nzbget_with_no_news_server_entered_is_a_problem(conn, secret_key, nzbget):
    _nzbget(conn, secret_key)
    nzbget.setattr(NzbgetClient, "settings", lambda self: KEPT._replace(news=False))

    assert _problem(conn, secret_key, "nzbget_no_news").level == "stop"


def test_something_saved_but_switched_off_is_not_said_to_be_missing(conn, secret_key, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    _nzbget(conn, secret_key, enabled=False)
    codes = _codes(conn, secret_key)
    assert "nzbget_off" in codes and "no_nzbget" not in codes


def test_every_root_folder_outside_the_delete_roots_is_in_one_problem(conn, secret_key, media):
    store.add_root_folder(conn, "movie", str(media / "movies"), NOW)
    store.add_root_folder(conn, "tv", str(media / "elsewhere"), NOW)

    problem = _problem(conn, secret_key, "may_not_delete", [str(media.parent / "other")])

    assert str(media / "movies") in problem.text and str(media / "elsewhere") in problem.text
    assert problem.text.count("MEDIAMAN_DELETE_ROOTS") == 1
    assert problem.kinds == ("movie", "tv")
    assert problem.folders == (
        ("movie", str(media / "movies")),
        ("tv", str(media / "elsewhere")),
    )


def test_a_root_folder_that_is_itself_a_delete_root_is_fine(conn, secret_key, media):
    store.add_root_folder(conn, "movie", str(media / "movies"), NOW)
    store.add_root_folder(conn, "tv", str(media / "elsewhere"), NOW)

    problem = _problem(conn, secret_key, "may_not_delete", [str(media / "movies")])

    assert problem.path == str(media / "elsewhere") and problem.kinds == ("tv",)


def test_an_nzbget_keeping_no_history_is_a_problem(conn, secret_key, nzbget):
    _nzbget(conn, secret_key)
    nzbget.setattr(NzbgetClient, "settings", lambda self: KEPT._replace(history_days=0))
    assert "KeepHistory" in _problem(conn, secret_key, "nzbget_no_history").text


@pytest.mark.parametrize(
    ("error", "code", "what"),
    [
        (DownloadClientError("refused"), "nzbget_never", None),
        (SSRFRefused("private"), "nzbget_never", None),
        (DownloadLoginError("401"), "nzbget_login", "wrong"),
        (DownloadLoginError("denied", add_only=True), "nzbget_login", "add_only"),
        (DownloadAddressError("gone", "name"), "nzbget_address", "name"),
    ],
)
def test_an_nzbget_that_cannot_be_read_is_a_problem_not_an_error(
    conn, secret_key, nzbget, error, code, what
):
    _nzbget(conn, secret_key)

    def down(self):
        raise error

    nzbget.setattr(NzbgetClient, "settings", down)

    assert _problem(conn, secret_key, code).what == what


def test_nzbgets_settings_are_read_once_for_checks_close_together_and_again_later(
    conn, secret_key, nzbget
):
    _nzbget(conn, secret_key)
    asked = []
    nzbget.setattr(NzbgetClient, "settings", lambda self: asked.append(1) or KEPT)

    _find(conn, secret_key)
    _find(conn, secret_key)
    assert len(asked) == 1
    nzbget.setattr(read_cache, "_now", lambda: read_cache.time.monotonic() + 61)
    _find(conn, secret_key)
    assert len(asked) == 2


def _wait_for_probes() -> None:
    """Let a stuck call released by the test end, so it holds nothing for the next test."""
    deadline = time.monotonic() + 5
    while health_check._flights and time.monotonic() < deadline:
        time.sleep(0.01)


def test_a_client_that_hangs_is_given_up_on_within_the_bound(monkeypatch):
    monkeypatch.setattr(health_check, "PROBE_SECONDS", 0.1)
    release = threading.Event()

    started = time.monotonic()
    try:
        with pytest.raises(DownloadClientError):
            health_check.bounded("hangs", lambda: release.wait(10))
        assert time.monotonic() - started < 2
    finally:
        release.set()
        _wait_for_probes()


def test_callers_close_together_share_one_call_and_its_answer(monkeypatch):
    monkeypatch.setattr(health_check, "PROBE_SECONDS", 2.0)
    asked: list[int] = []
    waiting: list[int] = []
    release = threading.Event()

    class Counted(health_check._Flight):
        def __init__(self):
            super().__init__()
            wait = self.done.wait
            self.done.wait = lambda timeout=None: (waiting.append(1), wait(timeout))[1]

    monkeypatch.setattr(health_check, "_Flight", Counted)

    def slow():
        asked.append(1)
        release.wait(5)
        return True

    answers: list[bool] = []
    callers = [
        threading.Thread(target=lambda: answers.append(health_check.bounded("slow", slow)))
        for _ in range(3)
    ]
    for caller in callers:
        caller.start()
    # All three wait on the call before it answers, so none can come after it ended.
    deadline = time.monotonic() + 5
    while len(waiting) < 3 and time.monotonic() < deadline:
        threading.Event().wait(0.005)
    release.set()
    for caller in callers:
        caller.join(5)
    assert answers == [True, True, True] and len(asked) == 1


def test_a_settings_read_that_hangs_is_a_problem_within_the_bound(conn, secret_key, nzbget):
    nzbget.setattr(health_check, "PROBE_SECONDS", 0.1)
    release = threading.Event()
    _nzbget(conn, secret_key)
    nzbget.setattr(NzbgetClient, "settings", lambda self: release.wait(10))

    started = time.monotonic()
    try:
        assert "nzbget_never" in _codes(conn, secret_key)
        assert time.monotonic() - started < 2
    finally:
        release.set()
        _wait_for_probes()


@pytest.fixture
def disks(monkeypatch):
    """Looks at folders, a second look and a slot's deadline all quick; a test makes a disk
    slow with ``disks.hold``."""
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.1)
    monkeypatch.setattr(health_check, "SECOND_LOOK_S", 0.6)
    monkeypatch.setattr(health_check, "SLOW_AFTER_S", 0.0, raising=False)
    health_check._folder_reads.reset()
    health_check._unanswering.clear()
    released = threading.Event()
    look = health_check._look

    class Disks:
        #: Seconds a look at a path holding the key takes; None for one that never comes back.
        hold: dict[str, float | None] = {}

    def slow(delete_roots, path):
        for part, seconds in Disks.hold.items():
            if part in path:
                released.wait(30 if seconds is None else seconds)
        return look(delete_roots, path)

    monkeypatch.setattr(health_check, "_look", slow)
    yield Disks
    released.set()
    Disks.hold.clear()


def _films(conn, media, name="movies"):
    root = store.add_root_folder(conn, "movie", str(media / name), NOW)
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=root)


def test_a_disk_slow_to_wake_is_still_being_checked_and_called_slow_only_after_half_a_minute(
    conn, secret_key, media, disks, monkeypatch
):
    monkeypatch.setattr(health_check, "SLOW_AFTER_S", 30.0)
    _films(conn, media)
    root = store.add_root_folder(conn, "tv", str(media / "elsewhere"), NOW)
    config_store.set_library_settings(conn, "2", kind="tv", root_folder_id=root)
    disks.hold.update({"/movies": 1.0, "/elsewhere": None})

    first = _find(conn, secret_key, [str(media)])

    assert [library.fact.trouble for library in first.libraries[:2]] == ["folder_checking"] * 2
    facts = replace(first.facts, gaps=())
    assert problems.state(facts, problems.judge(facts)) == "care"

    time.sleep(0.6)  # the films disk has woken
    started = time.monotonic()
    second = _find(conn, secret_key, [str(media)])
    assert time.monotonic() - started < 0.3
    assert [library.fact.trouble for library in second.libraries[:2]] == [None, "folder_checking"]

    health_check._unanswering[str(media / "elsewhere")] -= 31
    third = _find(conn, secret_key, [str(media)])
    assert third.libraries[1].fact.trouble == "folder_slow"


def test_a_disk_that_is_only_spinning_up_answers_the_second_look(conn, secret_key, media, disks):
    _films(conn, media)
    disks.hold["movies"] = 0.3

    found = _find(conn, secret_key, [str(media)])

    assert {p.code for p in found.problems} <= {"no_nzbget", "no_indexer", "no_tmdb"}


@pytest.mark.parametrize("silent", ["movies", "downloads"])
def test_a_disk_that_does_not_answer_is_told_with_its_folder_and_never_as_missing(
    conn, secret_key, media, nzbget, disks, silent
):
    (media / "downloads").mkdir()
    _films(conn, media)
    _nzbget(conn, secret_key)
    categories = (ClientCategory("mm-movies", str(media / "downloads")),)
    nzbget.setattr(NzbgetClient, "settings", lambda self: KEPT._replace(categories=categories))
    disks.hold[silent] = None

    found = _find(conn, secret_key, [str(media)])

    [problem] = [p for p in found.problems if p.code not in ("no_indexer", "no_tmdb")]
    assert (problem.code, problem.kinds) == ("folder_slow", ("movie",))
    assert problem.path == str(media / silent) and str(media / silent) in problem.text
    assert "slow to answer" in problem.text


def test_a_dead_disk_with_many_folders_does_not_keep_a_healthy_one_unread(
    conn, secret_key, media, disks
):
    for n in range(6):
        store.add_root_folder(conn, "tv", str(media / f"stuck{n}"), NOW)
    (media / "healthy").mkdir()
    _films(conn, media, "healthy")
    disks.hold["/stuck"] = None

    _find(conn, secret_key, [str(media)])
    found = _find(conn, secret_key, [str(media)])

    assert found.libraries[0].fact.trouble is None


def _grab_taken(conn, indexer_id, client_id):
    conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state,"
        " state_since, indexer_id, client_id, client_job_id, created_at, updated_at)"
        " VALUES ('old', 'tv', 1, 'Show.S01E01-GRP', 'rss', 'imported', ?, ?, ?, '7', ?, ?)",
        (NOW, indexer_id, client_id, NOW, NOW),
    )
    conn.commit()


@pytest.mark.parametrize(
    ("change", "address_proven", "key_proven", "rest_kept"),
    [
        ({"base_url": "https://typo.example"}, False, False, False),
        ({"api_path": "/typo"}, False, False, False),
        ({"api_key": "another"}, True, False, False),
        ({"base_url": "https://idx.example", "priority": 3}, True, True, True),
    ],
)
def test_what_an_indexer_did_before_proves_only_what_has_not_changed_since(
    conn, secret_key, change, address_proven, key_proven, rest_kept
):
    indexer = config_store.add_indexer(
        conn, secret_key, name="A", base_url="https://idx.example", api_key="k", now=NOW
    )
    _grab_taken(conn, indexer, None)
    kept = IndexerStatusService(DbStatusStore(lambda: conn))
    kept.record_query(indexer)
    kept.record_rss(indexer)
    kept.record_failure(indexer, "timeout")

    config_store.update_indexer(conn, secret_key, indexer, **change)

    [(_, status, fact)] = _find(conn, secret_key).indexers
    assert (fact.worked, fact.key_worked) == (address_proven, key_proven)
    assert (status.failure_count > 0, status.disabled_until is not None) == (rest_kept, rest_kept)
    assert status.query_count == 1


@pytest.mark.parametrize(
    ("change", "address_proven", "login_proven"),
    [
        ({"url": "http://typo.example:6789"}, False, False),
        ({"username": "typo"}, True, False),
        ({"password": "typo"}, True, False),
        ({"priority_user": 10}, True, True),
    ],
)
def test_what_nzbget_did_before_proves_only_what_has_not_changed_since(
    conn, secret_key, nzbget, change, address_proven, login_proven
):
    client = _nzbget(conn, secret_key)
    _grab_taken(conn, None, client)
    health_check.keep(conn, f"client_seen:{client}", '{"ok_at": "2026-01-01T11:00:00+00:00"}')
    read_before = datetime(2026, 1, 1, 11, 30, tzinfo=UTC)

    config_store.update_client(conn, secret_key, client, **change)

    found = health_check.find(conn, secret_key, [], mode="on", now=NOON, read_at=read_before)
    assert found.worked is address_proven and (found.answered_at is not None) is address_proven
    assert found.facts.nzbget is not None and found.facts.nzbget.login_worked is login_proven


@pytest.mark.parametrize(
    ("first", "last", "code"),
    [
        (2, 0, "indexer_down"),
        (25, 25, "indexer_down"),
        (25, 0, "indexer_address"),
    ],
)
def test_an_address_is_called_wrong_only_once_its_name_was_missed_again_a_day_later(
    first, last, code
):
    indexer = problems.IndexerFacts(
        1, "A", True, False, True, key_worked=True, failure="name",
        since=NOON - timedelta(hours=first), failed_last=NOON - timedelta(hours=last),
    )  # fmt: skip

    [problem] = problems.judge(problems.Facts("on", NOON, indexers=(indexer,)))

    assert (problem.code, problem.worked) == (code, True)


def test_the_days_until_an_indexer_runs_out_are_counted_from_the_day_where_it_is(conn, secret_key):
    insert_settings(conn, scan_timezone="Pacific/Auckland")
    indexer = config_store.add_indexer(
        conn, secret_key, name="A", base_url="https://idx.example", api_key="k", now=NOW
    )
    config_store.set_indexer_expiry(conn, indexer, date(2026, 1, 2), date(2026, 1, 1))
    late = datetime(2026, 1, 1, 23, 30, tzinfo=UTC)  # already the 2nd there

    found = health_check.find(conn, secret_key, [], mode="on", now=late)

    assert [problem.days for problem in found.problems if problem.code.startswith("indexer_")] == [
        0
    ]


@pytest.mark.parametrize(("tv_there", "level"), [(True, "warn"), (False, "stop")])
def test_a_library_whose_disk_is_away_holds_its_downloads_and_no_others(
    conn, secret_key, media, tv_there, level
):
    films, tv = media / "movies", media / "elsewhere"
    for folder, kind in ((films, "movie"), (tv, "tv")):
        root = store.add_root_folder(conn, kind, str(folder), NOW)
        config_store.set_library_settings(conn, kind, kind=kind, root_folder_id=root)
        # Titles are recorded there, so an empty folder is only what its disk left behind.
        insert_media_item(conn, id=kind, file_path=f"{folder}/A Title/file.mkv")
    if tv_there:
        (tv / "A Title").mkdir()

    away = [p for p in _find(conn, secret_key).problems if p.code == "library_away"]

    assert [(p.kinds, p.level) for p in away] == (
        [(("movie",), level)] if tv_there else [(("movie",), level), (("tv",), level)]
    )
    assert away[0].text == presence.AWAY.format(folder=films)


@pytest.mark.parametrize("chosen_too", [False, True], ids=["a bare folder", "another's chosen"])
def test_a_second_folder_of_a_kind_away_leaves_what_is_new_being_filed(
    conn, secret_key, media, chosen_too
):
    main, other = media / "movies", media / "elsewhere"
    root = store.add_root_folder(conn, "movie", str(main), NOW)
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=root)
    second = store.add_root_folder(conn, "movie", str(other), NOW)
    if chosen_too:
        config_store.set_library_settings(conn, "2", kind="movie", root_folder_id=second)
    (main / "A Title").mkdir()
    insert_media_item(conn, id="o", file_path=f"{other}/A Title/file.mkv")

    [away] = [p for p in _find(conn, secret_key).problems if p.code == "library_away"]

    assert (away.level, away.path, away.what) == ("warn", str(other), "other")


def test_a_moment_of_silence_from_nzbget_is_no_problem_to_who_reads_often_and_a_longer_one_is(
    conn, secret_key, nzbget, monkeypatch
):
    def silent():
        raise DownloadSlowError("no answer in time")

    def codes(seconds, *, patient=True):
        found = health_check.find(
            conn,
            secret_key,
            [],
            mode="on",
            now=NOON + timedelta(seconds=seconds),
            paused=paused,
            patient=patient,
        )
        return {p.code for p in found.problems} & {"nzbget_down", "nzbget_never", "nzbget_paused"}

    _nzbget(conn, secret_key)
    paused = lambda: False  # noqa: E731
    assert codes(0) == set()
    paused = silent
    assert codes(5) == set()
    # A check a person asked for says what it met.
    assert codes(6, patient=False) == {"nzbget_never"}
    assert codes(20) == {"nzbget_never"}
    paused = lambda: False  # noqa: E731
    assert codes(25) == set()
    paused = silent
    # Nor does an answer from long ago stand in.
    assert codes(600) == {"nzbget_never"}


def test_three_titles_that_could_not_be_filed_are_told_of_from_what_is_stored(conn, secret_key):
    at = NOON.isoformat()
    root = store.add_root_folder(conn, "movie", "/library/films", at)
    for number in range(3):
        assert "cannot_file" not in [p.code for p in _find(conn, secret_key).problems]
        film = store.add_movie(
            conn, tmdb_id=number + 1, title="Film", now=at, root_folder_id=root, path=f"f{number}"
        )
        grab = state.begin_grab(
            conn, tracking_id=f"trk-{number}", kind="movie", title_id=film, movie_id=film,
            release_title="Film", origin="press", now=at,
        )  # fmt: skip
        for step in ("queued", "downloading"):
            state.set_grab_state(conn, grab, step, at)
        state.set_grab_state(conn, grab, "held", at, error="permission_denied: x", our_fault=True)

    told = _problem(conn, secret_key, "cannot_file")
    assert (told.what, told.path, told.kinds, told.since) == (
        "not_writable",
        "/library/films",
        ("movie",),
        NOON,
    )


def _disk(conn, name, *roots, shared=True, state="in_use"):
    """A disk that holds the root folders *roots*, each with its library and own category."""
    disk = conn.execute(
        "INSERT INTO engine_disks (name, path, shared, state, added_at) VALUES (?, ?, ?, ?, ?)",
        (name, f"/disks/{name}", shared, state, NOW),
    ).lastrowid
    for root, library, category in roots:
        conn.execute(
            "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = ?, category = ?"
            " WHERE id = ?",
            (disk, library, category, root),
        )
    conn.commit()


@pytest.mark.parametrize("spread", [True, False], ids=["two disks", "one disk"])
def test_an_away_folder_is_told_only_where_its_library_has_no_other_disk(
    conn, secret_key, media, spread
):
    films, more = media / "movies", media / "elsewhere"
    first = store.add_root_folder(conn, "movie", str(films), NOW)
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=first)
    _disk(conn, "media", (first, "1", None), shared=False)
    if spread:
        second = store.add_root_folder(conn, "movie", str(more), NOW)
        _disk(conn, "garage", (second, "1", None))
    insert_media_item(conn, id="o", file_path=f"{films}/A Title/file.mkv")

    codes = _codes(conn, secret_key)

    assert ("library_away" in codes) is not spread
    assert "folder_missing" not in codes


def test_a_disks_own_category_that_nzbget_lacks_is_told(conn, secret_key, media, nzbget):
    _nzbget(conn, secret_key)
    films = store.add_root_folder(conn, "movie", str(media / "movies"), NOW)
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=films)
    more = store.add_root_folder(conn, "movie", str(media / "elsewhere"), NOW)
    _disk(conn, "garage", (more, "1", "mm-movies-garage"))
    nzbget.setattr(
        NzbgetClient,
        "settings",
        lambda self: KEPT._replace(categories=(ClientCategory("mm-movies", str(media)),)),
    )

    assert _problem(conn, secret_key, "category_missing").kinds == ("movie",)


def test_a_check_of_nzbget_asks_of_each_disks_folder_under_its_own_category(
    conn, secret_key, media, monkeypatch
):
    client = _nzbget(conn, secret_key)
    store.add_root_folder(conn, "movie", str(media / "movies"), NOW)
    more = store.add_root_folder(conn, "movie", str(media / "elsewhere"), NOW)
    _disk(conn, "garage", (more, "1", "mm-movies-garage"))
    asked = []
    monkeypatch.setattr(
        health_check.checks, "check_nzbget", lambda _box, wanted, _maps: asked.append(wanted) or []
    )

    health_check.client_check(conn, health_check.client_row(conn, secret_key), client)()

    assert asked == [
        {
            "mm-movies-garage": [str(media / "elsewhere")],
            "mm-movies": [str(media / "movies")],
        }
    ]
