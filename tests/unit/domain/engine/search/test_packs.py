"""What a pack of a season, or of several, is fetched for and what of it is put into the library."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import STOPPED
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab.grabber import ReleaseGone
from mediaman.domain.engine.importing.run import Importer
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import unwritten
from mediaman.domain.engine.search import runner, wishes

from .everyday_home import NOW, Home, _file, post

PACK = "Example.Show.S01.1080p.WEB-DL.x264-GRP"
SEASONS = "Example.Show.S01-S02.1080p.WEB-DL.x264-GRP"


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    # A search due at once runs with the waiting ones, on the thread that owns the database.
    monkeypatch.setattr(runner.SearchRunner, "_start_now", lambda self, job_id: None)
    made = Home(conn, monkeypatch, tmp_path)
    made.tv = tmp_path / "tv"
    yield made
    made.close()


def _single(number: int, season: int = 1) -> str:
    return f"Example.Show.S{season:02d}E{number:02d}.1080p.WEB-DL.x264-GRP"


def _season(home, count: int, *, here: dict[int, str] | None = None, **fields) -> int:
    """A show of one season; *here* maps an episode's number to the file there, which is on disk."""
    show = home.show(
        episodes=tuple((1, n) for n in range(1, count + 1)),
        have=here,
        original_language="en",
        runtime_minutes=50,
        **fields,
    )
    for file in _files(home, show, here or {}).values():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"old")
    return show


def _files(home, show: int, here: dict[int, str]):
    (path,) = home.conn.execute("SELECT path FROM engine_series WHERE id = ?", (show,)).fetchone()
    disk = home.tv / path / "Season 1"
    return {n: disk / f"{name}.mkv" for n, name in here.items()}


def _arrives(home, release: str, *places: tuple[int, int]) -> None:
    """The download of *release* is done, a video for each (season, episode) in it, and is put in."""
    (ref,) = home.conn.execute(
        "SELECT tracking_id FROM engine_grabs WHERE release_title = ?", (release,)
    ).fetchone()
    (grab,) = home.conn.execute(
        "SELECT id FROM engine_grabs WHERE tracking_id = ?", (ref,)
    ).fetchone()
    state.set_grab_state(home.conn, grab, "completed", home.now.isoformat())
    job = home.tv / ".mediaman-incoming" / "mm-tv" / release
    job.mkdir(parents=True)
    for season, number in places:
        (job / f"{_single(number, season)}.mkv").write_bytes(b"new")
    done = DownloadJob(
        client_id="1", tracking_id=ref, name="job", status=JobStatus.COMPLETED, category="mm-tv",
        total_bytes=0, remaining_bytes=0, in_history=True,
    )  # fmt: skip
    importer = Importer(
        lambda: home.conn,
        clock=lambda: home.now.isoformat(),
        read=lambda _: 3000.0,
        next_release=lambda unit: home.parts[0].retry_next(unit, asked=False),
    )
    importer.import_job(done, str(job))
    home.run_waiting()


def _brought(home) -> set[tuple[int, int]]:
    """The (season, episode) of each file there that a download brought."""
    rows = home.conn.execute(
        "SELECT e.season_number, e.episode_number FROM engine_episodes e"
        " JOIN engine_episode_files f ON f.id = e.file_id WHERE f.imported_from_grab_id IS NOT NULL"
    )
    return {(row[0], row[1]) for row in rows}


def _season_one(*numbers: int) -> list[tuple[int, int]]:
    return [(1, n) for n in numbers]


def _holds(home, release: str) -> list[int]:
    rows = home.conn.execute(
        "SELECT e.episode_number FROM engine_grab_items i JOIN engine_grabs g ON g.id = i.grab_id"
        " JOIN engine_episodes e ON e.id = i.episode_id WHERE g.release_title = ?"
        " ORDER BY e.episode_number",
        (release,),
    )
    return [row[0] for row in rows]


# --- A pack fills what the single episodes leave -----------------------------


