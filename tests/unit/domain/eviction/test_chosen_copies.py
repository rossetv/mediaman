"""A copy a person chose in place of a file, and that there is no room for: it waits, room is made
for it by the usual rules, and that very copy is then fetched. Real searches and passes, over real
files."""

from __future__ import annotations

import contextlib
import json
import os
import threading
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain.downloads import space as downloads_space
from mediaman.domain.downloads import titles
from mediaman.domain.engine import config_store, current, state
from mediaman.domain.engine.api import (
    ANOTHER_COPY,
    NO_ROOM,
    NO_ROOM_CAME,
    STOPPED,
    EventKind,
    GrabRefused,
    QueueStatus,
    TitleKey,
    UnknownDownload,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.grab.grabber import GONE
from mediaman.domain.engine.importing.run import not_placed_reason
from mediaman.domain.engine.indexers.newznab import (
    NewznabError,
    NewznabIndexerError,
    NewznabPage,
    NewznabRateLimitedError,
    NewznabUnsupportedSearchError,
)
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.live import reads
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.search import wishes
from mediaman.domain.eviction import press, run
from mediaman.domain.media_actions import jobs
from mediaman.platform.storage import disk_reads
from mediaman.web.repository.history import Filters, history_page, viewer_for
from mediaman.web.routes import downloads_room
from mediaman.web.routes.history import _build_item
from tests.helpers.factories import insert_media_item
from tests.unit.domain.eviction.test_press import gone, home, names, show  # noqa: F401
from tests.unit.domain.eviction.test_room_for_downloads import (  # noqa: F401 - fixtures
    ISO,
    KEEP,
    NOW,
    UNIT,
    _Episodes,
    _Hidden,
    _Hunt,
    _Sent,
    _states,
    search,
    tracks,
    world,
    write,
)

FILM = TitleKey("movie", 77)
NO_ROOM_LEFT = "no_room: 9 bytes needed, 1 free"


class _Offers(_Episodes):
    """Has a release of the film, of *units*, unless it is *down*."""

    down = False

    def __init__(self, units: int) -> None:
        super().__init__({"g": units})

    def search(self, kind, **how):
        if self.down:
            raise NewznabError("no answer")
        [item] = super().search(kind, **how)
        return [replace(item, title="Glass.Harbour.2020.1080p.BluRay.x264-GRP")]


@pytest.fixture
def chosen(world, search):  # noqa: F811
    """The film, with a file of 3 units that would be the first to go, beside 12 titles of 1; 11
    units are free, of which 10 are to stay so."""
    made = SimpleNamespace(world=world, indexer=_Offers(14))
    with _Hunt(world, [], made.indexer, _Sent(world)) as hunt:
        conn = world.conn
        made.hunt, made.film = hunt, hunt.unit.title_id
        made.file = world.library / "Glass Harbour (2020)" / "old.mkv"
        write(made.file, 3)
        store.record_movie_file(conn, made.film, "old.mkv", ISO, size_bytes=3 * UNIT)
        insert_media_item(
            conn, id="own", plex_rating_key="own", plex_library_id=1, title="Glass Harbour",
            added_at=(NOW - timedelta(days=2000)).isoformat(), file_path=str(made.file),
            file_size_bytes=3 * UNIT,
        )  # fmt: skip
        world.engine.know_movie(77, "Glass Harbour", year=2020)
        world.engine.add_title(FILM)
        conn.execute("UPDATE media_items SET tmdb_id = 77 WHERE id = 'own'")
        tracks(conn, "own", made.file)
        conn.commit()
        world.set_free(11)

        def engine() -> LiveEngine:
            parts = RuntimeParts(
                mode="on", connect=lambda: conn, runner=hunt.runner,
                grabber=hunt.runner._grabber, watcher=None, workers=None,
                client_for=lambda: None, mapper=PathMapper([]), slots={},
            )  # fmt: skip
            return LiveEngine(parts, clock=lambda: world.now)

        def pick() -> str:
            [release] = engine().search_releases(FILM)
            return engine().grab(release, replace_existing=True, picked=True, waits=True)

        made.engine, made.pick = engine, pick
        made.look = lambda: wishes.search_again(conn, world.now, hunt.runner.take_chosen)
        yield made


def test_a_chosen_copy_too_big_for_the_space_free_is_fetched_once_room_is_made(chosen):
    world = chosen.world  # noqa: F811
    [release] = chosen.engine().search_releases(FILM)
    with pytest.raises(GrabRefused):
        chosen.engine().grab(release, replace_existing=True, picked=True)
    assert chosen.engine().queue() == ()

    ref = chosen.pick()
    [waits] = chosen.engine().queue()
    assert (waits.ref, waits.status, waits.attention) == (ref, QueueStatus.NEEDS_ATTENTION, NO_ROOM)
    assert waits.unfetched and waits.replaces_existing and waits.asked
    chosen.look()
    assert chosen.indexer.fetched == [], "nothing is fetched on room that is yet to be made"

    # 14 to write with 11 free, of which 10 stay so and the old file gives back 3 in the end.
    assert world.evicts() == 10
    assert chosen.file.exists(), "what it replaces is never what goes for it"
    chosen.hunt.restart()
    world.now += timedelta(hours=7)
    chosen.look()
    assert chosen.indexer.fetched == ["g"]
    [comes] = chosen.engine().queue()
    assert (comes.ref, comes.unfetched, comes.replaces_existing) == (ref, False, True)
    assert _states(world) == {ref: "queued"}
    assert world.engine.wishes() == ()
    chosen.look()
    assert chosen.indexer.fetched == ["g"]


def _replaces_the_file(chosen, *, asked: bool) -> int:
    """A better copy of the film is on its way, which a person *asked* for."""
    conn = chosen.world.conn
    conn.execute("UPDATE engine_movie_files SET quality_name = 'Bluray-1080p', quality_known = 1")
    conn.commit()
    return state.begin_grab(
        conn, tracking_id="first", kind="movie", title_id=chosen.film, release_title="First",
        origin="upgrade", now=ISO, movie_id=chosen.film, asked=int(asked),
    )  # fmt: skip


def _runs_what_waits(world, hunt) -> str | None:  # noqa: F811
    ((job,),) = world.conn.execute(
        "SELECT id FROM engine_search_jobs WHERE finished_at IS NULL"
    ).fetchall()
    return hunt.runner.run_job(job)


def test_another_copy_a_person_asks_for_that_does_not_fit_waits_for_room_and_is_then_fetched(
    chosen, monkeypatch
):
    world = chosen.world  # noqa: F811
    monkeypatch.setattr(chosen.hunt.runner, "_start_now", lambda _job: None)
    _replaces_the_file(chosen, asked=False)
    chosen.engine().retry("first")
    _runs_what_waits(chosen.world, chosen.hunt)

    [waits] = chosen.engine().queue()
    assert (waits.unfetched, waits.attention, waits.size_bytes) == (True, NO_ROOM, 14 * UNIT)
    assert chosen.indexer.fetched == []
    assert world.evicts() == 10 and chosen.file.exists()
    chosen.look()
    assert chosen.indexer.fetched == ["g"]
    [comes] = chosen.engine().queue()
    assert (comes.ref, comes.unfetched) == (waits.ref, False)


@pytest.mark.parametrize("why", ["nobody asked", "it may be another film"])
def test_no_title_goes_for_the_next_copy_that_nobody_asked_for_or_that_may_be_another_films(
    chosen, monkeypatch, why
):
    world, runner = chosen.world, chosen.hunt.runner  # noqa: F811
    monkeypatch.setattr(runner, "_start_now", lambda _job: None)
    asked = why != "nobody asked"
    grab = _replaces_the_file(chosen, asked=asked)
    if asked:
        store.add_movie(world.conn, tmdb_id=78, title="Glass Harbour", year=2021, now=ISO)
        world.conn.commit()
        chosen.engine().retry("first")
    else:
        state.fail_release(world.conn, grab, ISO, error="it is broken")
        runner.retry_next(chosen.hunt.unit, frozenset({chosen.film}), asked=False)
    assert _runs_what_waits(chosen.world, chosen.hunt) == "none_taken"

    assert not any(item.unfetched for item in chosen.engine().queue())
    assert world.engine.wishes() == ()
    assert world.evicts() == 0


def test_what_does_not_fit_of_another_copy_of_two_episodes_waits_though_the_other_is_fetched(
    world,  # noqa: F811
    search,  # noqa: F811
    monkeypatch,
):
    conn, had = world.conn, _Episodes({"S01": 30, "S01E01": 6, "S01E02": 8})
    with _Hunt(world, ["", ""], had, _Sent(world)) as hunt:
        monkeypatch.setattr(hunt.runner, "_start_now", lambda _job: None)
        episodes = [e["id"] for e in store.list_episodes(conn, hunt.unit.title_id)]
        for n, episode in enumerate(episodes, 1):
            store.record_episode_file(
                conn, (episode,), f"{n}.mkv", ISO, size_bytes=UNIT, quality_name="WEBDL-1080p"
            )
            world.listed(world.library / "Quiet Engines" / f"{n}.mkv", 1)
        state.begin_grab(
            conn, tracking_id="first", kind="tv", title_id=hunt.unit.title_id, asked=1,
            release_title="First", origin="upgrade", now=ISO, episode_ids=episodes,
        )  # fmt: skip
        world.set_free(11)
        engine = _live(world, hunt)
        engine.retry("first")
        assert _runs_what_waits(world, hunt) == "grabbed"

        [fetched] = had.fetched
        assert fetched in ("S01E01", "S01E02")
        [waits] = [q for q in engine.queue() if q.unfetched]
        assert waits.size_bytes == (8 if fetched == "S01E01" else 6) * UNIT


@pytest.mark.parametrize("marked", ["asked", "again"])
@pytest.mark.parametrize("found_by", ["press", "backlog"])
def test_no_title_goes_for_another_copy_of_an_episode_whose_file_is_marked_for_replacement(
    world,  # noqa: F811
    search,  # noqa: F811
    monkeypatch,
    marked,
    found_by,
):
    conn, had = world.conn, _Episodes({"S01E01": 3})
    with _Hunt(world, [marked], had, _Sent(world), keep=1) as hunt:
        monkeypatch.setattr(hunt.runner, "_start_now", lambda _job: None)
        world.set_free(10)
        assert hunt.search(found_by) == "grabbed"
        [ref] = _states(world)
        had.offered = {"S01E01.PROPER": 8}
        world.set_free(5)
        _live(world, hunt).retry(ref)
        assert _runs_what_waits(world, hunt) == "no_space"

        assert world.engine.wishes() == () and world.evicts() == 0
        assert not any(item.unfetched for item in _live(world, hunt).queue())
        assert search_state.other_copy(conn, "tv", 900) == "no_space"


def test_no_title_goes_for_the_copy_of_a_marked_film_whose_search_a_person_starts(chosen):
    world = chosen.world  # noqa: F811
    world.conn.execute("UPDATE engine_movie_files SET other_show_state = 'again'")
    world.conn.commit()
    # Its 14 fit on the disk, but only in what is to stay free.
    world.set_free(16)
    chosen.hunt.search("press")
    assert world.evicts() == 0 and chosen.indexer.fetched == []


@pytest.mark.parametrize("marked", ["asked", "again"])
def test_no_title_goes_for_another_copy_of_a_film_whose_file_is_marked_for_replacement(
    chosen, monkeypatch, marked
):
    world = chosen.world  # noqa: F811
    monkeypatch.setattr(chosen.hunt.runner, "_start_now", lambda _job: None)
    _replaces_the_file(chosen, asked=True)
    world.conn.execute("UPDATE engine_movie_files SET other_show_state = ?", (marked,))
    world.conn.commit()
    chosen.engine().retry("first")
    assert _runs_what_waits(chosen.world, chosen.hunt) == "no_space"

    assert world.engine.wishes() == () and world.evicts() == 0
    assert not any(item.unfetched for item in chosen.engine().queue())
    assert search_state.other_copy(world.conn, "movie", 77) == "no_space"


@pytest.mark.parametrize("picked", [False, True])
def test_no_title_goes_for_a_waiting_copy_nobody_picked_once_its_file_is_marked_for_replacement(
    chosen, monkeypatch, picked
):
    world = chosen.world  # noqa: F811
    monkeypatch.setattr(chosen.hunt.runner, "_start_now", lambda _job: None)
    if picked:
        ref = chosen.pick()
    else:
        _replaces_the_file(chosen, asked=False)
        chosen.engine().retry("first")
        _runs_what_waits(world, chosen.hunt)
        [ref] = [item.ref for item in chosen.engine().queue() if item.unfetched]
    assert len(world.engine.wishes()) == 1
    world.conn.execute("UPDATE engine_movie_files SET other_show_state = 'again'")
    world.conn.commit()
    [waits] = [item for item in chosen.engine().queue() if item.unfetched]
    assert waits.costs_none is not picked

    if picked:
        assert world.evicts() == 10
        return
    assert world.engine.wishes() == () and world.evicts() == 0
    assert wishes.in_question(world.conn, world.now) == [], "it is the title's: nobody is asked"
    # 14 units would fit, but into the 10 that are to stay free.
    world.set_free(20)
    chosen.look()
    assert chosen.indexer.fetched == []
    assert ref in [item.ref for item in chosen.engine().queue() if item.unfetched]
    world.set_free(40)
    chosen.look()
    assert chosen.indexer.fetched == ["g"] and _states(world)[ref] == "queued"
    # Nor does one go for it on its way.
    world.set_free(12)
    assert world.evicts() == 0


@pytest.mark.parametrize("marked", ["asked", "again"])
def test_no_title_goes_for_a_waiting_copy_of_episodes_once_the_file_of_one_is_marked(
    world,  # noqa: F811
    search,  # noqa: F811
    marked,
):
    conn = world.conn
    with _Hunt(world, ["", ""], _Episodes({"S01": 14}), _Sent(world)) as hunt:
        for n, episode in enumerate(store.list_episodes(conn, hunt.unit.title_id), 1):
            store.record_episode_file(conn, (episode["id"],), f"{n}.mkv", ISO, size_bytes=UNIT)
            world.listed(world.library / "Quiet Engines" / f"{n}.mkv", 1)
        world.set_free(11)
        engine = _live(world, hunt)
        [season] = engine.search_releases(TitleKey("tv", 900), 1)
        engine.grab(season, replace_existing=True, waits=True)
        assert len(world.engine.wishes()) == 1

        conn.execute(
            "UPDATE engine_episode_files SET other_show_state = ? WHERE relative_path = '1.mkv'",
            (marked,),
        )
        conn.commit()
        assert world.engine.wishes() == () and world.evicts() == 0


def test_nothing_goes_for_a_chosen_copy_whose_room_cannot_all_be_made(chosen):
    chosen.indexer.offered = {"g": 40}
    ref = chosen.pick()
    assert chosen.world.evicts() == 0
    assert chosen.world.notice(str(chosen.world.library))[:2] == ("waiting", "for:Glass Harbour")
    assert [q.ref for q in chosen.engine().queue()] == [ref]


def test_with_eviction_off_an_admin_can_have_room_made_for_a_chosen_copy(chosen, home):  # noqa: F811
    ref = chosen.pick()
    assert home.evicts() == 0

    shown = show(home, FILM, ref)
    assert names(shown) and "own" not in names(shown)
    press.place(home.conn, shown, by="sam", now=home.now)
    home.run_pass()
    assert gone(home) == set(names(shown)) and chosen.file.exists()
    chosen.look()
    assert chosen.indexer.fetched == ["g"]


@pytest.mark.parametrize("how", ["stop", "cancel", "not wanted", "file gone", "days"])
def test_nothing_is_kept_for_a_chosen_copy_that_no_longer_waits(chosen, how):
    world = chosen.world  # noqa: F811
    ref = chosen.pick()
    if how == "stop":
        chosen.engine().retry(ref, fetch_next=False)
    elif how == "cancel":
        chosen.engine().cancel(ref)
    elif how == "not wanted":
        chosen.engine().set_wanted(FILM, False)
    elif how == "file gone":
        world.conn.execute("UPDATE engine_movies SET file_id = NULL, monitored = 0")
        world.conn.commit()
        chosen.look()
        store.record_movie_file(world.conn, chosen.film, "new.mkv", ISO, size_bytes=UNIT)
        world.conn.commit()
    else:
        world.now += wishes.CHOSEN_KEPT

    assert world.evicts() == 0 and world.engine.wishes() == ()
    assert chosen.engine().queue() == ()
    chosen.look()
    assert chosen.indexer.fetched == []
    ends = [e for e in chosen.engine().events() if e.ref == ref]
    assert [e.kind for e in ends] == (
        [EventKind.FAILED] if how == "days" else [EventKind.CANCELLED]
    )
    if how == "stop":
        assert ends[0].reason == STOPPED


def test_a_chosen_copy_whose_indexer_is_silent_when_room_is_made_is_fetched_later(chosen):
    world = chosen.world  # noqa: F811
    ref = chosen.pick()
    assert world.evicts() == 10
    chosen.hunt.restart()
    chosen.indexer.down = True
    chosen.look()
    assert [q.ref for q in chosen.engine().queue()] == [ref]

    chosen.indexer.down = False
    chosen.look()
    assert chosen.indexer.fetched == [], "it is not asked again at every look"
    world.now += timedelta(hours=1)
    chosen.look()
    assert chosen.indexer.fetched == ["g"] and world.evicts() == 0


@pytest.mark.parametrize("how", ["on its way", "in"])
def test_no_title_goes_for_a_chosen_copy_once_another_was_taken(chosen, how):
    world = chosen.world  # noqa: F811
    ref = chosen.pick()
    if how == "on its way":
        chosen.indexer.offered = {"small": 1}
        [small] = chosen.engine().search_releases(FILM)
        other = chosen.engine().grab(small, replace_existing=True, picked=True)
        # Though that one comes to nothing, it is over.
        chosen.engine().cancel(other)
    else:
        store.record_movie_file(world.conn, chosen.film, "small.mkv", ISO, size_bytes=UNIT)

    assert chosen.engine().queue() == () and world.engine.wishes() == ()
    assert world.evicts() == 0
    chosen.look()
    assert "g" not in chosen.indexer.fetched
    [end] = [e for e in chosen.engine().events() if e.ref == ref]
    assert (end.kind, end.reason) == (EventKind.CANCELLED, ANOTHER_COPY)


@pytest.mark.parametrize("picked", [False, True])
def test_no_title_goes_for_a_copy_of_a_file_in_doubt_since_but_the_very_one_a_person_picked(
    chosen, picked
):
    """Another copy, which mediaman chose, is refused the place of a file that may be another
    film's."""
    conn = chosen.world.conn
    chosen.pick()
    conn.execute(
        "UPDATE engine_release_candidates SET parsed = json_set(parsed, '$.picked', json(?))",
        (json.dumps(picked),),
    )
    conn.commit()
    assert len(chosen.engine().wishes()) == 1
    conn.execute("UPDATE engine_movie_files SET other_show_state = 'taken'")
    conn.commit()
    assert len(chosen.engine().wishes()) == int(picked)


@pytest.mark.parametrize("newer", ["", "one episode", "one episode comes"])
def test_a_chosen_season_waits_only_while_the_files_it_replaces_are_there(
    world,  # noqa: F811
    search,  # noqa: F811
    newer,
):
    conn = world.conn
    with _Hunt(world, ["", "", ""], _Episodes({"S01": 14}), _Sent(world)) as hunt:
        episodes = [e["id"] for e in store.list_episodes(conn, hunt.unit.title_id)]
        for n, episode in enumerate(episodes[:2]):
            store.record_episode_file(conn, (episode,), f"{n}.mkv", ISO, size_bytes=UNIT)
            world.listed(world.library / "Quiet Engines" / f"{n}.mkv", 1)
        world.set_free(11)
        engine = _live(world, hunt)
        [pack] = engine.search_releases(TitleKey("tv", 900), 1)
        engine.grab(pack, replace_existing=True, picked=True, waits=True)
        if newer:
            # The third has no file: that one comes takes nothing from what was chosen.
            fresh = episodes[1 if newer == "one episode" else 2]
            store.record_episode_file(conn, (fresh,), "new.mkv", ISO, size_bytes=UNIT)
            world.listed(world.library / "Quiet Engines" / "new.mkv", 1)

        waits = newer != "one episode"
        assert bool(world.engine.wishes()) is waits
        assert (world.evicts() > 0) is waits
        wishes.search_again(conn, world.now, hunt.runner.take_chosen)
        assert hunt.indexer.fetched == (["S01"] if waits else [])


def test_two_presses_at_once_keep_one_copy(chosen, monkeypatch):
    """The second looks before the first has written: only a look while it writes itself tells."""
    [release] = chosen.engine().search_releases(FILM)
    verdict, ctx = chosen.hunt.runner.verdict_for(release, replace_existing=True)
    conn, now = chosen.world.conn, chosen.world.now
    real, pressed = wishes.state.own_transaction, []

    def after_the_other(of):
        if not pressed:
            pressed.append(True)
            wishes.keep(conn, ctx.unit, verdict.candidate, now, picked=True)
        return real(of)

    monkeypatch.setattr(wishes.state, "own_transaction", after_the_other)
    with pytest.raises(GrabRefused):
        wishes.keep(conn, ctx.unit, verdict.candidate, now, picked=True)
    assert len(wishes.chosen(conn, now)) == 1


def test_a_chosen_copy_no_room_came_for_in_time_is_told_in_history(chosen):
    world = chosen.world  # noqa: F811
    chosen.indexer.offered = {"g": 40}
    ref = chosen.pick()
    world.now += wishes.CHOSEN_KEPT - timedelta(minutes=1)
    chosen.look()
    assert [q.ref for q in chosen.engine().queue()] == [ref]
    world.now += timedelta(minutes=2)
    # Any search forgets what was found and kept long enough.
    state.purge_expired_candidates(world.conn, world.now.isoformat())
    chosen.look()
    chosen.look()

    assert chosen.engine().queue() == () and world.evicts() == 0
    [end] = [e for e in chosen.engine().events() if e.ref == ref]
    assert (end.kind, end.reason) == (EventKind.FAILED, NO_ROOM_CAME)
    world.conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('alex', 'x', 'admin', '2026-01-01')"
    )
    page = history_page(world.conn, viewer_for(world.conn, "alex"), Filters(action="downloads"))
    [line] = [_build_item(entry) for entry in page.entries]
    assert line["action_label"] == "stopped waiting for room for a copy of"
    assert line["title"] == "Glass Harbour"
    assert "Glass.Harbour.2020.1080p.BluRay.x264-GRP" in line["detail"]
    assert "no room" in line["detail"]


