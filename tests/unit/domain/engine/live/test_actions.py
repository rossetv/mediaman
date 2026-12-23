"""The engine's write side over real tables: what each call changes, and that none runs in shadow."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import config_store, state
from mediaman.domain.engine.api import (
    AddOutcome,
    AlreadyImporting,
    EngineUnavailable,
    EpisodeRef,
    Overrides,
    TitleKey,
    UnknownDownload,
    UnknownTitle,
)
from mediaman.domain.engine.clients.base import ClientCategory, DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.specs import evaluate
from mediaman.domain.engine.decide.types import Reason, Unit
from mediaman.domain.engine.importing.run import DISK_AWAY, NOT_AT, not_placed_reason
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.library import store, wanted
from mediaman.domain.engine.live import actions, reads
from mediaman.domain.engine.metadata.tmdb import TmdbError, TmdbNotFoundError
from mediaman.domain.engine.metadata.types import MovieInfo, SeriesInfo
from mediaman.domain.engine.search.context import load_context
from tests.helpers.factories import insert_media_item

STAMP = "2026-03-01T12:00:00+00:00"
NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
FILM = TitleKey("movie", 21)
SHOW = TitleKey("tv", 11)
MAPPER = PathMapper([])


@dataclass
class Client:
    """A download client that holds some jobs and notes what is removed."""

    jobs: list[DownloadJob] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    root: str = "/dl"

    def queue(self):
        return [job for job in self.jobs if not job.in_history]

    def history(self):
        return [job for job in self.jobs if job.in_history]

    def categories(self):
        return [ClientCategory("tv", self.root)]

    def remove(self, job):
        self.removed.append(job.tracking_id)
        self.jobs.remove(job)


def _job(tracking: str) -> DownloadJob:
    return DownloadJob(
        client_id=f"c-{tracking}",
        tracking_id=tracking,
        name="r",
        status=JobStatus.DOWNLOADING,
        category="tv",
        total_bytes=10,
        remaining_bytes=5,
        in_history=False,
    )


class Tmdb:
    """TMDB as far as add_title reads it: the known titles by id, or an outage."""

    def __init__(self, *, down: bool = False):
        self.down = down
        self.movies = {21: MovieInfo(tmdb_id=21, title="The Glass: Orchard?", year=2024)}
        self.series_by_id = {
            11: SeriesInfo(tmdb_id=11, title="Harbour Lights", tvdb_id=99, year=2020)
        }

    def movie(self, tmdb_id):
        return self._get(self.movies, tmdb_id)

    def named(self, _name):
        return ()

    def series(self, tmdb_id):
        return self._get(self.series_by_id, tmdb_id)

    def _get(self, known, tmdb_id):
        if self.down:
            raise TmdbError("down")
        if tmdb_id not in known:
            raise TmdbNotFoundError("no such title")
        return known[tmdb_id]


def _ep(season: int, number: int):
    return {
        "tmdb_episode_id": season * 100 + number,
        "season_number": season,
        "episode_number": number,
    }


EPISODES = [_ep(0, 1), _ep(1, 1), _ep(1, 2), _ep(2, 1)]


class Refresher:
    """Stands in for the metadata refresh: a show gets these episodes, a movie nothing."""

    def __init__(self, result=True):
        self.result, self.calls = result, []

    def __call__(self, conn, kind, title_id, now, sources):
        self.calls.append((kind, title_id))
        if not self.result:
            return None
        if kind == "tv":
            store.refresh_episodes(conn, title_id, EPISODES, now.isoformat())
        return SimpleNamespace()


class Pressed(list):
    def __call__(self, unit):
        self.append(unit)


@pytest.fixture
def libraries(conn):
    for kind, path in (("movie", "/media/films"), ("tv", "/media/tv"), ("anime", "/media/anime")):
        root = store.add_root_folder(conn, kind, path, STAMP)
        config_store.set_library_settings(conn, f"lib-{kind}", kind=kind, root_folder_id=root)


@pytest.fixture
def press():
    return Pressed()


def _add(conn, key, seasons=None, *, press, refresh=None, tmdb=None, mode="on", **kw):
    return actions.add_title(
        conn, mode, key, seasons, now=NOW,
        sources=SimpleNamespace(tmdb=tmdb or Tmdb()),
        refresh_title=refresh or Refresher(), press=press, **kw,
    )  # fmt: skip


def _seasons(conn, key):
    return {s.number: (s.wanted, s.evicted) for s in reads.states(conn, [key], NOW)[key].seasons}


def _grab(conn, kind, title_id, tracking, st="downloading", origin="press"):
    if kind == "movie":
        ids = {"movie_id": title_id}
    else:
        ids = {
            "episode_ids": [
                e["id"] for e in store.list_episodes(conn, title_id) if e["season_number"] == 1
            ]
        }
    gid = state.begin_grab(
        conn, tracking_id=tracking, kind=kind, title_id=title_id, release_title="Rel.1",
        origin=origin, now=STAMP, guid=f"g-{tracking}", **ids,
    )  # fmt: skip
    conn.execute("UPDATE engine_grabs SET state = ? WHERE id = ?", (st, gid))
    conn.commit()
    return gid


@pytest.fixture
def film(conn, libraries, press):
    _add(conn, FILM, press=press)
    return conn.execute("SELECT id FROM engine_movies").fetchone()["id"]


@pytest.fixture
def show(conn, libraries, press):
    _add(conn, SHOW, press=press)
    return conn.execute("SELECT id FROM engine_series").fetchone()["id"]


def _state(conn, grab_id):
    return state.get_grab(conn, grab_id)["state"]


# --- shadow -------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["shadow", "off"])
def test_no_write_runs_unless_the_engine_is_on_and_each_leaves_the_tables_alone(
    conn, film, press, mode
):
    gid = _grab(conn, "movie", film, "t1")
    client = Client([_job("t1")])
    calls = [
        lambda: _add(conn, TitleKey("movie", 22), press=press, mode=mode),
        lambda: actions.set_wanted(
            conn, mode, FILM, False, now=NOW, press=press, client=client, mapper=MAPPER
        ),
        lambda: actions.set_overrides(conn, mode, FILM, Overrides(refused_terms=("cam",))),
        lambda: actions.forget_files(conn, mode, FILM, now=NOW, client=client, mapper=MAPPER),
        lambda: actions.cancel(conn, mode, "t1", now=NOW, client=client, mapper=MAPPER),
        lambda: actions.retry(
            conn, mode, "t1", now=NOW, client=client, mapper=MAPPER, next_release=lambda u, r: None
        ),
    ]
    for call in calls:
        with pytest.raises(EngineUnavailable):
            call()

    movie = store.get_movie(conn, film)
    assert (movie["monitored"], movie["evicted_at"], movie["profile_overrides"]) == (1, None, None)
    assert (
        _state(conn, gid) == "downloading"
        and client.removed == []
        and list(press) == [Unit("movie", film, None)]
    )
    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 1


# --- add_title ----------------------------------------------------------------------


def test_a_new_movie_is_tracked_in_its_library_folder_wanted_and_searched_for(
    conn, libraries, press
):
    added = _add(conn, FILM, press=press)

    assert added.outcome is AddOutcome.ADDED and added.title.key == FILM
    assert added.title.name == "The Glass: Orchard?" and not added.title.anime
    # characters a folder cannot hold are dropped from its name
    assert added.title.folder == "/media/films/The Glass Orchard (2024) {tmdb-21}"
    movie = store.get_movie(conn, conn.execute("SELECT id FROM engine_movies").fetchone()[0])
    assert movie["monitored"] == 1 and movie["plex_library_id"] == "lib-movie"
    assert list(press) == [Unit("movie", movie["id"], None)]


def test_a_new_show_wants_every_season_but_specials_and_the_ones_added_later(
    conn, libraries, press
):
    added = _add(conn, SHOW, press=press)

    assert added.outcome is AddOutcome.ADDED
    assert added.title.folder == "/media/tv/Harbour Lights (2020) {tmdb-11}"
    assert _seasons(conn, SHOW) == {0: (False, False), 1: (True, False), 2: (True, False)}
    sid = conn.execute("SELECT id FROM engine_series").fetchone()[0]
    assert store.get_series(conn, sid)["monitor_new"] == "all"
    assert sorted(u.season for u in press) == [1, 2]


def test_a_restart_while_a_new_show_is_read_leaves_it_wanted_whole(
    conn, libraries, press, monkeypatch
):
    class Killed(BaseException):
        pass

    def killed(*_a):
        raise Killed

    # A killed process cleans nothing up.
    monkeypatch.setattr(actions.store, "delete_title", lambda *_a: None)
    with pytest.raises(Killed):
        _add(conn, SHOW, press=press, refresh=killed)

    Refresher()(conn, "tv", 1, NOW, None)

    rows = conn.execute("SELECT DISTINCT season_number FROM engine_episodes WHERE monitored = 1")
    assert sorted(r[0] for r in rows) == [1, 2]
    assert _seasons(conn, SHOW)[0] == (False, False)


def test_a_new_show_never_gets_the_folder_of_another_of_its_name(conn, libraries, press):
    tmdb = Tmdb()
    tmdb.series_by_id = {
        n: SeriesInfo(tmdb_id=n, title=title, tvdb_id=n + 90, year=2021)
        for n, title in ((11, "Salt Road"), (12, "salt road"), (13, "Salt Road"), (14, "Reed"))
    }
    # A show Plex lists that the engine does not track.
    insert_media_item(conn, id="reed", media_type="tv_season", file_path="/media/tv/Reed/Season 1")

    folders = [
        _add(conn, TitleKey("tv", n), press=press, tmdb=tmdb).title.folder
        for n in tmdb.series_by_id
    ]

    assert folders == [
        "/media/tv/Salt Road (2021) {tmdb-11}",
        "/media/tv/salt road (2021) {tmdb-12}",
        "/media/tv/Salt Road (2021) {tmdb-13}",
        "/media/tv/Reed (2021) {tmdb-14}",
    ]


def test_a_new_show_that_plex_has_already_takes_the_folder_it_is_in(conn, libraries, press):
    insert_media_item(
        conn, id="s1", media_type="tv_season", file_path="/media/tv/Harbour Lights/S1"
    )
    conn.execute("UPDATE media_items SET tvdb_id = 99")
    conn.commit()

    assert _add(conn, SHOW, press=press).title.folder == "/media/tv/Harbour Lights"


def test_a_show_whose_episodes_lie_in_its_own_folder_stays_in_it(conn, libraries, press):
    insert_media_item(conn, id="s1", media_type="tv_season", file_path="/media/tv/Harbour Lights")
    conn.execute("UPDATE media_items SET tvdb_id = 99")
    conn.commit()

    assert _add(conn, SHOW, press=press).title.folder == "/media/tv/Harbour Lights"


def test_a_film_plex_has_in_a_folder_with_its_marks_written_otherwise_stays_in_it(
    conn, libraries, press
):
    tmdb = Tmdb()
    tmdb.movies = {21: MovieInfo(tmdb_id=21, title="Lantern: Rising", year=2021)}
    path = "/media/films/Lantern - Rising (2021)/film.mkv"
    insert_media_item(conn, id="f1", media_type="movie", file_path=path)
    conn.execute("UPDATE media_items SET tmdb_id = 21")
    conn.commit()

    added = _add(conn, FILM, press=press, tmdb=tmdb)

    assert added.title.folder == "/media/films/Lantern - Rising (2021)"


def test_a_new_show_added_for_some_seasons_wants_those_alone_and_none_added_later(
    conn, libraries, press
):
    _add(conn, SHOW, frozenset({1}), press=press)

    assert _seasons(conn, SHOW) == {0: (False, False), 1: (True, False), 2: (False, False)}
    assert store.get_series(conn, 1)["monitor_new"] == "none"
    assert [u.season for u in press] == [1]


def test_a_show_asked_for_whole_but_for_some_seasons_follows_the_later_ones(conn, show, press):
    actions.forget_files(conn, "on", SHOW, now=NOW, client=None, mapper=MAPPER)

    _add(conn, SHOW, frozenset({1}), press=press, follow=True)

    row = store.get_series(conn, show)
    assert (row["monitor_new"], row["evicted_whole"]) == ("all", 0)
    assert _seasons(conn, SHOW)[2] == (False, True)


def _anime_tmdb() -> Tmdb:
    tmdb = Tmdb()
    tmdb.series_by_id[11] = replace(tmdb.series_by_id[11], anime=True)
    return tmdb


def test_an_anime_goes_to_the_anime_library_as_an_anime_series(conn, libraries, press):
    added = _add(conn, SHOW, press=press, tmdb=_anime_tmdb())

    assert added.title.anime and added.title.folder.startswith("/media/anime/")
    assert store.get_series(conn, 1)["series_type"] == "anime"


def test_an_anime_with_no_anime_library_lies_with_tv_and_is_an_anime_all_the_same(conn, press):
    root = store.add_root_folder(conn, "tv", "/media/tv", STAMP)
    config_store.set_library_settings(conn, "lib-tv", kind="tv", root_folder_id=root)

    added = _add(conn, SHOW, press=press, tmdb=_anime_tmdb())

    assert added.title.anime and added.title.folder.startswith("/media/tv/")


@pytest.mark.parametrize("anime", [True, False])
def test_a_show_added_beside_another_is_an_anime_by_its_own_record(conn, libraries, anime):
    root = conn.execute("SELECT id FROM engine_root_folders WHERE kind = 'tv'").fetchone()[0]
    first = store.add_series(
        conn, tmdb_id=10, title="Harbour Lights", now=STAMP, root_folder_id=root,
        path="Harbour Lights", series_type="standard" if anime else "anime",
        plex_library_id="lib-tv",
    )  # fmt: skip
    actions.add_beside(
        conn, "on", 11, first, now=NOW, refresh_title=Refresher(),
        sources=SimpleNamespace(tmdb=_anime_tmdb() if anime else Tmdb()),
    )  # fmt: skip
    [added] = conn.execute("SELECT * FROM engine_series WHERE tmdb_id = 11").fetchall()
    assert added["series_type"] == ("anime" if anime else "standard")
    assert added["root_folder_id"] == root


@pytest.mark.parametrize(
    ("title", "year", "folder"),
    [
        ("Harbour Lights (2020)", 2020, "Harbour Lights (2020) {tmdb-11}"),
        ("Harbour Lights", None, "Harbour Lights {tmdb-11}"),
        ("é" * 200, 2020, "é" * 119 + " (2020) {tmdb-11}"),
    ],
    ids=["a year in its name", "no year known", "too long for a disk"],
)
def test_a_new_folder_ends_with_the_year_once_and_the_whole_id(
    conn, libraries, press, title, year, folder
):
    tmdb = Tmdb()
    tmdb.series_by_id[11] = SeriesInfo(tmdb_id=11, title=title, tvdb_id=99, year=year)

    assert _add(conn, SHOW, press=press, tmdb=tmdb).title.folder == f"/media/tv/{folder}"


@pytest.mark.parametrize(
    ("key", "tmdb", "refresh", "error"),
    [
        (TitleKey("movie", 999), None, None, UnknownTitle),
        (FILM, Tmdb(down=True), None, EngineUnavailable),
        (SHOW, None, Refresher(result=False), EngineUnavailable),
    ],
)
def test_a_title_that_cannot_be_looked_up_or_read_is_refused_and_leaves_nothing(
    conn, libraries, press, key, tmdb, refresh, error
):
    with pytest.raises(error):
        _add(conn, key, press=press, tmdb=tmdb, refresh=refresh)

    assert conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0
    assert list(press) == []


def test_seasons_for_a_movie_or_a_season_a_new_show_lacks_are_refused_and_leave_nothing(
    conn, libraries, press
):
    with pytest.raises(ValueError):
        _add(conn, FILM, frozenset({1}), press=press)
    with pytest.raises(ValueError):
        _add(conn, SHOW, frozenset({1, 7}), press=press)

    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM engine_title_aliases").fetchone()[0] == 0


def test_a_title_with_no_library_for_its_kind_is_refused(conn, press):
    with pytest.raises(EngineUnavailable, match="library"):
        _add(conn, FILM, press=press)


def test_a_show_added_beside_another_lies_with_it_and_nothing_of_it_is_wanted(conn, libraries):
    root = store.add_root_folder(conn, "tv", "/media/more-tv", STAMP)
    first = store.add_series(
        conn, tmdb_id=10, title="Harbour Lights", now=STAMP, year=2005, root_folder_id=root,
        path="Harbour Lights", plex_library_id="lib-tv",
    )  # fmt: skip
    for _ in range(2):
        actions.add_beside(
            conn, "on", 11, first, now=NOW, sources=SimpleNamespace(tmdb=Tmdb()),
            refresh_title=Refresher(),
        )  # fmt: skip
    [added] = conn.execute("SELECT * FROM engine_series WHERE tmdb_id = 11").fetchall()
    assert (added["root_folder_id"], added["plex_library_id"]) == (root, "lib-tv")
    assert store.get_title_path(conn, "series", added["id"]) == (
        "/media/more-tv/Harbour Lights (2020) {tmdb-11}"
    )
    assert not any(wanted for wanted, _ in _seasons(conn, SHOW).values())
    assert added["monitor_new"] == "none"
    assert planner.wanted_lists(conn, NOW).missing == ()


def test_a_title_added_again_is_not_looked_up_or_read_again(conn, film, press):
    refresher = Refresher()

    again = _add(conn, FILM, press=press, refresh=refresher, tmdb=Tmdb(down=True))

    assert again.outcome is AddOutcome.ALREADY_TRACKED and refresher.calls == []


def test_adding_a_tracked_show_for_more_seasons_wants_them_and_says_so(conn, libraries, press):
    first = _add(conn, SHOW, frozenset({1}), press=press)

    again = _add(conn, SHOW, frozenset({2}), press=press)

    assert again.title == first.title and again.outcome is AddOutcome.WANTED_AGAIN
    assert _seasons(conn, SHOW)[2] == (True, False)
    assert _add(conn, SHOW, frozenset({1}), press=press).outcome is AddOutcome.ALREADY_TRACKED
    with pytest.raises(ValueError):
        _add(conn, SHOW, frozenset({9}), press=press)


def test_an_evicted_season_stays_unwanted_when_added_with_a_new_one(conn, show, press):
    actions.forget_files(conn, "on", SHOW, 1, now=NOW, client=None, mapper=MAPPER)
    press.clear()

    added = _add(conn, SHOW, frozenset({1, 2}), press=press)

    assert added.outcome is AddOutcome.EVICTED
    assert (_seasons(conn, SHOW)[1], _seasons(conn, SHOW)[2]) == ((False, True), (True, False))
    assert [u.season for u in press] == [2]


def test_a_failing_search_start_does_not_undo_what_was_added(conn, libraries):
    def broken(unit):
        raise RuntimeError("pool stopped")

    added = _add(conn, FILM, press=broken)

    assert added.outcome is AddOutcome.ADDED
    assert conn.execute("SELECT monitored FROM engine_movies").fetchone()[0] == 1


# --- set_wanted ---------------------------------------------------------------------


def test_a_movie_no_longer_wanted_cancels_its_download_and_keeps_its_file(conn, film, press):
    store.add_movie_file(conn, film, "f.mkv", STAMP)
    gid = _grab(conn, "movie", film, "t1")
    client = Client([_job("t1")])

    actions.set_wanted(conn, "on", FILM, False, now=NOW, press=press, client=client, mapper=MAPPER)

    movie = store.get_movie(conn, film)
    assert movie["monitored"] == 0 and movie["file_id"] is not None
    assert _state(conn, gid) == "cancelled" and client.removed == ["t1"]
    assert state.get_grab(conn, gid)["last_error"] == "no longer wanted"


def test_a_download_being_imported_is_left_when_its_title_is_no_longer_wanted(conn, film, press):
    gid = _grab(conn, "movie", film, "t1", "importing")
    client = Client([_job("t1")])

    actions.set_wanted(conn, "on", FILM, False, now=NOW, press=press, client=client, mapper=MAPPER)

    assert _state(conn, gid) == "importing" and client.removed == []


def test_a_season_no_longer_wanted_stops_only_its_own_downloads(conn, show, press):
    one = _grab(conn, "tv", show, "t1")

    actions.set_wanted(
        conn, "on", SHOW, False, frozenset({2}), now=NOW, press=press, client=None, mapper=MAPPER
    )
    assert _state(conn, one) == "downloading"
    assert _seasons(conn, SHOW)[2] == (False, False) and _seasons(conn, SHOW)[1] == (True, False)

    actions.set_wanted(conn, "on", SHOW, False, now=NOW, press=press, client=None, mapper=MAPPER)
    assert _state(conn, one) == "cancelled"
    assert store.get_series(conn, show)["monitor_new"] == "none"


def test_wanting_an_evicted_movie_again_clears_the_eviction_and_searches(conn, film, press):
    actions.forget_files(conn, "on", FILM, now=NOW, client=None, mapper=MAPPER)
    press.clear()

    actions.set_wanted(conn, "on", FILM, True, now=NOW, press=press, client=None, mapper=MAPPER)

    movie = store.get_movie(conn, film)
    assert (movie["monitored"], movie["evicted_at"]) == (1, None)
    assert list(press) == [Unit("movie", film, None)]


def test_wanting_a_show_again_searches_its_seasons_but_not_specials_unless_asked(conn, show, press):
    actions.forget_files(conn, "on", SHOW, now=NOW, client=None, mapper=MAPPER)
    press.clear()

    actions.set_wanted(conn, "on", SHOW, True, now=NOW, press=press, client=None, mapper=MAPPER)
    assert sorted(u.season for u in press) == [1, 2]
    assert _seasons(conn, SHOW) == {0: (False, False), 1: (True, False), 2: (True, False)}

    press.clear()
    actions.set_wanted(
        conn, "on", SHOW, True, frozenset({0}), now=NOW, press=press, client=None, mapper=MAPPER
    )
    assert [u.season for u in press] == [0] and _seasons(conn, SHOW)[0] == (True, False)


def test_set_wanted_refuses_an_untracked_title_and_a_season_the_title_lacks(
    conn, film, show, press
):
    args = {"now": NOW, "press": press, "client": None, "mapper": MAPPER}
    with pytest.raises(UnknownTitle):
        actions.set_wanted(conn, "on", TitleKey("movie", 5), True, **args)
    with pytest.raises(ValueError):
        actions.set_wanted(conn, "on", SHOW, True, frozenset({7}), **args)
    with pytest.raises(ValueError):
        actions.set_wanted(conn, "on", FILM, False, frozenset({1}), **args)


# --- forget_files -------------------------------------------------------------------


def test_forgetting_a_movies_files_returns_them_drops_their_rows_and_stops_its_download(
    conn, film, press
):
    store.add_movie_file(conn, film, "f.mkv", STAMP, size_bytes=7)
    gid = _grab(conn, "movie", film, "t1", "queued")
    client = Client([_job("t1")])
    [file] = reads.files_of(conn, FILM)

    got = actions.forget_files(conn, "on", FILM, now=NOW, client=client, mapper=MAPPER)

    assert got == (file,)
    assert reads.files_of(conn, FILM) == () and reads.imported_at(conn) == {}
    movie = store.get_movie(conn, film)
    assert (movie["monitored"], movie["evicted_at"], movie["file_id"]) == (0, NOW.isoformat(), None)
    assert _state(conn, gid) == "cancelled" and client.removed == ["t1"]
    assert state.get_grab(conn, gid)["last_error"] == "the title was evicted"


def test_forgetting_one_season_leaves_the_others_and_forgets_only_its_files(conn, show, press):
    eps = store.list_episodes(conn, show)
    for ep in eps:
        store.add_episode_file(
            conn, ep["id"], f"s{ep['season_number']}e{ep['episode_number']}.mkv", STAMP
        )

    got = actions.forget_files(conn, "on", SHOW, 1, now=NOW, client=None, mapper=MAPPER)

    assert [f.path.rsplit("/", 1)[1] for f in got] == ["s1e1.mkv", "s1e2.mkv"]
    assert [f.path.rsplit("/", 1)[1] for f in reads.files_of(conn, SHOW)] == [
        "s0e1.mkv",
        "s2e1.mkv",
    ]
    assert _seasons(conn, SHOW)[1] == (False, True) and _seasons(conn, SHOW)[2] == (True, False)


def test_forgetting_a_season_leaves_out_a_file_another_season_still_holds(conn, show, press):
    eps = {
        (e["season_number"], e["episode_number"]): e["id"] for e in store.list_episodes(conn, show)
    }
    store.add_episode_file(conn, eps[(1, 1)], "s1e1.mkv", STAMP)
    store.add_episode_file(conn, [eps[(1, 2)], eps[(2, 1)]], "s1e2-s2e1.mkv", STAMP)

    got = actions.forget_files(conn, "on", SHOW, 1, now=NOW, client=None, mapper=MAPPER)

    assert [f.path.rsplit("/", 1)[1] for f in got] == ["s1e1.mkv"]
    assert [f.path.rsplit("/", 1)[1] for f in reads.files_of(conn, SHOW, 2)] == ["s1e2-s2e1.mkv"]


def test_forgetting_only_the_files_that_went_keeps_one_that_came_since_on_record(conn, show, press):
    eps = {
        (e["season_number"], e["episode_number"]): e["id"] for e in store.list_episodes(conn, show)
    }
    store.add_episode_file(conn, eps[(1, 1)], "s1e1.mkv", STAMP)
    store.add_episode_file(conn, eps[(1, 2)], "came.mkv", STAMP)
    gone = {f.path for f in reads.files_of(conn, SHOW) if f.path.endswith("s1e1.mkv")}

    got = actions.forget_files(conn, "on", SHOW, 1, gone, now=NOW, client=None, mapper=MAPPER)

    assert {f.path for f in got} == gone
    assert [f.path.rsplit("/", 1)[-1] for f in reads.files_of(conn, SHOW, 1)] == ["came.mkv"]
    assert _seasons(conn, SHOW)[1] == (False, True)


def test_forgetting_a_whole_show_evicts_every_season_and_the_ones_added_later(conn, show, press):
    actions.forget_files(conn, "on", SHOW, now=NOW, client=None, mapper=MAPPER)
    assert all(evicted for _, evicted in _seasons(conn, SHOW).values())

    store.refresh_episodes(conn, show, [_ep(1, 1), _ep(3, 1)], NOW.isoformat())

    assert _seasons(conn, SHOW)[3] == (False, True)


def test_forgetting_an_untracked_title_or_a_missing_season_is_refused(conn, film, show):
    with pytest.raises(UnknownTitle):
        actions.forget_files(conn, "on", TitleKey("tv", 5), now=NOW, client=None, mapper=MAPPER)
    with pytest.raises(ValueError):
        actions.forget_files(conn, "on", SHOW, 9, now=NOW, client=None, mapper=MAPPER)
    assert _seasons(conn, SHOW)[1] == (True, False)


# --- set_overrides ------------------------------------------------------------------


def _profile(conn):
    return conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality, max_quality)"
        " VALUES ('p', 'movie', 'SDTV', 'WEBDL-1080p', 'WEBDL-1080p')"
    ).lastrowid


def test_overrides_round_trip_through_the_read_side_and_are_replaced_whole(conn, film):
    profile = _profile(conn)
    overrides = Overrides(profile, ("hd cam",), False)

    actions.set_overrides(conn, "on", FILM, overrides)
    assert reads.title_for(conn, "movie", tmdb_id=21).overrides == overrides

    actions.set_overrides(conn, "on", FILM, Overrides())
    assert reads.title_for(conn, "movie", tmdb_id=21).overrides == Overrides()
    assert store.get_movie(conn, film)["profile_overrides"] is None


def test_overrides_naming_a_profile_that_does_not_exist_or_an_untracked_title_are_refused(
    conn, film
):
    with pytest.raises(ValueError):
        actions.set_overrides(conn, "on", FILM, Overrides(quality_profile_id=404))
    with pytest.raises(UnknownTitle):
        actions.set_overrides(conn, "on", TitleKey("movie", 5), Overrides())
    assert reads.title_for(conn, "movie", tmdb_id=21).overrides == Overrides()


# --- cancel and retry ---------------------------------------------------------------


def test_a_cancelled_download_ends_cancelled_its_job_goes_and_it_cannot_be_cancelled_twice(
    conn, film
):
    gid = _grab(conn, "movie", film, "t1")
    client = Client([_job("t1")])

    actions.cancel(conn, "on", "t1", now=NOW, client=client, mapper=MAPPER)

    assert _state(conn, gid) == "cancelled" and client.removed == ["t1"]
    assert store.get_movie(conn, film)["monitored"] == 1
    with pytest.raises(UnknownDownload):
        actions.cancel(conn, "on", "t1", now=NOW, client=client, mapper=MAPPER)
    with pytest.raises(UnknownDownload):
        actions.cancel(conn, "on", "nope", now=NOW, client=client, mapper=MAPPER)


@pytest.mark.parametrize("held", [True, False])
def test_a_cancelled_download_leaves_its_folder_only_while_a_held_grab_uses_it(
    conn, film, show, tmp_path, held
):
    _grab(conn, "movie", film, "t1", st="completed")
    if held:
        _grab(conn, "tv", show, "t2", st="held")  # the client no longer lists it
    root = tmp_path / ".mediaman-incoming" / "tv"
    folder = root / "Rel.1"
    folder.mkdir(parents=True)
    (folder / "a.mkv").write_bytes(b"x")
    job = replace(_job("t1"), status=JobStatus.COMPLETED, in_history=True, output_path=str(folder))
    client = Client([job], root=str(root))

    actions.cancel(conn, "on", "t1", now=NOW, client=client, mapper=MAPPER)

    assert folder.exists() is held


@pytest.mark.parametrize("press", ["stop", "another copy"])
def test_an_import_that_only_waits_can_be_stopped(conn, film, press):
    gid = _grab(conn, "movie", film, "t1", "importing")
    step = state.begin_import_step(conn, gid, "/in/a.mkv", "2026-01-01", target_path="/lib/a.mkv")
    client = Client([_job("t1")])

    if press == "stop":
        actions.cancel(conn, "on", "t1", now=NOW, client=client, mapper=MAPPER)
    else:
        asked = []
        actions.retry(
            conn, "on", "t1", now=NOW, client=client, mapper=MAPPER,
            next_release=lambda unit, _: asked.append(unit),
        )  # fmt: skip
        assert len(asked) == 1

    assert _state(conn, gid) == "cancelled" and client.removed == ["t1"]
    # An import that was about to take it up finds it stopped.
    with pytest.raises(ValueError, match="failed"):
        state.advance_import_step(conn, step, "transferring", "2026-01-01")


def test_an_import_that_waits_with_a_file_of_it_in_place_cannot_be_stopped(conn, film):
    gid = _grab(conn, "movie", film, "t1", "importing")
    for source, steps in (
        ("/in/a.mkv", ["transferring", "verified", "recorded"]),
        ("/in/b.mkv", []),
    ):
        step = state.begin_import_step(conn, gid, source, "2026-01-01", target_path=source)
        for to in steps:
            state.advance_import_step(conn, step, to, "2026-01-01")
    with pytest.raises(AlreadyImporting):
        actions.cancel(conn, "on", "t1", now=NOW, client=Client([]), mapper=MAPPER)


def test_a_download_being_imported_cannot_be_cancelled_or_retried(conn, film):
    held_state = "importing"
    gid = _grab(conn, "movie", film, "t1", held_state)
    client = Client([_job("t1")])

    with pytest.raises(AlreadyImporting):
        actions.cancel(conn, "on", "t1", now=NOW, client=client, mapper=MAPPER)
    with pytest.raises(AlreadyImporting):
        actions.retry(
            conn, "on", "t1", now=NOW, client=client, mapper=MAPPER, next_release=lambda u, r: None
        )

    assert _state(conn, gid) == held_state and client.removed == []
    assert conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


@pytest.mark.parametrize(
    "stop",
    [
        lambda conn, press, client: actions.cancel(
            conn, "on", "t1", now=NOW, client=client, mapper=MAPPER
        ),
        lambda conn, press, client: actions.set_wanted(
            conn, "on", FILM, False, now=NOW, press=press, client=client, mapper=MAPPER
        ),
        lambda conn, press, client: actions.forget_files(
            conn, "on", FILM, now=NOW, client=client, mapper=MAPPER
        ),
        lambda conn, press, client: actions.retry(
            conn, "on", "t1", now=NOW, client=client, mapper=MAPPER, next_release=lambda u, r: None
        ),
    ],
    ids=["cancel", "not-wanted", "evicted", "retried"],
)
def test_a_download_still_waiting_to_be_sent_is_stopped_with_one_cancelled_event(
    conn, film, press, stop
):
    gid = _grab(conn, "movie", film, "t1", "sending")

    stop(conn, press, Client())

    assert _state(conn, gid) == "cancelled"
    kinds = [r[0] for r in conn.execute("SELECT kind FROM engine_events WHERE ref = 't1'")]
    assert kinds == ["cancelled"]


def test_a_completed_download_can_be_cancelled(conn, film):
    gid = _grab(conn, "movie", film, "t1", "completed")

    actions.cancel(conn, "on", "t1", now=NOW, client=None, mapper=MAPPER)

    assert _state(conn, gid) == "cancelled"


def test_a_retry_blocklists_the_release_asks_for_the_next_and_returns_its_ref(conn, film):
    old = _grab(conn, "movie", film, "t1")
    client = Client([_job("t1")])
    asked = []

    def next_release(unit, replacing):
        asked.append((unit.kind, unit.title_id, replacing))
        _grab(conn, "movie", film, "t2")

    new = actions.retry(
        conn, "on", "t1", now=NOW, client=client, mapper=MAPPER, next_release=next_release
    )

    assert new == "t2" and asked == [("movie", film, frozenset())]
    assert _state(conn, old) == "cancelled" and client.removed == ["t1"]
    assert state.is_blocklisted(conn, "movie", "Rel.1", guid="g-t1")
    # a failure would count toward the cap; a retry does not
    assert (
        conn.execute("SELECT COALESCE(SUM(failures), 0) FROM engine_wanted_attempts").fetchone()[0]
        == 0
    )


def test_a_retried_replacement_asks_to_replace_only_what_it_was_for(conn, film):
    _grab(conn, "movie", film, "t1", origin="upgrade")
    asked = []

    new = actions.retry(
        conn, "on", "t1", now=NOW, client=None, mapper=MAPPER,
        next_release=lambda unit, replacing: asked.append(replacing),
    )  # fmt: skip

    assert asked == [frozenset({film})] and new is None


@pytest.mark.parametrize(
    ("last_arrived", "replaced"),
    [
        (None, slice(-1, None)),  # still missing: only it
        ("2026-01-01T00:00:00+00:00", slice(None)),  # every one on file: a swap, all
        ("2026-03-05T00:00:00+00:00", slice(0)),  # it came after the download was sent
    ],
)
def test_another_copy_of_a_download_that_brought_something_missing_replaces_no_other_episode(
    conn, show, last_arrived, replaced
):
    episodes = [e["id"] for e in store.list_episodes(conn, show) if e["season_number"] == 1]
    for n, episode in enumerate(episodes):
        arrived = "2026-01-01T00:00:00+00:00" if n < len(episodes) - 1 else last_arrived
        if arrived is not None:
            store.add_episode_file(conn, episode, f"e{n}.mkv", arrived)
    _grab(conn, "tv", show, "t1", origin="upgrade")
    asked = []

    actions.retry(
        conn, "on", "t1", now=NOW, client=None, mapper=MAPPER,
        next_release=lambda unit, replacing: asked.append(replacing),
    )  # fmt: skip

    assert asked == [frozenset(episodes[replaced])]


@pytest.mark.parametrize("had_a_file", [True, False], ids=["a swap", "one was missing"])
def test_another_copy_of_a_swap_partly_in_replaces_what_is_still_on_its_old_file(
    conn, show, had_a_file
):
    first, last = (e["id"] for e in store.list_episodes(conn, show) if e["season_number"] == 1)
    old = store.add_episode_file(conn, first, "old1.mkv", "2026-01-01T00:00:00+00:00")
    store.add_episode_file(conn, last, "old2.mkv", "2026-01-01T00:00:00+00:00")
    gid = _grab(conn, "tv", show, "t1", origin="upgrade")
    step = state.begin_import_step(
        conn, gid, "/dl/new1.mkv", STAMP, target_path="/media/tv/Harbour Lights/new1.mkv",
        old_file_id=old if had_a_file else None,
    )  # fmt: skip
    conn.execute("UPDATE engine_import_steps SET step = 'done' WHERE id = ?", (step,))
    conn.commit()
    later = "2026-03-05T00:00:00+00:00"
    store.add_episode_file(conn, first, "new1.mkv", later, imported_from_grab_id=gid)
    asked = []

    actions.retry(
        conn, "on", "t1", now=NOW, client=None, mapper=MAPPER,
        next_release=lambda unit, replacing: asked.append(replacing),
    )  # fmt: skip

    assert asked == [frozenset({last} if had_a_file else ())]


def test_a_retry_with_nothing_taken_returns_none_and_one_that_fails_queues_a_search(conn, film):
    _grab(conn, "movie", film, "t1")

    def broken(unit, replace):
        raise RuntimeError("indexers down")

    assert (
        actions.retry(conn, "on", "t1", now=NOW, client=None, mapper=MAPPER, next_release=broken)
        is None
    )
    row = conn.execute("SELECT kind, title_id FROM engine_search_jobs").fetchone()
    assert (row["kind"], row["title_id"]) == ("movie", film)


def test_a_retry_blocklists_the_release_before_anything_that_could_fail(conn, film, monkeypatch):
    _grab(conn, "movie", film, "t1")

    def stopped(*_args, **_kwargs):
        raise RuntimeError("the process stopped here")

    monkeypatch.setattr(actions, "_stop_grabs", stopped)

    with pytest.raises(RuntimeError):
        actions.retry(conn, "on", "t1", now=NOW, client=None, mapper=MAPPER, next_release=stopped)

    assert state.is_blocklisted(conn, "movie", "Rel.1", guid="g-t1")


def _held(conn, film, why):
    gid = _grab(conn, "movie", film, "t1", st="held")
    conn.execute("UPDATE engine_grabs SET last_error = ?, our_fault = 1 WHERE id = ?", (why, gid))
    conn.commit()
    return gid


@pytest.mark.parametrize(
    ("held_as", "missing", "told"),
    [
        (DISK_AWAY, DISK_AWAY, "disk with the download isn’t connected"),
        (DISK_AWAY, "the root folder /media is not mounted", "folder /media isn’t connected"),
        # Where nothing can be looked at, the grab's own word stands.
        ("the root folder /media is not mounted", None, "folder /media isn’t connected"),
    ],
)
def test_no_other_copy_is_fetched_for_a_download_whose_disk_is_away(
    conn, film, held_as, missing, told
):
    gid = _held(conn, film, held_as)
    asked = []

    with pytest.raises(EngineUnavailable, match=f"{told}.*by itself"):
        actions.retry(
            conn, "on", "t1", now=NOW, client=None, mapper=MAPPER,
            next_release=lambda *a: asked.append(a), disk_missing=lambda _ref: missing,
        )  # fmt: skip

    assert _state(conn, gid) == "held" and asked == []
    assert not state.is_blocklisted(conn, "movie", "Rel.1", guid="g-t1")


def test_a_download_whose_disk_is_away_can_be_stopped(conn, film):
    gid = _held(conn, film, DISK_AWAY)

    actions.retry(
        conn, "on", "t1", now=NOW, client=None, mapper=MAPPER,
        next_release=None, disk_missing=lambda _ref: DISK_AWAY,
    )  # fmt: skip

    assert _state(conn, gid) == "cancelled"


def test_another_copy_is_fetched_once_the_disk_is_back_without_the_files(conn, film):
    gid = _held(conn, film, DISK_AWAY)
    asked = []

    actions.retry(
        conn, "on", "t1", now=NOW, client=None, mapper=MAPPER,
        next_release=lambda *a: asked.append(a), disk_missing=lambda _ref: f"{NOT_AT}/gone",
    )  # fmt: skip

    assert _state(conn, gid) == "cancelled" and asked
    assert state.is_blocklisted(conn, "movie", "Rel.1", guid="g-t1")


def test_a_download_dropped_with_nothing_to_follow_leaves_the_film_wanted_with_its_file(conn, film):
    store.add_movie_file(conn, film, "f.mkv", STAMP)
    gid = _grab(conn, "movie", film, "t1", origin="upgrade")
    client = Client([_job("t1")])

    actions.retry(conn, "on", "t1", now=NOW, client=client, mapper=MAPPER, next_release=None)

    movie = store.get_movie(conn, film)
    assert movie["monitored"] == 1 and movie["file_id"] is not None
    assert _state(conn, gid) == "cancelled" and client.removed == ["t1"]
    assert state.get_grab(conn, gid)["last_error"] == "stopped by request"
    assert state.is_blocklisted(conn, "movie", "Rel.1", guid="g-t1")
    assert conn.execute("SELECT COUNT(*) FROM engine_search_jobs").fetchone()[0] == 0


@pytest.mark.parametrize(("folder_left", "gone"), [(True, False), (False, True)])
def test_a_kept_download_the_client_lists_no_more_has_gone_only_with_its_folder(
    conn, film, tmp_path, folder_left, gone
):
    gid = _grab(conn, "movie", film, "t1", "held")
    reason = not_placed_reason(10)
    conn.execute("UPDATE engine_grabs SET last_error = ? WHERE id = ?", (reason, gid))
    conn.commit()
    video = tmp_path / "Rel.1" / "video.mkv"
    if folder_left:
        video.parent.mkdir()
        video.write_bytes(b"x")
    client = Client(root=str(tmp_path))

    removed = actions.remove_kept(conn, "on", "t1", now=NOW, client=client, mapper=MAPPER)

    assert removed is gone and video.exists() is folder_left


def test_a_dropped_download_that_brings_something_missing_is_not_blocklisted(conn, film):
    _grab(conn, "movie", film, "t1", origin="upgrade")

    actions.retry(conn, "on", "t1", now=NOW, client=None, mapper=MAPPER, next_release=None)

    assert not state.is_blocklisted(conn, "movie", "Rel.1", guid="g-t1")


def test_wanting_a_title_again_lifts_what_a_stop_blocklisted_and_nothing_else(conn, film, press):
    store.add_movie_file(conn, film, "f.mkv", STAMP)
    _grab(conn, "movie", film, "t1", origin="upgrade")
    actions.retry(conn, "on", "t1", now=NOW, client=None, mapper=MAPPER, next_release=None)
    state.add_blocklist(conn, "movie", film, "Bad.1", STAMP, guid="g-bad", reason="it failed")

    actions.set_wanted(conn, "on", FILM, True, now=NOW, press=press, client=None, mapper=MAPPER)

    assert not state.is_blocklisted(conn, "movie", "Rel.1", guid="g-t1")
    assert state.is_blocklisted(conn, "movie", "Bad.1", guid="g-bad")


# --- a copy a person stopped -----------------------------------------------------------------

LOW = "WEBDL-720p"


def _upgradable(conn, film):
    """The film with a file a better copy would take the place of."""
    profile = conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES ('Example', 'movie', 'SDTV', 'WEBDL-1080p', 'Remux-2160p')"
    ).lastrowid
    conn.execute("UPDATE engine_movies SET profile_id = ?", (profile,))
    conn.commit()
    store.add_movie_file(conn, film, "f.mkv", STAMP, quality_name=LOW)


def _better_copy(conn) -> set[Reason]:
    """Why the engine by itself would not take a better copy of the film; empty when it would."""
    film = conn.execute("SELECT id FROM engine_movies").fetchone()["id"]
    ctx = load_context(conn, Unit("movie", film), NOW)
    item = NewznabItem(
        title="The.Glass.Orchard.2024.1080p.WEB-DL-GRP", guid="g-better",
        link="https://indexer.example.invalid/get/1", size=2 * 1024**3, pubdate=NOW,
        indexer_id=3, categories=(2040,), grabs=None, tvdbid=None, imdbid=None, tmdbid=21,
        tvmazeid=None,
    )  # fmt: skip
    verdict = evaluate(build_candidate(item, ctx), ctx, blocklisted=False, free_bytes=None)
    return {r.reason for r in verdict.rejections}


def _swept(conn) -> bool:
    """Whether the upgrade sweep would search for the film."""
    return bool(planner.wanted_lists(conn, NOW).cutoff_unmet)


def _stop_copy(conn, film) -> None:
    _grab(conn, "movie", film, "t1", origin="upgrade")
    actions.retry(conn, "on", "t1", now=NOW, client=None, mapper=MAPPER, next_release=None)


@pytest.mark.parametrize("by", ["want", "want without a search", "a new ask"])
def test_no_search_fetches_another_copy_after_a_stop_until_a_person_asks_again(
    conn, film, press, by
):
    _upgradable(conn, film)
    assert _swept(conn) and not _better_copy(conn)

    _stop_copy(conn, film)
    assert not _swept(conn) and _better_copy(conn) == {Reason.NOT_AN_UPGRADE}

    if by == "a new ask":
        _add(conn, FILM, press=press)
    else:
        press.clear()
        actions.set_wanted(
            conn, "on", FILM, True, now=NOW, press=press, client=None, mapper=MAPPER,
            search=by == "want",
        )  # fmt: skip
        assert bool(press) == (by == "want")
    assert _swept(conn) and not _better_copy(conn)


def test_a_film_switched_off_has_its_copies_stopped_until_it_is_wanted_again(conn, film, press):
    _upgradable(conn, film)
    assert not wanted.copies_stopped(conn, "movie", film)

    for now_wanted in (False, True):
        actions.set_wanted(
            conn, "on", FILM, now_wanted, now=NOW, press=press, client=None, mapper=MAPPER
        )
        assert wanted.copies_stopped(conn, "movie", film) is not now_wanted


def test_a_season_or_an_episode_switched_off_has_its_own_copies_stopped_alone(conn, show, press):
    ids = {}
    for episode in store.list_episodes(conn, show):
        ids[episode["season_number"], episode["episode_number"]] = episode["id"]
        store.add_episode_file(conn, episode["id"], f"e{episode['id']}.mkv", STAMP)
    how = {"now": NOW, "press": press, "client": None, "mapper": MAPPER}

    actions.set_wanted(conn, "on", SHOW, False, frozenset({2}), **how)
    actions.set_episodes_wanted(conn, "on", SHOW, frozenset({EpisodeRef(1, 2)}), False, **how)

    stopped = {e for e, i in ids.items() if wanted.copies_stopped(conn, "tv", show, [i])}
    assert stopped == {(2, 1), (1, 2)}


@pytest.mark.parametrize("by", ["the season", "the episode"])
def test_a_stopped_copy_of_episodes_holds_those_files_alone(conn, show, press, by):
    profile = conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES ('Example', 'tv', 'SDTV', 'WEBDL-1080p', 'Bluray-1080p')"
    ).lastrowid
    conn.execute("UPDATE engine_series SET profile_id = ?", (profile,))
    conn.execute("UPDATE engine_episodes SET air_date_utc = '2025-01-01'")
    conn.commit()
    for episode in store.list_episodes(conn, show):
        if episode["season_number"]:
            store.add_episode_file(
                conn, episode["id"], f"e{episode['id']}.mkv", STAMP, quality_name=LOW
            )

    def swept() -> set[int]:
        return {u.unit.season for u in planner.wanted_lists(conn, NOW).cutoff_unmet}

    _grab(conn, "tv", show, "t1", origin="upgrade")  # both episodes of season 1
    actions.retry(conn, "on", "t1", now=NOW, client=None, mapper=MAPPER, next_release=None)
    assert swept() == {2}

    if by == "the season":
        actions.set_wanted(
            conn, "on", SHOW, True, frozenset({1}), now=NOW, press=press, client=None,
            mapper=MAPPER,
        )  # fmt: skip
    else:
        actions.set_episodes_wanted(
            conn, "on", SHOW, frozenset({EpisodeRef(1, 1)}), True, now=NOW, press=press,
            client=None, mapper=MAPPER,
        )  # fmt: skip
    assert swept() == {1, 2}


def test_a_stop_holds_for_episodes_whose_files_are_another_shows(conn, show, press):
    conn.execute("UPDATE engine_episodes SET air_date_utc = '2025-01-01'")
    conn.commit()
    for episode in store.list_episodes(conn, show):
        if episode["season_number"] == 1:
            store.add_episode_file(conn, episode["id"], f"e{episode['id']}.mkv", STAMP)
    conn.execute("UPDATE engine_episode_files SET other_show_state = 'asked'")
    conn.commit()

    def searched() -> list[int]:
        lists = planner.wanted_lists(conn, NOW)
        return [len(u.slots) for u in lists.missing if u.unit.season == 1]

    _grab(conn, "tv", show, "t1", origin="backlog")
    actions.retry(conn, "on", "t1", now=NOW, client=None, mapper=MAPPER, next_release=None)
    assert searched() == []
    # The only copy of the show's own episodes, maybe: nothing keeps it from being taken later.
    assert not state.is_blocklisted(conn, "tv", "Rel.1", guid="g-t1")

    actions.set_episodes_wanted(
        conn, "on", SHOW, frozenset({EpisodeRef(1, 1)}), True, now=NOW, press=press,
        client=None, mapper=MAPPER,
    )  # fmt: skip
    assert searched() == [1]


def test_a_stop_holds_for_a_film_whose_file_is_another_films(conn, film, press):
    store.add_movie_file(conn, film, "Example Film.mkv", STAMP)
    conn.execute("UPDATE engine_movies SET release_date = '2025-01-01'")
    conn.execute("UPDATE engine_movie_files SET other_show_state = 'again'")
    conn.commit()
    assert len(planner.wanted_lists(conn, NOW).missing) == 1

    _grab(conn, "movie", film, "t1", origin="backlog")
    actions.retry(conn, "on", "t1", now=NOW, client=None, mapper=MAPPER, next_release=None)
    assert planner.wanted_lists(conn, NOW).missing == ()
    # The only copy of the film itself, maybe: nothing keeps it from being taken later.
    assert not state.is_blocklisted(conn, "movie", "Rel.1", guid="g-t1")

    actions.set_wanted(conn, "on", FILM, True, now=NOW, press=press, client=None, mapper=MAPPER)
    assert len(planner.wanted_lists(conn, NOW).missing) == 1


def test_no_copy_of_a_file_that_may_be_another_films_is_looked_for_until_a_person_says(conn, film):
    _upgradable(conn, film)
    conn.execute("UPDATE engine_movie_files SET other_show_state = 'taken'")
    conn.commit()
    assert not _swept(conn) and _better_copy(conn) == {Reason.NOT_AN_UPGRADE}


@pytest.mark.parametrize("let_go", [False, True])
def test_a_copy_kept_in_doubt_takes_no_ones_place_when_the_search_for_another_is_stopped(
    conn, film, let_go
):
    _upgradable(conn, film)
    _grab(conn, "movie", film, "t1", origin="upgrade")
    actions.retry(
        conn, "on", "t1", now=NOW, client=None, mapper=MAPPER,
        next_release=lambda unit, replacing: search_state.enqueue(conn, unit, "retry", STAMP),
    )  # fmt: skip
    doubted = _grab(conn, "movie", film, "t2", origin="upgrade")
    state.set_grab_state(conn, doubted, "failed", STAMP)
    state.hold_failed_grab(
        conn, doubted, STAMP, error=not_placed_reason(1, "its name says"), in_doubt=True
    )
    if let_go:
        state.drop_in_doubt(conn, doubted, STAMP)

    search_state.end_retries(conn, "movie", FILM.tmdb_id, STAMP)

    assert not _swept(conn)


@pytest.mark.parametrize("copies", [True, False], ids=["an admin", "a viewer"])
def test_wanting_what_a_stopped_pack_was_to_bring_lets_that_pack_be_taken_again(
    conn, show, press, copies
):
    first, second = (e["id"] for e in store.list_episodes(conn, show) if e["season_number"] == 1)
    store.add_episode_file(conn, first, "e1.mkv", STAMP)
    _grab(conn, "tv", show, "t1", origin="upgrade")  # both episodes of season 1
    actions.retry(conn, "on", "t1", now=NOW, client=None, mapper=MAPPER, next_release=None)
    assert wanted.copies_stopped(conn, "tv", show, [first])

    actions.set_episodes_wanted(
        conn, "on", SHOW, frozenset({EpisodeRef(1, 2)}), True, now=NOW, press=press,
        client=None, mapper=MAPPER, copies=copies,
    )  # fmt: skip

    assert wanted.copies_stopped(conn, "tv", show, [first]) is not copies


def test_wanting_a_missing_episode_leaves_a_copy_stopped_by_itself_stopped(conn, show, press):
    first, second = (e["id"] for e in store.list_episodes(conn, show) if e["season_number"] == 1)
    store.add_episode_file(conn, first, "e1.mkv", STAMP)
    for tracking, episodes in (("t1", [first, second]), ("t2", [first])):
        state.begin_grab(
            conn, tracking_id=tracking, kind="tv", title_id=show, release_title="Rel.1",
            origin="upgrade", now=STAMP, guid=f"g-{tracking}", episode_ids=episodes,
        )  # fmt: skip
        actions.retry(conn, "on", tracking, now=NOW, client=None, mapper=MAPPER, next_release=None)

    actions.set_episodes_wanted(
        conn, "on", SHOW, frozenset({EpisodeRef(1, 2)}), True, now=NOW, press=press,
        client=None, mapper=MAPPER,
    )  # fmt: skip

    assert wanted.copies_stopped(conn, "tv", show, [first])


def test_stopping_the_search_for_another_copy_keeps_the_upgrade_search_off_the_file(conn, film):
    _upgradable(conn, film)
    _grab(conn, "movie", film, "t1", origin="upgrade")
    actions.retry(
        conn, "on", "t1", now=NOW, client=None, mapper=MAPPER,
        next_release=lambda unit, replacing: search_state.enqueue(conn, unit, "retry", STAMP),
    )  # fmt: skip
    assert _swept(conn)

    search_state.end_retries(conn, "movie", FILM.tmdb_id, STAMP)

    assert not _swept(conn)


def test_a_season_still_wanted_whole_gets_its_later_listed_episodes_though_none_follows_the_show(
    conn, show, press
):
    actions.set_episodes_wanted(
        conn, "on", SHOW, frozenset({EpisodeRef(1, 2)}), False, now=NOW, press=press,
        client=None, mapper=MAPPER,
    )  # fmt: skip
    actions.unfollow(conn, "on", SHOW)

    store.refresh_episodes(conn, show, [*EPISODES, _ep(1, 3), _ep(2, 2), _ep(3, 1)], STAMP)

    came = {
        (e["season_number"], e["episode_number"]): bool(e["monitored"])
        for e in store.list_episodes(conn, show)
    }
    assert (came[1, 3], came[2, 2], came[3, 1]) == (False, True, False)
    assert _seasons(conn, SHOW)[3] == (False, False)


def test_stopping_to_follow_a_show_leaves_new_seasons_unwanted_and_the_rest_as_it_was(conn, show):
    before = _seasons(conn, SHOW)

    actions.unfollow(conn, "on", SHOW)
    store.add_episode(conn, show, 3, 1)

    assert _seasons(conn, SHOW) == before | {3: (False, False)}


def test_a_press_on_a_download_held_for_an_empty_folder_says_to_answer_for_its_disk(
    conn, film, tmp_path
):
    folder = tmp_path / "films"
    folder.mkdir()
    root = store.add_root_folder(conn, "movie", str(folder), STAMP)
    conn.execute("UPDATE engine_movies SET root_folder_id = ?", (root,))
    conn.commit()
    why = f"the root folder {folder} is not mounted"
    _held(conn, film, why)

    with pytest.raises(EngineUnavailable, match="folder is empty. Say whether its disk is"):
        actions.retry(
            conn, "on", "t1", now=NOW, client=None, mapper=MAPPER,
            next_release=lambda *a: None, disk_missing=lambda _ref: why,
        )  # fmt: skip