def test_a_pack_brings_in_only_what_no_single_episode_does_and_leaves_the_files_there(home):
    here = {1: "Example.Show.S01E01.1080p.WEB-DL.x264-OLD"}
    show = _season(home, 4, here=here)
    home.indexer(post(PACK, gb=8), post(_single(2)))

    home.press(Unit("tv", show, 1))

    assert sorted(home.client.sent) == sorted([_single(2), PACK])
    assert _holds(home, PACK) == [3, 4]
    _arrives(home, PACK, *_season_one(1, 2, 3, 4))
    assert _brought(home) == {(1, 3), (1, 4)}
    assert _files(home, show, here)[1].read_bytes() == b"old"


def test_the_one_episode_asked_for_comes_from_a_pack_where_only_a_pack_has_it(home):
    show = _season(home, 4)
    home.conn.execute("UPDATE engine_episodes SET monitored = (episode_number = 2)")
    home.conn.commit()
    home.indexer(post(PACK, gb=8))

    home.press(Unit("tv", show, 1))

    assert home.client.sent == [PACK]
    _arrives(home, PACK, *_season_one(1, 2, 3, 4))
    assert _brought(home) == {(1, 2)}


def test_a_season_with_one_episode_dated_long_after_its_pack_still_takes_it(home):
    posted = NOW - timedelta(days=900)
    show = _season(home, 4, aired=posted - timedelta(days=30))
    home.conn.execute(
        "UPDATE engine_episodes SET air_date_utc = ? WHERE episode_number = 4",
        ((posted + timedelta(days=730)).isoformat(),),
    )
    home.conn.commit()
    home.indexer(post(PACK, hours=900 * 24, gb=8))

    home.press(Unit("tv", show, 1))

    assert home.client.sent == [PACK]


def test_a_pack_fills_in_for_a_single_episode_that_is_gone(home, monkeypatch):
    show = _season(home, 3, here={1: "Example.Show.S01E01.1080p.WEB-DL.x264-OLD"})
    home.indexer(post(PACK, gb=8), post(_single(2)), post(_single(3)))
    grab = home.parts[2].grab

    def gone(verdict, *args, **kwargs):
        if verdict.candidate.name == _single(2):
            raise ReleaseGone("gone")
        return grab(verdict, *args, **kwargs)

    monkeypatch.setattr(home.parts[2], "grab", gone)

    home.press(Unit("tv", show, 1))

    assert home.client.sent == [_single(3), PACK]
    assert _holds(home, PACK) == [2]


def test_a_pack_counts_as_one_of_the_few_fetched_at_once(home):
    here = {1: "Example.Show.S01E01.1080p.WEB-DL.x264-OLD"}
    show = _season(home, 12, here=here)
    home.indexer(post(PACK, gb=24), *(post(_single(n)) for n in (2, 3, 4)))

    home.press(Unit("tv", show, 1))

    assert len(home.client.sent) == 4
    assert _holds(home, PACK) == list(range(5, 13))


def test_a_pack_waits_its_turn_behind_four_single_episodes(home):
    here = {1: "Example.Show.S01E01.1080p.WEB-DL.x264-OLD"}
    show = _season(home, 8, here=here)
    home.indexer(post(PACK, gb=16), *(post(_single(n)) for n in range(2, 7)))

    home.press(Unit("tv", show, 1))

    assert sorted(home.client.sent) == [_single(n) for n in range(2, 6)]
    home.arrive(4)
    assert sorted(home.client.sent[4:]) == sorted([_single(6), PACK])
    assert _holds(home, PACK) == [7, 8]


def test_a_pack_brings_no_episode_a_person_stopped(home):
    here = {1: "Example.Show.S01E01.1080p.WEB-DL.x264-OLD"}
    show = _season(home, 3, here=here)
    indexer = home.indexer(post(_single(2)))
    home.press(Unit("tv", show, 1))
    (grab,) = home.conn.execute("SELECT id FROM engine_grabs").fetchone()
    home.now += timedelta(minutes=1)
    state.cancel_grab(home.conn, grab, home.now.isoformat(), error=STOPPED)
    home.conn.commit()
    indexer.posts = [post(PACK, gb=8)]
    home.client.sent.clear()

    home.poll()
    home.search_due()

    assert _holds(home, PACK) == [3]