@pytest.mark.parametrize("free", [3, 14, 15])
@pytest.mark.parametrize("reason", ["cutoff", "retry"])
def test_an_automatic_better_copy_never_costs_a_title(chosen, free, reason):
    """5 units, where 10 are to stay free: with 14 it would have to be made room for."""
    world = chosen.world  # noqa: F811
    chosen.indexer.offered = {"g": 5}
    world.conn.execute(
        "UPDATE engine_movie_files SET quality_name = 'HDTV-720p', quality_known = 1"
    )
    world.conn.commit()
    # What stays free is there: only the better copy can be what a title goes for.
    world.set_free(free)
    if free < 10:
        world.conn.execute("UPDATE settings SET value = '1' WHERE key = 'keep_free_gb'")
        world.conn.commit()

    ended = chosen.hunt.search(reason)

    assert world.engine.wishes() == ()
    chosen.look()
    assert world.evicts() == 0
    assert chosen.indexer.fetched == (["g"] if free == 15 else []), ended


def test_only_one_copy_of_a_file_waits_for_room(chosen):
    chosen.pick()
    with pytest.raises(GrabRefused):
        chosen.pick()


def test_room_made_for_a_release_whose_indexer_is_silent_the_next_time_is_not_for_nothing(
    world,  # noqa: F811
    search,  # noqa: F811
):
    """Another indexer that answers that it has nothing says nothing of the one that had it."""
    conn = world.conn
    conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('two', 'https://two.example.invalid', 'x', ?)",
        (ISO,),
    )
    had = _Hidden("Quiet Engines", "S01E01", page=False)
    down = [False]

    def answers(ask):
        def search_it(*args, **how):
            if down[0]:
                raise NewznabError("no answer")
            return ask(*args, **how)

        return search_it

    had.search = answers(had.search)
    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        conn.execute("UPDATE engine_series SET tvdb_id = 4242")
        conn.commit()
        [slot] = hunt.runner._indexers
        none = SimpleNamespace(search=lambda *_, **__: [])
        hunt.runner.set_indexers([slot, replace(slot, id=2, name="two", client=none)])
        had.posted = True
        world.set_free(10)
        while hunt.search() != "no_space":
            world.now += timedelta(hours=1)
        assert world.evicts() == 12

        down[0] = True
        assert hunt.search() == "unheard"
        down[0] = False
        world.now += timedelta(hours=1)
        assert hunt.search() == "grabbed"


