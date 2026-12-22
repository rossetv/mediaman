"""The engine's health problems, in plain words."""

from __future__ import annotations

import pytest

from mediaman.domain.engine import config_store, news_server
from mediaman.domain.engine.clients.base import DownloadClientError
from mediaman.domain.engine.clients.nzbget import NzbgetClient
from mediaman.domain.engine.health_check import engine_problems
from mediaman.domain.engine.library import store
from mediaman.platform.http import SSRFRefused

NOW = "2026-01-01T12:00:00+00:00"


@pytest.fixture(autouse=True)
def _nothing_remembered():
    from mediaman.domain.engine import read_cache

    read_cache.forget_all()


@pytest.fixture
def media(tmp_path):
    root = tmp_path.resolve() / "media"
    (root / "movies").mkdir(parents=True)
    (root / "elsewhere").mkdir()
    return root


def test_an_unfinished_setup_names_each_thing_lacking_and_where_to_add_it(
    conn, secret_key, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    problems = engine_problems(conn, secret_key, [])
    assert [p.split(" in Settings, under ")[1] for p in problems] == [
        "Indexers.",
        "Download clients.",
        "Integrations.",
    ]


def test_a_root_folder_outside_the_delete_roots_is_named(conn, secret_key, media):
    store.add_root_folder(conn, "movie", str(media / "movies"), NOW)
    store.add_root_folder(conn, "tv", str(media / "elsewhere"), NOW)

    problems = engine_problems(conn, secret_key, [str(media / "movies")])

    assert len(problems) == 1 and str(media / "elsewhere") in problems[0]


def test_every_root_folder_outside_the_delete_roots_is_in_one_message(conn, secret_key, media):
    store.add_root_folder(conn, "movie", str(media / "movies"), NOW)
    store.add_root_folder(conn, "tv", str(media / "elsewhere"), NOW)

    (problem,) = engine_problems(conn, secret_key, [str(media.parent / "other")])

    assert str(media / "movies") in problem and str(media / "elsewhere") in problem
    assert problem.count("MEDIAMAN_DELETE_ROOTS") == 1


def test_a_root_folder_that_is_itself_a_delete_root_is_fine(conn, secret_key, media):
    store.add_root_folder(conn, "movie", str(media / "movies"), NOW)
    assert engine_problems(conn, secret_key, [str(media / "movies")]) == []


def test_with_no_delete_roots_set_one_problem_says_so(conn, secret_key, media):
    store.add_root_folder(conn, "movie", str(media / "movies"), NOW)
    store.add_root_folder(conn, "tv", str(media / "elsewhere"), NOW)
    (problem,) = engine_problems(conn, secret_key, [])
    assert "MEDIAMAN_DELETE_ROOTS" in problem


def _nzbget(conn, secret_key, name="Box", enabled=True):
    config_store.add_client(
        conn, secret_key, kind="nzbget", name=name, url="http://nzbget.example:6789",
        password="pw", enabled=enabled,
    )  # fmt: skip


def test_an_nzbget_keeping_no_history_is_a_problem(conn, secret_key, monkeypatch):
    _nzbget(conn, secret_key)
    _nzbget(conn, secret_key, name="Off", enabled=False)
    monkeypatch.setattr(NzbgetClient, "keep_history_days", lambda self: 0)
    (problem,) = engine_problems(conn, secret_key, [])
    assert "Box" in problem and "KeepHistory" in problem


def test_an_nzbget_keeping_history_is_fine(conn, secret_key, monkeypatch):
    _nzbget(conn, secret_key)
    monkeypatch.setattr(NzbgetClient, "keep_history_days", lambda self: 7)
    assert engine_problems(conn, secret_key, []) == []


@pytest.mark.parametrize("error", [DownloadClientError("refused"), SSRFRefused("private")])
def test_an_nzbget_that_cannot_be_read_is_a_problem_not_an_error(
    conn, secret_key, monkeypatch, error
):
    _nzbget(conn, secret_key)

    def _down(self):
        raise error

    monkeypatch.setattr(NzbgetClient, "keep_history_days", _down)
    (problem,) = engine_problems(conn, secret_key, [])
    assert "Box" in problem


def test_a_grab_held_for_our_fault_is_listed(conn, secret_key):
    conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state,"
        " state_since, our_fault, last_error, created_at, updated_at)"
        " VALUES ('t1', 'tv', 1, 'Show.S01E01-GRP', 'rss', 'held', ?, 1, 'no room', ?, ?)",
        (NOW, NOW, NOW),
    )
    (problem,) = engine_problems(conn, secret_key, [])
    assert "Show.S01E01-GRP" in problem and "no room" in problem


