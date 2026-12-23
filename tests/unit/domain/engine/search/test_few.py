"""A long show that is asked for: what is judged again after a failure, how many of it are fetched
at a time, and what becomes of a release group whose posts fail."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import timedelta

import pytest

from mediaman.domain.engine import failures, news_server, state
from mediaman.domain.engine.api import EpisodeRef, GrabRefused
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.specs import evaluate
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab.grabber import GONE, SUSPECT, Grabber
from mediaman.domain.engine.grab.nzb_fetch import HostPacer
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.live import actions
from mediaman.domain.engine.live import engine as live_engine
from mediaman.domain.engine.search import few, runner
from mediaman.domain.engine.search.context import load_context
from tests.helpers.import_steps import begin_step

from .everyday_home import NOW, Home, _file, post
from .test_further import START, _Indexer, world  # noqa: F401


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


def _copy(season: int, episode: int, group: str, *, gb: float = 1.5, hours: float = 300):
    name = f"Example.Show.S{season:02d}E{episode:02d}.1080p.WEB-DL.x264-{group}"
    return post(name, gb=gb, hours=hours)


def _judged(monkeypatch) -> list[str]:
    """The names judged from here on."""
    names: list[str] = []
    build = runner.build_candidate

    def counting(item, ctx, **kwargs):
        names.append(item.title)
        return build(item, ctx, **kwargs)

    monkeypatch.setattr(runner, "build_candidate", counting)
    return names


# --- After a failure ---------------------------------------------------------


def test_a_failed_download_has_only_its_own_season_judged_again(home, monkeypatch):
    posts = [
        _copy(s, e, group, gb=gb)
        for s in (1, 2, 3)
        for e in (1, 2)
        for group, gb in (("ALPHA", 2.0), ("BRAVO", 1.8))
    ]
    home.indexer(*posts)
    show = home.show(episodes=tuple((s, e) for s in (1, 2, 3) for e in (1, 2)))
    home.press(Unit("tv", show, 1))
    judged = _judged(monkeypatch)

    failed = home.client.sent[-1]
    home.fail()

    assert sorted(judged) == sorted(p.name for p in posts if ".S01E" in p.name)
    assert home.client.sent[-1] == failed.replace("ALPHA", "BRAVO")


def test_a_release_that_numbers_the_season_as_the_scene_does_is_still_judged(home):
    indexer = home.indexer(_copy(2, 1, "ALPHA", gb=2.0), _copy(2, 1, "BRAVO", gb=1.8))
    show = home.show(episodes=((1, 1),), episode={"scene_season": 2, "scene_episode": 1})
    home.press(Unit("tv", show, 1))

    home.fail()

    assert [n.rsplit("-", 1)[-1] for n in home.client.sent] == ["ALPHA", "BRAVO"]
    # From what was kept: left out of that, only another search would have found it.
    assert indexer.searched == 1


# --- A few at a time ---------------------------------------------------------


def _season(season: int, count: int, group: str = "ALPHA", *, gb: float = 1.5, hours: float = 300):
    return [_copy(season, e, group, gb=gb, hours=hours) for e in range(1, count + 1)]


def _episodes(*seasons: tuple[int, int]) -> tuple[tuple[int, int], ...]:
    return tuple((s, e) for s, count in seasons for e in range(1, count + 1))


def _under_way(home) -> list[str]:
    return [
        r[0]
        for r in home.conn.execute(
            "SELECT release_title FROM engine_grabs"
            " WHERE state IN ('sending', 'queued', 'downloading') ORDER BY id"
        )
    ]


def _all_arrive(home, together: int = 1) -> int:
    """Each download comes in turn, or *together* at once; the most that were ever under way."""
    most = len(_under_way(home))
    while home.arrive(together):
        most = max(most, len(_under_way(home)))
    return most


def _files(home) -> int:
    return home.conn.execute("SELECT COUNT(file_id) FROM engine_episodes").fetchone()[0]


def _places(names) -> list[str]:
    """Each name's season and episode, as "S01E02"."""
    return [name.split(".")[2] for name in names]


def _hold(home) -> None:
    """No search starts on a thread of its own: the test runs them."""
    home.parts[0]._start_now = lambda job_id: None


def test_four_of_a_title_are_fetched_at_a_time_and_the_rest_waits_its_turn(home):
    indexer = home.indexer(*(p for s in (1, 2, 3) for p in _season(s, 5)))
    show = home.show(episodes=_episodes((1, 5), (2, 5), (3, 5)))
    for season in (1, 2, 3):
        home.press(Unit("tv", show, season))
        home.now += timedelta(seconds=1)

    assert _places(_under_way(home)) == ["S01E01", "S01E02", "S01E03", "S01E04"]
    # The rest of a season partly sent, and one whose search has yet to be made: neither is
    # looked for, has failed or was searched for in vain.
    for season in (1, 2, 3):
        told = search_state.search_progress(home.conn, Unit("tv", show, season))
        assert (told.in_line, told.looking, told.outcome) == (True, False, "in_line")
    assert planner.due_searches(home.conn, home.now + timedelta(hours=1)) == []

    assert _all_arrive(home) == 4
    assert _files(home) == 15
    assert _places(home.client.sent) == sorted(_places(home.client.sent))
    assert indexer.searched == 3


def test_gaps_searched_for_without_a_press_are_held_to_four_too_and_outlast_a_restart(home):
    home.indexer(*(p for s in (1, 2, 3) for p in _season(s, 5)))
    home.show(episodes=_episodes((1, 5), (2, 5), (3, 5)))
    home.search_due()
    assert len(_under_way(home)) == 4
    home.arrive()

    home.close()
    home._parts = None
    home.run_waiting()
    assert len(_under_way(home)) == 4

    assert _all_arrive(home) == 4
    assert _files(home) == 15
    assert len(home.client.sent) == 15