def _live(world, hunt=None) -> LiveEngine:  # noqa: F811
    runner = hunt.runner if hunt else SimpleNamespace(waited_for=frozenset)
    parts = RuntimeParts(
        mode="on", connect=lambda: world.conn, runner=runner,
        grabber=hunt and hunt.runner._grabber, watcher=None,
        workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    return LiveEngine(parts, clock=lambda: world.now)


@pytest.mark.parametrize("marked", ["asked", "again"])
def test_a_marked_file_costs_no_title_and_its_row_says_how_much_room_is_missing(
    world,  # noqa: F811
    search,  # noqa: F811
    monkeypatch,
    marked,
):
    monkeypatch.setattr(downloads_space, "GB", UNIT)
    monkeypatch.setattr(downloads_space, "library_disks", lambda conn: run.library_disks(conn))
    with _Hunt(world, [marked], _Episodes({"S01E01": 5}), _Sent(world), keep=1) as hunt:
        world.set_free(3)
        assert hunt.search() == "no_space"
        assert world.evicts() == 0
        # What a search found is forgotten sooner, but not what waits.
        world.now += timedelta(hours=7)
        state.purge_expired_candidates(world.conn, world.now.isoformat())

        engine = _live(world)
        [row] = engine.queue()
        assert (row.status, row.attention) == (QueueStatus.SEARCHING, NO_ROOM)
        needs = downloads_space.Space(world.conn, engine).room(
            row.key, row.title, row.ref, row.size_bytes
        )
        assert needs["need"] == 3 * UNIT and needs["disk"]


@pytest.mark.parametrize("marked", ["", "asked", "again"])
def test_make_room_is_offered_only_on_a_row_a_title_may_go_for(
    world,  # noqa: F811
    search,  # noqa: F811
    monkeypatch,
    marked,
):
    monkeypatch.setattr(downloads_space, "GB", UNIT)
    monkeypatch.setattr(downloads_space, "library_disks", lambda conn: run.library_disks(conn))
    monkeypatch.setattr(titles, "now_utc", lambda: world.now)
    with _Hunt(world, [marked], _Episodes({"S01E01": 5}), _Sent(world), keep=1) as hunt:
        world.set_free(3)
        assert hunt.search() == "no_space"
        monkeypatch.setattr(current, "_published", [_live(world)])
        titles.reset()
        [row] = titles.built(world.conn, "0" * 64).rows
        titles.reset()

        assert row.item["room"]["need"] == 3 * UNIT
        assert ("room" in row.item["can"]) is (marked == "")
        # With nothing to remove for it, what is to take the place of a marked file only waits.
        assert row.item["state"] == ("needs_attention" if marked == "" else "waiting_for_space")
        if marked:
            with pytest.raises(jobs.JobError):
                downloads_room._work_out(world.conn, "0" * 64, row.item["key"])


# --- a copy or a release in doubt that an admin says is the title's, and room for it ---------------


def _amber_in_doubt(world, old: int = 0) -> int:  # noqa: F811
    """A copy of 8 units of a film, with a file of *old*, on another disk and kept in doubt."""
    conn = world.conn
    grab = world.download("Amber", 8, copied=True)
    if old:
        world.has_file("Amber", old)
    conn.execute("UPDATE engine_grabs SET unsure = 1, state = 'failed' WHERE id = ?", (grab,))
    conn.commit()
    assert state.hold_failed_grab(
        conn, grab, ISO, error=not_placed_reason(8 * UNIT, "it may be another film's"),
        in_doubt=True, kept_file=json.dumps({"file": "a.mkv", "videos": 1, "bytes": 8 * UNIT}),
    )  # fmt: skip
    return grab


@pytest.mark.parametrize(("free", "goes"), [(25, 7), (32, 0)])
def test_the_forecast_counts_the_release_of_another_film_that_waits_for_room(
    world,  # noqa: F811
    search,  # noqa: F811
    free,
    goes,
):
    """It waits for 14 units, where 10 are to stay free."""
    with _Hunt(world, [], _Offers(14), _Sent(world)) as hunt:
        world.set_free(12)
        assert hunt.search() == "no_space"
        _amber_in_doubt(world)
        world.set_free(free)
        assert world.evicts() == 0
        left = _live(world).room_for_kept("Amber")

        _live(world).use_kept("Amber")
        world.imports("Amber", [8], error=NO_ROOM_LEFT)

        assert (world.evicts(), left) == (goes, "tight" if goes else "enough")


def test_a_disk_that_hangs_holds_up_no_page_and_the_question_warns(world, monkeypatch):  # noqa: F811
    _amber_in_doubt(world, old=3)
    world.set_free(40)
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.2)
    monkeypatch.setattr(downloads_space, "library_disks", lambda conn: run.library_disks(conn))
    monkeypatch.setattr(titles, "now_utc", lambda: world.now)
    monkeypatch.setattr(current, "_published", [_live(world)])
    answers, looked, lstat = threading.Event(), set(), os.lstat

    def hangs(path, **where):
        if str(path).endswith("old.mkv"):
            looked.add(threading.current_thread() is threading.main_thread())
            answers.wait(5)
        return lstat(path, **where)

    monkeypatch.setattr(os, "lstat", hangs)
    titles.reset()
    try:
        rows = titles.built(world.conn, "0" * 64).rows
    finally:
        answers.set()
        titles.reset()
    [asked] = [row.item["kept"] for row in rows if "kept" in row.item]
    assert looked == {False}, "a page's own thread read the disk"
    assert asked["evicts"] is True