def test_a_news_server_that_gives_nothing_is_told_until_it_does_again(conn, secret_key):
    news_server.stalled(conn, now=NOW)
    assert engine_problems(conn, secret_key, []) == [news_server.PROBLEM]
    news_server.got_through(conn, now=NOW)
    assert engine_problems(conn, secret_key, []) == []


def test_nzbget_is_asked_once_for_checks_close_together_and_again_after_a_minute(
    conn, secret_key, monkeypatch
):
    from mediaman.domain.engine import read_cache

    _nzbget(conn, secret_key)
    asked = []
    monkeypatch.setattr(NzbgetClient, "keep_history_days", lambda self: asked.append(1) or 0)

    first = engine_problems(conn, secret_key, [])
    again = engine_problems(conn, secret_key, [])

    assert first == again and len(first) == 1 and len(asked) == 1
    monkeypatch.setattr(read_cache, "_now", lambda: read_cache.time.monotonic() + 61)
    engine_problems(conn, secret_key, [])
    assert len(asked) == 2


def _wait_for_probes(health_check) -> None:
    """Let a stuck call released by the test end, so it holds nothing for the next test."""
    import time

    deadline = time.monotonic() + 5
    while health_check._flights and time.monotonic() < deadline:
        time.sleep(0.01)


def test_a_client_that_hangs_is_called_not_answering_within_the_bound(monkeypatch):
    import threading
    import time

    from mediaman.domain.engine import health_check

    monkeypatch.setattr(health_check, "PROBE_SECONDS", 0.1)
    release = threading.Event()

    class Hangs:
        def downloads_paused(self):
            release.wait(10)
            return False

    started = time.monotonic()
    try:
        assert health_check.client_paused(Hangs()) is None  # type: ignore[arg-type]
        assert time.monotonic() - started < 2
    finally:
        release.set()
        _wait_for_probes(health_check)


def test_callers_close_together_share_one_call_and_its_answer(monkeypatch):
    import threading
    import time

    from mediaman.domain.engine import health_check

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

    class Slow:
        def downloads_paused(self):
            asked.append(1)
            release.wait(5)
            return True

    client = Slow()
    answers: list[bool | None] = []
    callers = [
        threading.Thread(target=lambda: answers.append(health_check.client_paused(client)))  # type: ignore[arg-type]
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


def test_a_history_setting_that_hangs_is_a_problem_within_the_bound(conn, secret_key, monkeypatch):
    import threading
    import time

    from mediaman.domain.engine import health_check

    monkeypatch.setattr(health_check, "PROBE_SECONDS", 0.1)
    release = threading.Event()
    _nzbget(conn, secret_key)
    monkeypatch.setattr(NzbgetClient, "keep_history_days", lambda self: release.wait(10))

    started = time.monotonic()
    try:
        (problem,) = engine_problems(conn, secret_key, [])
        assert "Box" in problem and time.monotonic() - started < 2
    finally:
        release.set()
        _wait_for_probes(health_check)


def test_something_saved_but_switched_off_is_not_said_to_be_missing(conn, secret_key, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    _nzbget(conn, secret_key, enabled=False)
    said = " ".join(engine_problems(conn, secret_key, []))
    assert "download client is switched off" in said and "No download client" not in said
