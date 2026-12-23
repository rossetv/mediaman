"""The verdict on downloading, from made-up facts."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine.api import CLIENT_NOT_ANSWERING, CLIENT_PAUSED
from mediaman.domain.engine.problems import (
    CODES,
    CannotFile,
    Facts,
    IndexerFacts,
    LibraryFacts,
    NzbgetFacts,
    judge,
    state,
)

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)
EARLIER = NOW - timedelta(hours=1)

INDEXER = IndexerFacts(id=1, name="First", in_use=True, key_unreadable=False, worked=True)
OTHER = replace(INDEXER, id=2, name="Second")
NZBGET = NzbgetFacts("ok", worked=True)
MOVIES = LibraryFacts("movie", "/media/films")
TV = LibraryFacts("tv", "/media/tv")
FINE = Facts("on", NOW, gaps=(), indexers=(INDEXER,), nzbget=NZBGET, libraries=(MOVIES, TV))


def _said(facts: Facts) -> list[tuple[str, str]]:
    return [(p.code, p.level) for p in judge(facts)]


def _indexer(**changes: object) -> Facts:
    return replace(FINE, indexers=(replace(INDEXER, **changes),))


def _nzbget(answer: str = "ok", **changes: object) -> Facts:
    return replace(FINE, nzbget=NzbgetFacts(answer, **{"worked": True} | changes))


def _trouble(trouble: str, path: str | None = None) -> Facts:
    return replace(FINE, libraries=(replace(MOVIES, trouble=trouble, path=path), TV))


# One case for each way a download can be stopped: the facts, then the problem they make.
CASES = [
    (replace(FINE, not_started=True), "not_started", "stop", None),
    (replace(FINE, gaps=("client",), nzbget=None), "no_nzbget", "setup", None),
    (replace(FINE, gaps=("client_off",), nzbget=None), "nzbget_off", "stop", None),
    (replace(FINE, gaps=("indexer",), indexers=()), "no_indexer", "setup", None),
    (replace(FINE, gaps=("indexer_off",), indexers=()), "indexers_off", "stop", None),
    (replace(FINE, gaps=("tmdb",)), "no_tmdb", "setup", None),
    (
        replace(FINE, libraries=(LibraryFacts("movie", None), LibraryFacts("tv", None))),
        "no_folders",
        "setup",
        None,
    ),
    *(
        (replace(FINE, cannot_file=CannotFile(what, NOW, ("tv",))), "cannot_file", "stop", what)
        for what in ("no_folder", "not_unpacked", "not_writable")
    ),
    (_nzbget("silent"), "nzbget_down", "stop", None),
    (_nzbget("silent", worked=False), "nzbget_never", "stop", None),
    (_nzbget("name", worked=False), "nzbget_address", "stop", "name"),
    (_nzbget("refused"), "nzbget_address", "stop", "refused"),
    (_nzbget("login"), "nzbget_login", "stop", "wrong"),
    (_nzbget("add_only"), "nzbget_login", "stop", "add_only"),
    (_nzbget("password_unreadable"), "nzbget_password_unreadable", "stop", None),
    (_nzbget(history_days=0), "nzbget_no_history", "stop", None),
    (_nzbget(paused=True), "nzbget_paused", "stop", None),
    (_nzbget(paused=True, post_paused=True), "nzbget_paused", "stop", "post"),
    (_nzbget(news_server_down=True), "nzbget_news_server", "stop", None),
    (_nzbget(news=False), "nzbget_no_news", "stop", None),
    (_nzbget(news_unproven=True), "nzbget_news_unproven", "warn", None),
    (_nzbget(renames=True), "nzbget_renames", "warn", None),
    (replace(FINE, second_client=True), "nzbget_second", "wait", None),
    (_indexer(failure="key"), "indexer_key", "stop", None),
    (_indexer(key_unreadable=True), "indexer_key_unreadable", "stop", None),
    (_indexer(failure="name", worked=False), "indexer_address", "stop", "name"),
    (_indexer(failure="refused"), "indexer_address", "stop", "refused"),
    (_indexer(failure="path"), "indexer_address", "stop", "path"),
    (_indexer(failure="silent", worked=False), "indexer_never", "stop", None),
    (_indexer(failure="silent"), "indexer_down", "stop", None),
    (_indexer(failure="limited"), "indexer_limited", "stop", None),
    (_indexer(used_up="downloads"), "indexer_used_up", "stop", "downloads"),
    (_indexer(failure="fault"), "indexer_fault", "stop", None),
    (_indexer(days=30), "indexer_expiring", "warn", None),
    (_indexer(days=-1), "indexer_expired", "warn", None),
    (_trouble("category_missing"), "category_missing", "warn", None),
    (_trouble("folder_unseen", "/downloads"), "folder_unseen", "warn", None),
    (_trouble("not_writable", "/media/films"), "not_writable", "warn", None),
    (_trouble("folder_missing", "/media/films"), "folder_missing", "warn", None),
    (
        replace(
            FINE,
            libraries=(
                replace(MOVIES, trouble="library_away", path="/media/films", why="Gone."),
                TV,
            ),
        ),
        "library_away",
        "warn",
        None,
    ),
    (_trouble("folder_slow", "/media/films"), "folder_slow", "warn", None),
    (_trouble("folder_checking", "/media/films"), "folder_checking", "warn", None),
    (
        replace(FINE, may_not_delete=(("movie", "/media/films"),)),
        "may_not_delete",
        "warn",
        None,
    ),
    (replace(FINE, not_moved_over="Rows are not moved over."), "not_moved_over", "wait", None),
]


@pytest.mark.parametrize(("facts", "code", "level", "what"), CASES, ids=[case[1] for case in CASES])
def test_each_trouble_is_told_under_its_code_and_level(facts, code, level, what):
    [problem] = judge(facts)
    assert (problem.code, problem.level, problem.what) == (code, level, what)
    assert problem.text


def test_there_is_a_case_for_every_code():
    assert {case[1] for case in CASES} == set(CODES)


def test_nothing_wrong_is_told_as_nothing_and_ready():
    assert judge(FINE) == []
    assert state(FINE, []) == "ready"


@pytest.mark.parametrize(
    ("facts", "verdict"),
    [
        (_nzbget("silent"), "stop"),
        (_indexer(days=3), "care"),
        (replace(FINE, gaps=("tmdb",)), "setup"),
        (replace(FINE, second_client=True), "ready"),
        (replace(_nzbget("silent"), mode="shadow"), "trial"),
    ],
)
def test_the_verdict_follows_the_first_problem_that_does_not_pass_by_itself(facts, verdict):
    assert state(facts, judge(facts)) == verdict


@pytest.mark.parametrize(
    ("changes", "alone", "beside_another"),
    [
        ({"failure": "key"}, "stop", "warn"),
        ({"failure": "silent"}, "stop", "wait"),
        ({"used_up": "searches"}, "stop", "wait"),
    ],
)
def test_an_indexer_in_trouble_stops_downloads_only_when_no_other_works(
    changes, alone, beside_another
):
    broken = replace(INDEXER, **changes)
    assert [p.level for p in judge(replace(FINE, indexers=(broken,)))] == [alone]
    assert [p.level for p in judge(replace(FINE, indexers=(broken, OTHER)))] == [beside_another]
    both = replace(FINE, indexers=(broken, replace(broken, id=2)))
    assert [p.level for p in judge(both)] == ["stop", "stop"]


def test_a_switched_off_indexer_is_neither_told_nor_counted_as_working():
    off = replace(OTHER, in_use=False, failure="key", days=1)
    facts = replace(FINE, indexers=(replace(INDEXER, failure="silent"), off))
    assert _said(facts) == [("indexer_down", "stop")]


def test_a_failing_indexer_is_still_told_once_its_rest_is_over():
    [resting] = judge(_indexer(failure="silent", since=EARLIER, until=LATER))
    [rested] = judge(_indexer(failure="silent", since=EARLIER, until=EARLIER))
    assert (resting.until, resting.since) == (LATER, EARLIER)
    assert (rested.code, rested.until) == ("indexer_down", None)


def test_a_used_up_indexer_goes_on_at_the_next_midnight_utc():
    [problem] = judge(_indexer(used_up="searches"))
    assert problem.until == datetime(2026, 3, 11, tzinfo=UTC)


def test_a_refused_key_is_told_before_a_used_up_limit():
    assert _said(_indexer(failure="key", used_up="searches")) == [("indexer_key", "stop")]


def test_an_indexer_running_out_is_told_beside_one_that_only_has_to_be_waited_for():
    facts = replace(FINE, indexers=(replace(INDEXER, failure="silent", days=2), OTHER))
    assert _said(facts) == [("indexer_expiring", "warn"), ("indexer_down", "wait")]
    assert state(facts, judge(facts)) == "care"


def test_a_client_that_does_not_answer_or_is_paused_says_the_words_the_queue_knows():
    # The download queue matches these two sentences to tell the client's own problems apart.
    assert [p.text for p in judge(_nzbget("silent"))] == [CLIENT_NOT_ANSWERING]
    # One that answers and turns the login away, or an address, is not "not answering".
    for answer in ("name", "refused", "login", "add_only"):
        [problem] = judge(_nzbget(answer, worked=False))
        assert "not answering" not in problem.text
    assert [p.text for p in judge(_nzbget(paused=True))] == [CLIENT_PAUSED]


def test_what_stops_downloads_comes_first_and_what_passes_by_itself_last():
    facts = replace(
        _nzbget("silent"),
        indexers=(
            replace(INDEXER, days=4),
            replace(OTHER, failure="key"),
            replace(OTHER, id=3, failure="silent"),
        ),
        libraries=(replace(MOVIES, trouble="not_writable", path="/media/films"), TV),
        second_client=True,
    )
    assert [p.code for p in judge(facts)] == [
        "nzbget_down",
        "indexer_key",
        "not_writable",
        "indexer_expiring",
        "indexer_down",
        "nzbget_second",
    ]


def test_a_library_with_nowhere_to_file_is_told_before_episodes_that_may_be_lost():
    facts = replace(_trouble("category_missing"), nzbget=replace(NZBGET, renames=True))
    assert [p.code for p in judge(facts)] == ["category_missing", "nzbget_renames"]


def test_while_setting_up_nzbget_comes_first_then_folders_then_the_indexer():
    facts = Facts(
        "on",
        NOW,
        gaps=("client", "indexer", "tmdb"),
        libraries=(LibraryFacts("movie", None), LibraryFacts("tv", None)),
    )
    assert [p.code for p in judge(facts)] == ["no_nzbget", "no_folders", "no_indexer", "no_tmdb"]


@pytest.mark.parametrize(
    ("tv", "level"), [("category_missing", "stop"), ("folder_missing", "stop"), (None, "warn")]
)
def test_filing_stops_downloads_once_every_library_in_use_is_in_trouble(tv, level):
    anime = LibraryFacts("anime", None)
    facts = replace(
        FINE,
        libraries=(
            replace(MOVIES, trouble="category_missing"),
            replace(TV, trouble=tv),
            anime,
        ),
    )
    assert {p.level for p in judge(facts)} == {level}


def test_kinds_with_the_same_trouble_are_one_problem():
    facts = replace(
        FINE,
        libraries=(
            replace(MOVIES, trouble="category_missing"),
            replace(TV, trouble="category_missing"),
        ),
    )
    [problem] = judge(facts)
    assert problem.kinds == ("movie", "tv")


@pytest.mark.parametrize(
    ("movies", "tv", "asked", "each"),
    [
        ("/downloads/films", "/downloads/tv", "/downloads", False),
        ("D:\\Downloads\\films", "d:\\downloads\\tv", "D:\\Downloads", False),
        ("/incoming", "/share/tv", "/incoming", True),
        ("C:\\films", "C:\\tv", "C:\\films", True),
        ("/mnt/disk1/films", "/mnt/disk2/tv", "/mnt/disk1/films", True),
        ("/media/films", "/media/tv", "/media/films", True),
        ("/mnt/user/films", "/mnt/user/tv", "/mnt/user/films", True),
        ("/mnt/downloads/films", "/mnt/downloads/tv", "/mnt/downloads", False),
    ],
)
def test_unseen_folders_are_asked_about_once_by_the_folder_they_share(movies, tv, asked, each):
    facts = replace(
        FINE,
        libraries=(
            replace(MOVIES, trouble="folder_unseen", path=movies),
            replace(TV, trouble="folder_unseen", path=tv),
        ),
    )
    [problem] = judge(facts)
    assert problem.path == asked
    # With nothing shared, a library's own page needs to know which folder is its own.
    assert problem.folders == ((("movie", movies), ("tv", tv)) if each else ())


def test_a_name_no_longer_found_is_not_blamed_on_an_address_that_has_worked():
    assert [(p.code, p.what) for p in judge(_nzbget("name"))] == [("nzbget_down", None)]
    [problem] = judge(_indexer(failure="name", why="its address can’t be found"))
    assert (problem.code, problem.what) == ("indexer_down", None)
    assert "address" not in problem.text


def test_the_worst_level_leads_and_decides_while_something_is_still_to_be_set_up():
    facts = replace(
        FINE,
        gaps=("tmdb",),
        indexers=(replace(INDEXER, failure="key"),),
        may_not_delete=(("movie", "/media/films"),),
    )
    found = judge(facts)
    assert [(p.code, p.level) for p in found] == [
        ("indexer_key", "stop"),
        ("no_tmdb", "setup"),
        ("may_not_delete", "warn"),
    ]
    assert state(facts, found) == "stop"


@pytest.mark.parametrize("trouble", ["folder_checking", "folder_slow"])
def test_disks_that_have_not_answered_are_each_named(trouble):
    libraries = (
        LibraryFacts("movie", "/media/films", trouble, "/media/films"),
        LibraryFacts("tv", "/other/tv", trouble, "/other/tv"),
    )

    [problem] = judge(replace(FINE, libraries=libraries))

    assert problem.folders == (("movie", "/media/films"), ("tv", "/other/tv"))
    assert "/media/films" in problem.text and "/other/tv" in problem.text


@pytest.mark.parametrize(
    ("what", "kind", "told"),
    [
        ("not_writable", "movie", False),
        ("not_writable", "tv", True),
        ("not_unpacked", "movie", True),
    ],
)
def test_a_folder_already_named_is_not_told_of_twice(what, kind, told):
    facts = replace(
        _trouble("not_writable", "/media/films"), cannot_file=CannotFile(what, NOW, (kind,))
    )
    assert ("cannot_file" in [code for code, _ in _said(facts)]) is told