@pytest.mark.parametrize(
    ("free", "old", "goes", "left"),
    [
        (KEEP + 3, 0, 5, "short"),
        (KEEP + 7, 0, 1, "tight"),
        (KEEP + 8, 0, 0, "enough"),
        # What it takes the place of gives its room back, but only once the copy is written.
        (KEEP + 7, 6, 0, "enough"),
        (KEEP + 1, 6, 6, "short"),
    ],
)
def test_room_is_made_for_a_copy_kept_in_doubt_once_an_admin_says_to_use_it(
    world,  # noqa: F811
    monkeypatch,
    free,
    old,
    goes,
    left,
):
    """It was fetched as one that may be another film's, for which nothing goes. What they are told
    before they say so is what then happens."""
    conn = world.conn
    for _ in range(12):
        world.title()
    grab = _amber_in_doubt(world, old)
    world.set_free(free)
    assert world.evicts() == 0
    assert _live(world).room_for_kept("Amber") == left

    there = reads.kept_copy(conn, state.get_grab(conn, grab)).replaces
    waits = _live(world).use_kept("Amber", replace=there)
    # Its row says at once that it waits, and not only once the import finds that out.
    [row] = [q for q in _live(world).queue() if q.ref == "Amber"]
    assert (waits, row.status, row.attention == NO_ROOM) == (
        (True, QueueStatus.NEEDS_ATTENTION, True)
        if left == "short"
        else (False, QueueStatus.IMPORTING, False)
    )
    world.imports("Amber", [8], error=NO_ROOM_LEFT)

    [(landing,)] = world.engine.landing_by_disk().values()
    assert (landing.unasked, landing.bytes) == (False, 8 * UNIT)
    assert world.evicts() == goes
    assert world.evicts() == 0


@pytest.fixture
def two(world, search):  # noqa: F811
    """Two films of one name, so that a release of the first is in doubt, and one found that there
    is no room for."""
    conn = world.conn
    indexer = _Offers(14)
    with _Hunt(world, [], indexer, _Sent(world)) as hunt:
        store.add_movie(conn, tmdb_id=78, title="Glass Harbour", year=2021, now=ISO)
        conn.commit()
        world.set_free(13)
        assert hunt.search() == "unsure_no_space"
        assert world.evicts() == 0
        yield SimpleNamespace(world=world, hunt=hunt, indexer=indexer, film=hunt.unit.title_id)


def _yes(two) -> None:
    (asked,) = wishes.in_question(two.world.conn, two.world.now)
    wishes.answer(two.world.conn, asked.ref, two.world.now, use=True)


def test_an_admins_yes_outlasts_a_silent_indexer_and_its_room_is_made_once(two):
    world = two.world  # noqa: F811
    _yes(two)
    assert world.evicts() == 11
    two.hunt.restart()
    world.now += timedelta(hours=7)
    two.indexer.down = True

    assert two.hunt.search() == "unavailable"
    assert state.titles_chosen_for(world.conn) == [("movie", two.film)]
    assert world.evicts() == 0

    two.indexer.down = False
    world.now += timedelta(hours=1)
    assert two.hunt.search() == "grabbed"
    assert two.indexer.fetched == ["g"] and world.evicts() == 0
    assert state.titles_chosen_for(world.conn) == []


def test_an_admins_yes_stands_while_only_the_indexer_that_has_the_release_is_silent(two):
    world, runner = two.world, two.hunt.runner  # noqa: F811
    world.conn.execute(
        "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
        " VALUES ('two', 'https://two.example.invalid', 'x', ?)",
        (ISO,),
    )
    world.conn.commit()
    [slot] = runner._indexers
    none = SimpleNamespace(search=lambda *_, **__: [])
    runner.set_indexers([slot, replace(slot, id=2, name="two", client=none)])
    _yes(two)
    assert world.evicts() == 11
    two.indexer.down = True
    world.now += timedelta(hours=1)

    assert two.hunt.search() == "unheard"
    assert state.titles_chosen_for(world.conn) == [("movie", two.film)]

    two.indexer.down = False
    world.now += timedelta(hours=1)
    assert two.hunt.search() == "grabbed"
    assert two.indexer.fetched == ["g"] and world.evicts() == 0


def _second_indexer(conn, runner, client):
    """A second indexer beside the runner's own."""
    conn.execute(
        "INSERT INTO engine_indexers (id, name, base_url, api_key, added_at)"
        " VALUES (2, 'two', 'https://two.example.invalid', 'x', ?)",
        (ISO,),
    )
    conn.commit()
    [first] = runner._indexers
    second = replace(first, id=2, name="two", client=client)
    runner.set_indexers([first, second])
    return second


@pytest.mark.parametrize("gone", ["from its indexer", "as it is fetched"])
def test_a_picked_copy_is_fetched_from_another_indexer_once_its_first_post_is_gone(chosen, gone):
    world, runner = chosen.world, chosen.hunt.runner  # noqa: F811
    [post] = chosen.indexer.search("movie")
    twin = replace(post, guid="twin", indexer_id=2, link="https://two.example.invalid/twin")
    other = _Offers(14)
    other.search = lambda *_, **__: [twin]
    second = _second_indexer(world.conn, runner, other)
    runner._grabber._indexers[2] = second
    [release] = chosen.engine().search_releases(FILM)
    assert release.guid == "g"
    chosen.engine().grab(release, replace_existing=True, picked=True, waits=True)
    assert world.evicts() == 10

    if gone == "from its indexer":
        chosen.indexer.search = lambda *_, **__: []
        chosen.hunt.restart()
        runner = chosen.hunt.runner
        runner.set_indexers([slot for slot in runner._indexers if slot.id == 1] + [second])
        world.now += timedelta(hours=7)
    else:

        def is_gone(url):
            raise NewznabIndexerError(300, "no such item")

        chosen.indexer.fetch_nzb = is_gone
        other.down = True
        other.fetch_nzb = lambda url: (_ for _ in ()).throw(NewznabError("no answer"))
        chosen.look()
        # The one post is gone and the other did not answer: it goes on waiting.
        assert [q.unfetched for q in chosen.engine().queue()] == [True]
        del other.fetch_nzb
        world.now += timedelta(hours=1)
        assert world.engine.wishes() != ()
    chosen.look()

    assert other.fetched == ["twin"]
    assert [(q.status, q.unfetched) for q in chosen.engine().queue()] == [
        (QueueStatus.QUEUED, False)
    ]


def test_a_picked_copy_whose_download_failed_is_not_tried_from_another_indexer(chosen):
    world = chosen.world  # noqa: F811
    [post] = chosen.indexer.search("movie")
    twin = replace(post, guid="twin", indexer_id=2)
    client = SimpleNamespace(search=lambda *_, **__: [twin])
    _second_indexer(world.conn, chosen.hunt.runner, client)
    chosen.pick()
    state.add_blocklist(
        world.conn, "movie", chosen.film, post.title, ISO, guid="g", indexer_id=1, reason="bad"
    )
    chosen.look()
    assert chosen.engine().queue() == () and world.engine.wishes() == ()


def _another_quiet_engines(conn) -> None:
    store.add_series(conn, tmdb_id=901, title="Quiet Engines", year=2024, now=ISO)
    namesakes.link(conn)
    conn.commit()


@pytest.mark.parametrize("page", [False, True], ids=["by its name", "on a later page"])
def test_an_admins_yes_outlasts_the_searches_that_do_not_ask_as_the_release_was_found(
    world,  # noqa: F811
    search,  # noqa: F811
    page,
):
    conn = world.conn
    had = _Hidden("Quiet Engines", "S01E01", page=page)
    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        conn.execute("UPDATE engine_series SET tvdb_id = 4242")
        _another_quiet_engines(conn)
        had.posted = True
        world.set_free(10)
        while hunt.search() != "unsure_no_space":
            world.now += timedelta(hours=3)
        (asked,) = wishes.in_question(conn, world.now)
        wishes.answer(conn, asked.ref, world.now, use=True)

        for _ in range(8):
            world.now += timedelta(hours=9)
            assert hunt.search() in ("none_found", "none_taken", "no_space")
            assert wishes.in_question(conn, world.now) == [], "the same is not asked twice"
            # The row says so all along, and room can be made at any time.
            [row] = [q for q in _live(world).queue() if q.title == "Quiet Engines"]
            assert (row.attention, row.size_bytes) == (NO_ROOM, 12 * UNIT)
            [(landing, _)] = world.engine.wishes()
            assert (landing.ref, landing.bytes) == (asked.ref, 12 * UNIT)
        assert state.titles_chosen_for(conn) == [("tv", hunt.unit.title_id)]

        had.posted, ended = False, []
        for _ in range(8):
            world.now += timedelta(hours=9)
            ended.append(hunt.search())
        assert ended.count("chosen_gone") == 1 and state.titles_chosen_for(conn) == []


