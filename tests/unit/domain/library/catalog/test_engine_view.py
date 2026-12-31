"""Watch's view of titles answered by the download engine while it is on."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.downloads import requested
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable, EpisodeRef, Release, TitleKey
from mediaman.domain.engine.library import on_disk, presence, store
from mediaman.domain.library import catalog
from mediaman.domain.library.catalog import _engine_view
from mediaman.domain.library.scanner.repository.media_items import upsert_media_item
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.seen_titles import PersonMarks
from mediaman.web.routes.watch import all_titles, explore_api, next_api
from tests.helpers.factories import insert_settings
from tests.helpers.fake_engine import FakeEngine

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
TODAY = NOW.date()
FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)
PAST = TODAY - timedelta(days=30)


class _Boom:
    """An engine that must not be asked."""

    def __getattr__(self, name: str):
        raise AssertionError(f"the engine was asked for {name}")


@pytest.fixture(autouse=True)
def _nothing_published(monkeypatch):
    monkeypatch.setattr(current, "_published", [None])


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    engine.know_show(
        SHOW.tmdb_id,
        "Salt Road",
        tvdb_id=9701,
        seasons={1: [PAST, PAST], 2: [PAST, PAST], 3: [TODAY + timedelta(days=9)]},
    )
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    return engine


def _film(guid: str = "f1") -> Release:
    return Release(
        key=FILM,
        guid=guid,
        indexer_id=1,
        indexer="Indexer A",
        name=f"Paper.Lanterns.2024.1080p.WEB-DL-{guid}",
        quality="WEBDL-1080p",
        size_bytes=4_000,
        age_days=2,
    )


def _season(number: int, guid: str) -> Release:
    return Release(
        key=SHOW,
        guid=guid,
        indexer_id=1,
        indexer="Indexer A",
        name=f"Salt.Road.S{number:02d}.1080p.WEB-DL-{guid}",
        quality="WEBDL-1080p",
        size_bytes=2_000,
        age_days=2,
        episodes=(EpisodeRef(number, 1), EpisodeRef(number, 2)),
        season_pack=True,
    )


def _grab(engine: FakeEngine, release: Release) -> str:
    engine.offer(release)
    return engine.grab(release)


@pytest.mark.parametrize("mode", ["off"])
def test_off_shows_no_state_and_never_asks_the_engine(monkeypatch, mode):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(current, "_published", [_Boom()])
    view = catalog.download_view()
    assert not isinstance(view, catalog.EngineView)
    assert view.state("movie", FILM.tmdb_id) == (None, None)
    assert (view.answers_for("movie"), view.starting) == (False, False)


def test_while_the_engine_starts_titles_show_no_state_and_the_page_asks_again(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    view = catalog.download_view()
    assert view.state("movie", FILM.tmdb_id) == (None, None)
    assert (view.answers_for("movie"), view.starting) == (False, True)
    assert not isinstance(view, catalog.EngineView)


def test_a_film_downloading_shows_its_percent(fake):
    fake.add_title(FILM)
    ref = _grab(fake, _film())
    fake.progress(ref, 1_000, bytes_per_second=10)
    view = catalog.download_view()
    assert view.state("movie", FILM.tmdb_id) == ("downloading", 75)
    assert view.answers_for("movie")


def test_a_film_whose_download_waits_its_turn_reads_queued(fake):
    fake.add_title(FILM)
    _grab(fake, _film())
    view = catalog.download_view()
    assert view.waits_its_turn("movie", FILM.tmdb_id)
    assert view.state("movie", FILM.tmdb_id) == ("queued", 0)


def test_a_film_held_back_needs_attention(fake):
    fake.add_title(FILM)
    fake.hold(_grab(fake, _film()), "No files to import")
    assert catalog.download_view().state("movie", FILM.tmdb_id) == ("needs_attention", None)


def test_a_film_in_the_library_and_one_not_wanted(fake):
    fake.add_title(FILM)
    fake.finish(_grab(fake, _film()))
    assert catalog.download_view().state("movie", FILM.tmdb_id) == ("in_library", None)
    fake.forget_files(FILM)
    assert catalog.download_view().state("movie", FILM.tmdb_id) == (None, None)


def test_an_untracked_title_has_no_state(fake):
    view = catalog.download_view()
    assert view.state("tv", SHOW.tmdb_id) == (None, None)
    assert not view.show_tracked(SHOW.tmdb_id)


def test_a_show_is_found_by_its_tvdb_id_and_each_season_says_what_it_is(fake):
    fake.add_title(SHOW, frozenset({1, 2, 3}))
    fake.finish(_grab(fake, _season(1, "s1")))
    ref = _grab(fake, _season(2, "s2"))
    fake.progress(ref, 1_000)
    view = catalog.download_view()
    assert view.tmdb_id_for_tvdb(9701) == SHOW.tmdb_id
    assert view.tvdb_id(SHOW.tmdb_id) == 9701
    assert view.seasons_with_files(SHOW.tmdb_id) == {1}
    seasons = view.show_seasons(None, 9701, {})
    assert seasons is not None
    status = {n: s.status for n, s in seasons.states.items()}
    assert (status[1], status[2], status[3]) == ("held", "downloading", "not_out")
    assert seasons.wanted == frozenset({1, 2, 3})


def test_a_season_not_asked_for_says_so(fake):
    fake.add_title(SHOW, frozenset({1}))
    seasons = catalog.download_view().show_seasons(SHOW.tmdb_id, None, {})
    assert seasons is not None
    assert seasons.states[2].status == "not_asked"
    assert seasons.states[1].status == "asked"


def test_an_engine_that_cannot_be_read_answers_for_nothing(fake, monkeypatch):
    fake.add_title(FILM)

    def unreadable(_keys):
        raise EngineUnavailable("down")

    monkeypatch.setattr(fake, "states", unreadable)
    view = catalog.download_view()
    assert view.state("movie", FILM.tmdb_id) == (None, None)
    assert not view.answers_for("movie")


def _evicted(season_number: int | None, tmdb_id: int) -> lib.Evicted:
    return lib.Evicted(
        audit_id=1,
        media_key="k",
        kind="movie" if season_number is None else "tv",
        title="Salt Road",
        season_number=season_number,
        tmdb_id=tmdb_id,
        tvdb_id=None,
        evicted_at="2026-03-01",
        size_bytes=None,
        detail="for:Paper Lanterns",
        asked=True,
    )


def test_an_evicted_season_coming_back_shows_the_engine_percent_and_a_film_its_year(fake):
    fake.add_title(SHOW, frozenset({2}))
    fake.progress(_grab(fake, _season(2, "s2")), 500)
    view = catalog.download_view()
    _step, pct = all_titles._step_of(_evicted(2, SHOW.tmdb_id), view)
    assert pct == 75
    fake.add_title(FILM)
    assert all_titles._told_year(FILM.tmdb_id, view) == 2024


def _count_state_reads(fake: FakeEngine, monkeypatch) -> list[int]:
    """The number of titles asked of each ``states`` call the engine gets."""
    asked: list[int] = []
    real = fake.states

    def states(keys):
        keys = list(keys)
        asked.append(len(keys))
        return real(keys)

    monkeypatch.setattr(fake, "states", states)
    return asked


def test_evicted_cards_read_their_states_from_the_engine_in_one_ask(fake, monkeypatch):
    asked = _count_state_reads(fake, monkeypatch)
    evicted = [_evicted(None, 501), _evicted(None, 502), _evicted(1, 601)]
    all_titles.evicted_groups(evicted, catalog.download_view())
    assert asked == [3]


def test_a_discover_row_reads_the_states_of_its_titles_from_the_engine_in_one_ask(
    fake, monkeypatch
):
    asked = _count_state_reads(fake, monkeypatch)
    cards = next_api._Cards(
        None,  # type: ignore[arg-type]
        "boss",
        catalog.LibraryIndex(),
        catalog.download_view(),
        lambda _ref: {"library_ref": None, "watched": False},
        PersonMarks(),
        None,
    )
    items = [{"id": i, "media_type": "movie", "title": f"T{i}"} for i in (501, 502, 503)]
    built = [build() for build in cards.lazy_tmdb(items)]
    assert [c["title"] for c in built] == ["T501", "T502", "T503"]
    assert asked == [3]


def test_held_cards_read_their_states_from_the_engine_in_one_ask(fake, conn, monkeypatch):
    asked = _count_state_reads(fake, monkeypatch)
    monkeypatch.setattr(catalog, "hold_posters", lambda *_a: None)
    items = [
        {"id": i, "media_type": "movie", "title": f"T{i}", "library_ref": f"ref{i}"}
        for i in (501, 502, 503)
    ]
    cards = explore_api._held_cards(conn, None, "boss", items)  # type: ignore[arg-type]
    assert len(cards) == 3
    assert asked == [3]


def test_a_failed_read_of_films_leaves_shows_answered(fake, monkeypatch):
    real = fake.states

    def states(keys):
        keys = list(keys)
        if any(k.kind == "movie" for k in keys):
            raise EngineUnavailable("down")
        return real(keys)

    monkeypatch.setattr(fake, "states", states)
    view = catalog.download_view()
    view.prime([("movie", FILM.tmdb_id)])
    view.prime([("tv", SHOW.tmdb_id)])
    assert not view.answers_for("movie")
    assert view.answers_for("tv")


def test_an_engine_that_is_down_answers_for_nothing_before_any_title_was_read(fake, monkeypatch):
    def down():
        raise EngineUnavailable("down")

    monkeypatch.setattr(fake, "queue", down)
    view = catalog.download_view()
    assert not view.answers_for("movie")
    assert not view.answers_for("tv")


def test_a_working_engine_answers_before_any_title_was_read(fake):
    view = catalog.download_view()
    assert view.answers_for("movie") and view.answers_for("tv")


def test_a_title_held_for_room_reads_as_coming_in_only_where_room_is_on_its_way(conn, fake):
    fake.add_title(FILM)
    fake.add_title(SHOW, frozenset({1}))
    for release in (_film(), _season(1, "s1")):
        fake.hold(_grab(fake, release), "no_room: 4000 bytes needed, 0 free")

    def said():
        view = catalog.download_view()
        seasons = view.show_seasons(SHOW.tmdb_id, None, {})
        return view.state("movie", FILM.tmdb_id), seasons.states[1].status

    assert said() == (("needs_attention", None), "needs_attention")
    for key in (FILM, SHOW):
        conn.execute(
            "INSERT INTO eviction_notices (disk_key, kind, for_title, for_key)"
            " VALUES (?, 'limit', 'x', ?)",
            (f"/{key.kind}", f"{key.kind}:{key.tmdb_id}"),
        )
    conn.commit()
    assert said() == (("waiting_for_space", None), "waiting_for_space")


def test_a_card_of_a_file_plex_has_yet_to_list_is_not_left_to_read_ready(fake, conn):
    fake.advance(timedelta(days=-9000))
    fake.add_title(FILM)
    fake.finish(_grab(fake, _film()))

    said = catalog.download_view().says("movie", FILM.tmdb_id)

    assert said == {
        "text": "Plex isn’t set up",
        "icon": "i-circle-exclamation",
        "arriving": True,
    }


def test_no_disk_is_looked_at_for_a_card_plex_can_play(fake, conn, monkeypatch):
    fake.advance(timedelta(days=-9000))
    fake.add_title(FILM)
    fake.finish(_grab(fake, _film()))
    monkeypatch.setattr(fake, "files_of", _Boom())

    assert catalog.download_view().says("movie", FILM.tmdb_id, listed=True) is None


def test_a_card_of_a_film_plex_takes_for_another_says_so(fake, conn):
    stamp = NOW.isoformat()
    root = store.add_root_folder(conn, "movie", "/films", stamp)
    film = store.add_movie(
        conn, tmdb_id=FILM.tmdb_id, title="Paper Lanterns", now=stamp, year=2024,
        root_folder_id=root, path="Paper Lanterns",
    )  # fmt: skip
    store.add_movie_file(conn, film, "one.mkv", stamp)
    path = "/films/Paper Lanterns/one.mkv"
    upsert_media_item(
        conn,
        item={
            "plex_rating_key": "300", "title": "Paper Lanterns", "year": 2024, "tmdb_id": 999,
            "file_path": path, "tracked_files": [{"path": path, "size": 1}],
        },
        library_id="1", media_type="movie", import_date=stamp,
    )  # fmt: skip
    conn.commit()
    fake.add_title(FILM)
    fake.finish(_grab(fake, _film()))

    said = catalog.download_view().says("movie", FILM.tmdb_id)

    assert said is not None
    assert said["text"] == "Filed as another film"


def _held_films(fake, conn, *ids):
    """Films of *ids* that are in place a while and that Plex, set up, has not listed."""
    insert_settings(conn, plex_url="http://plex.example:32400", plex_token="token")
    fake.advance(timedelta(days=-9000))
    for tmdb_id in ids:
        if tmdb_id != FILM.tmdb_id:
            fake.know_movie(tmdb_id, f"Film {tmdb_id}", year=2024)
        key = TitleKey("movie", tmdb_id)
        fake.add_title(key)
        release = _film(f"f{tmdb_id}")
        fake.finish(_grab(fake, replace(release, key=key)))


class _Silent:
    """A disk that gives no answer: each look takes all the time it is given."""

    def __init__(self, monkeypatch) -> None:
        self.looks: list[float] = []
        self.now = 100.0
        monkeypatch.setattr(on_disk, "look_at_all", self.look)
        monkeypatch.setattr(_engine_view.time, "monotonic", lambda: self.now)

    def look(self, paths, read, seconds=None):
        self.looks.append(seconds)
        self.now += seconds
        return {}


def test_a_page_of_cards_waits_one_short_while_for_a_disk_and_calls_no_file_lost(
    fake, conn, monkeypatch
):
    _held_films(fake, conn, 501, 502, 503)
    disk = _Silent(monkeypatch)
    view = catalog.download_view()

    said = [view.says("movie", tmdb_id)["text"] for tmdb_id in (501, 502, 503)]

    assert said == ["Can’t play yet"] * 3
    assert len(disk.looks) == 1 and disk.looks[0] <= 1


def test_no_disk_is_looked_at_for_the_cards_of_titles_the_library_holds(fake, conn, monkeypatch):
    _held_films(fake, conn, 501)
    disk = _Silent(monkeypatch)
    monkeypatch.setattr(catalog, "hold_posters", lambda *_a: None)
    items = [
        {"id": 501, "media_type": "movie", "title": "Paper Lanterns", "library_ref": "movie-9"}
    ]

    [card] = explore_api._held_cards(conn, None, "boss", items)  # type: ignore[arg-type]

    assert ("download_says" in card, disk.looks) == (False, [])


def test_a_file_the_disk_cannot_read_is_not_said_to_be_lost(fake, conn, monkeypatch):
    _held_films(fake, conn, 501)

    def broken(path, *args, **kwargs):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(_engine_view.os, "stat", broken)
    files = [f.path for f in fake.files_of(FILM)]

    assert _engine_view.why_title_unplayed(conn, "movie", FILM.tmdb_id, files) == "unknown"


def test_a_library_folder_that_does_not_answer_takes_no_time_past_the_cards(
    fake, conn, monkeypatch
):
    _held_films(fake, conn, 501)
    root = store.add_root_folder(conn, "movie", "/films", NOW.isoformat())
    store.add_movie(
        conn, tmdb_id=501, title="Paper Lanterns", now=NOW.isoformat(), root_folder_id=root
    )
    awake = threading.Event()
    monkeypatch.setattr(presence, "look", lambda _folder: awake.wait(5))
    files = [f.path for f in fake.files_of(FILM)]
    began = time.monotonic()

    why = _engine_view.why_title_unplayed(conn, "movie", FILM.tmdb_id, files, seconds=0.05)

    awake.set()
    assert why == "unknown" and time.monotonic() - began < 1


@pytest.mark.parametrize(
    ("asked", "told"), [(None, "in_library"), (frozenset({0}), "partial")], ids=["whole", "them"]
)
def test_specials_make_a_complete_show_partly_here_only_where_somebody_asked_for_them(
    conn, fake, asked, told
):
    create_user(conn, "amy", "password1234", enforce_policy=False)
    fake.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={0: [PAST], 1: [PAST]})
    fake.add_title(SHOW, frozenset({0, 1}))
    release = replace(_season(1, "s1"), episodes=(EpisodeRef(1, 1),))
    fake.finish(_grab(fake, release))
    requested.record(conn, "amy", "tv", SHOW.tmdb_id, NOW, asked_for=asked)

    assert catalog.download_view().state("tv", SHOW.tmdb_id) == (told, None)


def test_a_file_of_a_disk_that_is_away_is_told_as_away_whatever_the_titles_own_folder(
    conn, tmp_path
):
    insert_settings(conn, plex_url="http://plex.example:32400", plex_token="token")
    home = tmp_path / "media"
    home.mkdir()
    (home / "something").write_text("x")
    root = store.add_root_folder(conn, "movie", str(home), "2026-03-01")
    store.add_root_folder(conn, "movie", str(tmp_path / "garage"), "2026-03-01")
    film = store.add_movie(conn, tmdb_id=1, title="Glass Harbour", now="2026-03-01")
    store.set_title_path(conn, "movie", film, root, "Glass Harbour")
    path = str(tmp_path / "garage" / "Glass Harbour" / "film.mkv")

    assert _engine_view.why_unplayed(conn, "movie", 1, [path]) == {path: "away"}
