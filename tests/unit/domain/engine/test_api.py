"""The engine contract, as callers rely on it. Every test runs against each engine the
``world`` fixture builds, through the ``Engine`` methods and a ``Driver`` that plays the
metadata source, the indexers and the download client."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

import pytest

from mediaman.domain.engine.api import (
    EVENTS_KEPT,
    AddOutcome,
    AlreadyImporting,
    Engine,
    EngineUnavailable,
    EpisodeRef,
    EventKind,
    Evicted,
    GrabRefused,
    Overrides,
    QueueStatus,
    RejectionKind,
    Release,
    ReleaseGone,
    TitleKey,
    TitleStatus,
    UnknownDownload,
    UnknownTitle,
)
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.state import FAILURE_CAP

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
TODAY = NOW.date()
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)


class Driver(Protocol):
    def know_movie(
        self, tmdb_id: int, name: str, *, year: int, release_date: date | None = None
    ) -> None: ...
    def know_show(
        self,
        tmdb_id: int,
        name: str,
        *,
        tvdb_id: int,
        seasons: Mapping[int, Sequence[date | None]],
        year: int | None = None,
        titles: Mapping[EpisodeRef, str] | None = None,
    ) -> None: ...
    def add_episodes(self, tmdb_id: int, season: int, dates: Sequence[date | None]) -> None: ...
    def offer(self, release: Release) -> None: ...
    def run_searches(self) -> None: ...
    def progress(self, ref: str, remaining_bytes: int, *, bytes_per_second: int = 0) -> None: ...
    def pause(self, ref: str) -> None: ...
    def downloaded(self, ref: str) -> None: ...
    def hold(self, ref: str, reason: str) -> None: ...
    def finish(self, ref: str) -> None: ...
    def fail(self, ref: str, reason: str) -> None: ...
    def set_trouble(self, problem: str | None) -> None: ...
    def advance(self, delta: timedelta) -> None: ...
    def disk(self) -> frozenset[str]: ...


def _fake() -> tuple[Engine, Driver]:
    fake = FakeEngine(now=NOW)
    return fake, fake


@pytest.fixture(params=[_fake], ids=["fake"])
def world(request):
    engine, driver = request.param()
    driver.know_movie(FILM.tmdb_id, "The Glass Orchard", year=2024)
    past = TODAY - timedelta(days=30)
    driver.know_show(
        SHOW.tmdb_id,
        "Harbour Lights",
        tvdb_id=9601,
        seasons={0: [past], 1: [past, past], 2: [past, TODAY + timedelta(days=7)]},
        titles={EpisodeRef(1, 1): "The Lamp Room", EpisodeRef(1, 2): "Low Tide"},
    )
    return engine, driver


def _film(guid: str = "f1", **changes) -> Release:
    release = Release(
        key=FILM,
        guid=guid,
        indexer_id=1,
        indexer="Indexer A",
        name=f"The.Glass.Orchard.2024.1080p.WEB-DL-{guid}",
        quality="WEBDL-1080p",
        size_bytes=4_000,
        age_days=2,
    )
    return replace(release, **changes)


def _episodes(season: int, *numbers: int) -> tuple[EpisodeRef, ...]:
    return tuple(EpisodeRef(season, n) for n in numbers)


def _pack(season: int, numbers: Sequence[int], guid: str) -> Release:
    return Release(
        key=SHOW,
        guid=guid,
        indexer_id=1,
        indexer="Indexer A",
        name=f"Harbour.Lights.S{season:02d}.1080p.WEB-DL-{guid}",
        quality="WEBDL-1080p",
        size_bytes=1_000 * len(numbers),
        age_days=2,
        episodes=_episodes(season, *numbers),
        season_pack=len(numbers) > 1,
    )


def _grabbed(engine: Engine, driver: Driver, release: Release) -> str:
    driver.offer(release)
    return engine.grab(release)


def _film_in_library(engine: Engine, driver: Driver) -> None:
    engine.add_title(FILM)
    driver.finish(_grabbed(engine, driver, _film()))


def _status(engine: Engine, key: TitleKey) -> TitleStatus:
    return engine.states([key])[key].status


def _seasons(engine: Engine) -> dict[int, tuple[bool, bool]]:
    """Each season of the show: (wanted, evicted)."""
    return {s.number: (s.wanted, s.evicted) for s in engine.states([SHOW])[SHOW].seasons}


def _searching(engine: Engine) -> list:
    return [item for item in engine.queue() if item.status is QueueStatus.SEARCHING]


def test_an_added_title_is_wanted_and_searched_for_and_an_untracked_one_has_no_state(world):
    engine, _ = world

    added = engine.add_title(FILM)

    assert added.outcome is AddOutcome.ADDED
    assert added.title.key == FILM and added.title.name == "The Glass Orchard"
    assert engine.states([SHOW]) == {}
    assert engine.states([FILM, SHOW])[FILM].status is TitleStatus.QUEUED
    [item] = engine.queue()
    assert (item.key, item.status, item.searching_since) == (FILM, QueueStatus.SEARCHING, NOW)


def test_adding_a_title_the_metadata_source_does_not_know_is_refused(world):
    engine, _ = world

    with pytest.raises(UnknownTitle):
        engine.add_title(TitleKey("movie", 999))
    with pytest.raises(ValueError):
        engine.add_title(FILM, frozenset({1}))


def test_adding_a_tracked_title_again_wants_the_new_seasons_and_keeps_the_title(world):
    engine, _ = world
    first = engine.add_title(SHOW, frozenset({1}))

    again = engine.add_title(SHOW, frozenset({2}))

    assert again.title == first.title and again.outcome is AddOutcome.WANTED_AGAIN
    seasons = {s.number: s.wanted for s in engine.states([SHOW])[SHOW].seasons}
    assert seasons == {0: False, 1: True, 2: True}
    assert engine.add_title(SHOW, frozenset({1})).outcome is AddOutcome.ALREADY_TRACKED


def test_a_search_grabs_the_best_takeable_release_and_says_so(world):
    engine, driver = world
    driver.offer(_film("best"))
    driver.offer(_film("second"))
    engine.add_title(FILM)

    driver.run_searches()

    [item] = engine.queue()
    assert (item.status, item.release_name) == (QueueStatus.QUEUED, _film("best").name)
    [event] = engine.events()
    assert (event.kind, event.key, event.ref) == (EventKind.GRABBED, FILM, item.ref)
    driver.progress(item.ref, remaining_bytes=1_000)
    state = engine.states([FILM])[FILM]
    assert (state.status, state.progress) == (TitleStatus.DOWNLOADING, 75)
    assert engine.queue()[0].progress == 75


def test_a_finished_download_is_imported_into_the_title_folder(world):
    engine, driver = world
    title = engine.add_title(FILM).title

    driver.finish(_grabbed(engine, driver, _film()))

    [file] = engine.files_of(FILM)
    assert file.path.startswith(title.folder + "/") and file.path in driver.disk()
    assert engine.imported_at() == {file.path: NOW}
    assert _status(engine, FILM) is TitleStatus.IN_LIBRARY
    assert engine.queue() == ()
    assert [e.kind for e in engine.events()] == [EventKind.GRABBED, EventKind.IMPORTED]


def test_a_show_with_one_wanted_season_in_and_one_missing_is_partial_with_its_season_facts(
    world,
):
    engine, driver = world
    engine.add_title(SHOW)

    driver.finish(_grabbed(engine, driver, _pack(1, [1, 2], "s1")))

    state = engine.states([SHOW])[SHOW]
    assert state.status is TitleStatus.PARTIAL
    two = next(s for s in state.seasons if s.number == 2)
    assert (two.episodes, two.aired, two.with_file, two.missing) == (2, 1, 0, 1)
    assert two.next_airing == TODAY + timedelta(days=7)
    assert len(engine.files_of(SHOW, 1)) == 2 and engine.files_of(SHOW, 2) == ()


def test_specials_are_not_wanted_until_asked_for(world):
    engine, _ = world

    engine.add_title(SHOW)

    episodes = [e for item in engine.queue() for e in item.episodes]
    assert EpisodeRef(0, 1) not in episodes
    assert EpisodeRef(1, 1) in episodes


def test_a_title_no_longer_wanted_stops_downloading_and_is_not_searched(world):
    engine, driver = world
    engine.add_title(FILM)
    _grabbed(engine, driver, _film())

    engine.set_wanted(FILM, False)

    assert engine.queue() == ()
    assert _status(engine, FILM) is TitleStatus.NOT_WANTED
    assert engine.search_now(FILM) is False


def test_eviction_returns_the_files_and_nothing_but_a_person_wants_them_again(world):
    engine, driver = world
    _film_in_library(engine, driver)
    files = engine.files_of(FILM)

    assert engine.forget_files(FILM) == files

    assert engine.files_of(FILM) == ()
    assert engine.states([FILM])[FILM].evicted
    assert engine.add_title(FILM).outcome is AddOutcome.EVICTED
    assert engine.search_now(FILM) is False
    driver.offer(_film("other"))
    driver.run_searches()
    with pytest.raises(Evicted):
        engine.grab(_film("other"))
    assert engine.queue() == ()
    assert _status(engine, FILM) is TitleStatus.NOT_WANTED


def test_a_person_redownloading_an_evicted_season_wants_and_searches_it_again(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    driver.finish(_grabbed(engine, driver, _pack(1, [1, 2], "s1")))
    engine.forget_files(SHOW, 1)

    engine.set_wanted(SHOW, True, frozenset({1}))
    driver.run_searches()

    one = next(s for s in engine.states([SHOW])[SHOW].seasons if s.number == 1)
    assert one.wanted and not one.evicted
    [item] = engine.queue()
    assert (item.status, item.episodes) == (QueueStatus.QUEUED, _episodes(1, 1, 2))


def test_an_eviction_cancels_the_downloads_of_what_it_evicts(world):
    engine, driver = world
    engine.add_title(SHOW)
    _grabbed(engine, driver, _pack(1, [1, 2], "s1"))
    keep = _grabbed(engine, driver, _pack(2, [1], "s2"))

    engine.forget_files(SHOW, 1)

    assert [item.ref for item in engine.queue() if item.status is not QueueStatus.SEARCHING] == [
        keep
    ]


def test_an_eviction_during_an_import_stops_it_before_the_file_lands(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    ref = _grabbed(engine, driver, _pack(1, [1, 2], "s1"))
    driver.downloaded(ref)

    engine.forget_files(SHOW, 1)
    driver.finish(ref)

    assert engine.files_of(SHOW) == ()
    assert driver.disk() == frozenset()
    assert EventKind.IMPORTED not in [e.kind for e in engine.events()]
    last = engine.events()[-1]
    assert (last.kind, last.ref) == (EventKind.CANCELLED, ref)


def test_a_replacement_keeps_the_old_file_until_the_new_one_is_in_place(world):
    engine, driver = world
    _film_in_library(engine, driver)
    [old] = engine.files_of(FILM)

    driver.offer(_film("broken"))
    broken = engine.grab(_film("broken"), replace_existing=True)
    driver.fail(broken, "unpack failed")
    assert engine.files_of(FILM) == (old,) and old.path in driver.disk()
    assert [e.kind for e in engine.events() if e.ref == broken][-1] is EventKind.FAILED

    driver.offer(_film("good"))
    ref = engine.grab(_film("good"), replace_existing=True)
    driver.downloaded(ref)
    assert engine.queue()[0].replaces_existing
    assert engine.files_of(FILM) == (old,) and old.path in driver.disk()
    driver.finish(ref)

    [new] = engine.files_of(FILM)
    assert new.path != old.path
    assert driver.disk() == {new.path}
    last = engine.events()[-1]
    assert (last.kind, last.ref, last.replaced) == (EventKind.IMPORTED, ref, True)


def test_a_grab_without_replace_fills_only_what_has_no_file(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    driver.finish(_grabbed(engine, driver, _pack(1, [1], "e1")))
    [kept] = engine.files_of(SHOW, 1)

    driver.finish(_grabbed(engine, driver, _pack(1, [1, 2], "s1")))

    files = engine.files_of(SHOW, 1)
    assert kept in files and len(files) == 2
    assert engine.events()[-1].episodes == _episodes(1, 2)


def test_a_grab_is_refused_when_unknown_already_running_or_nothing_needs_it(world):
    engine, driver = world
    _film_in_library(engine, driver)

    with pytest.raises(ReleaseGone):
        engine.grab(_film("never-offered"))
    driver.offer(_film("again"))
    with pytest.raises(GrabRefused):
        engine.grab(_film("again"))
    engine.grab(_film("again"), replace_existing=True)
    with pytest.raises(GrabRefused):
        engine.grab(_film("again"), replace_existing=True)


def test_a_failed_release_is_blocklisted_and_the_next_one_fetched_at_once(world):
    engine, driver = world
    driver.offer(_film("bad"))
    driver.offer(_film("next"))
    engine.add_title(FILM)
    driver.run_searches()

    driver.fail(engine.queue()[0].ref, "par repair failed")

    failed, grabbed = engine.events()[-2:]
    assert (failed.kind, failed.retrying, failed.reason) == (
        EventKind.FAILED,
        True,
        "par repair failed",
    )
    assert (grabbed.kind, grabbed.release_name) == (EventKind.GRABBED, _film("next").name)
    rejected = {r.guid: [x.kind for x in r.rejections] for r in engine.search_releases(FILM)}
    assert rejected == {"bad": [RejectionKind.BLOCKLISTED], "next": []}


def test_the_engine_gives_up_after_the_failure_cap(world):
    engine, driver = world
    for n in range(FAILURE_CAP):
        driver.offer(_film(f"r{n}"))
    engine.add_title(FILM)
    driver.run_searches()

    for _ in range(FAILURE_CAP):
        driver.fail(engine.queue()[0].ref, "bad")

    kinds = [e.kind for e in engine.events()]
    assert kinds.count(EventKind.GAVE_UP) == 1 and kinds[-1] is EventKind.GAVE_UP
    assert engine.queue()[0].status is QueueStatus.SEARCHING


def test_title_overrides_reject_refused_terms_and_dolby_vision_everywhere(world):
    engine, driver = world
    driver.offer(_film("dv", dolby_vision=True))
    driver.offer(_film("cam", name="The.Glass.Orchard.2024.HD.CAM-x"))
    driver.offer(_film("plain"))
    engine.add_title(FILM)

    overrides = Overrides(
        quality_profile_id=7, refused_terms=("hd cam",), dolby_vision_allowed=False
    )
    engine.set_overrides(FILM, overrides)
    driver.run_searches()

    assert engine.title_for("movie", tmdb_id=FILM.tmdb_id).overrides == overrides
    rejected = {r.guid: bool(r.rejections) for r in engine.search_releases(FILM)}
    assert rejected == {"dv": True, "cam": True, "plain": False}
    assert engine.queue()[0].release_name == _film("plain").name
    with pytest.raises(GrabRefused):
        engine.grab(_film("dv"), replace_existing=True)


def test_events_after_a_seq_are_the_newer_ones_in_order(world):
    engine, driver = world
    _film_in_library(engine, driver)
    first, second = engine.events()

    assert second.seq > first.seq
    assert engine.events(after=first.seq) == (second,)
    assert engine.events(after=second.seq) == ()


def test_the_calendar_lists_wanted_episodes_in_range_and_not_evicted_ones(world):
    engine, _ = world
    engine.add_title(SHOW)
    week = (TODAY, TODAY + timedelta(days=7))

    [entry] = engine.calendar(*week)
    assert (entry.key, entry.date, entry.episode) == (SHOW, week[1], EpisodeRef(2, 2))

    engine.forget_files(SHOW, 2)
    assert engine.calendar(*week) == ()


def test_a_download_counts_against_its_root_until_imported(world):
    engine, driver = world
    title = engine.add_title(FILM).title
    ref = _grabbed(engine, driver, _film())

    [(root, landings)] = engine.landing_by_disk().items()
    assert title.folder.startswith(root + "/")
    assert [(x.ref, x.folder, x.bytes) for x in landings] == [(ref, title.folder, 4_000)]

    driver.finish(ref)
    assert engine.landing_by_disk() == {}


def test_a_library_item_is_matched_by_its_folder_first_then_by_id(world):
    engine, _ = world
    show = engine.add_title(SHOW).title
    film = engine.add_title(FILM).title

    assert engine.title_for("tv", path=show.folder + "/Season 01/x.mkv") == show
    assert engine.title_for("movie", tmdb_id=999, path=film.folder) == film
    assert engine.title_for("tv", tvdb_id=9601) == show
    assert engine.title_for("tv", tvdb_id=1) is None
    assert engine.title_for("movie", path="/elsewhere/x.mkv") is None


def test_with_no_indexer_answering_the_engine_cannot_tell_and_says_so(world):
    engine, driver = world
    engine.add_title(FILM)
    driver.offer(_film())
    assert engine.can_redownload(FILM) is True

    driver.set_trouble("No indexer answered")

    assert engine.health().problems == ("No indexer answered",)
    with pytest.raises(EngineUnavailable):
        engine.can_redownload(FILM)
    with pytest.raises(EngineUnavailable):
        engine.search_releases(FILM)
    with pytest.raises(EngineUnavailable):
        engine.grab(_film())


def test_can_redownload_needs_a_takeable_release_and_ignores_eviction(world):
    engine, driver = world
    engine.add_title(SHOW)
    driver.offer(_pack(1, [1, 2], "s1"))
    engine.forget_files(SHOW, 1)

    assert engine.can_redownload(SHOW, 1) is True
    assert engine.can_redownload(SHOW, 2) is False
    engine.set_overrides(SHOW, Overrides(refused_terms=("web dl",)))
    assert engine.can_redownload(SHOW, 1) is False


def test_a_held_download_needs_attention_with_the_reason(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())

    driver.hold(ref, "The library disk is full")

    [item] = engine.queue()
    assert (item.status, item.attention) == (
        QueueStatus.NEEDS_ATTENTION,
        "The library disk is full",
    )
    assert _status(engine, FILM) is TitleStatus.NEEDS_ATTENTION


def test_a_search_that_finds_nothing_is_counted_on_the_searching_item(world):
    engine, driver = world
    engine.add_title(FILM)

    driver.run_searches()

    [item] = engine.queue()
    assert (item.searches, item.last_searched_at) == (1, NOW)
    assert engine.search_now(FILM) is True


def test_a_rejection_only_about_the_file_there_is_taken_by_a_replacement_alone(world):
    engine, driver = world
    _film_in_library(engine, driver)
    driver.offer(_film("other"))

    [_, other] = engine.search_releases(FILM)

    assert [r.kind for r in other.rejections] == [RejectionKind.EXISTING_FILE]
    assert not other.takeable() and other.takeable(replace_existing=True)
    assert engine.can_redownload(FILM) is True
    with pytest.raises(GrabRefused):
        engine.grab(other)
    engine.grab(other, replace_existing=True)


def test_a_replacement_still_refuses_a_release_rejected_for_more_than_the_file_there(world):
    engine, driver = world
    _film_in_library(engine, driver)
    driver.offer(_film("broken"))
    driver.fail(engine.grab(_film("broken"), replace_existing=True), "unpack failed")

    broken = next(r for r in engine.search_releases(FILM) if r.guid == "broken")

    assert {r.kind for r in broken.rejections} == {
        RejectionKind.BLOCKLISTED,
        RejectionKind.EXISTING_FILE,
    }
    with pytest.raises(GrabRefused):
        engine.grab(broken, replace_existing=True)


def test_a_cancelled_download_ends_and_what_it_was_for_is_searched_for_again(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())

    engine.cancel(ref)

    [item] = engine.queue()
    assert item.status is QueueStatus.SEARCHING
    assert engine.events()[-1].kind is EventKind.CANCELLED and engine.events()[-1].ref == ref
    with pytest.raises(UnknownDownload):
        engine.cancel(ref)
    with pytest.raises(UnknownDownload):
        engine.cancel(item.ref)


def test_a_download_being_imported_cannot_be_cancelled_or_retried(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())
    driver.downloaded(ref)

    with pytest.raises(AlreadyImporting):
        engine.cancel(ref)
    with pytest.raises(AlreadyImporting):
        engine.retry(ref)


def test_a_retried_replacement_blocklists_its_release_and_fetches_the_next_in_its_place(world):
    engine, driver = world
    _film_in_library(engine, driver)
    driver.offer(_film("first"))
    driver.offer(_film("second"))
    ref = engine.grab(_film("first"), replace_existing=True)

    new = engine.retry(ref)

    [item] = engine.queue()
    assert (item.ref, item.release_name, item.replaces_existing) == (
        new,
        _film("second").name,
        True,
    )
    first = next(r for r in engine.search_releases(FILM) if r.guid == "first")
    assert RejectionKind.BLOCKLISTED in {r.kind for r in first.rejections}
    assert [e.kind for e in engine.events() if e.ref == ref][-1] is EventKind.CANCELLED


def test_a_retry_with_nothing_else_offered_leaves_it_searching_and_is_not_a_failure(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())

    assert engine.retry(ref) is None

    [item] = engine.queue()
    assert item.status is QueueStatus.SEARCHING
    assert EventKind.FAILED not in [e.kind for e in engine.events()]


def test_a_paused_download_is_listed_paused_until_resumed(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())
    driver.pause(ref)
    assert engine.queue()[0].status is QueueStatus.PAUSED

    assert engine.resume(ref) is True

    assert engine.queue()[0].status is not QueueStatus.PAUSED
    assert engine.resume(ref) is False
    with pytest.raises(UnknownDownload):
        engine.resume("dl-none")


def test_a_queued_download_carries_what_the_downloads_page_shows(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    ref = _grabbed(engine, driver, _pack(1, [1, 2], "s1"))
    driver.advance(timedelta(minutes=5))

    driver.progress(ref, remaining_bytes=1_500, bytes_per_second=100)

    [item] = engine.queue()
    assert item.episode_titles == ("The Lamp Room", "Low Tide")
    assert (item.added_at, item.bytes_per_second, item.seconds_left) == (NOW, 100, 15)


def test_each_season_is_searched_for_since_it_was_asked_for(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    driver.run_searches()
    driver.advance(timedelta(days=3))

    engine.add_title(SHOW, frozenset({2}))

    by_season = {i.episodes[0].season: i for i in _searching(engine)}
    assert (by_season[1].searching_since, by_season[1].searches) == (NOW, 1)
    assert (by_season[2].searching_since, by_season[2].searches) == (NOW + timedelta(days=3), 0)


def test_a_season_no_longer_wanted_and_asked_for_again_is_searched_for_from_then(world):
    engine, driver = world
    engine.add_title(FILM)
    engine.set_wanted(FILM, False)
    driver.advance(timedelta(days=3))

    engine.add_title(FILM)

    [item] = _searching(engine)
    assert item.searching_since == NOW + timedelta(days=3)


def test_a_show_added_whole_wants_the_seasons_added_later(world):
    engine, driver = world
    engine.add_title(SHOW)

    driver.add_episodes(SHOW.tmdb_id, 3, [TODAY])

    assert _seasons(engine)[3] == (True, False)


def test_a_wholly_evicted_show_wants_nothing_added_later_until_a_person_wants_it_all(world):
    engine, driver = world
    engine.add_title(SHOW)
    engine.forget_files(SHOW)
    engine.set_wanted(SHOW, True, frozenset({1}))

    driver.add_episodes(SHOW.tmdb_id, 3, [TODAY])
    driver.add_episodes(SHOW.tmdb_id, 2, [TODAY])

    assert _seasons(engine)[3] == (False, True)
    assert engine.add_title(SHOW).outcome is AddOutcome.EVICTED
    assert _seasons(engine)[3] == (False, True)
    assert {e.season for i in _searching(engine) for e in i.episodes} == {1}
    driver.offer(_pack(3, [1], "s3"))
    with pytest.raises(Evicted):
        engine.grab(_pack(3, [1], "s3"))

    engine.set_wanted(SHOW, True)
    assert _seasons(engine)[3] == (True, False)


def test_specials_added_after_a_whole_show_eviction_stay_evicted(world):
    engine, driver = world
    plain = TitleKey("tv", 602)
    driver.know_show(plain.tmdb_id, "Quiet Meridian", tvdb_id=9602, seasons={1: [TODAY]})
    engine.add_title(plain)
    engine.forget_files(plain)

    driver.add_episodes(plain.tmdb_id, 0, [TODAY])

    assert engine.add_title(plain, frozenset({0})).outcome is AddOutcome.EVICTED
    driver.offer(replace(_pack(0, [1], "sp"), key=plain))
    with pytest.raises(Evicted):
        engine.grab(replace(_pack(0, [1], "sp"), key=plain))


def test_adding_an_evicted_season_with_a_new_one_wants_the_new_one_and_says_evicted(world):
    engine, _ = world
    engine.add_title(SHOW, frozenset({1}))
    engine.forget_files(SHOW, 1)

    added = engine.add_title(SHOW, frozenset({1, 2}))

    assert added.outcome is AddOutcome.EVICTED
    assert (_seasons(engine)[1], _seasons(engine)[2]) == ((False, True), (True, False))


def test_events_older_than_the_kept_window_are_dropped_and_seq_keeps_rising(world):
    engine, driver = world
    _film_in_library(engine, driver)
    last_seq = engine.events()[-1].seq
    driver.advance(EVENTS_KEPT + timedelta(days=1))
    assert engine.events() == ()

    driver.offer(_film("newer"))
    engine.grab(_film("newer"), replace_existing=True)

    [event] = engine.events()
    assert event.kind is EventKind.GRABBED and event.seq > last_seq


def _kinds_of(engine: Engine, ref: str) -> list[EventKind]:
    return [e.kind for e in engine.events() if e.ref == ref]


def test_a_title_no_longer_wanted_ends_its_active_download_with_one_cancelled_event(world):
    engine, driver = world
    engine.add_title(FILM)
    ref = _grabbed(engine, driver, _film())

    engine.set_wanted(FILM, False)

    assert _kinds_of(engine, ref) == [EventKind.GRABBED, EventKind.CANCELLED]


def test_an_eviction_ends_its_active_download_with_one_cancelled_event(world):
    engine, driver = world
    _film_in_library(engine, driver)
    ref = engine.grab(_offered(driver, _film("up")), replace_existing=True)

    engine.forget_files(FILM)

    assert _kinds_of(engine, ref) == [EventKind.GRABBED, EventKind.CANCELLED]


def _offered(driver: Driver, release: Release) -> Release:
    driver.offer(release)
    return release


def test_failed_replacements_do_not_count_toward_the_failure_cap(world):
    engine, driver = world
    _film_in_library(engine, driver)

    for n in range(FAILURE_CAP):
        ref = engine.grab(_offered(driver, _film(f"swap{n}")), replace_existing=True)
        driver.fail(ref, "unpack failed")

    assert EventKind.GAVE_UP not in [e.kind for e in engine.events()]


def test_a_failure_past_the_cap_grabs_nothing_in_its_place(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1}))
    other = _grabbed(engine, driver, _pack(1, [2], "e2"))
    for n in range(FAILURE_CAP):
        driver.fail(_grabbed(engine, driver, _pack(1, [1], f"e1-{n}")), "bad")
    driver.offer(_pack(1, [2], "spare"))

    driver.fail(other, "bad")

    assert all(item.status is QueueStatus.SEARCHING for item in engine.queue())


def test_a_failure_for_another_season_grabs_nothing_for_one_that_gave_up(world):
    engine, driver = world
    engine.add_title(SHOW, frozenset({1, 2}))
    other = _grabbed(engine, driver, _pack(2, [1], "s2"))
    for n in range(FAILURE_CAP):
        driver.fail(_grabbed(engine, driver, _pack(1, [1, 2], f"s1-{n}")), "bad")
    driver.offer(_pack(1, [1, 2], "spare"))

    driver.fail(other, "bad")

    assert all(item.status is QueueStatus.SEARCHING for item in engine.queue())
