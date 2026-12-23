"""A copy a person chose in place of a file, and that there is no room for: it waits, room is made
for it by the usual rules, and that very copy is then fetched. Real searches and passes, over real
files."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain.downloads import space as downloads_space
from mediaman.domain.downloads import titles
from mediaman.domain.engine import current, state
from mediaman.domain.engine.api import (
    ANOTHER_COPY,
    NO_ROOM,
    NO_ROOM_CAME,
    STOPPED,
    EventKind,
    GrabRefused,
    QueueStatus,
    TitleKey,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.indexers.newznab import (
    NewznabError,
    NewznabIndexerError,
)
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.search import wishes
from mediaman.domain.engine.search.context import load_context
from mediaman.domain.eviction import press, run
from mediaman.web.repository.history import Filters, history_page, viewer_for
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
        #: Those of the releases that are not the usual one, by what they are offered under.
        self.names: dict[str, str] = {}

    def search(self, kind, **how):
        if self.down:
            raise NewznabError("no answer")
        usual = "Glass.Harbour.2020.1080p.BluRay.x264-GRP"
        return [
            replace(item, title=self.names.get(item.guid, usual))
            for item in super().search(kind, **how)
        ]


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
def test_no_title_goes_for_a_copy_of_a_file_kept_since_but_the_very_one_a_person_picked(
    chosen, picked
):
    """Another copy, which mediaman chose, is refused the place of a file a person keeps."""
    conn = chosen.world.conn
    chosen.pick()
    conn.execute(
        "UPDATE engine_release_candidates SET parsed = json_set(parsed, '$.picked', json(?))",
        (json.dumps(picked),),
    )
    conn.commit()
    assert len(chosen.engine().wishes()) == 1
    conn.execute("UPDATE engine_movie_files SET other_show_state = 'kept'")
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
def test_what_is_to_replace_a_marked_file_only_waits_for_room(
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
        assert row.item["state"] == ("needs_attention" if marked == "" else "waiting_for_space")


# --- a copy or a release in doubt that an admin says is the title's, and room for it ---------------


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


SILENT = "gone, and the first queries never get an answer"


def _no_answer(*_args, **_kwargs):
    raise NewznabError("no answer")


# --- A film with no file: nothing is there to play while the choice waits ---------------------


def _without_a_file(chosen, *, units: int = 12) -> None:
    """The film, not in the library yet, and a release of it of *units*: 11 are free, of which 10
    stay so."""
    conn = chosen.world.conn
    conn.execute("UPDATE engine_movies SET file_id = NULL")
    conn.execute("DELETE FROM engine_movie_files")
    conn.execute("DELETE FROM media_items WHERE id = 'own'")
    conn.commit()
    chosen.file.unlink()
    chosen.indexer.offered = {"g": units}
    chosen.world.set_free(11)


def _choose(chosen, guid: str = "g", *, by_hand: bool = False) -> str:
    """The copy *guid*, chosen while there is no room for it."""
    engine = chosen.engine()
    release = next(r for r in engine.search_releases(FILM) if r.guid == guid)
    if not by_hand:
        return engine.grab(release, picked=True, waits=True)
    verdict, ctx = chosen.hunt.runner.verdict_for(release)
    return wishes.keep(
        chosen.world.conn, ctx.unit, verdict.candidate, chosen.world.now, picked=True, by_hand=True
    )


@pytest.mark.parametrize("name", ["", "Glass.Harbour.2020.2160p.BluRay.x264-GRP"])
def test_a_copy_chosen_for_a_film_with_no_file_waits_through_a_restart_and_is_fetched(chosen, name):
    """The second is one the home's rules refuse: it was chosen over them."""
    world = chosen.world  # noqa: F811
    _without_a_file(chosen)
    if name:
        chosen.indexer.names = {"g": name}

    ref = _choose(chosen, by_hand=bool(name))
    chosen.look()
    [waits] = [q for q in chosen.engine().queue() if q.unfetched]
    assert waits.ref == ref
    assert not waits.replaces_existing, "nothing is there to be another copy of"
    assert chosen.indexer.fetched == []

    assert world.evicts() > 0
    chosen.hunt.restart()
    world.now += timedelta(hours=7)
    chosen.look()
    assert chosen.indexer.fetched == ["g"]
    assert _states(world) == {ref: "queued"}


def test_a_copy_the_rules_refuse_is_not_fetched_unless_it_was_chosen_by_hand(chosen):
    world = chosen.world  # noqa: F811
    _without_a_file(chosen)
    ref = _choose(chosen)
    chosen.indexer.names = {"g": "Glass.Harbour.2020.2160p.BluRay.x264-GRP"}
    chosen.hunt.restart()
    assert world.evicts() > 0
    world.now += timedelta(hours=7)

    chosen.look()

    assert chosen.indexer.fetched == []
    assert [e.kind for e in chosen.engine().events() if e.ref == ref] == [EventKind.FAILED]