def test_a_season_pack_counts_as_one_of_the_four(home):
    home.indexer(
        *(
            post(f"Example.Show.S{s:02d}.1080p.WEB-DL.x264-ALPHA", gb=3, hours=300)
            for s in range(1, 7)
        )
    )
    show = home.show(episodes=_episodes(*((s, 2) for s in range(1, 7))))
    for season in range(1, 7):
        home.press(Unit("tv", show, season))
        home.now += timedelta(seconds=1)

    assert len(_under_way(home)) == 4
    assert _all_arrive(home) == 4
    assert _files(home) == 12
    assert len(home.client.sent) == 6


def test_what_waits_is_sent_when_a_download_fails_or_is_stopped(home):
    home.indexer(*_season(1, 8))
    show = home.show(episodes=_episodes((1, 8)))
    home.press(Unit("tv", show, 1))

    home.fail()  # with no other copy to take its place
    assert _places(home.client.sent[4:]) == ["S01E05"]

    (grab,) = home.conn.execute("SELECT MIN(id) FROM engine_grabs").fetchone()
    state.set_grab_state(home.conn, grab, "cancelled", home.now.isoformat())
    home.run_waiting()
    # What was stopped stays wanted, so the place may go to it again.
    assert (len(home.client.sent), len(_under_way(home))) == (6, 4)


def test_a_title_of_200_episodes_with_no_season_numbers_comes_whole(home):
    posts = [
        post(f"[ALPHA] Example Show - {n:03d} [WEB-DL 1080p]", hours=300) for n in range(1, 201)
    ]
    home.indexer(*posts)
    show = home.show(episodes=(), series_type="anime")
    for n in range(1, 201):
        store.add_episode(
            home.conn, show, 1, n, absolute_number=n, air_date_utc="2024-01-01T00:00:00+00:00"
        )

    home.press(Unit("tv", show, 1))

    assert len(_under_way(home)) == 4
    # Four at once: each pass judges all 200 releases, and 196 of them take 16 seconds.
    assert _all_arrive(home, together=4) == 4
    assert _files(home) == 200
    assert len(home.client.sent) == 200


def test_what_waits_its_turn_outlasts_a_restart(home):
    indexer = home.indexer(*_season(1, 6), *_season(2, 6))
    show = home.show(episodes=_episodes((1, 6), (2, 6)))
    for season in (1, 2):
        home.press(Unit("tv", show, season))
    home.arrive()

    home.close()
    home._parts = None
    waiting = home.conn.execute(
        "SELECT reason FROM engine_search_jobs WHERE finished_at IS NULL"
    ).fetchall()
    assert [r[0] for r in waiting] == ["press", "press"]
    searched = indexer.searched

    assert _all_arrive(home) == 4
    assert _files(home) == 12
    # What was found is forgotten with the process: each season is asked for once more.
    assert indexer.searched == searched + 2


def test_two_searches_cannot_both_take_the_last_place(home, monkeypatch):
    home.indexer(*_season(1, 6))
    show = home.show(episodes=_episodes((1, 6)))
    unit = Unit("tv", show, 1)
    home.press(unit)
    home.arrive()
    home.conn.execute("DELETE FROM engine_search_jobs")
    home.conn.execute("DELETE FROM engine_grabs WHERE id = (SELECT MAX(id) FROM engine_grabs)")
    home.conn.commit()
    assert len(_under_way(home)) == 3

    ctx = load_context(home.conn, unit, home.now)
    held = {r[0] for r in home.conn.execute("SELECT episode_id FROM engine_grab_items")}
    last_two = [
        c
        for c in (build_candidate(n, ctx) for n in home.indexers[0]._posted())
        if not held.intersection(c.episode_ids)
    ]
    assert len(last_two) == 2
    # With a connection of each thread's own.
    grabber = Grabber(
        home.client,
        home.slots,
        home.status,
        pacer=HostPacer(clock=lambda: 0.0, sleep=lambda _s: None),
        clock=home.clock,
    )
    # Both have passed every look made before the write lock when they ask for it.
    both = threading.Barrier(2)
    begin = state.begin_grab

    def meet(conn, **kwargs):
        both.wait(5)
        return begin(conn, **kwargs)

    monkeypatch.setattr(state, "begin_grab", meet)
    ended = []

    # Judged here: the context reads what it is asked for on the thread that loaded it.
    verdicts = [evaluate(c, ctx, blocklisted=False, free_bytes=None) for c in last_two]

    def grab(verdict):
        wanted = few.gate(unit, lambda _conn: True, ahead=False)
        try:
            grabber.grab(verdict, ctx, origin="backlog", still_wanted=wanted)
            ended.append("sent")
        except GrabRefused:
            ended.append("refused")
        except few.FewFirst:
            ended.append("in line")

    threads = [threading.Thread(target=grab, args=(v,)) for v in verdicts]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert sorted(ended) == ["in line", "sent"]
    assert len(_under_way(home)) == 4


def test_a_download_not_yet_filed_keeps_its_place_and_one_held_does_not(home):
    home.indexer(*_season(1, 12))
    show = home.show(episodes=_episodes((1, 12)))
    home.press(Unit("tv", show, 1))

    for step in ("downloading", "completed"):
        for (grab,) in home.conn.execute("SELECT id FROM engine_grabs").fetchall():
            state.set_grab_state(home.conn, grab, step, home.now.isoformat())
    home.run_waiting()
    assert len(home.client.sent) == 4

    for (grab,) in home.conn.execute("SELECT id FROM engine_grabs").fetchall():
        state.set_grab_state(home.conn, grab, "held", home.now.isoformat())
    home.run_waiting()
    assert len(home.client.sent) == 8