def test_another_copy_of_a_file_there_still_takes_the_whole_pack(home):
    here = {1: "Example.Show.S01E01.1080p.WEB-DL.x264-OLD"}
    show = _season(home, 2, here=here)
    home.indexer(post(PACK, gb=4))
    (first,) = home.conn.execute(
        "SELECT id FROM engine_episodes WHERE episode_number = 1"
    ).fetchone()

    home.parts[0].retry_next(Unit("tv", show, 1), frozenset({first}))
    home.run_waiting()

    assert _holds(home, PACK) == [1, 2]


def _dies(home, release: str) -> None:
    """The download of *release* never arrives."""
    (grab,) = home.conn.execute(
        "SELECT id FROM engine_grabs WHERE release_title = ?", (release,)
    ).fetchone()
    state.set_grab_state(home.conn, grab, "downloading", home.now.isoformat())
    failures.release_failed(
        home.conn,
        grab,
        "deleted HEALTH",
        now=home.now.isoformat(),
        dead=True,
        next_release=lambda unit: home.parts[0].retry_next(unit, asked=False),
    )
    home.run_waiting()


# Room for the one download and no more: what joins it takes none.
@pytest.mark.parametrize("free", [500, 50])
def test_a_pack_on_its_way_takes_the_episodes_whose_single_ones_die(home, monkeypatch, free):
    show = _season(home, 6, here={1: "Example.Show.S01E01.1080p.WEB-DL.x264-OLD"})
    home.indexer(*(post(_single(n)) for n in (2, 3, 4)), post(PACK, gb=40))
    monkeypatch.setattr(unwritten, "free_on", lambda _folder: free * 1024**3)
    monkeypatch.setattr(unwritten, "_usage", lambda _path: (10**15, free * 1024**3))
    home.press(Unit("tv", show, 1))

    for number in (2, 3, 4):
        _dies(home, _single(number))

    assert home.client.sent.count(PACK) == 1
    assert _holds(home, PACK) == [2, 3, 4, 5, 6]
    _arrives(home, PACK, *_season_one(1, 2, 3, 4, 5, 6))
    assert _brought(home) == set(_season_one(2, 3, 4, 5, 6))


# With a fifth episode, which the first pack does hold, that one is imported and counts too.
@pytest.mark.parametrize("episodes", [4, 5])
def test_two_packs_without_an_episode_are_enough_and_single_ones_are_still_looked_for(
    home, episodes
):
    here = {n: f"Example.Show.S01E0{n}.1080p.WEB-DL.x264-OLD" for n in (1, 2, 3)}
    show = _season(home, episodes, here=here)
    packs = [PACK.replace("GRP", group) for group in ("ONE", "TWO", "THREE", "FOUR")]
    indexer = home.indexer(*(post(name, gb=8 + n) for n, name in enumerate(packs)))
    home.press(Unit("tv", show, 1))

    # None of them holds the fourth.
    for turn in range(len(packs)):
        if len(home.client.sent) > turn:
            brought = [(1, n) for n in (1, 2, 3, 5) if n <= episodes]
            _arrives(home, home.client.sent[turn], *brought)
        home.pass_time(timedelta(days=8), timedelta(hours=12))

    assert len(home.client.sent) == 2

    indexer.posts.append(post(_single(4)))
    home.pass_time(timedelta(days=15), timedelta(hours=12))

    assert home.client.sent[2:] == [_single(4)]


