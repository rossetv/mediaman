"""The live engine: in shadow it reads and refuses every change a person asks for, and it\nshows only what the download client said lately."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from mediaman.domain.downloads import titles
from mediaman.domain.downloads.queue.from_engine import engine_queue
from mediaman.domain.downloads.strip import STUCK_AFTER_SEARCHES
from mediaman.domain.engine import config_store, current, failures, state
from mediaman.domain.engine.api import (
    ANOTHERS,
    MAYBE_ANOTHER,
    UNNAMED_PACKS,
    Asks,
    EngineUnavailable,
    EpisodeRef,
    Overrides,
    QueueStatus,
    TitleKey,
    UnknownDownload,
)
from mediaman.domain.engine.clients.base import ClientCategory, DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing.run import KEPT_FOLDERS, not_placed_reason
from mediaman.domain.engine.importing.watcher import MISSING
from mediaman.domain.engine.library import namesakes, presence, store
from mediaman.domain.engine.live import unwritten
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.migrate import rekey
from mediaman.domain.library.activity import needs
from mediaman.domain.media_actions import swap
from mediaman.shared.deleted_media import record_deleted_media
from tests.helpers.factories import insert_media_item, insert_settings

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
FILM = TitleKey("movie", 501)


class _Runner:
    """Records searches and grabs asked for; a shadow engine must ask for none."""

    def __init__(self) -> None:
        self.pressed: list[object] = []
        #: The jobs a person waits for.
        self.waited: set[int] = set()

    def waited_for(self) -> frozenset[int]:
        return frozenset(self.waited)

    def press(self, unit, *, requested_by=None, anew=True) -> int:
        self.pressed.append(unit)
        return 1

    def retry_later(self, unit, replacing=frozenset(), *, first=None) -> None:
        self.pressed.append(unit)

    def problems(self) -> list[str]:
        return []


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
        lambda e: e.set_episodes_wanted(TitleKey("tv", 601), frozenset(), True),
        lambda e: e.unblock(FILM),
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
        "set_episodes_wanted",
        "unblock",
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
    def __init__(self, read, failed=None) -> None:
        self.read = read
        self.failed = failed

    def last_read(self):
        return self.read

    def last_failed_read(self):
        return self.failed

    def refused(self):
        return ["ref-better", "ref-dropped"]

    def speeds(self):
        return {}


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


@pytest.mark.parametrize(
    ("set_up", "answers", "past_known", "known"),
    [(False, False, False, True), (True, True, True, True), (True, False, True, False),
     (True, True, False, False)],
)  # fmt: skip
def test_the_client_is_known_once_it_answers_and_has_dealt_with_what_was_stopped(
    conn, monkeypatch, set_up, answers, past_known, known
):
    parts = RuntimeParts(
        mode="on", connect=lambda: conn, runner=_Runner(), grabber=None,  # type: ignore[arg-type]
        watcher=SimpleNamespace(past_is_known=lambda conn: past_known), workers=None,  # type: ignore[arg-type]
        client_for=lambda: object() if set_up else None, mapper=PathMapper([]), slots={},  # type: ignore[arg-type]
    )  # fmt: skip
    engine = LiveEngine(parts, clock=lambda: NOW)
    monkeypatch.setattr(engine, "_folders", lambda: object() if answers else None)
    assert engine.client_known() is known


def test_the_room_for_an_anime_is_looked_for_with_tv_where_no_anime_library_is_set_up(
    conn, tmp_path, monkeypatch
):
    incoming = tmp_path / ".mediaman-incoming" / "mm-tv"
    incoming.mkdir(parents=True)
    engine = _on_engine(conn)
    folders = unwritten.ClientFolders([ClientCategory("mm-tv", str(incoming))], "", {})
    monkeypatch.setattr(engine, "_folders", lambda: folders)

    ways = engine.way_in(str(tmp_path), "anime")

    assert ways and ways == engine.way_in(str(tmp_path), "tv")


def _at(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).isoformat()


def _searched(conn, unit, created, started=None, finished=None) -> None:
    job = search_state.enqueue(conn, unit, "backlog", created)
    conn.execute(
        "UPDATE engine_search_jobs SET started_at = ?, finished_at = ? WHERE id = ?",
        (started, finished, job),
    )
    conn.commit()


def _on_engine(conn) -> LiveEngine:
    parts = RuntimeParts(
        mode="on", connect=lambda: conn, runner=_Runner(), grabber=None,  # type: ignore[arg-type]
        watcher=None, workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    return LiveEngine(parts, clock=lambda: NOW)


def _missing_titles(conn, films: int, *, unaired: int | None = None) -> tuple[list[int], int]:
    """*films* missing films and a show missing two seasons, with season *unaired* not out
    yet when given; their ids."""
    movies = [
        store.add_movie(conn, tmdb_id=600 + n, title=f"Example Film {n}", now=_at(100))
        for n in range(films)
    ]
    show = store.add_series(conn, tmdb_id=700, title="Example Show", now=_at(100))
    aired = [(70 + n, s, n, _at(90)) for s, n in ((1, 1), (1, 2), (2, 1))]
    later = [] if unaired is None else [(80, unaired, 1, (NOW + timedelta(days=7)).isoformat())]
    store.refresh_episodes(
        conn,
        show,
        [
            {"tmdb_episode_id": i, "season_number": s, "episode_number": n, "air_date_utc": at}
            for i, s, n, at in aired + later
        ],
        _at(100),
    )
    return movies, show


def test_each_search_in_the_queue_shows_its_progress_as_the_state_store_counts_it(conn):
    (film, reset_film), show = _missing_titles(conn, 2)
    _searched(conn, Unit("movie", film), _at(50), started=_at(49), finished=_at(48))
    _searched(conn, Unit("movie", film), _at(10))
    _searched(conn, Unit("movie", film), _at(9), finished=_at(8))  # closed unstarted
    _searched(conn, Unit("movie", reset_film), _at(40), started=_at(40), finished=_at(39))
    state.reset_attempts(conn, "movie", reset_film, _at(30))
    _searched(conn, Unit("movie", reset_film), _at(20), started=_at(20), finished=_at(19))
    _searched(conn, Unit("tv", show, 1), _at(60), started=_at(60), finished=_at(59))
    _searched(conn, Unit("tv", show, None), _at(30), started=_at(30), finished=_at(29))
    grab = state.begin_grab(
        conn, tracking_id="ref-9", kind="tv", title_id=show, release_title="x",
        origin="backlog", now=_at(45), episode_ids=[
            r[0] for r in conn.execute(
                "SELECT id FROM engine_episodes WHERE series_id = ? AND season_number = 2",
                (show,),
            )
        ],
    )  # fmt: skip
    state.set_grab_state(conn, grab, "failed", _at(44))
    _searched(conn, Unit("tv", show, 2), _at(70), started=_at(70), finished=_at(69))

    items = _on_engine(conn).queue()

    units = {(i.key.kind, i.key.tmdb_id, i.episodes[0].season if i.episodes else None): i
             for i in items}  # fmt: skip
    assert len(units) == 4
    for (kind, tmdb_id, season), item in units.items():
        table = "engine_movies" if kind == "movie" else "engine_series"
        title_id = conn.execute(f"SELECT id FROM {table} WHERE tmdb_id = ?", (tmdb_id,))
        unit = Unit(kind, title_id.fetchone()[0], season)
        expected = search_state.search_progress(conn, unit)
        assert (item.searching_since, item.searches, item.last_searched_at) == (
            expected.searching_since, expected.searches, expected.last_searched_at,
        ), unit  # fmt: skip
    assert sorted(i.searches for i in items) == [1, 1, 1, 2]


def test_a_search_the_daily_limits_stopped_counts_as_none_in_the_queue_and_is_told(conn):
    (film, _), _ = _missing_titles(conn, 2)
    unit = Unit("movie", film)
    _searched(conn, unit, _at(50), started=_at(49), finished=_at(48))
    _searched(conn, unit, _at(10), started=_at(10), finished=_at(9))
    conn.execute(
        "UPDATE engine_search_jobs SET outcome = 'daily_limit' WHERE created_at = ?", (_at(10),)
    )
    conn.commit()

    items = _on_engine(conn).queue()

    (item,) = [i for i in items if i.key.tmdb_id == 600]
    assert (item.searches, item.last_searched_at.isoformat()) == (1, _at(49))
    assert item.outcome == "daily_limit"


def test_the_queue_reads_the_searches_in_as_many_statements_however_many_are_missing(tmp_path):
    from mediaman.platform.db import init_db

    counts = []
    for films in (1, 6):
        conn = init_db(str(tmp_path / f"m{films}.db"))
        movies, show = _missing_titles(conn, films)
        for movie in movies:
            _searched(conn, Unit("movie", movie), _at(5), started=_at(5), finished=_at(4))
        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        _on_engine(conn).queue()
        conn.set_trace_callback(None)
        counts.append(len(statements))
        conn.close()
    assert counts[0] == counts[1]


def test_adding_a_tracked_show_again_presses_nothing_on_its_way_or_not_out_yet(conn):
    _, show = _missing_titles(conn, 0, unaired=3)
    state.begin_grab(
        conn, tracking_id="ref-2", kind="tv", title_id=show, release_title="x",
        origin="backlog", now=_at(1), episode_ids=[
            r[0] for r in conn.execute(
                "SELECT id FROM engine_episodes WHERE series_id = ? AND season_number = 2",
                (show,),
            )
        ],
    )  # fmt: skip
    engine = _on_engine(conn)

    engine.add_title(TitleKey("tv", 700))

    assert engine._parts.runner.pressed == [Unit("tv", show, 1)]


@pytest.mark.parametrize(
    ("reason", "started", "finished", "outcome", "again"),
    [
        ("press", None, None, None, False),  # a person's search waits
        ("backlog", 0.1, None, None, True),  # one nobody asked for runs: it becomes theirs
        ("press", 0.1, 0.1, "none_found", False),  # a person's has just looked
        ("press", 1, 1, "none_found", True),  # that was a while ago
        ("press", 0.1, 0.1, "grabbed", True),  # what it took is missing again: cancelled
        ("press", 0.1, 0.1, "unavailable", True),  # it could not look
        ("backlog", None, None, None, True),  # one waiting its turn goes ahead
    ],
)
def test_adding_a_title_again_searches_only_when_no_search_stands_for_the_person(
    conn, reason, started, finished, outcome, again
):
    (film,), _ = _missing_titles(conn, 1)
    job = search_state.enqueue(conn, Unit("movie", film), reason, _at(1))
    conn.execute(
        "UPDATE engine_search_jobs SET started_at = ?, finished_at = ?, outcome = ? WHERE id = ?",
        (*(None if h is None else _at(h) for h in (started, finished)), outcome, job),
    )
    conn.commit()
    engine = _on_engine(conn)

    engine.add_title(TitleKey("movie", 600))

    assert bool(engine._parts.runner.pressed) is again


def test_search_now_presses_each_missing_season_of_the_title_and_no_other(conn):
    _, show = _missing_titles(conn, 1, unaired=3)
    state.begin_grab(
        conn, tracking_id="ref-2", kind="tv", title_id=show, release_title="x",
        origin="backlog", now=_at(1), episode_ids=[
            r[0] for r in conn.execute(
                "SELECT id FROM engine_episodes WHERE series_id = ? AND season_number = 2",
                (show,),
            )
        ],
    )  # fmt: skip
    engine = _on_engine(conn)
    runner = engine._parts.runner

    assert engine.search_now(TitleKey("tv", 700)) is True
    assert engine.search_now(TitleKey("tv", 700), frozenset({2, 3})) is False
    assert engine.search_now(TitleKey("movie", 600)) is True

    assert runner.pressed == [Unit("tv", show, 1), Unit("movie", runner.pressed[-1].title_id)]


def test_no_longer_wanting_the_last_seasons_closes_the_shows_own_waiting_search(conn):
    _, show = _missing_titles(conn, 0)
    _searched(conn, Unit("tv", show, None), _at(2))
    engine = _on_engine(conn)

    def waiting() -> bool:
        return (
            conn.execute(
                "SELECT 1 FROM engine_search_jobs WHERE title_id = ? AND season_number IS NULL"
                " AND finished_at IS NULL",
                (show,),
            ).fetchone()
            is not None
        )

    engine.set_wanted(TitleKey("tv", 700), False, frozenset({1}))
    assert waiting()
    engine.set_wanted(TitleKey("tv", 700), False, frozenset({2}))
    assert not waiting()


def _steps(conn, call) -> int:
    """How many SQLite steps *call* takes."""
    steps = [0]

    def count() -> int:
        steps[0] += 1
        return 0

    conn.set_progress_handler(count, 1)
    try:
        call()
    finally:
        conn.set_progress_handler(None, 0)
    return steps[0]


def test_the_queue_costs_no_more_for_a_bigger_library_with_nothing_more_missing(tmp_path):
    from mediaman.platform.db import init_db

    steps = []
    for filed in (2, 300):
        conn = init_db(str(tmp_path / f"l{filed}.db"))
        _missing_titles(conn, 1)
        whole = store.add_series(conn, tmdb_id=800, title="Example Whole Show", now=_at(100))
        for n in range(1, filed + 1):
            episode = store.add_episode(conn, whole, 1, n, air_date_utc=_at(90))
            store.add_episode_file(conn, episode, f"e{n}.mkv", _at(80))
        engine = _on_engine(conn)
        steps.append(_steps(conn, engine.queue))
        assert len(engine.queue()) == 3
        conn.close()
    assert steps[1] < steps[0] * 1.2


def test_the_queue_lists_more_missing_titles_than_one_statement_may_bind(tmp_path):
    import sqlite3

    from mediaman.platform.db import init_db

    conn = init_db(str(tmp_path / "many.db"))
    _missing_titles(conn, 600)
    conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 1100)

    assert len(_on_engine(conn).queue()) == 602


def test_the_queue_searches_what_the_planner_counts_missing(conn):
    from mediaman.domain.engine.decide import planner

    _, show = _missing_titles(conn, 2, unaired=3)
    whole = store.add_series(conn, tmdb_id=800, title="Example Whole Show", now=_at(100))
    store.add_episode_file(
        conn, store.add_episode(conn, whole, 1, 1, air_date_utc=_at(90)), "e1.mkv", _at(80)
    )
    state.begin_grab(
        conn, tracking_id="ref-3", kind="tv", title_id=show, release_title="x", origin="backlog",
        now=_at(1), episode_ids=[store.list_episodes(conn, show)[0]["id"]],
    )  # fmt: skip
    missing = planner.wanted_lists(conn, NOW).missing

    items = [i for i in _on_engine(conn).queue() if i.status is QueueStatus.SEARCHING]

    def place(i) -> tuple:
        return (i.key.kind, i.key.tmdb_id, tuple(i.episodes))

    expected = []
    for w in missing:
        table = "engine_movies" if w.unit.kind == "movie" else "engine_series"
        tmdb = conn.execute(f"SELECT tmdb_id FROM {table} WHERE id = ?", (w.unit.title_id,))
        refs = ()
        if w.unit.kind == "tv":
            rows = [store.get_episode(conn, slot) for slot in w.slots]
            refs = tuple(sorted(EpisodeRef(r["season_number"], r["episode_number"]) for r in rows))
        expected.append((w.unit.kind, tmdb.fetchone()[0], refs))
    assert sorted(map(place, items)) == sorted(expected) and len(items) == 4


def _show_of_three(conn) -> tuple[int, list[int]]:
    show = store.add_series(conn, tmdb_id=77, title="Harbour Lights", now=_at(100))
    return show, [store.add_episode(conn, show, 1, n, air_date_utc=_at(500)) for n in (1, 2, 3)]


def _grabbed(
    conn, show: int, ref: str, episode: int, hours_ago: float, *, replaces: bool = False
) -> None:
    grab = state.begin_grab(
        conn, tracking_id=ref, kind="tv", title_id=show, release_title=ref,
        origin="upgrade" if replaces else "backlog", asked=int(replaces),
        now=_at(hours_ago), episode_ids=[episode], size_bytes=1000,
    )  # fmt: skip
    conn.execute("UPDATE engine_grabs SET state = 'queued' WHERE id = ?", (grab,))
    conn.commit()


def _landed(conn, ref: str, episode: int, number: int, hours_ago: float) -> None:
    store.add_episode_file(conn, episode, f"{ref}.mkv", _at(hours_ago))
    conn.execute(
        "UPDATE engine_grabs SET state = 'imported', state_since = ? WHERE tracking_id = ?",
        (_at(hours_ago), ref),
    )
    conn.execute(
        "UPDATE engine_grab_items SET active = 0 WHERE grab_id ="
        " (SELECT id FROM engine_grabs WHERE tracking_id = ?)",
        (ref,),
    )
    conn.execute(
        "INSERT INTO engine_events (at, kind, ref, title_kind, tmdb_id, title, episodes)"
        " VALUES (?, 'imported', ?, 'tv', 77, 'Harbour Lights', ?)",
        (_at(hours_ago), ref, json.dumps([[1, number]])),
    )
    conn.commit()


@pytest.fixture
def percent_at(conn, monkeypatch):
    """How far Harbour Lights is, as the list of downloads says so many hours ago."""
    clock = SimpleNamespace(now=NOW)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [_on(conn, _Client(), clock=lambda: clock.now)])
    monkeypatch.setattr(titles, "now_utc", lambda: clock.now)

    def percent(hours_ago: float) -> int | None:
        clock.now = NOW - timedelta(hours=hours_ago)
        titles.forget_built()
        (row,) = titles._gathered(conn).rows
        return row.item["percent"]

    return percent


def test_an_episode_found_long_after_the_rest_landed_does_not_start_the_show_over(conn, percent_at):
    show, (one, two, three) = _show_of_three(conn)
    unit = Unit("tv", show, 1)
    _searched(conn, unit, _at(9.1), started=_at(9.1), finished=_at(9))
    _grabbed(conn, show, "a", one, 9)
    _grabbed(conn, show, "b", two, 9)
    seen = [percent_at(8.9)]
    _landed(conn, "a", one, 1, 8.8)
    seen.append(percent_at(8.7))
    _landed(conn, "b", two, 2, 8.5)
    for n in range(STUCK_AFTER_SEARCHES):
        at = _at(8.4 - n / 2)
        _searched(conn, unit, at, started=at, finished=at)
        if n in (0, STUCK_AFTER_SEARCHES - 1):  # looked for, and then not found for long
            seen.append(percent_at(8.3 - n / 2))
    # Eight hours after the last landing.
    _grabbed(conn, show, "c", three, 0.5)
    seen.append(percent_at(0.4))
    _landed(conn, "c", three, 3, 0.2)
    seen.append(percent_at(0.1))

    assert seen == [0, 33, 66, 66, 66, 100]


def test_the_episode_of_this_week_starts_a_go_of_its_own(conn, percent_at):
    show, (one, _two, _three) = _show_of_three(conn)
    conn.execute("DELETE FROM engine_episodes WHERE series_id = ? AND id != ?", (show, one))
    conn.commit()
    unit = Unit("tv", show, 1)
    _searched(conn, unit, _at(70), started=_at(70), finished=_at(70))
    _grabbed(conn, show, "a", one, 70)
    _landed(conn, "a", one, 1, 69)
    new = store.add_episode(conn, show, 1, 4, air_date_utc=_at(3))
    _searched(conn, unit, _at(2), started=_at(2), finished=_at(2))
    _grabbed(conn, show, "d", new, 2)

    # Nothing of it has come, and what landed three days ago is no part of it.
    assert percent_at(1) is None


def test_a_season_that_is_all_here_is_told_as_one_whose_files_are_to_be_replaced(conn, percent_at):
    """A person wants two of its files replaced, for which the engine looks as if none were there."""
    show, ids = _show_of_three(conn)
    for n, episode in enumerate(ids, 1):
        store.add_episode_file(conn, episode, f"e{n}.mkv", _at(400))
    store.add_episode(conn, show, 2, 1, air_date_utc=_at(300))  # not here at all
    conn.execute(
        "UPDATE engine_episode_files SET other_show_state = 'asked' WHERE id IN"
        " (SELECT file_id FROM engine_episodes WHERE id IN (?, ?))",
        ids[:2],
    )
    conn.commit()
    for season in (1, 2):
        unit = Unit("tv", show, season)
        _searched(conn, unit, _at(5), started=_at(5), finished=_at(5))
    percent_at(1)

    found = titles._gathered(conn)
    parts = titles.parts(found, "tv-77")

    assert found.rows[0].item["seasons"] == [{"n": 1, "replacing": 2}, {"n": 2, "missing": 1}]
    assert (parts[1]["replacing"], parts[2]["replacing"]) == ([1, 2], [])
    # With nothing else to look for it is another copy, though still looked for.
    conn.execute("DELETE FROM engine_episodes WHERE series_id = ? AND season_number = 2", (show,))
    conn.commit()
    (row,) = titles._gathered(conn).rows
    assert (row.item["copy"], row.item["group"]) == ("another", "looking")


def _week_of_ten(conn, *, lacks: int | None = None) -> tuple[int, dict[int, int]]:
    """A show whose ten episodes, but *lacks*, landed three days ago: its id and theirs."""
    show = store.add_series(conn, tmdb_id=77, title="Harbour Lights", now=_at(900))
    ids = {n: store.add_episode(conn, show, 1, n, air_date_utc=_at(800)) for n in range(1, 11)}
    _searched(conn, Unit("tv", show, 1), _at(75), started=_at(75), finished=_at(75))
    for n, episode in ids.items():
        if n != lacks:
            _grabbed(conn, show, f"e{n}", episode, 74)
            _landed(conn, f"e{n}", episode, n, 72)
    return show, ids


def test_another_copy_of_an_old_episode_is_no_part_of_the_go_that_brought_the_rest(
    conn, percent_at
):
    show, ids = _week_of_ten(conn)
    _grabbed(conn, show, "copy", ids[1], 1, replaces=True)

    assert percent_at(0.5) is None  # nothing of the copy has come


def test_a_new_episode_starts_afresh_though_an_old_one_was_never_found(conn, percent_at):
    show = store.add_series(conn, tmdb_id=77, title="Harbour Lights", now=_at(900))
    store.add_episode(conn, show, 1, 1, air_date_utc=_at(800))  # never found
    unit = Unit("tv", show, 1)
    seen = []
    for number, day in ((2, 3), (3, 2), (4, 1), (5, 0)):
        aired = 24 * day + 14
        episode = store.add_episode(conn, show, 1, number, air_date_utc=_at(aired))
        for hours in (aired - 1, aired - 2):
            _searched(conn, unit, _at(hours), started=_at(hours), finished=_at(hours))
        _grabbed(conn, show, f"e{number}", episode, aired - 2)
        start = percent_at(aired - 3)
        _landed(conn, f"e{number}", episode, number, aired - 4)
        seen.append((start, percent_at(aired - 5)))

    assert [start for start, _ in seen] == [0, 0, 0, 0]
    assert all(end >= 50 for _, end in seen)


def test_an_episode_deleted_and_asked_for_again_starts_afresh(conn, percent_at):
    show, ids = _week_of_ten(conn)
    unit = Unit("tv", show, 1)
    conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE id = ?", (ids[1],))
    conn.commit()
    _searched(conn, unit, _at(2), started=_at(2), finished=_at(2))
    _grabbed(conn, show, "again", ids[1], 1)

    assert percent_at(0.5) is None


def test_a_season_deleted_and_asked_for_again_starts_afresh_whatever_brought_its_files(
    conn, percent_at
):
    """Files that were there before the engine have no landing of their own."""
    show, ids = _week_of_ten(conn, lacks=1)
    store.add_episode_file(conn, ids[1], "old.mkv", _at(800))
    audit = conn.execute(
        "INSERT INTO audit_log (media_item_id, action, created_at) VALUES ('9001', 'deleted', ?)",
        (_at(3),),
    ).lastrowid
    record_deleted_media(
        conn, audit, media_type="tv_season", tmdb_id=77, tvdb_id=None, season_number=1,
        title="Harbour Lights",
    )  # fmt: skip
    conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE series_id = ?", (show,))
    conn.commit()
    _searched(conn, Unit("tv", show, 1), _at(2), started=_at(2), finished=_at(2))
    for n in (1, 2):
        _grabbed(conn, show, f"again{n}", ids[n], 1)

    assert percent_at(0.5) == 0


def test_the_queue_tells_no_search_for_what_the_source_lists_no_longer(conn):
    show = store.add_series(conn, tmdb_id=800, title="Example Show", now=_at(900))
    there, gone, late = (
        store.add_episode(conn, show, 1, n, air_date_utc=_at(24 * days))
        for n, days in ((1, 800), (2, 793), (3, 10))
    )
    store.add_episode_file(conn, there, "e1.mkv", _at(700))
    conn.execute(
        "UPDATE engine_episodes SET gone_from_source_at = ? WHERE id != ?", (_at(5), there)
    )
    conn.commit()
    engine = _on_engine(conn)

    [item] = engine.queue()
    assert item.episodes == (EpisodeRef(1, 3),)
    store.add_episode_file(conn, late, "e3.mkv", _at(1))
    assert engine.queue() == ()


class _Client:
    """The download client as a health check asks it: whether its downloads are paused."""

    def __init__(self, down: bool = False, paused: bool = False) -> None:
        self.down = down
        self.paused = paused
        self.asked = 0

    def downloads_paused(self) -> bool:
        from mediaman.domain.engine.clients.base import DownloadClientError

        self.asked += 1
        if self.down:
            raise DownloadClientError("connection refused")
        return self.paused


def _on(conn, client, watcher=None, clock=lambda: NOW) -> LiveEngine:
    parts = RuntimeParts(
        mode="on", connect=lambda: conn, runner=_Runner(), grabber=None,  # type: ignore[arg-type]
        watcher=watcher, workers=None, client_for=lambda: client, mapper=PathMapper([]), slots={},  # type: ignore[arg-type,return-value]
    )  # fmt: skip
    return LiveEngine(parts, clock=clock)


@pytest.mark.parametrize("down", [True, False])
def test_health_names_a_download_client_that_is_not_answering_at_once(conn, down):
    from mediaman.domain.engine.api import CLIENT_NOT_ANSWERING

    problems = _on(conn, _Client(down)).health().problems
    assert (CLIENT_NOT_ANSWERING in problems) is down


def test_health_names_a_library_folder_whose_disk_is_away_until_it_is_back(conn, tmp_path):
    folder = tmp_path / "tv"
    folder.mkdir()
    store.add_root_folder(conn, "tv", str(folder), NOW.isoformat())
    insert_media_item(conn, id="t", file_path=f"{folder}/Show/s01e01.mkv")
    engine = _on(conn, _Client())

    assert presence.AWAY.format(folder=folder) in engine.health().problems

    (folder / "Show").mkdir()
    assert presence.AWAY.format(folder=folder) not in engine.health().problems


def test_health_says_once_that_the_disk_of_a_chosen_library_is_away(conn, tmp_path):
    folder = tmp_path / "tv"
    folder.mkdir()
    root = store.add_root_folder(conn, "tv", str(folder), NOW.isoformat())
    config_store.set_library_settings(conn, "1", kind="tv", root_folder_id=root)
    insert_media_item(conn, id="t", file_path=f"{folder}/Show/s01e01.mkv")

    health = _on(conn, _Client()).health()

    assert health.problems.count(presence.AWAY.format(folder=folder)) == 1
    codes = [p.code for p in health.found]
    assert codes.count("library_away") == 1 and "folder_missing" not in codes


def test_health_says_a_library_folder_that_was_never_there_cannot_be_found(
    conn, tmp_path, monkeypatch
):
    folder = tmp_path / "tv"
    # Else the folder is also told of as one nothing may be deleted from.
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    store.add_root_folder(conn, "tv", str(folder), NOW.isoformat())
    engine = _on(conn, _Client())

    said = [p for p in engine.health().problems if str(folder) in p]

    assert said == [presence.NOT_FOUND.format(folder=folder)]


def test_health_names_a_new_library_folder_mediaman_cannot_write_to(conn, tmp_path):
    folder = tmp_path / "tv"
    folder.mkdir()
    store.add_root_folder(conn, "tv", str(folder), NOW.isoformat())
    presence.say_connected(conn, str(folder), lambda _: False)

    problems = _on(conn, _Client()).health().problems

    assert presence.SAID_UNMARKED.format(folder=folder) in problems


def test_health_asks_the_client_nothing_when_the_watcher_read_it_just_now(conn):
    from mediaman.domain.engine.api import CLIENT_NOT_ANSWERING

    client = _Client()
    job = DownloadJob("1", "ref-1", "x", JobStatus.DOWNLOADING, "mm-movies", 4_000, 1_000, False)
    engine = _on(conn, client, _Watcher(([job], NOW.timestamp() - 3)))

    assert CLIENT_NOT_ANSWERING not in engine.health().problems
    assert client.asked == 0


def test_health_asks_the_client_when_the_watcher_failed_to_read_it_since(conn):
    from mediaman.domain.engine.api import CLIENT_NOT_ANSWERING

    client = _Client(down=True)
    job = DownloadJob("1", "ref-1", "x", JobStatus.DOWNLOADING, "mm-movies", 4_000, 1_000, False)
    engine = _on(conn, client, _Watcher(([job], NOW.timestamp() - 3), NOW.timestamp() - 1))

    assert CLIENT_NOT_ANSWERING in engine.health().problems


def test_health_names_a_paused_client_with_nothing_downloading(conn):
    from mediaman.domain.engine.api import CLIENT_PAUSED

    engine = _on(conn, _Client(paused=True), _Watcher(None))

    assert CLIENT_PAUSED in engine.health().problems


def test_a_client_that_hangs_holds_one_probe_however_often_health_is_asked(conn, monkeypatch):
    import threading
    import time

    from mediaman.domain.engine import health_check
    from mediaman.domain.engine.api import CLIENT_NOT_ANSWERING

    monkeypatch.setattr(health_check, "PROBE_SECONDS", 0.5)
    release = threading.Event()

    class Hangs(_Client):
        def downloads_paused(self) -> bool:
            self.asked += 1
            release.wait(10)
            return False

    def probes() -> int:
        return sum(t.name == "engine-health-probe" for t in threading.enumerate())

    before = probes()
    client = Hangs()
    engine = _on(conn, client)
    try:
        engine.health()
        started = time.monotonic()
        answers = [engine.health().problems for _ in range(5)]
        assert time.monotonic() - started < 0.5
        assert probes() - before <= 1 and client.asked == 1
        assert all(CLIENT_NOT_ANSWERING in a for a in answers)
    finally:
        release.set()


def test_health_lists_a_grab_held_for_our_fault(conn):
    conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state,"
        " state_since, our_fault, last_error, created_at, updated_at)"
        " VALUES ('t1', 'tv', 1, 'Show.S01E01-GRP', 'rss', 'held', ?, 1, 'no room', ?, ?)",
        (NOW.isoformat(), NOW.isoformat(), NOW.isoformat()),
    )
    problems = _on(conn, _Client()).health().problems
    assert any("Show.S01E01-GRP" in p and "no room" in p for p in problems)


def test_health_asks_for_a_person_where_a_file_may_be_another_shows(conn):
    series = store.add_series(conn, tmdb_id=1, title="Harbour Lights", now=NOW.isoformat())
    episode = store.add_episode(conn, series, 1, 1)
    store.add_episode_file(conn, [episode], "a.mkv", NOW.isoformat())
    conn.execute("UPDATE engine_episode_files SET other_show_state = 'unsure'")
    conn.commit()
    problems = _on(conn, _Client()).health().problems
    assert any("Harbour Lights" in p and "another show" in p for p in problems)


def test_health_says_whose_upgrades_wait_for_room_and_that_it_needs_nobody(conn):
    from mediaman.domain.engine.api import ROOM_GOES_ON

    engine = _on(conn, _Client())
    assert not [p for p in engine.health().problems if p.endswith(ROOM_GOES_ON)]
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES ('upgrades_waiting', '[\"/media/films\"]')"
    )
    conn.commit()

    [line] = [p for p in engine.health().problems if p.endswith(ROOM_GOES_ON)]
    assert "/media/films" in line


def test_health_names_a_better_copy_that_made_way_and_that_the_client_will_not_remove(conn):
    from mediaman.domain.engine.api import NOT_REMOVED
    from mediaman.domain.engine.grab.allowance import MADE_WAY

    film = store.add_movie(conn, tmdb_id=900, title="Example Film", now=_at(1))
    for name, why in (("better", MADE_WAY), ("dropped", "cancelled by the admin")):
        grab = state.begin_grab(
            conn, tracking_id=f"ref-{name}", kind="movie", title_id=film, movie_id=film,
            release_title=f"Example.Film.{name}", origin="upgrade", now=_at(1),
        )  # fmt: skip
        state.cancel_grab(conn, grab, _at(1), error=why)

    problems = _on(conn, _Client(), _Watcher(None)).health().problems

    assert NOT_REMOVED.format(title="Example.Film.better") in problems
    assert not [p for p in problems if "Example.Film.dropped" in p]


def test_health_names_why_the_rows_kept_by_arr_ids_are_not_yet_moved(conn):
    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at) VALUES ('admin', 'x', ?)",
        (NOW.isoformat(),),
    )
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, service, arr_id, step,"
        " download_id, pressed_at, updated_at) VALUES ('rk-1', 'admin', 'Example Film', 'm',"
        " 'radarr', 4, 'downloading', 'D1', ?, ?)",
        (NOW.isoformat(), NOW.isoformat()),
    )
    insert_settings(conn, radarr_url="http://radarr", radarr_api_key="k")
    engine = _on(conn, _Client())
    assert any("Example Film" in p for p in engine.health().problems)

    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, ?)", (rekey.REKEYED_KEY, NOW.isoformat())
    )
    conn.commit()

    assert not any("Sonarr and Radarr" in p for p in engine.health().problems)


def test_carry_over_moves_the_rows_kept_by_arr_ids_without_waiting_for_a_start(conn):
    conn.execute(
        "INSERT INTO pending_unmonitors (audit_id, radarr_id, sonarr_id) VALUES (1, 4, NULL)"
    )
    conn.commit()
    engine = _on(conn, _Client())

    engine.carry_over()

    done = "SELECT 1 FROM engine_meta WHERE key = ?"
    assert conn.execute(done, (rekey.REKEYED_KEY,)).fetchone()


def test_carry_over_does_nothing_while_the_engine_is_in_shadow(shadow, conn):
    engine, _ = shadow

    engine.carry_over()

    done = "SELECT 1 FROM engine_meta WHERE key = ?"
    assert not conn.execute(done, (rekey.REKEYED_KEY,)).fetchone()


def test_carry_over_asks_plex_to_scan_only_the_folder_of_a_file_put_back(
    conn, tmp_path, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    original, link = tmp_path / "Film" / "Film.mkv", tmp_path / "held.mkv"
    link.write_bytes(b"only copy")
    conn.execute(
        "INSERT INTO title_swaps (rating_key, username, name, media_id, section_id, service,"
        " arr_id, step, old_path, safety_link, pressed_at, updated_at) VALUES ('1', 'u', 'Film',"
        " '1', '3', 'radarr', 7, 'replacing', ?, ?, '2026-01-01', '2026-01-01')",
        (str(original), str(link)),
    )
    conn.commit()
    scanned = []
    monkeypatch.setattr(swap, "_scan", lambda c, k, *where: scanned.append(where))

    _on(conn, _Client()).carry_over()

    assert original.read_bytes() == b"only copy"
    assert scanned == [("3", str(original.parent))]


def test_the_clients_folders_are_asked_for_once_in_a_while_and_not_again_at_once_when_it_is_down(
    conn,
):
    from mediaman.domain.engine.clients.base import DownloadClientError

    asked, now = [], [NOW]

    class Client(_Client):
        def categories(self):
            asked.append(now[0])
            if self.down:
                raise DownloadClientError("connection refused")
            return []

        def inter_dir(self):
            return ""

    root = store.add_root_folder(conn, "movie", "/media/movies", NOW.isoformat())
    film = store.add_movie(conn, tmdb_id=1, title="Glass Harbour", now=NOW.isoformat())
    store.set_title_path(conn, "movie", film, root, "Glass Harbour")
    state.begin_grab(
        conn, tracking_id="ref", kind="movie", title_id=film, movie_id=film, release_title="r",
        origin="press", now=NOW.isoformat(), size_bytes=5,
    )  # fmt: skip
    client = Client(down=True)
    engine = _on(conn, client, clock=lambda: now[0])

    for seconds in (0, 30, 90, 200, 600):
        client.down = seconds < 60
        now[0] = NOW + timedelta(seconds=seconds)
        assert engine.still_to_write() == {"ref": None}

    assert [int((at - NOW).total_seconds()) for at in asked] == [0, 90, 600]


def test_what_is_searched_for_says_that_a_copy_of_it_waits_for_an_admin(conn):
    stamp = NOW.isoformat()
    films = [store.add_movie(conn, tmdb_id=n, title=f"Film {n}", now=stamp) for n in (1, 2)]
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=films[0], release_title="Film.1.2019",
        origin="backlog", now=stamp, movie_id=films[0],
    )  # fmt: skip
    state.set_grab_state(conn, grab, "failed", stamp)
    why = not_placed_reason(1, "its name says Film 9")
    assert state.hold_failed_grab(conn, grab, stamp, error=why, in_doubt=True)
    # The daily limits stopped the search since: none was made, and the copy still waits.
    later = (NOW + timedelta(minutes=1)).isoformat()
    conn.execute(
        "INSERT INTO engine_search_jobs (kind, title_id, reason, priority, created_at, started_at,"
        " finished_at, outcome) VALUES ('movie', ?, 'backlog', -50, ?, ?, ?, 'daily_limit')",
        (films[0], later, later, later),
    )
    conn.commit()
    engine = _on(conn, _Client(), _Watcher(None))
    assert {q.searches for q in engine.queue() if q.status is QueueStatus.SEARCHING} == {0}

    waiting = {q.title: q.attention for q in engine.queue() if q.status is QueueStatus.SEARCHING}
    assert waiting == {"Film 1": MAYBE_ANOTHER, "Film 2": ""}
    asked = {q.title: q.kept and q.kept.why for q in engine.queue()}
    assert asked == {"Film 1": "its name says Film 9", "Film 2": None}
    cards = {card["title"]: card["search_hint"] for card in engine_queue(engine, NOW)[0]}
    assert cards["Film 1"].startswith(MAYBE_ANOTHER)


def _film(conn, tmdb_id: int = 900, released: str | None = None) -> int:
    movie = store.add_movie(conn, tmdb_id=tmdb_id, title="Example Film", now=_at(100))
    conn.execute("UPDATE engine_movies SET release_date = ? WHERE id = ?", (released, movie))
    conn.commit()
    return movie


def test_a_season_that_takes_only_what_says_whose_it_is_says_so(conn):
    show = store.add_series(conn, tmdb_id=801, title="Example Show", now=_at(9))
    for season in (1, 2):
        store.add_episode(conn, show, season, 1, air_date_utc=_at(2000))
    episode = store.list_episodes(conn, show)[0]["id"]
    store.add_series(conn, tmdb_id=802, title="Example Show (2010)", now=_at(9), year=2010)
    namesakes.link(conn)
    conn.commit()
    for n in range(8):
        grab = state.begin_grab(
            conn, tracking_id=f"t{n}", kind="tv", title_id=show, release_title=f"Show.S01E01-{n}",
            guid=f"g{n}", origin="backlog", now=_at(5), episode_ids=[episode],
        )  # fmt: skip
        state.set_grab_state(conn, grab, "downloading", _at(5))
        why = f"{state.OTHER_SHOW}Example Show (2010), not Example Show"
        assert failures.release_failed(conn, grab, why, now=_at(4), next_release=str) == []
    engine = _on_engine(conn)
    waiting = {q.episodes[0].season: q.attention for q in engine.queue()}
    assert waiting == {1: ANOTHERS, 2: ""}
    [card] = engine_queue(engine, NOW)[0]
    assert card["search_hint"].startswith(ANOTHERS)


def _attempted(conn, movie: int, **columns: object) -> None:
    record = {"failures": 0, "next_search_at": None, "gave_up_at": None} | columns
    conn.execute(
        "INSERT INTO engine_wanted_attempts (kind, title_id, season_number, failures,"
        " next_search_at, gave_up_at) VALUES ('movie', ?, -1, ?, ?, ?)",
        (movie, record["failures"], record["next_search_at"], record["gave_up_at"]),
    )
    conn.commit()


def _later(days: float) -> str:
    return (NOW + timedelta(days=days)).isoformat()


@pytest.mark.parametrize(
    ("released", "ran_hours_ago", "attempt"),
    [
        (None, None, None),
        (None, 2, None),
        (None, 2, {"gave_up_at": _at(30), "failures": 3}),
        (None, 2, {"next_search_at": _later(3)}),
        (_later(40)[:10], 2, None),
    ],
    ids=["never", "backing-off", "given-up", "held-back-by-a-failure", "not-out-yet"],
)
def test_the_queue_says_when_the_planner_next_queues_a_search(
    conn, released, ran_hours_ago, attempt
):
    movie = _film(conn, released=released)
    if ran_hours_ago is not None:
        ran = _at(ran_hours_ago)
        _searched(conn, Unit("movie", movie), ran, started=ran, finished=ran)
    if attempt is not None:
        _attempted(conn, movie, **attempt)

    (item,) = _on_engine(conn).queue()

    due_at = max(item.next_search_at, NOW)
    if due_at > NOW:
        assert planner.due_searches(conn, due_at - timedelta(seconds=1)) == []
    assert [d.unit for d in planner.due_searches(conn, due_at)] == [Unit("movie", movie)]
    assert item.gave_up == bool(attempt and attempt.get("gave_up_at"))


@pytest.mark.parametrize(
    ("finished", "attempt", "waiting", "outcome"),
    [
        ([], None, False, ""),
        ([], None, True, ""),
        (["none_found", "none_taken"], None, False, "none_taken"),
        (["none_found", "interrupted"], None, True, "none_found"),
        ([], {"failures": 1}, False, "failed"),
    ],
)
def test_the_queue_says_whether_a_search_waits_and_how_the_last_one_ended(
    conn, finished, attempt, waiting, outcome
):
    movie = _film(conn)
    for hours, how in zip((5, 4), finished, strict=False):
        job = search_state.enqueue(conn, Unit("movie", movie), "backlog", _at(hours))
        conn.execute(
            "UPDATE engine_search_jobs SET started_at = ?, finished_at = ?, outcome = ?"
            " WHERE id = ?",
            (_at(hours), _at(hours), how, job),
        )
        conn.commit()
    if attempt:
        _attempted(conn, movie, **attempt)
    if waiting:
        search_state.enqueue(conn, Unit("movie", movie), "press", _at(1))

    (item,) = _on_engine(conn).queue()

    assert (item.looking, item.outcome) == (waiting, outcome)


@pytest.mark.parametrize(
    ("error", "doubted_since", "outcome"),
    [(state.TRIED_ANOTHER, False, "another"), (state.TRIED_ANOTHER, True, "another"),
     ("broken", False, "")],
)  # fmt: skip
def test_a_search_for_a_copy_a_person_turned_down_says_another_is_looked_for(
    conn, error, doubted_since, outcome
):
    movie = _film(conn)
    grab = state.begin_grab(
        conn, tracking_id="ref-1", kind="movie", title_id=movie, release_title="x",
        origin="press", now=_at(3), movie_id=movie, size_bytes=4_000,
    )  # fmt: skip
    state.cancel_grab(conn, grab, _at(2), error=error)
    if doubted_since:
        doubted = state.begin_grab(
            conn, tracking_id="ref-2", kind="movie", title_id=movie, release_title="y",
            origin="backlog", now=_at(2), movie_id=movie, size_bytes=4_000,
        )  # fmt: skip
        state.set_grab_state(conn, doubted, "failed", _at(2))
        state.hold_failed_grab(
            conn, doubted, _at(2), error=not_placed_reason(1, "its name says"), in_doubt=True
        )
    job = search_state.enqueue(conn, Unit("movie", movie), "retry", _at(1))
    engine = _on_engine(conn)
    engine._parts.runner.waited.add(job)

    (item,) = engine.queue()

    assert (item.looking, item.outcome) == (True, outcome)


def test_another_copy_a_person_asked_for_is_still_looked_for_after_a_restart(conn):
    movie = _film(conn)
    grab = state.begin_grab(
        conn, tracking_id="ref-1", kind="movie", title_id=movie, release_title="x",
        origin="press", now=_at(3), movie_id=movie, size_bytes=4_000,
    )  # fmt: skip
    state.cancel_grab(conn, grab, _at(2), error=state.TRIED_ANOTHER)
    search_state.enqueue(conn, Unit("movie", movie), "retry", _at(1))

    # A new engine remembers nobody's press: only what is saved says a person waits.
    (item,) = _on_engine(conn).queue()

    assert (item.looking, item.outcome) == (True, "another")


@pytest.mark.parametrize(
    ("finishing", "status"), [(True, QueueStatus.IMPORTING), (False, QueueStatus.DOWNLOADING)]
)
def test_a_download_being_checked_and_unpacked_shows_as_importing(conn, finishing, status):
    movie = _film(conn)
    grab = state.begin_grab(
        conn, tracking_id="ref-1", kind="movie", title_id=movie, release_title="x",
        origin="press", now=_at(3), movie_id=movie, size_bytes=4_000, asked=1,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "downloading", _at(2))
    job = DownloadJob(
        "1", "ref-1", "x", JobStatus.DOWNLOADING, "mm-movies", 4_000, 0, False,
        finishing=finishing,
    )  # fmt: skip
    parts = RuntimeParts(
        mode="on", connect=lambda: conn, runner=_Runner(), grabber=None,  # type: ignore[arg-type]
        watcher=_Watcher(([job], NOW.timestamp())), workers=None,  # type: ignore[arg-type]
        client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip

    (item,) = LiveEngine(parts, clock=lambda: NOW).queue()

    assert (item.status, item.asked, item.stoppable) == (status, True, True)


@pytest.mark.parametrize("step", ["planned", "transferring"])
def test_an_import_can_be_stopped_only_while_it_waits(conn, step):
    movie = _film(conn)
    grab = state.begin_grab(
        conn, tracking_id="ref-1", kind="movie", title_id=movie, release_title="x",
        origin="press", now=_at(3), movie_id=movie,
    )  # fmt: skip
    for to in ("downloading", "completed", "importing"):
        state.set_grab_state(conn, grab, to, _at(2))
    begun = state.begin_import_step(conn, grab, "/in/a.mkv", _at(2), target_path="/lib/a.mkv")
    if step != "planned":
        state.advance_import_step(conn, begun, step, _at(2))

    (item,) = _on_engine(conn).queue()

    assert (item.status, item.stoppable) == (QueueStatus.IMPORTING, step == "planned")


@pytest.mark.parametrize(
    ("reason", "percent"), [("The download is password protected", 100), (MISSING, 0)]
)
def test_a_held_download_the_client_no_longer_queues_had_finished(conn, reason, percent):
    movie = _film(conn)
    grab = state.begin_grab(
        conn, tracking_id="ref-1", kind="movie", title_id=movie, release_title="x",
        origin="press", now=_at(3), movie_id=movie, size_bytes=4_000,
    )  # fmt: skip
    state.set_grab_state(conn, grab, "downloading", _at(2))
    state.set_grab_state(conn, grab, "held", _at(1), error=reason, our_fault=True)

    (item,) = _on_engine(conn).queue()

    assert item.progress == percent


def test_a_season_of_which_only_packs_with_unnamed_videos_are_found_says_so(conn, monkeypatch):
    show = store.add_series(conn, tmdb_id=77, title="Harbour Lights", now=NOW.isoformat())
    ends = ["none_taken", search_state.UNNAMED_PACKS, "none_found"]
    for season, outcome in enumerate(ends, 1):
        store.add_season(conn, show, season)
        store.add_episode(conn, show, season, 1, air_date_utc=_at(500))
        job = search_state.enqueue(conn, Unit("tv", show, season), "backlog", _at(2))
        conn.execute("UPDATE engine_search_jobs SET started_at = ? WHERE id = ?", (_at(2), job))
        conn.commit()
        state.finish_search_job(conn, job, outcome, _at(1))
    engine = _on(conn, _Client(), _Watcher(None))

    assert [(q.episodes[0].season, q.attention) for q in engine.queue()] == [
        (1, ""),
        (2, UNNAMED_PACKS),
        (3, ""),
    ]
    told = [p for p in engine.health().problems if "names" in p]
    assert len(told) == 1 and "Harbour Lights, season 2" in told[0]
    [card] = engine_queue(engine, NOW)[0]
    assert card["search_hint"].startswith(UNNAMED_PACKS)
    # Activity asks an admin about it, and does not also say that the show is looked for.
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    config_store.add_indexer(
        conn,
        "k" * 64,
        name="Indexer A",
        base_url="https://indexer.example",
        api_key="k",
        now=_at(9),
    )
    titles.reset()
    said = needs.say(conn, "k" * 64, sources={}, rate=None, watching=0)
    titles.reset()
    assert [e["title"] for e in said["needs"] if "Harbour Lights" in (e["title"] or "")] == [
        told[0].partition(". mediaman")[0]
    ]
    assert not [e["title"] for e in said["now"] if "Harbour Lights" in (e["title"] or "")]


def test_the_folders_of_past_downloads_are_told_together_and_let_go_as_told(conn):
    kept = {}
    for n, size in ((1, 5), (2, 9)):
        film = store.add_movie(conn, tmdb_id=600 + n, title=f"Example Film {n}", now=_at(9))
        grab = state.begin_grab(
            conn, tracking_id=f"trk-{n}", kind="movie", title_id=film, movie_id=film,
            release_title=f"Film.{n}", origin="backlog", now=_at(5),
        )  # fmt: skip
        state.set_grab_state(conn, grab, "failed", _at(4))
        kept[f"/in/Film.{n}"] = {"videos": [["a.mkv", size]], "bytes": size, "by": [f"trk-{n}"]}
    conn.execute("INSERT INTO engine_meta VALUES (?, ?)", (KEPT_FOLDERS, json.dumps(kept)))
    conn.commit()
    engine, woken = _on_engine(conn), []
    watcher = SimpleNamespace(wake=lambda: woken.append(1))
    engine._parts = replace(engine._parts, watcher=watcher)

    past = engine.past_folders()
    assert past is not None and (past.names, past.size_bytes) == (("Film.2", "Film.1"), 14)
    with pytest.raises(UnknownDownload):
        engine.clear_past_folders("another")
    assert engine.past_folders() == past and woken == []

    engine.clear_past_folders(past.ref)
    assert engine.past_folders() is None and woken == [1]


def test_a_copy_an_admin_uses_shows_as_being_put_in_its_place_and_wakes_the_watcher(conn):
    film = store.add_movie(conn, tmdb_id=601, title="Example Film", now=_at(9))
    grab = state.begin_grab(
        conn, tracking_id="trk", kind="movie", title_id=film, movie_id=film,
        release_title="Example.Film.2160p", origin="backlog", now=_at(5),
    )  # fmt: skip
    state.set_grab_state(conn, grab, "failed", _at(4))
    state.hold_failed_grab(
        conn, grab, _at(4), error=not_placed_reason(1, "its name says Film 9"), in_doubt=True,
        kept_file=json.dumps({"file": "a.mkv", "videos": 1, "bytes": 5}),
    )  # fmt: skip
    engine, woken = _on_engine(conn), []
    watcher = SimpleNamespace(wake=lambda: woken.append(1), jobs=lambda: None)
    engine._parts = replace(engine._parts, watcher=watcher)
    engine._read = lambda: None  # type: ignore[method-assign]

    engine.use_kept("trk")

    assert woken == [1]
    assert [(q.ref, q.status) for q in engine.queue()] == [("trk", QueueStatus.IMPORTING)]
    assert failures.held_problems(conn) == ()
    # What holds it afterwards is told of, whoever chose it.
    conn.execute("UPDATE engine_grabs SET last_error = 'cannot be marked as a library'")
    conn.commit()
    assert len(failures.held_problems(conn)) == 1


def test_once_an_admin_refuses_a_release_found_the_title_is_searched_for_at_once(conn):
    film = store.add_movie(conn, tmdb_id=601, title="Example Film", now=_at(9))
    unit = Unit("movie", film)
    root = store.add_root_folder(conn, "movie", "/library/films", _at(9))
    store.set_title_path(conn, "movie", film, root, "Example Film")
    job = search_state.enqueue(conn, unit, "backlog", _at(2))
    conn.execute(
        "UPDATE engine_search_jobs SET started_at = ?, finished_at = ?,"
        " outcome = 'unsure_no_space'",
        (_at(2), _at(2)),
    )
    conn.commit()
    lacked = json.dumps([{"kind": "profile", "reason": "no_space", "text": ""}])
    found = {"guid": "g", "release_title": "one", "size_bytes": 5, "rank": 0, "rejection": lacked,
             "parsed": {"unsure": True}}  # fmt: skip
    state.record_candidates(conn, job, [found], (NOW + timedelta(days=1)).isoformat())
    engine = _on_engine(conn)
    (asked,) = [q.kept for q in engine.queue()]

    engine.answer_found(asked.ref, use=False)

    assert engine._parts.runner.pressed == [unit]


@pytest.mark.parametrize(
    ("reason", "started", "waited", "looking"),
    [
        # Waiting for its turn, or for the daily limit to start again, nothing looks yet.
        ("backlog", False, False, False),
        ("retry", False, False, False),
        ("backlog", True, False, True),
        # A person's press counts at once, though it queues behind others.
        ("press", False, False, True),
        ("retry", False, True, True),
    ],
)
def test_a_waiting_search_counts_as_looking_only_once_it_runs_or_a_person_waits(
    conn, reason, started, waited, looking
):
    movie = _film(conn)
    job = search_state.enqueue(conn, Unit("movie", movie), reason, _at(1))
    if started:
        conn.execute("UPDATE engine_search_jobs SET started_at = ? WHERE id = ?", (_at(1), job))
        conn.commit()
    engine = _on_engine(conn)
    if waited:
        engine._parts.runner.waited.add(job)

    (item,) = engine.queue()

    assert item.looking is looking


def test_a_title_of_an_empty_library_waiting_for_a_yes_is_told_as_that_and_not_as_an_absent_disk(
    conn, tmp_path
):
    folder = tmp_path / "films"
    folder.mkdir()
    root = store.add_root_folder(conn, "movie", str(folder), NOW.isoformat())
    config_store.set_library_settings(conn, "7", kind="movie", root_folder_id=root)
    movie, held = _film(conn, 901), _film(conn, 902)
    conn.execute("UPDATE engine_movies SET root_folder_id = ?", (root,))
    conn.commit()
    grab = state.begin_grab(
        conn, tracking_id="t1", kind="movie", title_id=held, movie_id=held,
        release_title="Rel.1", origin="press", now=NOW.isoformat(),
    )  # fmt: skip
    conn.execute(
        "UPDATE engine_grabs SET state = 'held', our_fault = 1, last_error = ?",
        (f"the root folder {folder} is not mounted",),
    )
    conn.commit()
    presence.note_seen(conn, lambda _: True)
    engine = _on(conn, _Client())
    words = "The films folder is empty. Say whether its disk is connected."
    page = "settings/files/library-7"
    asks = Asks("films", page)

    by_tmdb = {item.key.tmdb_id: item for item in engine.queue()}
    health = engine.health()

    assert grab and (by_tmdb[901].asks, by_tmdb[901].looking) == (asks, False)
    assert (by_tmdb[902].asks, by_tmdb[902].attention) == (asks, words)
    assert [p.asks for p in health.found if p.code == "library_away"] == [asks]
    assert f"Rel.1 is held: {words}" in health.problems

    # Something is recorded there: now its disk is away, and a yes would not help.
    store.add_movie_file(conn, movie, "Example.mkv", NOW.isoformat())
    by_tmdb = {item.key.tmdb_id: item for item in engine.queue()}

    assert by_tmdb[902].asks is None
    assert by_tmdb[902].attention == f"The library folder {folder} isn’t connected"