@pytest.mark.parametrize("how", ["it came", "it is coming"])
def test_a_choice_for_a_film_with_no_file_ends_once_another_copy_is_there_or_coming(chosen, how):
    world = chosen.world  # noqa: F811
    _without_a_file(chosen)
    ref = _choose(chosen)
    if how == "it came":
        store.record_movie_file(world.conn, chosen.film, "other.mkv", ISO, size_bytes=UNIT)
    else:
        state.begin_grab(
            world.conn, tracking_id="other", kind="movie", title_id=chosen.film,
            release_title="Other", origin="backlog", now=ISO, movie_id=chosen.film,
        )  # fmt: skip

    chosen.look()

    assert not any(q.unfetched for q in chosen.engine().queue())
    [end] = [e for e in chosen.engine().events() if e.ref == ref]
    assert (end.kind, end.reason) == (EventKind.CANCELLED, ANOTHER_COPY)


def _history(world) -> list[dict]:  # noqa: F811
    world.conn.execute(
        "INSERT INTO admin_users (username, password_hash, role, created_at)"
        " VALUES ('alex', 'x', 'admin', '2026-01-01')"
    )
    world.conn.commit()
    page = history_page(world.conn, viewer_for(world.conn, "alex"), Filters(action="downloads"))
    return [_build_item(entry) for entry in page.entries]


def test_a_choice_for_a_film_with_no_file_ends_after_a_day_and_is_looked_for_again(chosen):
    world = chosen.world  # noqa: F811
    _without_a_file(chosen, units=40)
    ref = _choose(chosen)
    world.now += timedelta(hours=23)
    chosen.look()
    assert [q.ref for q in chosen.engine().queue() if q.unfetched] == [ref]

    world.now += timedelta(hours=2)
    chosen.look()

    assert not any(q.unfetched for q in chosen.engine().queue())
    [line] = _history(world)
    assert "Glass.Harbour.2020.1080p.BluRay.x264-GRP" in line["detail"]
    assert "no room for it in a day" in line["detail"]
    chosen.indexer.offered = {"small": 1}
    assert chosen.hunt.search() == "grabbed"
    assert chosen.indexer.fetched == ["small"]


@pytest.mark.parametrize("reason", ["backlog", "press", "retry"])
def test_nothing_else_is_fetched_for_a_film_while_the_choice_of_a_copy_waits(chosen, reason):
    world = chosen.world  # noqa: F811
    _without_a_file(chosen)
    ref = _choose(chosen)
    chosen.indexer.offered = {"small": 1}

    chosen.hunt.search(reason)

    assert chosen.indexer.fetched == []
    assert Unit("movie", chosen.film) not in {
        u.unit for u in planner.wanted_lists(world.conn, world.now).missing
    }
    assert [q.ref for q in chosen.engine().queue() if q.unfetched] == [ref]
    # Once the day is over, it is a title like any other.
    world.now += timedelta(hours=25)
    assert chosen.hunt.search(reason) == "grabbed"


def test_no_title_goes_for_the_automatic_wish_while_a_chosen_copy_waits(chosen):
    world = chosen.world  # noqa: F811
    _without_a_file(chosen)
    assert chosen.hunt.search() == "no_space"
    assert len(world.engine.wishes()) == 1

    ref = _choose(chosen)

    assert [landing.ref for landing, _ in world.engine.wishes()] == [ref]


def test_nothing_else_is_fetched_for_a_season_while_the_choice_of_a_pack_waits(
    world,  # noqa: F811
    search,  # noqa: F811
):
    offers = _Episodes({"S01": 14})
    with _Hunt(world, ["", ""], offers, _Sent(world)) as hunt:
        world.set_free(11)
        engine = _live(world, hunt)
        [pack] = engine.search_releases(TitleKey("tv", 900), 1)
        engine.grab(pack, picked=True, waits=True)
        offers.offered = {"S01E01": 1}

        hunt.search()

        assert offers.fetched == []
        assert planner.wanted_lists(world.conn, world.now).missing == ()


@pytest.mark.parametrize("by_hand", [(False, False), (False, True), (True, True)])
def test_a_new_choice_takes_the_place_of_one_that_only_waits(chosen, by_hand):
    world = chosen.world  # noqa: F811
    _without_a_file(chosen)
    chosen.indexer.offered = {"g": 12, "h": 13}
    chosen.indexer.names = {"h": "Glass.Harbour.2020.1080p.WEB-DL.H.264-OTHER"}
    first = _choose(chosen, "g", by_hand=by_hand[0])

    second = _choose(chosen, "h", by_hand=by_hand[1])

    assert [q.ref for q in chosen.engine().queue() if q.unfetched] == [second]
    [end] = [e for e in chosen.engine().events() if e.ref == first]
    assert (end.kind, end.reason) == (EventKind.CANCELLED, ANOTHER_COPY)
    assert world.evicts() > 0
    chosen.look()
    assert chosen.indexer.fetched == ["h"]