@pytest.mark.parametrize(
    ("steps", "freed"),
    [(("planned",), 4), (("recorded", "planned"), 4), (("transferring", "planned"), 0)],
    ids=["waits to go in", "waits to delete the old file", "being copied"],
)
def test_an_import_that_waits_for_a_viewer_holds_no_place(home, steps, freed):
    home.indexer(*_season(1, 12))
    show = home.show(episodes=_episodes((1, 12)))
    home.press(Unit("tv", show, 1))
    now = home.now.isoformat()
    for (grab,) in home.conn.execute("SELECT id FROM engine_grabs").fetchall():
        for to in ("downloading", "completed", "importing"):
            state.set_grab_state(home.conn, grab, to, now)
        for n, step in enumerate(steps):
            made = begin_step(home.conn, grab, f"{grab}-{n}.mkv", now)
            home.conn.execute("UPDATE engine_import_steps SET step = ? WHERE id = ?", (step, made))
            home.conn.commit()

    home.run_waiting()

    assert len(home.client.sent) == 4 + freed


def _all_fail(home) -> None:
    for _ in range(100):
        if not _under_way(home):
            return
        _failed(home, _under_way(home)[0])
    raise AssertionError("still fetching after 100 failures")


@pytest.mark.parametrize("pressed", [True, False], ids=["pressed", "by itself"])
def test_a_season_that_gave_up_has_nothing_more_sent_from_the_line(home, pressed):
    indexer = home.indexer(*_season(1, 30))
    show = home.show(episodes=_episodes((1, 30)))
    unit = Unit("tv", show, 1)
    _hold(home)
    if pressed:
        home.parts[0].run_job(home.parts[0].press(unit))
    else:
        home.search_due()

    _all_fail(home)
    # A search for each failed episode that had no other copy, until the season gave up: the
    # place of the failure that made it give up is not filled.
    assert len(home.client.sent) == 11
    assert indexer.searched <= state.FAILURE_CAP

    searched = indexer.searched
    home.now += timedelta(days=8)
    assert home.search_due() == 1  # the weekly look still comes
    _all_fail(home)
    assert (len(home.client.sent), indexer.searched - searched) == (15, 1)


def test_a_season_with_two_copies_of_each_stops_once_it_gave_up(home):
    indexer = home.indexer(*_season(1, 20, gb=2.0), *_season(1, 20, "BRAVO", gb=1.8))
    show = home.show(episodes=_episodes((1, 20)))
    _hold(home)
    home.parts[0].run_job(home.parts[0].press(Unit("tv", show, 1)))

    _all_fail(home)

    assert len(home.client.sent) <= 4 + state.FAILURE_CAP
    assert indexer.searched <= state.FAILURE_CAP


def test_each_press_of_a_season_gives_up_again(home):
    groups = ("ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO")
    home.indexer(*(p for n, g in enumerate(groups) for p in _season(1, 20, g, gb=2.0 - n / 10)))
    show = home.show(episodes=_episodes((1, 20)))
    unit = Unit("tv", show, 1)
    _hold(home)

    sent = []
    for first in (frozenset(), frozenset(), frozenset({EpisodeRef(1, 15)})):
        home.now += timedelta(minutes=1)
        before = len(home.client.sent)
        home.parts[0].run_job(home.parts[0].press(unit, first=first))
        _all_fail(home)
        sent.append(len(home.client.sent) - before)

    # Four, and a next copy for each failure before the eighth, at which it gives up.
    assert sent == [11, 11, 11]
    assert _places(home.client.sent[before:])[0] == "S01E15"


# --- What a person asked for is not held --------------------------------------


def test_another_copy_of_a_file_is_sent_while_the_title_is_full(home):
    old = "Example.Show.S01E01.1080p.WEB-DL.x264-OLD"
    home.indexer(_copy(1, 1, "BRAVO"), *_season(2, 6))
    show = home.show(episodes=_episodes((1, 1), (2, 6)))
    (there,) = home.conn.execute(
        "SELECT id FROM engine_episodes WHERE season_number = 1"
    ).fetchone()
    store.add_episode_file(home.conn, there, f"{old}.mkv", NOW.isoformat(), **_file(old))
    home.conn.commit()
    home.press(Unit("tv", show, 2))
    assert len(_under_way(home)) == 4
    _hold(home)

    home.parts[0].retry_later(Unit("tv", show, 1), frozenset({there}))
    home.run_waiting()

    assert _places(_under_way(home))[4:] == ["S01E01"]


def test_another_copy_not_yet_known_is_searched_for_while_the_title_is_full(home):
    old = "Example.Show.S01E01.1080p.WEB-DL.x264-OLD"
    indexer = home.indexer(*_season(1, 7)[1:])
    show = home.show(episodes=_episodes((1, 7)))
    (there,) = home.conn.execute("SELECT MIN(id) FROM engine_episodes").fetchone()
    store.add_episode_file(home.conn, there, f"{old}.mkv", NOW.isoformat(), **_file(old))
    home.conn.commit()
    home.press(Unit("tv", show, 1))
    _hold(home)
    indexer.posts.append(_copy(1, 1, "BRAVO"))

    home.parts[0].retry_later(Unit("tv", show, 1), frozenset({there}))
    home.run_waiting()

    assert _places(_under_way(home))[4:] == ["S01E01"]


