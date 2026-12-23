"""A copy a person chose in place of a file, and that there is no room for: it waits, room is made
for it by the usual rules, and that very copy is then fetched. Real searches and passes, over real
files."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain.downloads import space as downloads_space
from mediaman.domain.engine import state
from mediaman.domain.engine.api import (
    NO_ROOM,
    STOPPED,
    EventKind,
    GrabRefused,
    QueueStatus,
    TitleKey,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.indexers.newznab import NewznabError
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.search import wishes
from mediaman.domain.eviction import press, run
from tests.helpers.factories import insert_media_item
from tests.unit.domain.eviction.test_press import gone, home, names, show  # noqa: F401
from tests.unit.domain.eviction.test_room_for_downloads import (  # noqa: F401 - fixtures
    ISO,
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
    assert [e.kind for e in ends] == ([] if how == "days" else [EventKind.CANCELLED])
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


@pytest.mark.parametrize("marked", ["asked", "again", "replace"])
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

        parts = RuntimeParts(
            mode="on", connect=lambda: world.conn, runner=None, grabber=None, watcher=None,
            workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
        )  # fmt: skip
        engine = LiveEngine(parts, clock=lambda: world.now)
        [row] = engine.queue()
        assert (row.status, row.attention) == (QueueStatus.SEARCHING, NO_ROOM)
        needs = downloads_space.Space(world.conn, engine).room(
            row.key, row.title, row.ref, row.size_bytes
        )
        assert needs["need"] == 3 * UNIT and needs["disk"]