@pytest.mark.parametrize("size", [1, 13])
def test_a_copy_chosen_by_hand_gives_way_to_no_search_for_another_sound_language(chosen, size):
    """With room for that one or without."""
    _without_a_file(chosen)
    chosen.indexer.offered = {"g": 12, "h": size}
    chosen.indexer.names = {"h": "Glass.Harbour.2020.1080p.WEB-DL.H.264-OTHER"}
    ref = _choose(chosen, "g", by_hand=True)

    with pytest.raises(GrabRefused):
        _choose(chosen, "h")

    assert chosen.indexer.fetched == []
    assert [q.ref for q in chosen.engine().queue() if q.unfetched] == [ref]


def test_a_copy_chosen_by_hand_keeps_its_place_though_another_was_judged_before_it(chosen):
    """The other press looked before this one was kept: only keeping it can tell."""
    _without_a_file(chosen)
    release = chosen.engine().search_releases(FILM)[0]
    verdict, ctx = chosen.hunt.runner.verdict_for(release)
    ref = _choose(chosen, by_hand=True)

    with pytest.raises(GrabRefused):
        wishes.keep(chosen.world.conn, ctx.unit, verdict.candidate, chosen.world.now, picked=True)

    assert [q.ref for q in chosen.engine().queue() if q.unfetched] == [ref]


def test_a_copy_chosen_by_hand_waits_one_day_even_beside_a_file(chosen):
    world = chosen.world  # noqa: F811
    chosen.indexer.offered = {"g": 40}
    ref = _choose(chosen, by_hand=True)
    world.now += timedelta(hours=23)
    chosen.look()
    assert [q.ref for q in chosen.engine().queue()] == [ref]

    world.now += timedelta(hours=2)
    chosen.look()

    assert chosen.engine().queue() == ()
    [line] = _history(world)
    assert "no room for it in a day" in line["detail"]


# --- What may take the place of a chosen copy once it is here ----------------------------------

PASSED_OVER = "you chose the copy that is here, and this one was on offer then"


@pytest.mark.parametrize(
    ("picked", "chose_at", "taken"),
    [
        (True, timedelta(0), False),
        (True, -timedelta(hours=4), True),
        (False, timedelta(0), True),
    ],
    ids=["on offer then", "posted since", "nobody chose it"],
)
def test_only_a_copy_posted_since_the_choice_takes_the_place_of_a_chosen_one_by_itself(
    chosen, picked, chose_at, taken
):
    """The better copy was posted three hours before now."""
    world = chosen.world  # noqa: F811
    conn = world.conn
    at = (NOW + chose_at).isoformat()
    grab = state.begin_grab(
        conn, tracking_id="had", kind="movie", title_id=chosen.film, release_title="Had",
        origin="press", now=at, movie_id=chosen.film, picked=int(picked),
    )  # fmt: skip
    conn.execute("UPDATE engine_grabs SET state = 'imported'")
    conn.execute("UPDATE engine_grab_items SET active = 0")
    conn.execute(
        "UPDATE engine_movie_files SET quality_name = 'HDTV-720p', quality_known = 1,"
        " imported_from_grab_id = ?",
        (grab,),
    )
    conn.commit()
    chosen.indexer.offered = {"g": 5}
    world.set_free(100)

    [release] = chosen.engine().search_releases(FILM)
    chosen.hunt.search("cutoff")

    assert [r.text for r in release.rejections] == ([] if taken else [PASSED_OVER])
    assert chosen.indexer.fetched == (["g"] if taken else [])


def test_an_episode_knows_when_its_file_was_chosen(world, search):  # noqa: F811
    with _Hunt(world, ["", ""], _Episodes({}), _Sent(world)) as hunt:
        conn = world.conn
        first, _second = [e["id"] for e in store.list_episodes(conn, hunt.unit.title_id)]
        grab = state.begin_grab(
            conn, tracking_id="had", kind="tv", title_id=hunt.unit.title_id, release_title="Had",
            origin="press", now=ISO, episode_ids=(first,), picked=1,
        )  # fmt: skip
        conn.commit()
        store.record_episode_file(conn, (first,), "one.mkv", ISO, imported_from_grab_id=grab)

        assert load_context(conn, hunt.unit, world.now).chosen_at == {first: NOW}