def test_the_next_copy_of_a_failed_download_is_sent_though_its_place_was_taken(home):
    home.indexer(*_season(1, 8, gb=2.0), *_season(1, 8, "BRAVO", gb=1.8), *_season(2, 4))
    home.show(episodes=_episodes((1, 8), (2, 4)))
    home.search_due()  # nobody pressed: nothing of it is a person's
    failed = home.client.sent[-1]
    (grab,) = home.conn.execute("SELECT MAX(id) FROM engine_grabs").fetchone()
    state.set_grab_state(home.conn, grab, "downloading", home.now.isoformat())

    def after_the_tick(unit):
        home.run_waiting()  # which gives the freed place to what waits: the other season
        home.parts[0].retry_next(unit, asked=False)

    runner.failures.release_failed(
        home.conn, grab, "failed", now=home.now.isoformat(), next_release=after_the_tick
    )

    assert _places(home.client.sent[4:]) == ["S02E01", "S01E04"]
    assert home.client.sent[-1] == failed.replace("ALPHA", "BRAVO")


def test_a_pressed_episode_goes_at_once_to_its_last_copy_while_the_title_is_full(home):
    home.indexer(*_season(1, 8, gb=2.0), *_season(1, 8, "BRAVO", gb=1.8))
    show = home.show(episodes=_episodes((1, 8)))
    unit = Unit("tv", show, 1)
    home.press(unit)
    grab = home.parts[2].grab

    def refusing(verdict, *args, **kwargs):
        if verdict.candidate.name == _copy(1, 7, "ALPHA").name:
            raise GrabRefused("refused")
        return grab(verdict, *args, **kwargs)

    home.parts[2].grab = refusing
    _hold(home)

    home.parts[0].run_job(home.parts[0].press(unit, first=frozenset({EpisodeRef(1, 7)})))

    assert home.client.sent[4:] == [_copy(1, 7, "BRAVO").name]


def test_a_pressed_episodes_second_copy_goes_before_the_rest_of_its_season(home):
    home.indexer(*_season(1, 8, gb=2.0), *_season(1, 8, "BRAVO", gb=1.8))
    show = home.show(episodes=_episodes((1, 8)))
    grab = home.parts[2].grab

    def refusing(verdict, *args, **kwargs):
        if verdict.candidate.name == _copy(1, 7, "ALPHA").name:
            raise GrabRefused("refused")
        return grab(verdict, *args, **kwargs)

    home.parts[2].grab = refusing
    _hold(home)

    job = home.parts[0].press(Unit("tv", show, 1), first=frozenset({EpisodeRef(1, 7)}))
    home.parts[0].run_job(job)

    assert _places(home.client.sent) == ["S01E07", "S01E01", "S01E02", "S01E03"]


def test_a_failed_download_with_no_copy_in_hand_is_searched_for_though_others_wait(home):
    indexer = home.indexer(*_season(1, 8))
    home.show(episodes=_episodes((1, 8)))
    home.search_due()
    _hold(home)
    indexer.posts.append(_copy(1, 2, "BRAVO"))

    _failed(home, home.client.sent[1])

    assert _copy(1, 2, "BRAVO").name in home.client.sent


def test_another_copy_posted_since_is_searched_for_though_others_wait(home):
    indexer = home.indexer(*_season(1, 8))
    show = home.show(episodes=_episodes((1, 8)))
    unit = Unit("tv", show, 1)
    home.press(unit)
    _hold(home)
    indexer.posts.append(_copy(1, 2, "BRAVO"))
    grab = _latest_grab(home, home.client.sent[1])["id"]
    row, now = state.get_grab(home.conn, grab), home.now.isoformat()
    state.add_blocklist(
        home.conn, "tv", show, row["release_title"], now, guid=row["guid"],
        indexer_id=row["indexer_id"], reason=state.TRIED_ANOTHER,
    )  # fmt: skip
    state.set_grab_state(home.conn, grab, "cancelled", now, error=state.TRIED_ANOTHER)

    home.parts[0].retry_later(unit, frozenset())
    home.run_waiting()

    assert _copy(1, 2, "BRAVO").name in home.client.sent


def test_a_pressed_episode_not_among_the_finds_is_searched_for(home, monkeypatch):
    indexer = home.indexer(*_season(1, 8))
    show = home.show(episodes=_episodes((1, 12)))
    unit = Unit("tv", show, 1)
    home.press(unit)
    _hold(home)
    indexer.posts.append(_copy(1, 11, "BRAVO"))
    with monkeypatch.context() as patch:
        patch.setattr(home, "run_waiting", lambda: None)
        home.arrive()  # its place is free until the next tick

    home.parts[0].run_job(home.parts[0].press(unit, first=frozenset({EpisodeRef(1, 11)})))

    assert _copy(1, 11, "BRAVO").name in home.client.sent


def test_the_feed_sends_four_and_queues_a_search_for_the_rest(home):
    indexer = home.indexer(post("Filler.S01E01.1080p.WEB-DL.x264-ALPHA", hours=5))
    show = home.show(episodes=_episodes((1, 8)), aired=NOW)
    _hold(home)
    home.parts[1].poll()  # from here on the feed's posts are new
    indexer.posts += _season(1, 8, hours=-0.1)
    home.now += timedelta(minutes=30)

    home.parts[1].poll()

    assert len(_under_way(home)) == 4
    told = search_state.search_progress(home.conn, Unit("tv", show, 1))
    assert (told.in_line, told.looking) == (True, False)
    assert _all_arrive(home) == 4
    assert _files(home) == 8


def test_the_sweep_passes_a_title_that_is_full_and_goes_on_with_the_others(home):
    low = {1: "Example.Show.S01E01.720p.HDTV.x264-OLD"}
    home.indexer(*_season(2, 8))
    long = home.show(episodes=_episodes((1, 1), (2, 8)))
    (there,) = home.conn.execute(
        "SELECT id FROM engine_episodes WHERE season_number = 1"
    ).fetchone()
    store.add_episode_file(home.conn, there, "old.mkv", NOW.isoformat(), **_file(low[1]))
    other = home.show("Other Show", episodes=((1, 1),), have=low)
    home.conn.commit()
    now = home.now.isoformat()
    # One queued before the title was full.
    early = search_state.enqueue(home.conn, Unit("tv", long, 1), "cutoff", now)
    home.press(Unit("tv", long, 2))

    home.run_waiting()

    (outcome,) = home.conn.execute(
        "SELECT outcome FROM engine_search_jobs WHERE id = ?", (early,)
    ).fetchone()
    assert outcome == "held_back"
    assert [d.unit for d in planner.due_searches(home.conn, home.now) if d.reason == "cutoff"] == [
        Unit("tv", other, 1)
    ]