@pytest.mark.parametrize("why", ["chosen before it was kept how", "too many posts to read"])
def test_a_choice_no_search_can_tell_to_be_gone_ends_once_unseen_for_two_weeks(
    world,  # noqa: F811
    search,  # noqa: F811
    why,
):
    conn, had = world.conn, _Episodes({"S01E01": 12})
    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        assert hunt.search() == "unsure_no_space"
        (asked,) = wishes.in_question(conn, world.now)
        wishes.answer(conn, asked.ref, world.now, use=True)
        title = hunt.unit.title_id
        if why == "chosen before it was kept how":
            [one] = state.chosen_releases(conn, "tv", title)
            state._set_chosen(
                conn, "tv", title, [{k: one[k] for k in ("season", "episodes", "copies")}]
            )
        conn.commit()
        none_of_it = _others_alone(had, 100 if why == "too many posts to read" else 0)

        def looks(days: int) -> str | None:
            for _ in range(days):
                world.now += timedelta(days=1)
                ended = hunt.search()
            return ended

        had.search = none_of_it
        looks(10)
        # The days its indexer does not answer tell nothing.
        had.search = _no_answer
        looks(3)
        had.search = none_of_it
        assert looks(4) != "chosen_gone" and state.titles_chosen_for(conn) != []

        assert "chosen_gone" in [looks(1) for _ in range(5)]
        assert state.titles_chosen_for(conn) == []


def _others_alone(had: _Episodes, a_page: int):
    """Offers other shows' posts alone, so many on every page there is."""
    offers = _Episodes({"S01E01": 1}).search

    def pages(kind, *, offset=0, **_):
        [post] = offers(kind)
        return [
            replace(post, title=f"Other.Show.{offset + n}.S01E01.1080p", guid=f"{offset + n}")
            for n in range(a_page)
        ]

    return pages


