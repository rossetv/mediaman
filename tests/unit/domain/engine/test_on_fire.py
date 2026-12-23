"""When an admin is called, and when nothing is said."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from mediaman.domain.engine import config_store, health_check, on_fire
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.live.config import DbStatusStore
from mediaman.domain.engine.problems import (
    CannotFile,
    Facts,
    IndexerFacts,
    LibraryFacts,
    NzbgetFacts,
    Problem,
    judge,
)
from tests.helpers.factories import insert_settings

NOW = datetime(2026, 6, 1, 12, tzinfo=UTC)
KEY = "k" * 64
PLEX = {"plex_url": "http://plex.test:32400", "plex_token": "tok"}


@pytest.fixture(autouse=True)
def _downloads_on(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")


_OK = IndexerFacts(1, "Alpha", in_use=True, key_unreadable=False, worked=True)


def _indexer(n: int, **facts: object) -> IndexerFacts:
    return IndexerFacts(n, f"Indexer {n}", in_use=True, key_unreadable=False, worked=True, **facts)  # type: ignore[arg-type]


def _found(**facts: object) -> list[Problem]:
    return judge(Facts("on", NOW, **facts))  # type: ignore[arg-type]


_AWAY = _found(nzbget=NzbgetFacts("silent", worked=True), indexers=(_OK,))


def _after(conn, found, hours: float):
    """What is told *hours* after *found* was first seen, and every half hour between."""
    for half in range(int(hours * 2)):
        on_fire.look(conn, KEY, found, NOW + timedelta(minutes=30 * half))
    return on_fire.call(conn, found, NOW + timedelta(hours=hours))


@pytest.mark.parametrize(
    ("found", "href"),
    [
        (_found(nzbget=NzbgetFacts("login", worked=True)), "/settings/downloading/nzbget"),
        (
            _found(nzbget=NzbgetFacts("ok", worked=True, news_server_down=True)),
            "/settings/downloading/nzbget",
        ),
        (_found(indexers=(_indexer(1, failure="key"),)), "/settings/downloading"),
        (
            _found(libraries=(LibraryFacts("tv", "/shows", "not_writable", "/shows"),)),
            "/settings/downloading/library-tv",
        ),
        *(
            (
                _found(cannot_file=CannotFile(what, NOW, ("tv",), "/shows")),
                "/settings/downloading/library-tv",
            )
            for what in ("no_folder", "not_unpacked", "not_writable")
        ),
    ],
)
def test_what_turns_mediaman_away_is_told_at_once_with_where_it_is_mended(conn, found, href):
    told = on_fire.call(conn, found, NOW)

    assert told is not None and told.href == href


@pytest.mark.parametrize(
    ("what", "path", "says"),
    [
        ("no_folder", None, "can’t be used"),
        ("not_unpacked", None, "Unpack"),
        ("not_writable", "/shows", "/shows"),
        ("not_writable", None, "the library folder"),
    ],
)
def test_what_keeps_downloads_out_of_the_library_is_told_by_its_cause(conn, what, path, says):
    found = _found(cannot_file=CannotFile(what, NOW, ("tv",), path))

    told = on_fire.call(conn, found, NOW)

    assert told is not None and says in told.text and "None" not in told.text


@pytest.mark.parametrize("what", ["not_filed", "a cause of later"])
def test_a_cause_with_no_words_of_its_own_is_not_said_to_be_another(conn, what):
    stops = Problem("cannot_file", "stop", "file", "folder", "x", ("tv",), what=what, path="/shows")

    told = on_fire.call(conn, [stops], NOW)

    assert told is not None and "the folder NZBGet and mediaman share" in told.text
    assert "write" not in told.text


def test_nzbget_silent_is_told_after_three_hours_and_goes_when_it_answers(conn):
    assert _after(conn, _AWAY, 2.9) is None

    told = on_fire.call(conn, _AWAY, NOW + timedelta(hours=3))
    assert told is not None and told.text.startswith("NZBGet has not answered")

    assert on_fire.call(conn, (), NOW + timedelta(hours=3, minutes=1)) is None
    # Away again, the hours start again.
    assert on_fire.call(conn, _AWAY, NOW + timedelta(hours=4)) is None


def test_the_hours_do_not_go_on_where_health_could_not_be_read_nor_are_they_lost(conn):
    on_fire.look(conn, KEY, _AWAY, NOW)
    on_fire.look(conn, KEY, None, NOW + timedelta(hours=1))

    assert on_fire.call(conn, _AWAY, NOW + timedelta(hours=3)) is not None


def test_what_was_silent_is_forgotten_once_downloads_are_off_but_plex_is_not(conn, monkeypatch):
    def ping(self) -> None:
        raise on_fire.PlexError("no answer")

    monkeypatch.setattr(on_fire.PlexWatch, "ping", ping)
    insert_settings(conn, **PLEX)
    down = _found(
        nzbget=NzbgetFacts("silent", worked=True),
        indexers=(_indexer(1, failure="silent"),),
        libraries=(LibraryFacts("tv", "/shows", "folder_missing", "/shows"),),
    )
    on_fire.look(conn, KEY, down, NOW)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

    told = on_fire.call(conn, None, NOW + timedelta(hours=5))

    assert told is not None and told.text.startswith("Plex")
    assert set(health_check.kept_json(conn, on_fire.SILENT_KEY)) == {"plex"}


@pytest.mark.parametrize(
    "second",
    [
        {},  # it answers
        {"failure": "limited"},  # it passes by itself
        {"used_up": "searches"},
    ],
)
def test_an_indexer_down_or_refused_is_silent_while_another_works_or_only_rests(conn, second):
    for first in ({"failure": "silent"}, {"failure": "key"}):
        found = _found(indexers=(_indexer(1, **first), _indexer(2, **second)))
        assert _after(conn, found, 5) is None


@pytest.mark.parametrize("other", [None, "HTTP 503 from indexer", "HTTP 401 from indexer"])
@pytest.mark.parametrize("rests", ["used up", "limited"])
def test_indexers_that_only_rest_raise_nothing_by_health_s_own_answer(conn, rests, other):
    """At their daily limit, or asked to wait, they are searched again by themselves."""
    ids = [
        config_store.add_indexer(
            conn, KEY, name=name, base_url=f"https://{name}.example", api_key="k",
            now=(NOW - timedelta(days=9)).isoformat(), daily_query_limit=1,
        )
        for name in ("alpha", "beta")
    ]  # fmt: skip
    kept = IndexerStatusService(DbStatusStore(lambda: conn), clock=lambda: NOW)
    for n in ids:
        if rests == "limited":
            kept.record_rate_limited(n, 24 * 3600)
        else:
            kept.record_query(n)
    if other:
        kept.record_failure(ids[0], other)
    seen = set()
    for half in range(10):
        now = NOW + timedelta(minutes=30 * half)
        found = health_check.find(conn, KEY, [], mode="on", now=now, probe=False).problems
        seen |= {p.code for p in found if p.about == "indexer" and p.level == "stop"}
        assert on_fire.call(conn, found, now) is None

    assert {"indexer_used_up" if rests == "used up" else "indexer_limited"} <= seen


def test_an_account_past_its_day_that_still_answers_and_is_used_up_has_not_run_out(conn):
    found = _found(indexers=(_indexer(1, used_up="searches", days=-3),))

    assert _after(conn, found, 5) is None


@pytest.mark.parametrize("trouble", ["folder_unseen", "folder_missing"])
def test_a_folder_that_is_not_there_is_told_after_three_hours(conn, trouble):
    """Health then leaves cannot_file out, as it says as much."""
    found = _found(
        libraries=(LibraryFacts("tv", "/shows", trouble, "/shows"),),
        cannot_file=CannotFile("no_folder", NOW, ("tv",)),
    )

    assert _after(conn, found, 2) is None
    told = _after(conn, found, 3)
    assert told is not None and told.text.startswith("A folder that finished downloads go through")


def test_every_indexer_down_is_told_after_three_hours(conn):
    found = _found(indexers=(_indexer(1, failure="silent"), _indexer(2, failure="silent")))

    assert _after(conn, found, 2) is None
    told = _after(conn, found, 3)
    assert told is not None and told.text.startswith("No indexer has worked")


def test_an_account_past_its_day_that_says_nothing_has_run_out(conn):
    days = (date(2026, 5, 1) - NOW.date()).days
    ran_out = _indexer(1, failure="silent", days=days)

    told = on_fire.call(conn, _found(indexers=(ran_out,)), NOW)
    assert told is not None and "turns mediaman away" in told.text
    assert on_fire.call(conn, _found(indexers=(ran_out, _indexer(2))), NOW) is None


def test_plex_silent_is_told_after_three_hours_and_goes_once_the_look_behind_finds_it_back(
    conn, monkeypatch
):
    plex = {"up": False, "asked": 0}

    def ping(self) -> None:
        plex["asked"] += 1
        if not plex["up"]:
            raise on_fire.PlexError("no answer")

    monkeypatch.setattr(on_fire.PlexWatch, "ping", ping)
    insert_settings(conn, **PLEX)

    assert _after(conn, (), 2.9) is None
    three = NOW + timedelta(hours=3)
    asked = plex["asked"]
    told = on_fire.call(conn, _AWAY, three)
    # Nothing can be watched: that comes before what stops downloading. No page waited for Plex.
    assert told is not None and told.text.startswith("Plex has not answered")
    assert plex["asked"] == asked

    plex["up"] = True
    on_fire.look_for_plex(conn, KEY, three + timedelta(minutes=3))
    assert on_fire.call(conn, (), three + timedelta(minutes=3)) is None
    # It answered: it is left alone until the next look at everything.
    on_fire.look_for_plex(conn, KEY, three + timedelta(minutes=6))
    assert plex["asked"] == asked + 1


def test_the_rest_of_health_is_not_told_here(conn):
    found = _found(
        nzbget=NzbgetFacts("ok", worked=True, paused=True, history_days=0, renames=True),
        libraries=(LibraryFacts("movie", "/films", "library_away", "/films"),),
        gaps=("indexer",),
        not_started=True,
    )

    assert _after(conn, found, 5) is None


def _no_category(level: str, what: str | None) -> Problem:
    return Problem("category_missing", level, "file", "library", "x", ("tv",), what=what)  # type: ignore[arg-type]


def test_an_nzbget_that_refuses_to_be_set_up_is_told_at_once(conn):
    told = on_fire.call(conn, [_no_category("stop", "refused")], NOW)

    assert told is not None and told.href == "/settings/downloading"
    assert told.text.startswith("NZBGet doesn’t let mediaman set it up")


@pytest.mark.parametrize(
    ("level", "what"), [("stop", None), ("wait", "setting"), ("warn", "refused"), ("wait", None)]
)
def test_a_missing_category_that_needs_nobody_is_not_told(conn, level, what):
    assert on_fire.call(conn, [_no_category(level, what)], NOW) is None