def test_what_waits_its_turn_asks_no_indexer_and_is_not_paced(home):
    indexer = home.indexer(*_season(1, 6), daily_query_limit=100)
    home.show(episodes=_episodes((1, 6)))
    home.search_due()
    assert len(_under_way(home)) == 4
    # The part of the day's queries the backlog may have used by now is used up.
    for _ in range(60):
        home.status.begin_query(indexer.id, query_limit=None, grab_limit=None)
    searched = indexer.searched

    home.arrive()

    assert len(home.client.sent) == 5
    assert indexer.searched == searched


def test_a_stopped_show_has_nothing_more_fetched(home):
    home.indexer(*_season(1, 8))
    show = home.show(episodes=_episodes((1, 8)))
    home.press(Unit("tv", show, 1))

    live_engine._close_waiting(home.conn, Unit("tv", show, None), None, home.now)

    _all_arrive(home)
    assert len(home.client.sent) == 4


def test_a_full_title_does_not_take_the_turn_an_indexer_owes_the_others(home):
    indexer = home.indexer(*_season(1, 6), daily_query_limit=1000)
    long = home.show(episodes=_episodes((1, 6), (2, 1)))
    other = home.show("Other Show", episodes=((1, 1),))
    home.press(Unit("tv", long, 1))
    for minute, unit in enumerate((Unit("tv", long, 2), Unit("tv", other, 1))):
        at = (home.now + timedelta(minutes=minute)).isoformat()
        search_state.note_turns(home.conn, unit, at, asked=(), missed=(indexer.id,))

    home.run_waiting()

    assert search_state.search_progress(home.conn, Unit("tv", other, 1)).searches == 1
    assert not search_state.backlog_waits(home.conn, indexer.id)  # nothing that will ask waits


# --- What a person stopped ---------------------------------------------------


def _latest_grab(home, name: str):
    return home.conn.execute(
        "SELECT id, tracking_id FROM engine_grabs WHERE release_title = ? ORDER BY id DESC", (name,)
    ).fetchone()


def _deleted_in_the_client(home, name: str) -> None:
    home.now += timedelta(minutes=1)
    assert failures.job_deleted(home.conn, _latest_grab(home, name)["id"], now=home.now.isoformat())


def _cancelled(home, name: str) -> None:
    home.now += timedelta(minutes=1)
    ref = _latest_grab(home, name)["tracking_id"]
    actions.cancel(home.conn, "on", ref, now=home.now, client=None, mapper=PathMapper(()))


def _restart(home) -> None:
    home.close()
    home._parts = None
    _hold(home)


def _failed(home, name: str) -> None:
    """The latest download of *name* comes to nothing."""
    home.now += timedelta(minutes=5)
    grab = _latest_grab(home, name)["id"]
    state.set_grab_state(home.conn, grab, "downloading", home.now.isoformat())
    failures.release_failed(
        home.conn,
        grab,
        "the download failed",
        now=home.now.isoformat(),
        next_release=lambda unit: home.parts[0].retry_next(unit, asked=False),
    )
    home.run_waiting()


@pytest.mark.parametrize("stop", [_deleted_in_the_client, _cancelled])
@pytest.mark.parametrize("restarted", [False, True], ids=["running", "restarted"])
@pytest.mark.parametrize("pressed", [True, False], ids=["pressed", "by itself"])
def test_a_stopped_download_is_not_sent_again_from_the_line(home, stop, restarted, pressed):
    home.indexer(*_season(1, 8), *_season(1, 8, "BRAVO", gb=1.4))
    show = home.show(episodes=_episodes((1, 8)))
    if pressed:
        home.press(Unit("tv", show, 1))
    else:
        home.search_due()
    first = home.client.sent[0]

    stop(home, first)
    if restarted:
        _restart(home)
    home.run_waiting()

    # Its place goes to the next one waiting; neither it nor another copy of it comes back.
    assert _places(home.client.sent[4:]) == ["S01E05"]
    _all_arrive(home)
    assert _places(home.client.sent[4:]) == ["S01E05", "S01E06", "S01E07", "S01E08"]
    # The next planned search looks for it again, as it did before there was a line.
    home.now += timedelta(days=2)
    home.search_due()
    assert _places(home.client.sent[8:]) == ["S01E01"]


def test_stopped_episodes_wait_their_turn_when_their_season_is_pressed_again(home):
    home.indexer(*_season(1, 12))
    show = home.show(episodes=_episodes((1, 12)))
    unit = Unit("tv", show, 1)
    home.press(unit)
    _hold(home)
    for name in list(home.client.sent[:3]):
        _deleted_in_the_client(home, name)
        home.run_waiting()

    home.now += timedelta(minutes=1)
    home.parts[0].run_job(home.parts[0].press(unit))
    assert len(_under_way(home)) == 4

    _restart(home)
    assert _all_arrive(home) == 4
    assert _files(home) == 12