def test_single_episodes_that_came_to_nothing_do_not_count_against_packs(home):
    here = {n: f"Example.Show.S01E0{n}.1080p.WEB-DL.x264-OLD" for n in (1, 2, 3)}
    show = _season(home, 4, here=here)
    (fourth,) = home.conn.execute(
        "SELECT id FROM engine_episodes WHERE episode_number = 4"
    ).fetchone()
    for n in (1, 2):
        grab = state.begin_grab(
            home.conn,
            tracking_id=f"earlier-{n}",
            kind="tv",
            title_id=show,
            release_title=_single(4).replace("GRP", f"OLD{n}"),
            origin="backlog",
            now=home.now.isoformat(),
            episode_ids=(fourth,),
        )
        for step in ("completed", "importing", "failed"):
            state.set_grab_state(
                home.conn, grab, step, home.now.isoformat(), error=failures.NOTHING_TO_IMPORT
            )
    home.indexer(post(PACK, gb=8))

    home.press(Unit("tv", show, 1))

    assert home.client.sent == [PACK]


@pytest.mark.parametrize(("here", "waits"), [(9, False), (5, True)])
def test_titles_go_for_a_pack_only_while_half_of_it_is_missing(home, monkeypatch, here, waits):
    there = {n: f"Example.Show.S01E{n:02d}.1080p.WEB-DL.x264-OLD" for n in range(1, here + 1)}
    show = _season(home, 10, here=there)
    home.indexer(post(PACK, gb=60))
    monkeypatch.setattr(unwritten, "free_on", lambda _folder: 20 * 1024**3)
    monkeypatch.setattr(unwritten, "_usage", lambda _path: (10**15, 20 * 1024**3))

    home.press(Unit("tv", show, 1))

    assert home.client.sent == []
    assert bool(wishes.claims(home.conn, home.now)) is waits


# --- A pack of several seasons -----------------------------------------------


def _two_seasons(home) -> int:
    return home.show(episodes=((1, 1), (1, 2), (2, 1), (2, 2)), original_language="en")


def test_a_pack_of_several_seasons_is_taken_when_none_of_them_is_here(home):
    show = _two_seasons(home)
    home.indexer(post(SEASONS, gb=16))

    home.press(Unit("tv", show, 1))
    home.press(Unit("tv", show, 2))

    assert home.client.sent == [SEASONS]
    everything = [(1, 1), (1, 2), (2, 1), (2, 2)]
    _arrives(home, SEASONS, *everything)
    assert _brought(home) == set(everything)


def test_a_pack_of_several_seasons_is_left_when_one_of_them_is_partly_here(home):
    show = _two_seasons(home)
    (episode,) = home.conn.execute(
        "SELECT id FROM engine_episodes WHERE season_number = 2 AND episode_number = 1"
    ).fetchone()
    name = "Example.Show.S02E01.720p.HDTV.x264-OLD"
    store.add_episode_file(home.conn, episode, f"{name}.mkv", NOW.isoformat(), **_file(name))
    home.conn.commit()
    home.indexer(post(SEASONS, gb=16))

    home.press(Unit("tv", show, 1))

    assert home.client.sent == []


def test_one_loose_episode_does_not_shut_out_a_pack_of_several_seasons(home):
    show = _two_seasons(home)
    home.indexer(post(SEASONS, gb=16), post(_single(1)))

    home.press(Unit("tv", show, 1))
    home.press(Unit("tv", show, 2))

    assert home.client.sent == [SEASONS]


def test_single_episodes_that_make_the_whole_season_go_before_several_seasons(home):
    show = _two_seasons(home)
    home.indexer(post(SEASONS, gb=16), post(_single(1)), post(_single(2)))

    home.press(Unit("tv", show, 1))

    assert sorted(home.client.sent) == [_single(1), _single(2)]


def test_a_pack_of_one_season_goes_before_one_of_several(home):
    show = _two_seasons(home)
    home.indexer(post(SEASONS.replace("1080p", "Bluray-1080p"), gb=16), post(PACK, gb=8))

    home.press(Unit("tv", show, 1))

    assert home.client.sent == [PACK]
