"""The live engine: in shadow it reads and refuses every change a person asks for, and it\nshows only what the download client said lately."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import EngineUnavailable, Overrides, TitleKey
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
FILM = TitleKey("movie", 501)


class _Runner:
    """Records searches and grabs asked for; a shadow engine must ask for none."""

    def __init__(self) -> None:
        self.pressed: list[object] = []

    def press(self, unit, *, requested_by=None) -> int:
        self.pressed.append(unit)
        return 1

    def retry_next(self, unit, replace_existing=False) -> str:
        self.pressed.append(unit)
        return "grabbed"


@pytest.fixture
def shadow(conn):
    store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="The Glass Orchard", now=NOW.isoformat())
    runner = _Runner()
    parts = RuntimeParts(
        mode="shadow", connect=lambda: conn, runner=runner, grabber=None,  # type: ignore[arg-type]
        watcher=None, workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    return LiveEngine(parts, clock=lambda: NOW), runner


@pytest.mark.parametrize(
    "change",
    [
        lambda e: e.add_title(TitleKey("movie", 502)),
        lambda e: e.set_wanted(FILM, True),
        lambda e: e.set_wanted(FILM, False),
        lambda e: e.search_now(FILM),
        lambda e: e.cancel("ref-1"),
        lambda e: e.retry("ref-1"),
        lambda e: e.resume("ref-1"),
        lambda e: e.forget_files(FILM),
        lambda e: e.set_overrides(FILM, Overrides(refused_terms=("cam",))),
    ],
    ids=[
        "add_title",
        "want",
        "unwant",
        "search_now",
        "cancel",
        "retry",
        "resume",
        "forget_files",
        "set_overrides",
    ],
)
def test_a_shadow_engine_refuses_each_change_and_changes_nothing(shadow, conn, change):
    engine, runner = shadow
    before = engine.states([FILM])

    with pytest.raises(EngineUnavailable):
        change(engine)

    assert engine.states([FILM]) == before
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 1
    assert runner.pressed == []


def test_a_shadow_engine_refuses_a_grab_before_it_looks_the_release_up(shadow):
    from mediaman.domain.engine.api import Release

    engine, _ = shadow
    release = Release(FILM, "g1", 1, "Indexer A", "The.Glass.Orchard.2024.1080p.WEB-DL",
                      "WEBDL-1080p", 4_000, 2)  # fmt: skip

    with pytest.raises(EngineUnavailable):
        engine.grab(release)


class _Watcher:
    def __init__(self, read) -> None:
        self.read = read

    def last_read(self):
        return self.read


@pytest.mark.parametrize(("age", "progress"), [(10, 75), (600, 0)])
def test_progress_comes_only_from_a_recent_read_of_the_download_client(conn, age, progress):
    movie = store.add_movie(
        conn, tmdb_id=FILM.tmdb_id, title="The Glass Orchard", now=NOW.isoformat()
    )
    grab = state.begin_grab(
        conn, tracking_id="ref-1", kind="movie", title_id=movie, release_title="x",
        origin="press", now=NOW.isoformat(), movie_id=movie, size_bytes=4_000,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "downloading", NOW.isoformat())
    job = DownloadJob("1", "ref-1", "x", JobStatus.DOWNLOADING, "mm-movies", 4_000, 1_000, False)
    watcher = _Watcher(([job], NOW.timestamp() - age))
    parts = RuntimeParts(
        mode="on", connect=lambda: conn, runner=_Runner(), grabber=None,  # type: ignore[arg-type]
        watcher=watcher, workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},  # type: ignore[arg-type]
    )  # fmt: skip
    engine = LiveEngine(parts, clock=lambda: NOW)

    assert engine.states([FILM])[FILM].progress == progress
    assert engine.queue()[0].progress == progress