def test_a_stopped_season_pack_is_not_sent_again_from_the_line(home):
    packs = [
        post(f"Example.Show.S{s:02d}.1080p.WEB-DL.x264-ALPHA", gb=3, hours=300) for s in (1, 2)
    ]
    home.indexer(*packs, *_season(3, 5))
    show = home.show(episodes=_episodes((1, 2), (2, 2), (3, 5)))
    for season in (1, 2, 3):
        home.press(Unit("tv", show, season))
        home.now += timedelta(seconds=1)
    assert len(_under_way(home)) == 4
    home.press(Unit("tv", show, 1))  # pressed again while it comes: a search of it waits
    home.now += timedelta(seconds=1)

    _deleted_in_the_client(home, packs[0].name)
    _restart(home)
    home.run_waiting()
    _all_arrive(home)

    assert home.client.sent.count(packs[0].name) == 1


def test_a_stopped_download_leaves_its_place_free_where_nothing_else_is_missing(home):
    home.indexer(*_season(1, 4))
    show = home.show(episodes=_episodes((1, 4)))
    home.press(Unit("tv", show, 1))
    home.press(Unit("tv", show, 1))  # a search of it waits, with nothing else to take

    _deleted_in_the_client(home, home.client.sent[0])
    home.run_waiting()

    assert len(home.client.sent) == 4


def test_a_failure_after_a_stop_does_not_bring_the_stopped_one_back(home):
    home.indexer(*_season(1, 8), *_season(1, 8, "BRAVO", gb=1.4))
    home.show(episodes=_episodes((1, 8)))
    home.search_due()
    _cancelled(home, home.client.sent[0])

    home.fail()  # its own next copy follows, and the freed place is not the stopped one's

    assert "S01E01" not in _places(home.client.sent[4:])


def test_a_stopped_episode_stays_away_though_others_are_stopped_and_fail_later(home):
    home.indexer(*_season(1, 12))
    show = home.show(episodes=_episodes((1, 12)))
    home.press(Unit("tv", show, 1))
    _hold(home)
    for name in list(home.client.sent[:2]):
        _deleted_in_the_client(home, name)
        home.run_waiting()
    _restart(home)

    _failed(home, _under_way(home)[0])
    _all_arrive(home)

    again = {"S01E01", "S01E02"}.intersection(_places(home.client.sent[2:]))
    assert (again, _files(home)) == (set(), 9)


@pytest.mark.parametrize("single", [False, True], ids=["no other copy", "a copy of its own"])
def test_a_release_holding_a_stopped_episode_still_brings_what_nothing_else_has(home, single):
    indexer = home.indexer(_copy(1, 1, "ALPHA"), *_season(1, 6)[2:])
    show = home.show(episodes=_episodes((1, 6)))
    home.press(Unit("tv", show, 1))
    _hold(home)
    double = post("Example.Show.S01E01E02.1080p.WEB-DL.x264-ALPHA", gb=3, hours=300)
    indexer.posts += [double, _copy(1, 2, "BRAVO")] if single else [double]

    _deleted_in_the_client(home, home.client.sent[0])
    _restart(home)
    home.run_waiting()
    _all_arrive(home)

    assert (double.name in home.client.sent, _files(home)) == (not single, 5 if single else 6)


def test_downloads_that_stand_out_a_wait_with_nothing_blamed_hold_no_place(home):
    """What ended so twice may stand in the client for days before it ends again."""
    home.indexer(*_season(1, 6))
    show = home.show(episodes=_episodes((1, 6)))
    home.press(Unit("tv", show, 1))
    for _ in range(2):
        for (grab,) in home.conn.execute(
            "SELECT id FROM engine_grabs WHERE state = 'queued' ORDER BY id LIMIT 4"
        ).fetchall():
            home.now += timedelta(minutes=31)
            now = home.now.isoformat()
            failures.blameless(home.conn, grab, failures.STOOD_STILL, now=now)
            home.run_waiting()

    assert {"S01E05", "S01E06"} <= set(_places(home.client.sent))


def test_a_file_whose_replacement_waits_for_a_place_keeps_its_turn(home):
    """Five files of a show are replaced at a time, and four of its downloads are sent."""
    home.indexer(*_season(1, 5))
    here = {n: f"Example.Show.S01E{n:02d}.1080p.WEB-DL.x264-WRONG" for n in range(1, 6)}
    show = home.show(episodes=_episodes((1, 5)), have=here)
    home.conn.execute("UPDATE engine_episode_files SET other_show_state = 'replace'")
    home.conn.commit()
    assert namesakes.replace_wrong(home.conn, home.now.isoformat()) == 5
    home.now += timedelta(minutes=1)
    home.run_waiting()
    assert len(home.client.sent) == 4

    home.now += timedelta(minutes=1)
    namesakes.replace_wrong(home.conn, home.now.isoformat())
    waits = [turn for turn in namesakes.turns(home.conn, show).values() if turn.since is None]
    _all_arrive(home)

    assert waits == []
    assert _places(home.client.sent) == [f"S01E{n:02d}" for n in range(1, 6)]


# --- A release group whose posts are dead --------------------------------------

_DEAD = "deleted HEALTH"


def _fail(home, name: str, reason: str = _DEAD) -> None:
    _hold(home)  # one connection serves every thread here, so none may search on its own
    home.now += timedelta(minutes=1)
    grab = _latest_grab(home, name)["id"]
    state.set_grab_state(home.conn, grab, "downloading", home.now.isoformat())
    failures.release_failed(
        home.conn,
        grab,
        reason,
        now=home.now.isoformat(),
        next_release=lambda unit: home.parts[0].retry_next(unit, asked=False),
        dead=reason == _DEAD,  # as the watcher says it
    )
    home.run_waiting()


def _play_out(home, dies: str) -> int:
    """The oldest download at a time: it never arrives if it is of the group *dies*, and else comes.
    The most that were ever under way."""
    most = 0
    while names := _under_way(home):
        most = max(most, len(names))
        if names[0].endswith(f"-{dies}"):
            _fail(home, names[0])
        else:
            home.arrive()
    return most


