"""A copy a person said won't play, swapped through the real engine, search and grabber: only the
indexers, the download client and Plex are stand-ins."""

from __future__ import annotations

import itertools
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import current, state
from mediaman.domain.engine.api import EpisodeRef
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.domain.engine.grab.nzb_fetch import HostPacer
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.migrate.rekey import REKEYED_KEY
from mediaman.domain.media_actions import swap
from tests.unit.domain.engine.search.test_runner import FAST, ISO, NOW, World, _Client, _Indexer

ONE, TWO, THREE = (
    f"Example.Show.S01E01.1080p.WEB-DL.H264-{group}" for group in ("ONE", "TWO", "THREE")
)


class Home:
    """An episode whose file came from ONE, played by a person whose copies may not play."""

    def __init__(self, conn, monkeypatch, root: Path, *offers: tuple[str, ...]) -> None:
        self.conn, self.root = conn, root
        self.world = World(conn, monkeypatch)
        self.episode = self.world.episodes[0]
        folder = conn.execute(
            "INSERT INTO engine_root_folders (path, kind, added_at) VALUES (?, 'tv', ?)",
            (str(root), ISO),
        ).lastrowid
        conn.execute(
            "UPDATE engine_series SET root_folder_id = ?, path = 'Example Show'", (folder,)
        )
        conn.execute(
            "INSERT INTO media_items (id, title, media_type, season_number, plex_library_id,"
            " plex_rating_key, tmdb_id, added_at, file_path, file_size_bytes)"
            " VALUES ('210', 'Example Show', 'tv_season', 1, 1, '210', 901, ?, '/m', 1)",
            (ISO,),
        )
        conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, 'x')", (REKEYED_KEY,))
        conn.commit()
        self.indexers = [_Indexer(*names) for names in offers]
        slots = self.world.slots(*self.indexers)
        by_id = {s.id: s for s in slots}
        pacer = HostPacer(clock=lambda: 0.0, sleep=lambda _s: None)
        grabber = Grabber(_Client(), by_id, self.world.status, pacer=pacer, clock=lambda: NOW)
        self.runner = self.world.runner(slots, grabber, **FAST)
        parts = RuntimeParts(
            mode="on", connect=lambda: conn, runner=self.runner, grabber=grabber, watcher=None,
            workers=None, client_for=lambda: None, mapper=PathMapper([]), slots=by_id,
        )  # fmt: skip
        self.engine = LiveEngine(parts, clock=lambda: NOW)
        ticks = itertools.count()
        monkeypatch.setattr(swap, "now_utc", lambda: NOW + timedelta(microseconds=next(ticks)))
        monkeypatch.setattr(swap, "_sleep", lambda _s: self.import_it())
        monkeypatch.setattr(swap, "_running", set())
        monkeypatch.setattr(swap, "build_plex_from_db", lambda _conn, _secret: self._plex())
        monkeypatch.setattr(current, "engine", lambda: self.engine)
        self._bring(ONE, None)

    def _plex(self):
        part = SimpleNamespace(file=str(self.path), size=self.path.stat().st_size)
        section = SimpleNamespace(update=lambda path: None)
        return SimpleNamespace(
            server=SimpleNamespace(
                fetchItem=lambda _key: SimpleNamespace(media=[SimpleNamespace(parts=[part])]),
                library=SimpleNamespace(sectionByID=lambda _n: section),
            )
        )

    def _bring(self, name: str, grab: int | None) -> None:
        self.path = self.root / "Example Show" / "Season 01" / f"{name}.mkv"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(b"video")
        store.add_episode_file(
            self.conn, self.episode, f"Season 01/{name}.mkv", ISO, quality_name="WEBDL-1080p",
            size_bytes=5, release_title=name, imported_from_grab_id=grab,
        )  # fmt: skip

    def import_it(self) -> None:
        grab = self.conn.execute(
            "SELECT * FROM engine_grabs WHERE state IN ('queued', 'downloading')"
        ).fetchone()
        for to in ("completed", "importing"):
            state.set_grab_state(self.conn, grab["id"], to, ISO)
        self._bring(grab["release_title"], grab["id"])
        state.set_grab_state(self.conn, grab["id"], "imported", ISO)

    def it_will_not_play(self) -> swap.Swap:
        """The press, carried to its end."""
        swap.press(
            self.conn,
            swap.Pressed(
                rating_key="401", username="alice", name="Example Show S01E01", media_id="210",
                section_id="1", service="sonarr", arr_id=self.world.series,
                episode_id=self.episode, height=1080, dolby_vision=False,
            ),
        )  # fmt: skip
        swap.run(self.conn, "secret", "401")
        found = swap.load(self.conn, "401")
        assert found is not None
        return found

    def came(self) -> list[str]:
        rows = self.conn.execute("SELECT release_title FROM engine_grabs ORDER BY id")
        return [r[0] for r in rows]


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    made: list[Home] = []

    def make(*offers: tuple[str, ...]) -> Home:
        made.append(Home(conn, monkeypatch, tmp_path / "tv", *offers))
        return made[0]

    yield make
    for one in made:
        one.runner.stop()


def test_each_copy_a_person_refuses_gives_way_to_one_they_have_not_had(home):
    it = home((ONE, TWO, THREE))

    assert [it.it_will_not_play().step for _ in range(3)] == ["done", "done", "waiting"]

    assert sorted(it.came()) == sorted([TWO, THREE])
    last = swap.load(it.conn, "401")
    assert last.reason == "No other copy that plays was found yet. mediaman keeps looking."


def test_a_refused_copy_does_not_come_back_from_another_indexer_or_by_a_search_of_the_engines(home):
    it = home((ONE,), (ONE.replace(".", " "), TWO))
    assert it.it_will_not_play().step == "done"
    assert it.it_will_not_play().step == "waiting"
    assert it.came() == [TWO]

    # The file goes, and the engine looks for the episode by itself.
    it.conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE id = ?", (it.episode,))
    it.conn.commit()
    it.world.queue("backlog")
    it.runner.run_next()

    assert it.came() == [TWO]


def test_a_refused_copy_comes_again_once_it_is_allowed_on_the_titles_page(home):
    it = home((ONE, TWO))
    it.it_will_not_play()
    assert it.it_will_not_play().step == "waiting"
    key = it.engine.title_for("tv", tmdb_id=901).key
    refused = {b.release_name: b.id for b in it.engine.blocklist(key)}
    assert set(refused) == {ONE, TWO}

    it.engine.unblock(key, frozenset({refused[ONE]}))

    assert it.it_will_not_play().step == "done"
    assert it.came() == [TWO, ONE]


def test_a_copy_that_was_only_stopped_may_come_when_another_is_asked_for_again(home, monkeypatch):
    it = home((ONE, TWO))
    key = it.engine.title_for("tv", tmdb_id=901).key
    with monkeypatch.context() as stops:
        stops.setattr(
            swap, "_sleep", lambda _s: it.engine.retry(it.engine.queue()[0].ref, fetch_next=False)
        )
        assert it.it_will_not_play().step == "not_in_arr"

    swap.lift_stop(it.engine, key, EpisodeRef(1, 1))

    assert it.it_will_not_play().step == "done"
    assert it.came() == [TWO, TWO]