@pytest.mark.parametrize("since", ["its show has an id", "the other episode came"])
def test_a_choice_ends_as_a_second_search_that_asks_as_it_was_found_reads_it_gone(
    world,  # noqa: F811
    search,  # noqa: F811
    since,
):
    """Though the title itself is asked for in another way by now."""
    conn, had = world.conn, _Episodes({"S01E01": 12})
    if since == "the other episode came":
        # Only the search of the whole season brings it.
        by_season = had.search
        had.search = lambda kind, **how: [] if how.get("episode") else by_season(kind, **how)
    with _Hunt(world, ["", ""], had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        assert hunt.search() == "unsure_no_space"
        (asked,) = wishes.in_question(conn, world.now)
        wishes.answer(conn, asked.ref, world.now, use=True)
        title = hunt.unit.title_id
        if since == "its show has an id":
            conn.execute("UPDATE engine_series SET tvdb_id = 4242 WHERE id = ?", (title,))
        else:
            second = store.list_episodes(conn, title)[1]["id"]
            store.record_episode_file(conn, (second,), "2.mkv", ISO, size_bytes=UNIT)
        conn.commit()

        assert hunt.search() == "no_space" and state.titles_chosen_for(conn) != []
        had.offered = {}
        for hours in (0, 5):
            world.now += timedelta(hours=hours)
            assert hunt.search() == "none_found" and state.titles_chosen_for(conn) != []
            assert world.engine.wishes() == (), "no room is claimed for it meanwhile"
        world.now += timedelta(hours=1)
        assert hunt.search() == "chosen_gone" and state.titles_chosen_for(conn) == []


def _yes_to_it(world, hunt):  # noqa: F811
    """The release in doubt found for *hunt*'s show is said to be the show's."""
    assert hunt.search() == "unsure_no_space"
    (asked,) = wishes.in_question(world.conn, world.now)
    wishes.answer(world.conn, asked.ref, world.now, use=True)
    return asked


@pytest.mark.parametrize("answer", ["empty", "none of the posts it says it has"])
def test_a_faulty_answer_ends_no_choice_that_is_still_offered(world, search, answer):  # noqa: F811
    conn, had = world.conn, _Episodes({"S01E01": 12})
    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        _yes_to_it(world, hunt)
        as_ever = had.search

        def faulty(*_, **__):
            page = NewznabPage()
            page.hollow = answer != "empty"
            return page

        # An answer that contradicts itself tells nothing, however often it comes.
        for faults in (1, 1) if answer == "empty" else (5,):
            had.search = faulty
            for _ in range(faults):
                world.now += timedelta(days=1)
                assert hunt.search() == "none_found"
            had.search = as_ever
            world.now += timedelta(days=1)
            assert hunt.search() == "no_space"
        assert state.titles_chosen_for(conn) != []


@pytest.mark.parametrize("one_goes_first", [True, False])
def test_a_choice_of_two_posts_found_before_it_was_kept_how_claims_no_room_once_both_are_gone(
    world,  # noqa: F811
    search,  # noqa: F811
    one_goes_first,
):
    conn, had = world.conn, _Episodes({"S01E01": 12})
    one = had.search

    def two(kind, **how):
        found = one(kind, **how)
        return [*found, *(replace(post, guid=f"{post.guid}b") for post in found)]

    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        had.search = two
        assert hunt.search() == "unsure_no_space"
        conn.execute("UPDATE engine_release_candidates SET parsed = json_remove(parsed, '$.ways')")
        conn.commit()
        (asked,) = wishes.in_question(conn, world.now)
        wishes.answer(conn, asked.ref, world.now, use=True)
        if one_goes_first:
            had.search = one
            world.now += timedelta(hours=9)
            assert hunt.search() == "no_space"
        had.offered = {}
        ended = []
        for _ in range(16):
            world.now += timedelta(days=1)
            ended.append(hunt.search())
            assert world.engine.wishes() == ()
        assert "chosen_gone" in ended and state.titles_chosen_for(conn) == []


@pytest.mark.parametrize("same", [True, False], ids=["the same upload", "another upload"])
def test_a_yes_holds_for_a_post_of_the_same_upload_that_is_found_only_later(world, search, same):  # noqa: F811
    conn, had = world.conn, _Episodes({"S01E01": 12})
    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        asked = _yes_to_it(world, hunt)
        first = had.search
        later = timedelta(seconds=30) if same else timedelta(days=1)
        had.search = lambda kind, **how: [
            replace(post, guid="elsewhere", pubdate=post.pubdate - later)
            for post in first(kind, **how)
        ]
        world.now += timedelta(days=1)

        assert hunt.search() == ("no_space" if same else "unsure_no_space")
        refs = [landing.ref for landing, _ in world.engine.wishes()]
        assert refs == ([asked.ref] if same else [])
        assert len(wishes.in_question(conn, world.now)) == (0 if same else 1)


def test_an_indexer_that_asks_for_a_rest_is_not_asked_again_in_the_same_search(
    world,  # noqa: F811
    search,  # noqa: F811
):
    conn, had = world.conn, _Hidden("Quiet Engines", "S01E01", page=False)
    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        conn.execute("UPDATE engine_series SET tvdb_id = 4242")
        _another_quiet_engines(conn)
        had.posted = True
        world.set_free(10)
        while hunt.search() != "unsure_no_space":
            world.now += timedelta(hours=3)
        (asked,) = wishes.in_question(conn, world.now)
        wishes.answer(conn, asked.ref, world.now, use=True)
        as_ever, by_name = had.search, []

        def rests(kind, *, ids=None, **how):
            if ids is None:
                by_name.append(how)
                raise NewznabRateLimitedError("slow down", 500)
            return as_ever(kind, ids=ids, **how)

        had.search = rests
        for _ in range(4):
            world.now += timedelta(days=2)
            before = len(by_name)
            hunt.search("press")
            assert len(by_name) <= before + 1
        assert by_name and state.titles_chosen_for(conn) != []


def test_a_season_of_choices_costs_a_search_few_queries_and_each_has_its_turn(
    world,  # noqa: F811
    search,  # noqa: F811
):
    conn, last = world.conn, 8
    had = _Episodes({f"S01E{n:02}": 12 for n in range(1, last + 1)})
    each, asked = had.search, []

    def by_episode(kind, *, episode=None, offset=0, **how):
        asked.append(episode)
        if episode is None:
            return _others_alone(had, 100)(kind, offset=offset)
        return [post for post in each(kind) if post.guid == f"S01E{int(episode):02}"]

    had.search = by_episode
    with _Hunt(world, [""] * last, had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        title = hunt.unit.title_id

        def costs() -> int:
            before = len(asked)
            world.now += timedelta(hours=7)
            hunt.search()
            return len(asked) - before

        without = max(costs() for _ in range(4))
        for _ in range(20):
            for one in wishes.in_question(conn, world.now):
                with contextlib.suppress(UnknownDownload):
                    wishes.answer(conn, one.ref, world.now, use=True)
            costs()
        assert len(state.chosen_releases(conn, "tv", title)) == last
        assert max(costs() for _ in range(6)) <= without + 6
        # One not asked for is not missed, and all are found out in time.
        had.offered = {}
        costs()
        assert len(state.chosen_releases(conn, "tv", title)) == last
        for _ in range(12):
            costs()
        assert state.titles_chosen_for(conn) == []


@pytest.mark.parametrize("first", ["S01E01", "S01"])
def test_a_second_yes_for_an_episode_claims_no_room_beside_the_first(world, search, first):  # noqa: F811
    """The one said yes to first, an episode or its season, was missed as the other was asked of,
    and is back."""
    conn, had, other = world.conn, _Episodes({first: 12}), _Episodes({"S01E01": 13})
    by_name = other.search
    other.search = lambda kind, **how: [
        replace(post, guid="B", indexer_id=2, title="Quiet.Engines.S01E01.720p.WEB-DL.H.264-OTH")
        for post in by_name(kind, **how)
    ]
    with _Hunt(world, ["", ""], had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        title = hunt.unit.title_id

        def claims() -> list[int]:
            world.now += timedelta(hours=1)
            hunt.search()
            return [landing.bytes // UNIT for landing, _ in world.engine.wishes()]

        world.may_fetch = lambda unit, indexers: True
        _yes_to_it(world, hunt)
        _second_indexer(conn, hunt.runner, other)
        as_ever, had.search = had.search, lambda *_, **__: []
        assert claims() == []
        [asked] = wishes.in_question(conn, world.now)
        wishes.answer(conn, asked.ref, world.now, use=True)
        assert claims() == [13]

        # A season still brings the other episode too: it stands, and is all that is waited for.
        had.search = as_ever
        assert len(state.chosen_releases(conn, "tv", title)) == (2 if first == "S01" else 1)
        assert claims() == ([12] if first == "S01" else [13])
        assert wishes.in_question(conn, world.now) == []
        had.search = lambda *_, **__: []
        assert claims() == [13], "the other may still come"


def test_the_rest_of_a_chosen_season_is_still_fetched_once_one_of_its_episodes_came(
    world,  # noqa: F811
    search,  # noqa: F811
):
    """It was missed once, as a release of that episode was said yes to, and is back."""
    conn, had = world.conn, _Episodes({"S01": 12})
    with _Hunt(world, ["", ""], had, _Sent(world)) as hunt:
        # The season is of a fit size for its two episodes, though not for one.
        conn.execute("UPDATE engine_quality_profiles SET max_mb_per_min = 0.012")
        conn.execute("UPDATE engine_series SET runtime_minutes = 45")
        _another_quiet_engines(conn)
        world.set_free(10)
        title = hunt.unit.title_id
        first, second = (e["id"] for e in store.list_episodes(conn, title))
        _yes_to_it(world, hunt)
        as_ever, had.search = had.search, lambda *_, **__: []
        world.now += timedelta(days=1)
        assert hunt.search() == "none_found"
        store.record_episode_file(conn, (first,), "1.mkv", ISO, size_bytes=UNIT)
        world.listed(world.library / "Quiet Engines" / "1.mkv", 1)
        wishes.search_again(conn, world.now)
        assert state.titles_chosen_for(conn) != [] and world.engine.wishes() == ()

        had.search = as_ever
        world.now += timedelta(hours=1)
        assert hunt.search() == "no_space"
        assert wishes.in_question(conn, world.now) == []
        assert [landing.bytes for landing, _ in world.engine.wishes()] == [12 * UNIT]
        world.set_free(40)
        assert wishes.search_again(conn, world.now) == 1
        assert hunt.search() == "grabbed"

        # The file that came is not for it to replace.
        items = conn.execute("SELECT episode_id FROM engine_grab_items").fetchall()
        assert [tuple(row) for row in items] == [(second,)]
        assert state.titles_chosen_for(conn) == []


def test_a_word_on_the_rest_of_a_season_ends_its_choice_and_nothing_less_does(world, search):  # noqa: F811
    """One of its episodes came, and then a release of the other is said yes to."""
    conn, had = world.conn, _Episodes({"S01": 12})
    with _Hunt(world, ["", ""], had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        title = hunt.unit.title_id
        _yes_to_it(world, hunt)
        first = store.list_episodes(conn, title)[0]["id"]
        store.record_episode_file(conn, (first,), "1.mkv", ISO, size_bytes=UNIT)
        wishes.search_again(conn, world.now)
        [season] = state.chosen_releases(conn, "tv", title)

        had.offered = {"S01E02": 13}
        world.now += timedelta(days=1)
        asked = _yes_to_it(world, hunt)

        [left] = state.chosen_releases(conn, "tv", title)
        assert left["wish"]["ref"] == asked.ref != season["wish"]["ref"]


def _came(world, hunt, episodes: int, *, marked: str | None = None, looks: bool = True) -> None:  # noqa: F811
    """A file of each of the first *episodes* came another way, and the choices are looked
    through."""
    conn = world.conn
    for n, episode in enumerate(store.list_episodes(conn, hunt.unit.title_id)[:episodes], 1):
        if episode["file_id"] is not None:
            continue
        store.record_episode_file(conn, (episode["id"],), f"{n}.mkv", ISO, size_bytes=UNIT)
        world.listed(world.library / "Quiet Engines" / f"{n}.mkv", 1)
    conn.execute("UPDATE engine_episode_files SET other_show_state = ?", (marked,))
    conn.commit()
    world.set_free(10)
    if looks:
        wishes.search_again(conn, world.now)


@pytest.mark.parametrize(
    ("came", "why", "makes_room"),
    [
        (0, "", True),
        (2, "", True),
        (3, "", False),
        (2, "chosen before the number was kept", False),
        (3, "marked for replacement", False),
    ],
)
def test_titles_go_for_a_chosen_season_only_while_half_its_episodes_have_no_file(
    world,  # noqa: F811
    search,  # noqa: F811
    came,
    why,
    makes_room,
):
    conn, had = world.conn, _Episodes({"S01": 12})
    with _Hunt(world, [""] * 4, had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        _yes_to_it(world, hunt)
        if why == "chosen before the number was kept":
            conn.execute("UPDATE engine_meta SET value = json_remove(value, '$[0].of')")
            conn.commit()
        _came(world, hunt, came, marked="again" if why == "marked for replacement" else None)

        world.now += timedelta(hours=1)
        assert hunt.search() == "no_space"
        assert wishes.in_question(conn, world.now) == [], "they said yes to it already"
        assert len(world.engine.wishes()) == makes_room
        assert world.evicts() == (12 if makes_room else 0)
        assert state.titles_chosen_for(conn) != []


def test_no_title_goes_for_a_season_chosen_before_the_number_was_kept_from_when_a_file_of_it_is_there(
    world,  # noqa: F811
    search,  # noqa: F811
):
    """A search ends after the file came, and before the choices are next looked through."""
    conn, had = world.conn, _Episodes({"S01": 12})
    with _Hunt(world, [""] * 4, had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        _yes_to_it(world, hunt)
        conn.execute("UPDATE engine_meta SET value = json_remove(value, '$[0].of', '$[0].pack')")
        conn.commit()
        assert len(world.engine.wishes()) == 1, "all of it is missing"
        _came(world, hunt, 1, looks=False)

        world.now += timedelta(hours=1)
        hunt.search()
        for _ in range(2):
            assert world.engine.wishes() == () and world.evicts() == 0
            wishes.search_again(conn, world.now)


def test_a_season_of_which_little_is_missing_takes_only_room_no_title_goes_for(
    world,  # noqa: F811
    search,  # noqa: F811
    monkeypatch,
):
    conn, had = world.conn, _Episodes({"S01": 12})
    monkeypatch.setattr(downloads_space, "GB", UNIT)
    monkeypatch.setattr(downloads_space, "library_disks", lambda conn: run.library_disks(conn))
    monkeypatch.setattr(titles, "now_utc", lambda: world.now)
    with _Hunt(world, [""] * 4, had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        _yes_to_it(world, hunt)
        _came(world, hunt, 3)
        # It would fit, but into the 10 units that are to stay free.
        world.set_free(14)
        world.now += timedelta(hours=1)
        assert hunt.search() == "no_space" and had.fetched == []

        with monkeypatch.context() as shown:
            shown.setattr(current, "_published", [_live(world, hunt)])
            titles.reset()
            [row] = [r for r in titles.built(conn, "0" * 64).rows if r.media == TitleKey("tv", 900)]
            titles.reset()
        assert (row.item["told"], row.item["room"]["need"]) == ("no_space", 8 * UNIT)
        assert "room" not in row.item["can"]

        world.set_free(40)
        world.now += timedelta(hours=1)
        assert hunt.search() == "grabbed"
        last = store.list_episodes(conn, hunt.unit.title_id)[3]["id"]
        items = conn.execute("SELECT episode_id FROM engine_grab_items").fetchall()
        assert [tuple(row) for row in items] == [(last,)]
        # Nor does one go for it on its way, though the room is taken by something else.
        world.set_free(12)
        assert world.evicts() == 0


def test_a_season_taken_back_as_its_room_was_wanted_is_not_asked_about_again(world, search):  # noqa: F811
    conn, had = world.conn, _Episodes({"S01": 12})
    with _Hunt(world, [""] * 4, had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        _yes_to_it(world, hunt)
        _came(world, hunt, 3)
        world.set_free(40)
        assert hunt.search() == "grabbed"
        [ref] = _states(world)

        world.set_free(10)
        assert allowance.take_back(conn, ref, world.now)
        world.now += timedelta(hours=1)
        assert hunt.search() == "no_space"
        assert wishes.in_question(conn, world.now) == [] and world.engine.wishes() == ()
        # It ends with the last of its episodes.
        _came(world, hunt, 4)
        assert state.titles_chosen_for(conn) == []


@pytest.mark.parametrize("fits", [True, False])
def test_a_season_of_which_little_is_missing_shuts_out_no_other_release_of_that(
    world,  # noqa: F811
    search,  # noqa: F811
    fits,
):
    conn, had = world.conn, _Episodes({"S01": 20})
    with _Hunt(world, [""] * 4, had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        season = _yes_to_it(world, hunt)
        _came(world, hunt, 3)
        had.offered = {"S01": 20, "S01E04": 2}
        world.set_free(14 if fits else 11)
        world.now += timedelta(hours=1)

        if fits:
            assert hunt.search() == "grabbed" and had.fetched == ["S01E04"]
            return
        single = _yes_to_it(world, hunt)
        assert single.name != season.name
        assert [landing.ref for landing, _ in world.engine.wishes()] == [single.ref]
        [left] = state.chosen_releases(conn, "tv", hunt.unit.title_id)
        assert left["wish"]["ref"] == single.ref


SILENT = "gone, and the first queries never get an answer"


@pytest.mark.parametrize("fate", ["gone", "offered by its name alone", SILENT])
def test_a_season_chosen_before_it_was_kept_how_is_looked_for_a_few_queries_at_a_time(
    world,  # noqa: F811
    search,  # noqa: F811
    fate,
):
    conn, had, asked = world.conn, _Episodes({"S01": 12}), []
    brings = had.search

    def answers(kind, *, ids=None, episode=None, **how):
        asked.append((ids is None, episode))
        if fate == SILENT and ids and int(episode or 0) in range(1, 7):
            raise NewznabUnsupportedSearchError("not like that")
        # The very last of all the queries that can have found it.
        named = ids is None and episode is None and how.get("season") == 1
        return brings(kind) if fate == "offered by its name alone" and named else []

    with _Hunt(world, [""] * 24, had, _Sent(world)) as hunt:
        conn.execute("UPDATE engine_series SET tvdb_id = 4242")
        _another_quiet_engines(conn)
        world.set_free(10)
        _yes_to_it(world, hunt)
        title = hunt.unit.title_id
        [one] = state.chosen_releases(conn, "tv", title)
        kept = {part: one[part] for part in ("season", "episodes", "copies", "wish")}
        state.forget_chosen(conn, "tv", title, one["copies"])
        had.search = answers

        def costs() -> int:
            before = len(asked)
            world.now += timedelta(days=1)
            hunt.search()
            return len(asked) - before

        without = max(costs() for _ in range(8))
        asked.clear()
        state._set_chosen(conn, "tv", title, [kept])
        conn.commit()
        days = 0
        while state.titles_chosen_for(conn) and days < 40:
            days += 1
            assert costs() <= without + 8
            if fate != "offered by its name alone":
                assert world.engine.wishes() == ()
        if fate == "gone":
            assert 14 <= days <= 30
        elif fate == SILENT:
            assert {int(e) for _, e in asked if e} == set(range(1, 25)), "each has its turn"
        else:
            assert days == 40 and len(world.engine.wishes()) == 1


def test_a_choice_made_of_a_whole_show_stands_as_its_other_seasons_are_searched(
    world,  # noqa: F811
    search,  # noqa: F811
):
    conn, had = world.conn, _Episodes({"S01E01": 12})
    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        title = hunt.unit.title_id
        aired = (NOW - timedelta(days=400)).isoformat()
        listed = [
            {"tmdb_episode_id": n, "season_number": n, "episode_number": 1, "air_date_utc": aired}
            for n in (1, 2)
        ]
        store.refresh_episodes(conn, title, listed, ISO)
        world.set_free(10)
        hunt.unit = Unit("tv", title)
        _yes_to_it(world, hunt)
        for season in (2, 2, 1, 2):
            hunt.unit = Unit("tv", title, season)
            world.now += timedelta(hours=9)
            assert hunt.search() != "chosen_over"
            assert len(world.engine.wishes()) == 1


def test_a_choice_made_of_a_whole_show_is_told_of_by_the_search_of_its_season(
    world,  # noqa: F811
    search,  # noqa: F811
):
    conn, had = world.conn, _Episodes({"S01E01": 12})
    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        season, hunt.unit = hunt.unit, Unit("tv", hunt.unit.title_id)
        _yes_to_it(world, hunt)
        hunt.unit, had.offered = season, {}
        hunt.search()
        assert world.engine.wishes() == ()
        world.now += timedelta(days=1)
        assert hunt.search() == "chosen_gone" and state.titles_chosen_for(conn) == []


@pytest.mark.parametrize("page", [False, True], ids=["by its name", "on a later page"])
def test_a_choice_still_offered_outlasts_weekly_searches(world, search, page):  # noqa: F811
    """As of a title that was given up on."""
    conn = world.conn
    had = _Hidden("Quiet Engines", "S01E01", page=page)
    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        conn.execute("UPDATE engine_series SET tvdb_id = 4242")
        _another_quiet_engines(conn)
        had.posted = True
        world.set_free(10)
        while hunt.search() != "unsure_no_space":
            world.now += timedelta(hours=3)
        (asked,) = wishes.in_question(conn, world.now)
        wishes.answer(conn, asked.ref, world.now, use=True)
        for _ in range(8):
            world.now += timedelta(days=7)
            assert hunt.search() == "no_space"
        assert state.titles_chosen_for(conn) != []


@pytest.mark.parametrize("how", ["silent", "switched off", "at its daily limit"])
def test_a_choice_outlasts_an_indexer_that_tells_nothing_for_weeks(world, search, how):  # noqa: F811
    conn, had = world.conn, _Episodes({"S01E01": 12})
    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(10)
        none = SimpleNamespace(search=lambda *_, **__: [])
        [first] = hunt.runner._indexers
        second = _second_indexer(conn, hunt.runner, none)
        assert hunt.search() == "unsure_no_space"
        (asked,) = wishes.in_question(conn, world.now)
        wishes.answer(conn, asked.ref, world.now, use=True)
        as_ever = had.search
        if how == "silent":
            had.search = _no_answer
        elif how == "switched off":
            hunt.runner.set_indexers([replace(first, enabled=False), second])
        else:
            hunt.runner.set_indexers([replace(first, daily_query_limit=0), second])
        for _ in range(20):
            world.now += timedelta(days=1)
            if how == "at its daily limit":  # which counts from the day's first query
                hunt.runner._status.begin_query(first.id)
            hunt.search()
        assert state.titles_chosen_for(conn) != []

        had.search = as_ever
        hunt.runner.set_indexers([first, second])
        world.now += timedelta(days=1)
        assert hunt.search() == "no_space"


def test_no_title_goes_for_a_chosen_release_from_when_it_is_not_seen_until_it_is_again(
    world,  # noqa: F811
    search,  # noqa: F811
):
    """Its indexer has more posts than are ever read, so none can tell that it is gone."""
    conn, had = world.conn, _Episodes({"S01E01": 12})
    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(12)
        assert hunt.search() == "unsure_no_space"
        (asked,) = wishes.in_question(conn, world.now)
        wishes.answer(conn, asked.ref, world.now, use=True)
        assert world.evicts() == 10
        as_ever, had.search = had.search, _others_alone(had, 100)
        assert wishes.search_again(conn, world.now) == 1
        assert hunt.search() == "none_taken" and state.titles_chosen_for(conn) != []

        # What is free is taken meanwhile: nothing more goes for it, and its row waits for no room.
        world.set_free(11)
        assert world.engine.wishes() == () and world.evicts() == 0
        [row] = [q for q in _live(world).queue() if q.title == "Quiet Engines"]
        assert (row.attention, row.size_bytes) == ("", 0)

        had.search = as_ever
        assert hunt.search() == "no_space"
        assert [landing.ref for landing, _ in world.engine.wishes()] == [asked.ref]


def test_a_release_said_to_be_it_is_fetched_by_the_first_search_there_is_room_for(
    world,  # noqa: F811
    search,  # noqa: F811
    home,  # noqa: F811
):
    """Its title is asked for by an id, which does not bring it."""
    conn, tv = world.conn, TitleKey("tv", 900)
    had = _Hidden("Quiet Engines", "S01E01", page=False)
    with _Hunt(world, [""], had, _Sent(world)) as hunt:
        conn.execute("UPDATE engine_series SET tvdb_id = 4242")
        _another_quiet_engines(conn)
        had.posted = True
        world.set_free(10)
        while hunt.search() != "unsure_no_space":
            world.now += timedelta(hours=3)
        (asked,) = wishes.in_question(conn, world.now)
        wishes.answer(conn, asked.ref, world.now, use=True)
        world.now += timedelta(hours=9)
        assert hunt.search() == "no_space"
        assert wishes.search_again(conn, world.now) == 0

        press.place(conn, show(home, tv, searched=True), by="sam", now=world.now)
        home.run_pass()
        assert gone(home) and wishes.search_again(conn, world.now) == 1
        # An indexer that does not answer is not asked at every look.
        search_as_ever, had.search = had.search, _no_answer
        assert hunt.search() == "unavailable"
        world.now += timedelta(minutes=1)
        assert wishes.search_again(conn, world.now) == 0
        had.search = search_as_ever
        world.now += timedelta(minutes=30)
        assert wishes.search_again(conn, world.now) == 1
        assert hunt.search() == "grabbed" and had.fetched == ["S01E01"]
    assert world.engine.wishes() == () and state.titles_chosen_for(conn) == []


def _no_answer(*_args, **_kwargs):
    raise NewznabError("no answer")


@pytest.mark.parametrize("pack", ["S01", "S01E01"])
def test_the_question_of_a_release_found_names_the_picked_copy_a_yes_ends(
    world,  # noqa: F811
    search,  # noqa: F811
    pack,
):
    """The first episode is missing, and another copy picked for the second one's file."""
    conn = world.conn
    with _Hunt(world, ["", "again"], _Episodes({"S01E02": 14}), _Sent(world)) as hunt:
        _another_quiet_engines(conn)
        world.set_free(11)
        [release] = _live(world, hunt).search_releases(TitleKey("tv", 900), 1)
        ref = _live(world, hunt).grab(release, replace_existing=True, picked=True, waits=True)
        hunt.indexer.offered = {pack: 14}
        hunt.restart()
        assert hunt.search() == "unsure_no_space"
        engine = _live(world, hunt)
        kept = next(q.kept for q in engine.queue() if q.kept is not None)

        engine.answer_found(kept.ref, use=True)
        world.set_free(60)
        assert hunt.search() == "grabbed"
        wishes.tidy(conn, world.now)

        waits = ref in [q.ref for q in engine.queue()]
        assert (kept.pick, kept.stops_pick, waits) == (
            (release.name, True, False) if pack == "S01" else ("", False, True)
        )


@pytest.mark.parametrize("then", ["has it no more", "is removed"])
def test_an_admins_yes_ends_only_once_every_post_of_the_release_is_seen_gone(two, then):
    conn, runner = two.world.conn, two.hunt.runner
    [first] = runner._indexers
    [post] = two.indexer.search("movie")
    offers = [replace(post, guid="other", indexer_id=2)]
    client = SimpleNamespace(search=lambda *_, **__: list(offers))
    second = _second_indexer(conn, runner, client)
    assert two.hunt.search() == "unsure_no_space"
    _yes(two)
    [one] = state.chosen_releases(conn, "movie", two.film)
    assert sorted(one["copies"]) == [(1, "g"), (2, "other")]

    # The first still lists what it said is gone, and the second may be asked no more today.
    state.add_blocklist(
        conn, "movie", two.film, post.title, ISO, guid="g", indexer_id=1, reason=GONE
    )
    runner.set_indexers([first, replace(second, daily_query_limit=1)])
    assert two.hunt.search() == "none_taken"
    assert state.titles_chosen_for(conn) == [("movie", two.film)]

    if then == "is removed":
        config_store.delete_indexer(conn, 2)
        runner.set_indexers([first])
    else:
        offers.clear()
        runner.set_indexers([first, second])
        two.hunt.search()
        assert state.titles_chosen_for(conn) != [], "one search alone tells it"
        two.world.now += timedelta(hours=6)
    assert two.hunt.search() == "chosen_gone"
    assert state.titles_chosen_for(conn) == []


def test_with_eviction_off_a_release_in_doubt_gets_its_room_by_a_yes_and_then_a_press(two, home):  # noqa: F811
    assert two.hunt.search() == "unsure_no_space"
    with pytest.raises(press.Refused):
        show(home, FILM, searched=True)
    _yes(two)
    shown = show(home, FILM, searched=True)
    assert home.evicts() == 0
    press.place(home.conn, shown, by="sam", now=home.now)
    home.run_pass()
    assert gone(home) == set(names(shown)) != set()
    assert two.hunt.search() == "grabbed"


def test_a_yes_that_ends_leaves_the_copy_chosen_for_another_episode_waiting(world, search):  # noqa: F811
    """Of one season: a release in doubt an admin said to use for what is missing, and another copy
    picked in place of the first episode's file."""
    conn = world.conn
    with _Hunt(world, ["", ""], _Episodes({"S01E01": 14}), _Sent(world)) as hunt:
        first, second = (e["id"] for e in store.list_episodes(conn, hunt.unit.title_id))
        store.record_episode_file(conn, (first,), "1.mkv", ISO, size_bytes=UNIT)
        world.listed(world.library / "Quiet Engines" / "1.mkv", 1)
        world.set_free(11)
        job = search_state.enqueue(conn, hunt.unit, "backlog", ISO)
        conn.execute(
            "UPDATE engine_search_jobs SET started_at = ?, finished_at = ?,"
            " outcome = 'unsure_no_space'",
            (ISO, ISO),
        )
        conn.commit()
        found = {"guid": "e2", "release_title": "Quiet.Engines.S01E02", "size_bytes": 14 * UNIT}
        found |= {"indexer_id": 1, "rank": 0, "parsed": {"episode_ids": [second], "unsure": True}}
        found["rejection"] = json.dumps([{"kind": "room", "reason": "no_space", "text": "no room"}])
        state.record_candidates(conn, job, [found], (NOW + timedelta(days=1)).isoformat())
        (asked,) = wishes.in_question(conn, NOW)
        wishes.answer(conn, asked.ref, NOW, use=True)
        engine = _live(world, hunt)
        [other] = engine.search_releases(TitleKey("tv", 900), 1)
        ref = engine.grab(other, replace_existing=True, picked=True, waits=True)
        assert len(world.engine.wishes()) == 2

        store.record_episode_file(conn, (second,), "2.mkv", ISO, size_bytes=UNIT)
        world.listed(world.library / "Quiet Engines" / "2.mkv", 1)
        wishes.search_again(conn, NOW)

        assert state.titles_chosen_for(conn) == []
        assert [(q.ref, q.unfetched) for q in engine.queue() if q.unfetched] == [(ref, True)]
        ended = "SELECT reason, outcome FROM engine_search_jobs WHERE finished_at IS NOT NULL"
        assert dict(conn.execute(ended).fetchall()) == {
            "backlog": "chosen_over",
            "chosen": "no_space",
        }


@pytest.mark.parametrize("kept_for", [0, 1])
def test_a_picked_season_is_said_to_stop_only_for_an_episode_whose_file_it_replaces(
    world,  # noqa: F811
    search,  # noqa: F811
    kept_for,
):
    conn = world.conn
    with _Hunt(world, ["", ""], _Episodes({"S01": 14}), _Sent(world)) as hunt:
        show_id = hunt.unit.title_id
        episodes = [e["id"] for e in store.list_episodes(conn, show_id)]
        store.record_episode_file(conn, (episodes[0],), "1.mkv", ISO, size_bytes=UNIT)
        world.listed(world.library / "Quiet Engines" / "1.mkv", 1)
        grab = state.begin_grab(
            conn, tracking_id="kept", kind="tv", title_id=show_id, release_title="Kept",
            origin="upgrade" if kept_for == 0 else "press", now=ISO,
            episode_ids=[episodes[kept_for]],
        )  # fmt: skip
        conn.execute("UPDATE engine_grabs SET state = 'failed' WHERE id = ?", (grab,))
        conn.execute("UPDATE engine_grab_items SET active = 0")
        conn.commit()
        assert state.hold_failed_grab(
            conn, grab, ISO, error=not_placed_reason(UNIT, "it may be another show's"),
            in_doubt=True, kept_file=json.dumps({"file": "a.mkv", "videos": 1, "bytes": UNIT}),
        )  # fmt: skip
        world.set_free(11)
        engine = _live(world, hunt)
        [pack] = engine.search_releases(TitleKey("tv", 900), 1)
        picked = engine.grab(pack, replace_existing=True, picked=True, waits=True)
        kept = reads.kept_copy(conn, state.get_grab(conn, grab))

        engine.use_kept("kept", replace=kept.replaces)
        wishes.tidy(conn, world.now)

        ended = picked not in [q.ref for q in engine.queue()]
        assert (kept.stops_pick, ended) == ((True, True) if kept_for == 0 else (False, False))


def test_the_copy_an_admin_picked_waits_no_longer_once_they_say_to_use_one_kept_in_doubt(chosen):
    world, conn = chosen.world, chosen.world.conn  # noqa: F811
    grab = state.begin_grab(
        conn, tracking_id="kept", kind="movie", title_id=chosen.film, movie_id=chosen.film,
        release_title="Glass.Harbour.1080p-GRP", origin="press", now=ISO,
    )  # fmt: skip
    conn.execute("UPDATE engine_grabs SET state = 'failed' WHERE id = ?", (grab,))
    conn.execute("UPDATE engine_grab_items SET active = 0")
    conn.commit()
    assert state.hold_failed_grab(
        conn, grab, ISO, error=not_placed_reason(UNIT, "it may be another film's"), in_doubt=True,
        kept_file=json.dumps({"file": "a.mkv", "videos": 1, "bytes": UNIT}),
    )  # fmt: skip
    assert not reads.kept_copy(conn, state.get_grab(conn, grab)).stops_pick
    picked = chosen.pick()
    # The question says that a yes ends the wait for it.
    assert reads.kept_copy(conn, state.get_grab(conn, grab)).stops_pick
    there = store.get_movie(conn, chosen.film)["file_id"]

    chosen.engine().use_kept("kept", replace=[there])

    assert [(q.ref, q.status) for q in chosen.engine().queue()] == [("kept", QueueStatus.IMPORTING)]
    assert world.engine.wishes() == () and world.evicts() == 0
    chosen.look()
    assert chosen.indexer.fetched == []
    [end] = [e for e in chosen.engine().events() if e.ref == picked]
    assert (end.kind, end.reason) == (EventKind.CANCELLED, ANOTHER_COPY)


def test_a_row_asks_of_the_release_in_doubt_and_after_the_yes_says_that_room_is_wanting(
    two, monkeypatch
):
    world = two.world  # noqa: F811
    monkeypatch.setattr(downloads_space, "GB", UNIT)
    monkeypatch.setattr(downloads_space, "library_disks", lambda conn: run.library_disks(conn))
    monkeypatch.setattr(titles, "now_utc", lambda: world.now)
    monkeypatch.setattr(current, "_published", [_live(world, two.hunt)])

    def row():
        titles.reset()
        rows = titles.built(world.conn, "0" * 64).rows
        titles.reset()
        return next(one.item for one in rows if one.media == FILM)

    asks = row()
    assert (asks["stuck"], asks["kept"]["found"]) == ("doubt", True)
    assert "use" in asks["can"] and "room" not in asks["can"]

    _yes(two)

    wants = row()
    assert wants["stuck"] == "room" and "kept" not in wants
    assert wants["room"]["need"] == 11 * UNIT
    assert "room" in wants["can"] and "use" not in wants["can"]