def test_a_group_whose_posts_are_dead_is_tried_only_a_few_times(home):
    home.indexer(
        *_season(1, 10, "DEAD", gb=2.0),
        *_season(1, 10, "DEAD", gb=1.9, hours=200),
        *_season(1, 10, "GOOD"),
    )
    show = home.show(episodes=_episodes((1, 10)))
    home.press(Unit("tv", show, 1))

    assert _play_out(home, "DEAD") <= 4

    assert _files(home) == 10
    assert sum(n.endswith("-DEAD") for n in home.client.sent) <= 4


def test_with_one_group_only_it_is_left_out_after_eight_dead_but_for_what_it_posts_later(home):
    indexer = home.indexer(*_season(1, 14))
    show = home.show(episodes=_episodes((1, 14)))
    unit = Unit("tv", show, 1)
    _hold(home)
    home.press(unit)

    _play_out(home, "ALPHA")

    first = len(home.client.sent)
    assert 8 <= first <= 11
    outcomes = {r[0] for r in home.conn.execute("SELECT outcome FROM engine_search_jobs")}
    assert "all_left_out" in outcomes
    home.now += timedelta(minutes=1)
    search_state.enqueue(home.conn, unit, "backlog", home.now.isoformat())
    home.run_waiting()
    assert search_state.search_progress(home.conn, unit).outcome == "none_taken"

    indexer.posts.append(_copy(1, 1, "ALPHA", gb=1.7, hours=-24))
    home.now += timedelta(days=2)
    search_state.enqueue(home.conn, unit, "backlog", home.now.isoformat())
    home.run_waiting()

    assert len(home.client.sent) == first + 1
    assert _places(home.client.sent[-1:]) == ["S01E01"]
    _fail(home, home.client.sent[-1])

    before = len(home.client.sent)

    home.parts[0].press(unit)
    home.run_waiting()

    assert len(home.client.sent) > before


def test_a_healthy_group_with_two_dead_posts_among_many_that_came_is_not_put_behind(home):
    home.indexer(*_season(1, 10, "ALPHA", gb=2.0), *_season(1, 10, "BRAVO"))
    show = home.show(episodes=_episodes((1, 10)))
    home.press(Unit("tv", show, 1))
    home.arrive(4)
    for name in _under_way(home)[:2]:
        _fail(home, name)

    _all_arrive(home)

    last = [n for n in home.client.sent if _places([n])[0] in ("S01E09", "S01E10")]
    assert [n.rsplit("-", 1)[-1] for n in last] == ["ALPHA", "ALPHA"]


@pytest.mark.parametrize("reason", ["the sound is not in English", "par FAILURE", "unpack FAILURE"])
def test_a_download_that_arrived_and_was_no_good_does_not_count_as_dead(home, reason):
    home.indexer(*_season(1, 6, "ALPHA", gb=2.0), *_season(1, 6, "BRAVO"))
    show = home.show(episodes=_episodes((1, 6)))
    home.press(Unit("tv", show, 1))
    for name in _under_way(home)[:3]:
        _fail(home, name, reason)

    _all_arrive(home)

    last = [n for n in home.client.sent if _places([n])[0] in ("S01E05", "S01E06")]
    assert [n.rsplit("-", 1)[-1] for n in last] == ["ALPHA", "ALPHA"]


def test_the_search_asks_on_by_name_when_what_it_found_is_of_a_group_that_failed(world):  # noqa: F811
    unit = world.season(1)
    world.conn.commit()
    [episode] = world.conn.execute("SELECT id FROM engine_episodes").fetchone()
    grab = state.begin_grab(
        world.conn, tracking_id="before", kind="tv", title_id=unit.title_id, origin="backlog",
        release_title="Example.Show.S01E01.1080p.WEB-DL.x264-ALPHA", guid="before",
        episode_ids=[episode], now=START.isoformat(),
    )  # fmt: skip
    state.set_grab_state(world.conn, grab, "downloading", START.isoformat())
    failures.release_failed(
        world.conn, grab, _DEAD, now=START.isoformat(), next_release=lambda _unit: None
    )
    other = "Example.Show.S01E01.1080p.WEB-DL.x264-BRAVO"
    # An id brings the failed group's repost only, the name the other group's too.
    world.start(_Indexer("Example.Show.S01E01.720p.WEB.x264-ALPHA", untagged=(other,)))

    world.press(unit)

    assert world.grabber.names == [other]


def test_a_dead_post_posted_again_is_refused_unless_a_person_picks_it(home):
    indexer = home.indexer(_copy(1, 1, "ALPHA", gb=2.0))
    show = home.show()
    home.press(Unit("tv", show, 1))
    _fail(home, home.client.sent[-1])
    twin = indexer.posts[0]._replace(name=indexer.posts[0].name + "-xpost", age=timedelta(1))
    indexer.posts = [twin]
    ctx = load_context(home.conn, Unit("tv", show, 1), home.now)
    [item] = indexer.search()
    candidate = build_candidate(item, ctx, indexer_priority=1)
    bad = failures.bad_uploads(home.conn, "tv", show)

    assert failures.is_blocked(home.conn, ctx, candidate, bad)
    picked = replace(ctx, chosen=frozenset({(item.indexer_id, item.guid)}))
    assert not failures.is_blocked(home.conn, picked, candidate, bad)


def test_a_press_on_a_film_starts_the_count_of_its_dead_posts_anew(home):
    home.indexer(post("Example.Film.2019.1080p.BluRay.x264-ALPHA", gb=8, hours=300))
    film = home.film()
    home.press(film)
    _fail(home, home.client.sent[-1])
    assert load_context(home.conn, film, home.now).record_of("alpha", film.title_id).dead == 1

    home.now += timedelta(minutes=1)
    state.reset_attempts(home.conn, "movie", film.title_id, home.now.isoformat())

    assert load_context(home.conn, film, home.now).record_of("alpha", film.title_id).dead == 0


def test_a_group_dead_for_one_season_is_still_fetched_for_the_others(home):
    home.indexer(*_season(1, 10), *_season(2, 5))
    show = home.show(episodes=_episodes((1, 10), (2, 5)))
    _hold(home)
    for season in (1, 2):
        home.press(Unit("tv", show, season))

    while names := _under_way(home):
        if _places(names[:1])[0].startswith("S01"):
            _fail(home, names[0])
        else:
            home.arrive()

    assert _files(home) == 5


def test_a_press_on_one_season_starts_the_count_of_that_season_alone(home):
    home.indexer(*_season(1, 12), *_season(2, 12))
    show = home.show(episodes=_episodes((1, 12), (2, 12)))
    _hold(home)
    for season in (1, 2):
        home.press(Unit("tv", show, season))
    _play_out(home, "ALPHA")
    before = len(home.client.sent)

    home.parts[0].press(Unit("tv", show, 1))
    home.run_waiting()

    assert {p[:3] for p in _places(home.client.sent[before:])} == {"S01"}
    ctx = load_context(home.conn, Unit("tv", show), home.now)
    other = next(e.id for e in ctx.episodes if e.season == 2)
    assert ctx.record_of("alpha", other).dead >= 8


def test_a_group_left_out_is_tried_again_after_a_week_without_a_press(home):
    home.indexer(*_season(1, 14))
    show = home.show(episodes=_episodes((1, 14)))
    home.press(Unit("tv", show, 1))
    _play_out(home, "ALPHA")
    before = len(home.client.sent)

    home.pass_time(timedelta(days=20))

    assert 1 <= len(home.client.sent) - before <= 4


def test_posts_that_name_no_group_are_not_held_against_each_other(home):
    home.indexer(*(post(f"Example.Show.S01E{e:02d}.1080p.WEB-DL", hours=300) for e in range(1, 13)))
    show = home.show(episodes=_episodes((1, 12)))
    home.press(Unit("tv", show, 1))

    while names := _under_way(home):
        _fail(home, names[0])

    assert len(home.client.sent) == 12


def _refused_twin(home, reason: str, posted_after_days: float, judged_after_days: int = 3) -> bool:
    """Whether a repost is refused of a release blocklisted for *reason*."""
    home.indexer()
    show = home.show()
    name = "Example.Show.S01E01.1080p.WEB-DL.x264-ALPHA"
    state.add_blocklist(
        home.conn, "tv", show, name, NOW.isoformat(), guid="gone", size_bytes=2 * 1024**3,
        reason=reason,
    )  # fmt: skip
    home.now = NOW + timedelta(days=judged_after_days)
    twin = post(f"{name}-xpost", gb=2, hours=-24 * posted_after_days + 1)
    home.indexers[0].posts = [twin]
    ctx = load_context(home.conn, Unit("tv", show, 1), home.now)
    [item] = home.indexers[0].search()
    candidate = build_candidate(item, ctx, indexer_priority=1)
    return failures.is_blocked(
        home.conn, ctx, candidate, failures.bad_uploads(home.conn, "tv", show)
    )


@pytest.mark.parametrize(("posted_after_days", "refused"), [(0, True), (2, False)])
def test_a_repost_is_refused_only_when_it_was_there_as_the_download_failed(
    home, posted_after_days, refused
):
    assert _refused_twin(home, _DEAD, posted_after_days) is refused


@pytest.mark.parametrize("reason", [GONE, SUSPECT, failures.SKIPPED, news_server.SET_ASIDE])
def test_what_says_nothing_of_a_post_refuses_no_repost_of_it(home, reason):
    assert not _refused_twin(home, reason, 0)


def test_the_only_copy_left_posted_again_before_the_failure_arrives_after_a_week(home):
    original = post("Example.Film.2019.1080p.BluRay.x264-ALPHA", gb=8, hours=300)
    indexer = home.indexer(original)
    film = home.film()
    home.press(film)
    indexer.posts = [post(f"{original.name}-xpost", gb=8, hours=200)]
    _fail(home, original.name)

    home.pass_time(timedelta(days=6))
    assert home.client.sent == [original.name]
    home.pass_time(timedelta(days=14))

    assert home.client.sent == [original.name, f"{original.name}-xpost"]


def test_a_repost_of_what_a_person_turned_down_stays_refused(home):
    assert _refused_twin(home, state.REFUSED, 0, judged_after_days=30)


@pytest.mark.parametrize("posted_after_days", [0, 2])
def test_what_a_person_had_replaced_stays_refused_however_and_whenever_posted_again(
    home, posted_after_days
):
    name = "Example.Show.S01E01.1080p.WEB-DL.x264-ALPHA"
    home.indexer(post(f"{name}-xpost", gb=2, hours=-24 * posted_after_days + 1))
    show = home.show()
    state.refuse_file(home.conn, "tv", show, name, NOW.isoformat())
    home.now = NOW + timedelta(days=30)
    ctx = load_context(home.conn, Unit("tv", show, 1), home.now)
    [item] = home.indexers[0].search()
    candidate = build_candidate(item, ctx, indexer_priority=1)

    bad = failures.bad_uploads(home.conn, "tv", show)
    assert failures.is_blocked(home.conn, ctx, candidate, bad)
    assert "a person asked" in failures.why_blocked(home.conn, ctx, candidate, bad)


def test_a_group_is_not_put_behind_for_what_our_own_full_disk_cut_short(home):
    home.indexer(_copy(1, 1, "ALPHA", gb=2.0), _copy(1, 1, "BRAVO"))
    show = home.show()
    home.press(Unit("tv", show, 1))
    first = home.client.sent[-1]

    _fail(home, first, failures.CUT_SHORT)

    assert home.client.sent == [first, first]
