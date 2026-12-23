"""Swapping a title's file for a copy that plays through the download engine: the old file stays
until the engine has put the new one in, and no title is ever left with no file."""

from __future__ import annotations

import itertools
import json
import os
import threading
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from plexapi.exceptions import NotFound

from mediaman.domain.auth.password_hash import create_user, delete_user
from mediaman.domain.downloads.queue import build_downloads_response
from mediaman.domain.engine import config_store, current, news_server
from mediaman.domain.engine import state as engine_state
from mediaman.domain.engine.api import (
    ANOTHER_COPY,
    NO_ROOM_CAME,
    Asks,
    DailyLimitUsed,
    EngineError,
    EngineUnavailable,
    EpisodeRef,
    EventKind,
    GrabRefused,
    PickNotServed,
    Release,
    TitleKey,
)
from mediaman.domain.engine.decide.types import Verdict
from mediaman.domain.engine.failures import NOTHING_TO_IMPORT
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.grab.grabber import LibraryAsks, LibraryAway, LibraryWaking
from mediaman.domain.engine.importing.run import not_placed_reason
from mediaman.domain.engine.importing.select import SHORTER_THAN_LIBRARY
from mediaman.domain.engine.indexers.newznab import NewznabIndexerError
from mediaman.domain.engine.library import plex_folders, plex_paths, store, wanted
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.migrate.rekey import REKEYED_KEY
from mediaman.domain.eviction.removed import removals
from mediaman.domain.media_actions import jobs, swap
from mediaman.shared.audit import log_audit
from mediaman.web.history_text import shown_detail
from mediaman.web.repository.asked import requests_of
from tests.helpers.factories import insert_settings
from tests.unit.domain.engine.grab.test_grabber import World

NOW = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
FILM = TitleKey("movie", 603)
OTHER_FILM = TitleKey("movie", 604)
SHOW = TitleKey("tv", 700)
_HOUR = timedelta(hours=1)


class FakePlex:
    """Plex playing, for each rating key, the file *files* gives for it at that moment."""

    def __init__(self, files: dict | None = None) -> None:
        self.files = files or {}
        self.gone: set[str] = set()
        self.scanned: list[tuple[int, str]] = []
        section = lambda n: SimpleNamespace(  # noqa: E731
            update=lambda path: self.scanned.append((n, path))
        )
        self.server = SimpleNamespace(
            library=SimpleNamespace(sectionByID=section), fetchItem=self._item
        )

    def _item(self, key):
        if str(key) in self.gone:
            raise NotFound(f"no item {key}")
        path = Path(self.files[str(key)]())
        part = SimpleNamespace(file=str(path), size=path.stat().st_size if path.exists() else None)
        return SimpleNamespace(media=[SimpleNamespace(parts=[part])])


class _Boom:
    def __getattr__(self, name: str):
        raise AssertionError(f"the engine was asked for {name}")


def _no_wait(seconds):
    raise AssertionError("the swap waited with nothing to wait for")


def release(key: TitleKey, name: str, *, quality="WEBDL-2160p", dv=False, **more) -> Release:
    return Release(key, name, 1, "Indexer", name, quality, 4_000, 1, dolby_vision=dv, **more)


def film_engine() -> FakeEngine:
    """The engine tracking the film with a Dolby Vision file, and offering other copies."""
    fake = FakeEngine(now=NOW)
    fake.know_movie(603, "Film", year=2020)
    fake.add_title(FILM)
    fake.offer(release(FILM, "Film.2020.2160p.DV", dv=True))
    fake.run_searches()
    fake.finish(fake.queue()[0].ref)
    fake.offer(release(FILM, "Film.2020.2160p.DoVi.REPACK"))
    fake.offer(release(FILM, "Film.2020.2160p.HDR10"))
    return fake


def plain_film_engine() -> FakeEngine:
    """The engine tracking the film with a file from a release that plays everywhere."""
    fake = FakeEngine(now=NOW)
    fake.know_movie(603, "Film", year=2020)
    fake.add_title(FILM)
    fake.offer(release(FILM, "Film.2020.2160p.HDR10-GRP"))
    fake.run_searches()
    fake.finish(fake.queue()[0].ref)
    return fake


def show_engine() -> FakeEngine:
    """The engine tracking the show, with episodes 7 and 8 of season 1 each in a file of its
    own, from one release; and offering copies of one, both or the whole season."""
    fake = FakeEngine(now=NOW)
    fake.know_show(700, "Show", tvdb_id=81, seasons={1: [date(2025, 1, d) for d in range(1, 9)]})
    fake.add_title(SHOW, frozenset({1}))
    both = (EpisodeRef(1, 7), EpisodeRef(1, 8))
    fake.offer(release(SHOW, "Show.S01E07E08.2160p.DV", dv=True, episodes=both))
    fake.run_searches()
    fake.finish(next(q.ref for q in fake.queue() if q.release_name))
    every = tuple(EpisodeRef(1, n) for n in range(1, 9))
    fake.offer(release(SHOW, "Show.S01.2160p.HDR10", episodes=every, season_pack=True))
    fake.offer(release(SHOW, "Show.S01E07E08.2160p.HDR10", episodes=both))
    fake.offer(release(SHOW, "Show.S01E07.2160p.HDR10", episodes=both[:1]))
    return fake


def file_of(engine, key: TitleKey, episode: EpisodeRef | None = None) -> str:
    return next(f.path for f in engine.files_of(key) if episode is None or episode in f.episodes)


def coming(fake: FakeEngine) -> list[str]:
    """The releases the engine is downloading."""
    return [q.release_name for q in fake.queue() if q.release_name]


def finish(fake: FakeEngine):
    """A wait of the swap's in which the engine puts its download in."""
    return lambda seconds: fake.finish(next(q.ref for q in fake.queue() if q.release_name))


@pytest.fixture
def plex(monkeypatch):
    found = FakePlex()
    monkeypatch.setattr(swap, "build_plex_from_db", lambda conn, secret: found)
    return found


@pytest.fixture(autouse=True)
def _world(monkeypatch, conn, tmp_path):
    ticks = itertools.count()
    monkeypatch.setattr(swap, "now_utc", lambda: NOW + timedelta(microseconds=next(ticks)))
    monkeypatch.setattr(swap, "_sleep", _no_wait)
    # A title another test left claimed would not be looked at.
    monkeypatch.setattr(swap, "_running", set())
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path / "library"))
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, season_number, plex_library_id,"
        " plex_rating_key, tmdb_id, added_at, file_path, file_size_bytes) VALUES"
        " ('401', 'Film', 'movie', NULL, 1, '401', 603, datetime('now'), '/m', 1),"
        " ('210', 'Show', 'tv_season', 1, 1, '210', 700, datetime('now'), '/m', 1)"
    )
    conn.commit()


def switch_on(monkeypatch, conn, engine, *, ready: bool = True) -> None:
    """The engine on and published; *ready* once the rows kept from before it are moved over."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [engine])
    if ready:
        conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, ?)", (REKEYED_KEY, "x"))
        conn.commit()


def press(
    conn, key="401", *, arr_id=55, episode_id=None, media_id=None, service="radarr",
    dolby_vision=True,
):  # fmt: skip
    return swap.press(
        conn,
        swap.Pressed(
            rating_key=key,
            username="alice",
            name="Film",
            media_id=media_id or key,
            section_id="1",
            service=service,
            arr_id=arr_id,
            episode_id=episode_id,
            height=2160,
            dolby_vision=dolby_vision,
        ),
    )


def pressed_film(monkeypatch, conn, plex, fake, engine=None, *, dolby_vision=True) -> None:
    """The engine on, and a swap of the film pressed; Plex playing its file."""
    switch_on(monkeypatch, conn, engine or fake)
    plex.files["401"] = lambda: file_of(fake, FILM)
    press(conn, arr_id=fake.ids_of(FILM).title, dolby_vision=dolby_vision)


def run(conn, key="401", **more):
    swap.run(conn, "secret", key, **more)
    return swap.load(conn, key)


def test_the_copy_replaces_the_file_through_the_engine_and_the_title_then_refuses_dolby_vision(
    monkeypatch, conn, plex
):
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    monkeypatch.setattr(swap, "_sleep", finish(fake))

    done = run(conn)

    new = file_of(fake, FILM)
    assert (done.step, done.done_count) == ("done", 1)
    # Neither Dolby Vision copy was taken; the grab took the file's place, as only a
    # replacement may when the film has its file.
    assert "HDR10" in new
    assert done.old_file_id == fake.ids_of(FILM).files[new]
    assert fake.title_for("movie", tmdb_id=603).overrides.dolby_vision_allowed is False
    assert plex.scanned


def test_where_plex_names_the_folder_its_own_way_the_old_file_is_known_by_mediamans_path(
    monkeypatch, conn, plex
):
    """The old file is put back from its link by that path; Plex is asked to scan by its own."""
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    old = file_of(fake, FILM)
    folder = str(Path(old).parent.parent)
    root = store.add_root_folder(conn, "movie", folder, NOW.isoformat())
    config_store.set_library_settings(conn, "1", kind="movie", root_folder_id=root)
    conn.commit()
    insert_settings(conn, setup_plex_locations='{"1": ["/plexside/films"]}')
    [library] = plex_paths.libraries(conn).values()
    found = plex_folders.Decision(library, (("/plexside/films", folder),))
    written = plex_folders.written({"1": found})
    insert_settings(conn, plex_folders_decided=json.dumps(written))
    plex.files["401"] = lambda: file_of(fake, FILM).replace(folder, "/plexside/films")

    assert run(conn, follow=False).old_path == old
    monkeypatch.setattr(swap, "_sleep", finish(fake))
    assert run(conn).step == "done"

    [(_, scanned)] = plex.scanned
    assert scanned == str(Path(file_of(fake, FILM)).parent).replace(folder, "/plexside/films")


def test_a_copy_of_an_episode_takes_only_a_release_of_just_the_episodes_its_file_holds(
    monkeypatch, conn, plex
):
    fake = show_engine()
    switch_on(monkeypatch, conn, fake)
    plex.files["201"] = lambda: file_of(fake, SHOW, EpisodeRef(1, 7))
    ids = fake.ids_of(SHOW)
    press(
        conn, "201", arr_id=ids.title, episode_id=ids.episodes[EpisodeRef(1, 7)],
        media_id="210", service="sonarr",
    )  # fmt: skip

    after = run(conn, "201", follow=False)

    assert after.step == "downloading"
    # The season and the two-episode copies, ranked first, would replace other files too.
    assert after.release == "Show.S01E07.2160p.HDR10"
    assert after.episode_ids == (ids.episodes[EpisodeRef(1, 7)],)
    assert [q.release_name for q in fake.queue() if q.ref == after.download_id] == [after.release]
    # Refused before the copy lands, so that no pick of the engine's own takes it meanwhile.
    assert fake.title_for("tv", tmdb_id=700).overrides.dolby_vision_allowed is False


def test_a_failed_download_is_tried_again_with_the_old_file_left_alone(monkeypatch, conn, plex):
    fake = film_engine()
    old = file_of(fake, FILM)
    pressed_film(monkeypatch, conn, plex, fake)
    monkeypatch.setattr(swap, "_sleep", lambda s: fake.fail(fake.queue()[0].ref, "broken"))

    after = run(conn)

    assert (after.step, after.download_id) == ("retry", None)
    assert "failed" in after.reason
    assert file_of(fake, FILM) == old


def test_a_search_the_daily_limits_stopped_says_so_and_is_tried_again(monkeypatch, conn, plex):
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)

    def used_up(*_a, **_k):
        raise DailyLimitUsed

    monkeypatch.setattr(fake, "search_releases", used_up)
    after = run(conn)

    assert after.step == "retry" and "daily limit" in after.reason
    assert "mediaman tries again every day" in after.reason


def test_a_copy_whose_download_was_stopped_is_not_grabbed_again(monkeypatch, conn, plex):
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    monkeypatch.setattr(swap, "_sleep", lambda s: fake.cancel(fake.queue()[0].ref))
    assert "stopped" in run(conn).reason

    after = run(conn)

    assert after.step == "waiting" and coming(fake) == []


@pytest.mark.parametrize("stopped", ["while it is followed", "dropped", "from Downloads"])
def test_a_copy_a_person_stopped_is_closed_and_no_other_is_looked_for(
    monkeypatch, conn, plex, stopped
):
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    if stopped == "while it is followed":
        monkeypatch.setattr(swap, "_sleep", lambda s: fake.set_wanted(FILM, False))
        run(conn)
    elif stopped == "dropped":
        monkeypatch.setattr(
            swap, "_sleep", lambda s: fake.retry(fake.queue()[0].ref, fetch_next=False)
        )
        run(conn)
    else:
        ref = run(conn, follow=False).download_id
        fake.hold(ref, "no_room: 4000 bytes needed, 0 free")
        card = jobs.find_item(build_downloads_response(conn), f"engine:{ref}")
        jobs.cancel_item(conn, card, user="admin", via="web")

    after = run(conn)

    # Told as with no swap under way, so that the pages offer one again.
    assert swap.state(after) == {
        "step": None,
        "reason": "The download was stopped.",
        "tried": True,
    }
    assert after.step == "not_in_arr" and coming(fake) == []


def test_a_copy_there_is_no_room_for_waits_and_is_put_in_once_there_is(monkeypatch, conn, plex):
    fake = film_engine()
    old = file_of(fake, FILM)
    fake.make_room(3_999)
    pressed_film(monkeypatch, conn, plex, fake)
    said = []

    def sleep(seconds):
        said.append(swap.state(swap.load(conn, "401")))
        assert len(coming(fake)) == 1 and len(said) < 4
        if len(said) == 1:
            assert file_of(fake, FILM) == old
            fake.make_room(None)
        elif len(said) == 2:
            fake.finish(next(q.ref for q in fake.queue() if q.release_name))

    monkeypatch.setattr(swap, "_sleep", sleep)
    done = run(conn)

    assert [(one["step"], "waits" in one) for one in said] == [
        ("downloading", True),
        ("downloading", False),
    ]
    assert "room" in said[0]["reason"] and "old copy stays" in said[0]["reason"]
    assert done.step == "done" and file_of(fake, FILM) != old


def test_a_copy_with_no_room_in_a_day_is_said_to_wait_for_that(monkeypatch, conn, plex):
    fake = film_engine()
    fake.make_room(3_999)
    pressed_film(monkeypatch, conn, plex, fake)
    monkeypatch.setattr(swap, "_DOWNLOAD_FOR", timedelta(0))

    after = run(conn)

    assert after.step == "retry" and "no room yet" in after.reason
    assert after.download_id and len(coming(fake)) == 1


def _waiting_for_room(monkeypatch, conn, plex) -> FakeEngine:
    """The swap found a copy there is no room for, and is left to the daily look."""
    fake = film_engine()
    fake.make_room(3_999)
    pressed_film(monkeypatch, conn, plex, fake)
    monkeypatch.setattr(swap, "_DOWNLOAD_FOR", timedelta(0))
    assert run(conn).step == "retry"
    return fake


def test_the_daily_look_takes_no_copy_for_a_file_another_has_replaced_since(
    monkeypatch, conn, plex
):
    fake = _waiting_for_room(monkeypatch, conn, plex)
    small = replace(release(FILM, "Film.2020.GERMAN", quality="WEBDL-1080p"), size_bytes=1_000)
    fake.offer(small)
    fake.drop_unfetched(ANOTHER_COPY)
    fake.finish(fake.grab(small, replace_existing=True, picked=True))
    now = file_of(fake, FILM)

    after = run(conn)

    assert (after.step, after.reason) == ("done", swap._CHANGED)
    assert coming(fake) == [] and file_of(fake, FILM) == now


def test_a_swap_no_room_came_for_ends_and_can_be_pressed_again(monkeypatch, conn, plex):
    fake = _waiting_for_room(monkeypatch, conn, plex)
    fake.drop_unfetched(NO_ROOM_CAME)

    for _ in range(2):
        after = run(conn)
    told = swap.state(after)

    assert told["step"] is None and told["gave_up"] is True and "no room" in told["reason"]
    assert coming(fake) == []


def test_a_copy_there_is_room_for_goes_before_a_better_one_there_is_none_for(
    monkeypatch, conn, plex
):
    fake = film_engine()
    fake.make_room(3_999)
    fake.offer(replace(release(FILM, "Film.2020.1080p", quality="WEBDL-1080p"), size_bytes=2_000))
    pressed_film(monkeypatch, conn, plex, fake)

    assert run(conn, follow=False).release == "Film.2020.1080p"


def test_a_download_not_in_within_a_day_is_looked_at_again_daily(monkeypatch, conn, plex):
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    monkeypatch.setattr(swap, "_DOWNLOAD_FOR", timedelta(0))

    after = run(conn)

    assert after.step == "retry" and "didn’t finish" in after.reason
    # The download is kept and followed again, not asked for twice.
    assert after.download_id and len(coming(fake)) == 1


def test_a_release_the_engine_refuses_is_passed_over_for_the_next(monkeypatch, conn, plex):
    fake = plain_film_engine()
    fake.offer(release(FILM, "Film.2020.2160p.WEB-A"))
    fake.offer(release(FILM, "Film.2020.2160p.WEB-B"))
    grab = fake.grab

    def refuse_a(found, **more):
        if found.name.endswith("WEB-A"):
            raise GrabRefused("no")
        return grab(found, **more)

    monkeypatch.setattr(fake, "grab", refuse_a)
    pressed_film(monkeypatch, conn, plex, fake, dolby_vision=False)

    assert run(conn, follow=False).release == "Film.2020.2160p.WEB-B"


def test_the_walk_asks_an_indexer_for_a_few_gone_copies_and_is_taken_up_again(
    monkeypatch, conn, plex
):
    fake = plain_film_engine()
    for letter in "ABCDEFG":
        fake.offer(release(FILM, f"Film.2020.2160p.WEB-{letter}"))
    # The engine's own way of taking a release, against an indexer whose links are all gone.
    world = World(conn)
    source = world.sources[world.indexer_ids[0]]
    source.answers = [NewznabIndexerError("gone", 404)] * 7
    ctx = world.movie_ctx()
    runner = SimpleNamespace(
        verdict_for=lambda found, **_: (Verdict(world.release(ctx, name=found.name)), ctx)
    )
    live = LiveEngine(
        SimpleNamespace(mode="on", connect=lambda: conn, grabber=world.grabber(), runner=runner)
    )
    monkeypatch.setattr(fake, "grab", live.grab)
    pressed_film(monkeypatch, conn, plex, fake, dolby_vision=False)

    stopped = run(conn, follow=False)

    assert len(source.links) == 5
    assert stopped.step == "retry" and "tries again" in stopped.reason
    assert "couldn’t be fetched" in stopped.reason


def test_a_row_that_names_another_engine_title_is_closed_and_nothing_is_grabbed(
    monkeypatch, conn, plex
):
    fake = film_engine()
    switch_on(monkeypatch, conn, fake)
    plex.files["401"] = lambda: file_of(fake, FILM)
    press(conn, arr_id=fake.ids_of(FILM).title + 100)

    after = run(conn)

    assert after.step == "not_in_arr" and "Radarr" not in after.reason
    assert coming(fake) == []


@pytest.mark.parametrize("mode", ["on", "off"], ids=["starting", "downloads off"])
def test_while_the_engine_starts_or_downloads_are_off_no_swap_moves(monkeypatch, conn, mode):
    switch_on(monkeypatch, conn, None)
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    press(conn)

    swap.run(conn, "secret", "401")
    swap.look_again(conn, "secret")

    assert swap.load(conn, "401").step == "looking"


def test_until_the_rows_are_moved_to_the_engines_ids_no_swap_moves(monkeypatch, conn):
    # Before the move the row's 55 is Radarr's id, which names another title to the engine.
    switch_on(monkeypatch, conn, _Boom(), ready=False)
    press(conn)

    swap.run(conn, "secret", "401")
    swap.look_again(conn, "secret")

    assert swap.load(conn, "401").step == "looking"


class _Seen:
    """The fake engine as the swap sees it, with what the test changes of its answers: its
    failures said to be retried (the fake fetches nothing in a replacement's place), its files
    without the release they came from, and the cursors the swap read events from."""

    def __init__(self, fake: FakeEngine, *, retrying=False, release_names=True) -> None:
        self._fake = fake
        self._retrying = retrying
        self._release_names = release_names
        self.afters: list[int] = []

    def __getattr__(self, name):
        return getattr(self._fake, name)

    def events(self, after=0, **kwargs):
        self.afters.append(after)
        found = self._fake.events(after, **kwargs)
        if not self._retrying:
            return found
        return tuple(replace(e, retrying=e.kind is EventKind.FAILED) for e in found)

    def files_of(self, key, season=None):
        found = self._fake.files_of(key, season)
        return found if self._release_names else tuple(replace(f, release_name="") for f in found)


@pytest.mark.parametrize("release_names", [True, False], ids=["release kept", "file name only"])
def test_the_release_the_file_came_from_is_not_grabbed_again_under_another_spelling(
    monkeypatch, conn, plex, release_names
):
    fake = plain_film_engine()
    twin = replace(release(FILM, "film 2020 2160p hdr10 grp"), guid="elsewhere")
    fake.offer(twin)
    fake.offer(release(FILM, "Film.2020.2160p.WEB-OTHER"))
    engine = _Seen(fake, release_names=release_names)
    pressed_film(monkeypatch, conn, plex, fake, engine, dolby_vision=False)

    assert run(conn, follow=False).release == "Film.2020.2160p.WEB-OTHER"
    # A file that did not fail for its Dolby Vision leaves the title as it was.
    assert fake.title_for("movie", tmdb_id=603).overrides.dolby_vision_allowed is not False


def _failed_then(fake: FakeEngine, then: Release):
    """Fail the swap's download, the engine fetching *then* in its place as a replacement."""

    def sleep(seconds):
        going = next(q for q in fake.queue() if q.release_name)
        fake.fail(going.ref, "broken")
        fake.grab(then, replace_existing=True)

    return sleep


def test_a_failed_download_the_engine_retries_is_followed_to_the_engines_replacement(
    monkeypatch, conn, plex
):
    fake = film_engine()
    seen = _Seen(fake, retrying=True)
    pressed_film(monkeypatch, conn, plex, fake, seen)
    then = release(FILM, "Film.2020.2160p.WEB-NEXT")
    fake.offer(then)
    sleeps = iter([_failed_then(fake, then), finish(fake)])
    monkeypatch.setattr(swap, "_sleep", lambda s: next(sleeps)(s))

    done = run(conn)

    assert (done.step, done.done_count) == ("done", 1)
    assert file_of(fake, FILM).endswith("Film.2020.2160p.WEB-NEXT.mkv")
    # Read on from the last event seen, never everything since the grab again.
    assert seen.afters[0] == 0 and seen.afters[-1] > 0


@pytest.mark.parametrize(
    "then",
    [
        # Named so, though the engine did not judge it Dolby Vision.
        release(FILM, "Film.2020.2160p.DV.WEB"),
        release(FILM, "Film.2020.720p.WEB", quality="WEBDL-720p"),
    ],
    ids=["dolby vision", "too low"],
)
def test_an_engine_retry_the_swap_would_not_take_is_stopped_and_the_swap_picks_its_own(
    monkeypatch, conn, plex, then
):
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake, _Seen(fake, retrying=True))
    fake.offer(then)
    fake.offer(release(FILM, "Film.2020.2160p.WEB-LAST"))
    sleeps = iter([_failed_then(fake, then), finish(fake)])
    monkeypatch.setattr(swap, "_sleep", lambda s: next(sleeps)(s))

    done = run(conn)

    assert (done.step, done.done_count) == ("done", 1)
    assert file_of(fake, FILM).endswith("Film.2020.2160p.WEB-LAST.mkv")
    assert [e.release_name for e in fake.events(kinds=(EventKind.CANCELLED,))] == [then.name]


# ── Copies that could not be used ──


def _unused_copies(conn, fake, count, **last) -> None:
    """*count* copies of the film asked for after the press that were only parts of it."""
    film = fake.ids_of(FILM).title
    later = (NOW + timedelta(hours=1)).isoformat()
    movie = store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="Film", now=later)
    conn.execute("UPDATE engine_movies SET id = ? WHERE id = ?", (film, movie))
    conn.commit()
    for n in range(count):
        grab = engine_state.begin_grab(
            conn, tracking_id=f"part-{n}", kind="movie", title_id=film, release_title=f"Film.{n}",
            origin="upgrade", now=later, movie_id=film, asked=1,
        )  # fmt: skip
        engine_state.set_grab_state(conn, grab, "failed", later, error=NOTHING_TO_IMPORT)


@pytest.mark.parametrize(("unused", "fetched"), [(2, 1), (3, 0)])
def test_the_daily_look_fetches_no_more_once_three_copies_since_the_press_could_not_be_used(
    monkeypatch, conn, plex, unused, fetched
):
    fake = _waiting(monkeypatch, conn, plex)
    _unused_copies(conn, fake, unused)

    after = run(conn, follow=False)

    assert len(coming(fake)) == fetched
    told = swap.state(after)
    if fetched:
        assert told["step"] == "downloading"
        return
    assert told["step"] is None and told["gave_up"] and "every day" not in told["reason"]
    # A press starts the count afresh.
    monkeypatch.setattr(swap, "now_utc", lambda: NOW + timedelta(days=1))
    press(conn, arr_id=fake.ids_of(FILM).title, dolby_vision=True)
    assert run(conn, follow=False).step == "downloading"


def test_the_copy_the_engine_fetches_after_the_third_unusable_one_is_stopped(
    monkeypatch, conn, plex
):
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake, _Seen(fake, retrying=True))
    then = release(FILM, "Film.2020.2160p.WEB-NEXT")
    fake.offer(then)

    def third_fails(seconds):
        _unused_copies(conn, fake, 3)
        _failed_then(fake, then)(seconds)

    sleeps = iter([third_fails, finish(fake)])
    monkeypatch.setattr(swap, "_sleep", lambda s: next(sleeps)(s))

    after = run(conn)

    assert coming(fake) == []
    assert swap.state(after)["gave_up"]


def test_a_copy_refused_for_being_shorter_than_the_library_file_is_said_to_be(
    monkeypatch, conn, plex
):
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    why = f"it runs 22 minutes, {SHORTER_THAN_LIBRARY} (40 minutes)"

    def refused(seconds):
        ref = fake.queue()[0].ref
        _unused_copies(conn, fake, 1)
        conn.execute(
            "UPDATE engine_grabs SET tracking_id = ?, state = 'held', last_error = ?",
            (ref, not_placed_reason(1024, why)),
        )
        conn.commit()
        fake.fail(ref, "broken")

    monkeypatch.setattr(swap, "_sleep", refused)

    after = run(conn)

    assert after.step == "retry" and why in after.reason


# ── What the engine does not keep is left alone ──


def test_a_press_on_a_copy_the_engine_does_not_keep_replaces_nothing(
    monkeypatch, conn, plex, tmp_path
):
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    plex.files["401"] = lambda: tmp_path / "Film.another.copy.mkv"

    after = run(conn)

    assert after.step == "not_in_arr" and "isn’t the download engine’s file" in after.reason
    assert coming(fake) == []


def _waiting(monkeypatch, conn, plex) -> FakeEngine:
    """A swap of the film that found no copy, and one offered since."""
    fake = plain_film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    assert run(conn).step == "waiting"
    fake.offer(release(FILM, "Film.2020.2160p.WEB-LATE"))
    return fake


@pytest.mark.parametrize("gone", ["from the engine", "from Plex"])
def test_the_daily_look_does_not_fetch_again_a_film_that_was_removed(monkeypatch, conn, plex, gone):
    fake = _waiting(monkeypatch, conn, plex)
    if gone == "from Plex":
        plex.gone.add("401")
    else:
        fake.forget_files(FILM)

    after = run(conn)

    assert after.step == "not_in_arr" and "removed" in after.reason
    assert coming(fake) == []


def test_the_daily_look_ends_a_swap_whose_film_a_person_stopped_since(monkeypatch, conn, plex):
    fake = _waiting(monkeypatch, conn, plex)
    film = store.add_movie(conn, tmdb_id=FILM.tmdb_id, title="Film", now=NOW.isoformat())
    conn.execute("UPDATE engine_movies SET id = ?", (fake.ids_of(FILM).title,))
    conn.commit()
    film = fake.ids_of(FILM).title
    store.add_movie_file(conn, film, "Film.mkv", NOW.isoformat())
    wanted.unmonitor(conn, "movie", film, None, NOW.isoformat())

    after = run(conn)

    assert swap.state(after)["reason"] == "The download was stopped."
    assert after.step == "not_in_arr" and coming(fake) == []


def test_a_film_whose_file_changed_since_the_press_is_left_with_it_and_not_counted(
    monkeypatch, conn, plex
):
    fake = _waiting(monkeypatch, conn, plex)
    other = release(FILM, "Film.2020.2160p.Remux")
    fake.offer(other)
    fake.grab(other, replace_existing=True)
    fake.finish(fake.queue()[0].ref)

    after = run(conn)

    assert (after.step, after.done_count) == ("done", 0)
    assert "different copy" in after.reason
    assert coming(fake) == []


def test_no_look_of_a_swap_says_a_person_picked_the_copy(monkeypatch, conn, plex):
    """They pressed for another copy, and never saw which: the engine refuses one in doubt."""
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)

    def in_doubt(_found, *, picked=False, pressed=False, **_how):
        assert pressed and not picked
        raise GrabRefused("it may be another title's")

    monkeypatch.setattr(fake, "grab", in_doubt)
    old = file_of(fake, FILM)
    run(conn)
    swap.look_again(conn, "secret")

    assert file_of(fake, FILM) == old
    assert swap.load(conn, "401").step in swap.AGAIN


def test_a_mark_the_engine_did_not_take_is_tried_again_on_the_daily_look(monkeypatch, conn, plex):
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    mark = fake.set_overrides

    def down(key, overrides):
        raise EngineError("down")

    monkeypatch.setattr(fake, "set_overrides", down)
    monkeypatch.setattr(swap, "_sleep", finish(fake))
    done = run(conn)
    assert (done.step, done.mark_pending) == ("done", True)
    monkeypatch.setattr(fake, "set_overrides", mark)

    swap.look_again(conn, "secret")

    assert fake.title_for("movie", tmdb_id=603).overrides.dolby_vision_allowed is False
    assert not swap.load(conn, "401").mark_pending


def _deleted_while_downloading(monkeypatch, conn, plex) -> FakeEngine:
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)

    def sleep(seconds):
        with conn:
            log_audit(conn, "401", "deleted", "Deleted: Film [rk:401]")

    monkeypatch.setattr(swap, "_sleep", sleep)
    return fake


def test_a_film_mediaman_deletes_while_its_copy_downloads_has_the_download_stopped(
    monkeypatch, conn, plex
):
    fake = _deleted_while_downloading(monkeypatch, conn, plex)

    after = run(conn)

    assert after.step == "not_in_arr" and "removed" in after.reason
    assert coming(fake) == []


def test_a_download_that_cannot_be_stopped_still_ends_the_swap(monkeypatch, conn, plex, caplog):
    fake = _deleted_while_downloading(monkeypatch, conn, plex)

    def down(ref):
        raise EngineError("down")

    monkeypatch.setattr(fake, "cancel", down)

    assert run(conn).step == "not_in_arr"
    assert "could not be stopped" in caplog.text


# ── Done once Plex has it ──


def test_the_swap_is_done_only_once_plex_has_the_new_file(monkeypatch, conn, plex):
    fake = film_engine()
    old = file_of(fake, FILM)
    pressed_film(monkeypatch, conn, plex, fake)
    behind: list[str] = []

    def playing():
        # Plex still has the old file at its first two looks after the import.
        if file_of(fake, FILM) != old and len(behind) < 2:
            behind.append(swap.load(conn, "401").step)
            return old
        return file_of(fake, FILM)

    plex.files["401"] = playing
    sleeps = iter([finish(fake), lambda s: None, lambda s: None])
    monkeypatch.setattr(swap, "_sleep", lambda s: next(sleeps)(s))

    assert run(conn).step == "done"
    assert len(behind) == 2 and "done" not in behind


def test_a_swap_whose_new_file_plex_never_shows_is_done_after_ten_minutes(
    monkeypatch, conn, plex, caplog
):
    fake = film_engine()
    old = file_of(fake, FILM)
    pressed_film(monkeypatch, conn, plex, fake)
    plex.files["401"] = lambda: old
    waits: list[float] = []

    def sleep(seconds):
        waits.append(seconds)
        assert len(waits) < 50, "the swap waited on with nothing changing"
        if len(waits) == 1:
            finish(fake)(seconds)

    monkeypatch.setattr(swap, "_sleep", sleep)

    assert run(conn).step == "done"
    assert waits.count(swap._PLEX_EVERY_S) * swap._PLEX_EVERY_S == 600
    assert "after ten minutes" in caplog.text


# ── Presses on one file, and how often it is replaced ──


def test_a_press_while_the_swap_is_under_way_starts_nothing(conn):
    press(conn)

    again, started = press(conn, "402")

    assert (again.rating_key, again.step, started) == ("401", "looking", False)


def test_a_press_keeps_the_safety_link_a_swap_holds(conn):
    press(conn)
    conn.execute("UPDATE title_swaps SET step = 'retry', safety_link = '/m/.mediaman-swap/x'")

    pressed, _ = press(conn)

    assert pressed.safety_link == "/m/.mediaman-swap/x"


def test_a_press_waits_behind_a_swap_of_the_same_film_that_is_tried_again_daily(
    monkeypatch, conn, plex
):
    fake = plain_film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    assert run(conn).step == "waiting"

    shown, started = press(conn, "402", arr_id=fake.ids_of(FILM).title)

    assert (shown.rating_key, shown.step, started) == ("401", "waiting", False)
    assert swap.shown(conn, swap.load(conn, "402")).rating_key == "401"


def test_a_film_is_replaced_twice_and_no_more_and_looks_that_find_nothing_do_not_count(
    monkeypatch, conn, plex
):
    fake = plain_film_engine()
    pressed_film(monkeypatch, conn, plex, fake, dolby_vision=False)
    assert run(conn).step == "waiting"
    monkeypatch.setattr(swap, "_sleep", finish(fake))
    for name in ("Film.2020.2160p.WEB-A", "Film.2020.2160p.WEB-B"):
        fake.offer(release(FILM, name))
        press(conn, arr_id=fake.ids_of(FILM).title, dolby_vision=False)
        assert run(conn).step == "done"

    pressed, started = press(conn, arr_id=fake.ids_of(FILM).title)

    assert pressed.step == "limit" and not started
    assert pressed.reason and "twice" in pressed.reason


def _replaced_twice_long_ago(conn):
    conn.execute(
        "UPDATE title_swaps SET step = 'done', done_count = 2, updated_at = '2000-01-01'"
        " WHERE rating_key = '402'"
    )


def _replaced_since_the_press(conn):
    conn.execute(
        "UPDATE title_swaps SET step = 'done', done_count = 1, updated_at = '2999-01-01'"
        " WHERE rating_key = '402'"
    )


def test_a_swap_whose_film_reached_the_limit_since_its_press_looks_for_nothing(
    monkeypatch, conn, plex
):
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    press(conn, "402", arr_id=fake.ids_of(FILM).title)
    _replaced_twice_long_ago(conn)

    assert run(conn).step == "limit"
    assert coming(fake) == []


@pytest.mark.parametrize(
    ("stopped", "step"),
    [(_replaced_twice_long_ago, "limit"), (_replaced_since_the_press, "done")],
    ids=["limit", "replaced"],
)
def test_a_swap_stopped_by_another_of_its_film_takes_its_copy_off_the_queue(
    monkeypatch, conn, plex, stopped, step
):
    fake = film_engine()
    old = file_of(fake, FILM)
    pressed_film(monkeypatch, conn, plex, fake)
    press(conn, "402", arr_id=fake.ids_of(FILM).title)
    assert run(conn, follow=False).step == "downloading"
    stopped(conn)

    assert run(conn).step == step
    assert coming(fake) == [] and file_of(fake, FILM) == old


class _OneFile(_Seen):
    """The fake engine keeping the episodes of one release in one file, as of a double
    episode."""

    def files_of(self, key, season=None):
        joined: dict = {}
        for f in self._fake.files_of(key, season):
            first = joined.setdefault(f.release_name, f)
            if first is not f:
                joined[f.release_name] = replace(first, episodes=(*first.episodes, *f.episodes))
        return tuple(joined.values())

    def ids_of(self, key):
        ids = self._fake.ids_of(key)
        kept = {f.path for f in self.files_of(key)}
        return replace(ids, files={p: i for p, i in ids.files.items() if p in kept})


def test_two_episodes_of_one_file_pressed_apart_have_it_grabbed_and_replaced_once(
    monkeypatch, conn, plex
):
    fake = show_engine()
    one = _OneFile(fake)
    switch_on(monkeypatch, conn, one)
    ids = fake.ids_of(SHOW)
    for key, number in (("201", 7), ("202", 8)):
        plex.files[key] = lambda: file_of(one, SHOW, EpisodeRef(1, 7))
        # Pressed before either is looked at, so neither knows yet that one file holds both.
        press(
            conn, key, arr_id=ids.title, episode_id=ids.episodes[EpisodeRef(1, number)],
            media_id="210", service="sonarr",
        )  # fmt: skip
    monkeypatch.setattr(swap, "_sleep", finish(fake))

    for key in ("202", "201", "202"):
        swap.run(conn, "secret", key)

    first, second = swap.load(conn, "201"), swap.load(conn, "202")
    assert (first.step, second.step) == ("done", "done")
    assert first.done_count + second.done_count == 1
    # The file is replaced as a whole: by the copy of both its episodes, and no other.
    new = {f.release_name for f in one.files_of(SHOW)}
    assert new == {"Show.S01E07E08.2160p.HDR10"}


# ── The daily look ──


def test_no_copy_found_waits_and_the_daily_look_swaps_one_in_without_a_new_press(
    monkeypatch, conn, plex
):
    fake = _waiting(monkeypatch, conn, plex)
    monkeypatch.setattr(swap, "_follow", lambda secret, key: swap._carry_on(conn, secret, key))
    monkeypatch.setattr(swap, "_sleep", finish(fake))

    swap.look_again(conn, "secret")

    assert swap.load(conn, "401").step == "done"
    assert file_of(fake, FILM).endswith("WEB-LATE.mkv")


def test_the_daily_look_carries_swaps_on_one_at_a_time_in_its_own_thread(monkeypatch, conn):
    switch_on(monkeypatch, conn, _Boom())
    press(conn, "401")
    press(conn, "402", arr_id=56)
    ran = []
    monkeypatch.setattr(
        swap,
        "run",
        lambda conn, secret, key, **_: ran.append(
            (key, threading.current_thread(), set(swap._running))
        ),
    )

    swap.look_again(conn, "secret")

    here = threading.current_thread()
    assert sorted(ran, key=lambda r: r[0]) == [("401", here, {"401"}), ("402", here, {"402"})]


def test_the_daily_look_hands_a_grabbed_copy_to_its_follower_and_searches_the_next_title(
    monkeypatch, conn, plex
):
    fake = plain_film_engine()
    fake.know_movie(604, "Other", year=2021)
    fake.add_title(OTHER_FILM)
    fake.offer(release(OTHER_FILM, "Other.2021.2160p.HDR10-GRP"))
    fake.run_searches()
    fake.finish(fake.queue()[0].ref)
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " tmdb_id, added_at, file_path, file_size_bytes) VALUES ('402', 'Other', 'movie', 1,"
        " '402', 604, datetime('now'), '/o', 1)"
    )
    switch_on(monkeypatch, conn, fake)
    films = (("401", FILM, "Film.2020"), ("402", OTHER_FILM, "Other.2021"))
    for key, film, _ in films:
        plex.files[key] = lambda film=film: file_of(fake, film)
        press(conn, key, arr_id=fake.ids_of(film).title)
        assert run(conn, key).step == "waiting"
    for _, film, name in films:
        fake.offer(release(film, f"{name}.2160p.WEB"))
    followed: list[str] = []
    monkeypatch.setattr(swap, "_follow", lambda secret, key: followed.append(key))

    # No wait: the first copy, which has not come down, holds nothing up.
    swap.look_again(conn, "secret")

    assert sorted(coming(fake)) == ["Film.2020.2160p.WEB", "Other.2021.2160p.WEB"]
    assert sorted(followed) == ["401", "402"]


def test_a_copy_the_daily_look_grabs_for_someone_idle_leaves_them_idle(monkeypatch, conn, plex):
    from mediaman.domain.library.activity.last_active import last_active, mark_active
    from mediaman.shared.time import now_utc

    conn.execute(
        "INSERT INTO admin_users (username, password_hash, created_at)"
        " VALUES ('alice', 'x', '2026-01-01')"
    )
    conn.commit()
    away = now_utc() - timedelta(days=20)
    mark_active(conn, "alice", away)
    fake = _waiting(monkeypatch, conn, plex)
    monkeypatch.setattr(swap, "_follow", lambda secret, key: swap._carry_on(conn, secret, key))
    monkeypatch.setattr(swap, "_sleep", finish(fake))

    swap.look_again(conn, "secret")

    asked = conn.execute("SELECT tmdb_id FROM user_download_requests").fetchall()
    assert [r[0] for r in asked] == [603]
    assert last_active(conn, "alice") == away.isoformat()


# ── The spare links earlier swaps left ──


@pytest.fixture
def old(monkeypatch, conn, tmp_path) -> Path:
    """A film's file in the library, with the engine on: settling a link asks it nothing."""
    switch_on(monkeypatch, conn, _Boom())
    path = tmp_path / "library" / "movies" / "Film" / "Film.2160p.DV.mkv"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"old picture")
    return path


def _safety(old: Path) -> Path:
    safe = old.parent.parent / swap.SAFETY_FOLDER
    safe.mkdir()
    return safe


def _made(conn, link, original, key="401"):
    """The link noted as made for *original* by the swap of *key*, as a swap noted it before
    making it."""
    conn.execute(
        "INSERT INTO title_swap_links (link, original, made_at, rating_key)"
        " VALUES (?, ?, '2026-12-01', ?)",
        (str(link), str(original), key),
    )


def _links(old, conn) -> Path:
    """A safety folder holding a spare link to the old file, one a swap holds, and one whose
    library file is not known."""
    safe = _safety(old)
    for name in ("spare", "held", "unknown"):
        os.link(old, safe / name)
    _made(conn, safe / "spare", old)
    press(conn)
    conn.execute("UPDATE title_swaps SET step = 'done', safety_link = ?", (str(safe / "held"),))
    return safe


def test_the_daily_look_removes_a_spare_link_to_the_library_file_and_keeps_unknown_ones(
    conn, old, caplog
):
    safe = _links(old, conn)

    swap.look_again(conn, "secret")

    assert sorted(os.listdir(safe)) == ["held", "unknown"]
    assert old.read_bytes() == b"old picture"
    assert "not known" in caplog.text
    # The library keeps the file, so nothing is on its way back.
    assert removals(conn) == []


def test_the_daily_look_leaves_a_spare_link_alone_while_the_swap_of_its_file_runs(
    conn, old, monkeypatch
):
    safe = _links(old, conn)
    conn.execute("UPDATE title_swaps SET old_path = ?", (str(old),))
    # Noted by the swap, and not made yet.
    _made(conn, safe / "making", old)
    monkeypatch.setattr(swap, "_running", {"401"})

    swap.look_again(conn, "secret")

    assert sorted(os.listdir(safe)) == ["held", "spare", "unknown"]
    noted = conn.execute("SELECT link FROM title_swap_links").fetchall()
    assert str(safe / "making") in {row["link"] for row in noted}


def test_the_daily_look_settles_spare_links_while_another_titles_swap_runs(conn, old, monkeypatch):
    safe = _links(old, conn)
    monkeypatch.setattr(swap, "_running", {"402"})

    swap.look_again(conn, "secret")

    assert sorted(os.listdir(safe)) == ["held", "unknown"]


def _spare_of_gone_file(conn, old, monkeypatch, key="401") -> Path:
    """A spare link to the old file, noted as made by the swap of *key*, whose library name
    went; the daily look settles links and carries no swap on."""
    monkeypatch.setattr(swap, "run", lambda *args, **kwargs: None)
    safe = _safety(old)
    os.link(old, safe / "spare")
    _made(conn, safe / "spare", old, key)
    old.unlink()
    return safe


def test_a_spare_link_is_put_back_where_its_library_file_is_gone_though_a_seed_shares_it(
    conn, old, tmp_path, monkeypatch
):
    # The old file is a hard link of a download still seeding; the library's name went.
    os.link(old, tmp_path / "seeding.mkv")
    press(conn)
    safe = _spare_of_gone_file(conn, old, monkeypatch)

    swap.look_again(conn, "secret")

    assert old.read_bytes() == b"old picture"
    assert os.listdir(safe) == []


def test_the_old_file_is_not_put_back_outside_the_folders_mediaman_may_delete_from(
    conn, old, tmp_path, monkeypatch, caplog
):
    press(conn)
    safe = _spare_of_gone_file(conn, old, monkeypatch)
    conn.execute("UPDATE title_swap_links SET original = ?", (str(tmp_path / "outside.mkv"),))

    swap.look_again(conn, "secret")

    assert not (tmp_path / "outside.mkv").exists() and os.listdir(safe) == ["spare"]
    assert "outside the folders" in caplog.text


def _replaced(conn):
    conn.execute("UPDATE title_swaps SET step = 'done'")


def _deleted(conn):
    with conn:
        log_audit(conn, "401", "deleted", "Deleted: Film [rk:401]")


def _evicted(conn):
    with conn:
        log_audit(conn, "401", "evicted", "Evicted: Film [rk:401]")


@pytest.mark.parametrize(
    "ended", [_replaced, _deleted, _evicted], ids=["replaced", "deleted", "evicted"]
)
def test_a_spare_link_is_removed_not_put_back_where_the_old_file_is_not_to_come_back(
    conn, old, monkeypatch, ended
):
    press(conn)
    safe = _spare_of_gone_file(conn, old, monkeypatch)
    ended(conn)

    swap.look_again(conn, "secret")

    assert not old.exists()
    assert os.listdir(safe) == []


def test_the_last_link_of_a_swapped_file_is_noted_before_it_goes(conn, old, monkeypatch):
    press(conn)
    safe = _spare_of_gone_file(conn, old, monkeypatch)
    _replaced(conn)

    swap.look_again(conn, "secret")

    # So that the room it gives back is not made a second time by eviction.
    [noted] = removals(conn)
    assert (os.path.dirname(noted.path), noted.bytes) == (str(safe), len(b"old picture"))


def test_a_spare_link_no_swap_is_known_to_have_made_is_not_put_back(conn, old, monkeypatch, caplog):
    safe = _spare_of_gone_file(conn, old, monkeypatch, key="999")

    swap.look_again(conn, "secret")

    assert not old.exists()
    assert os.listdir(safe) == ["spare"]
    assert "no swap is known to have made it" in caplog.text


def test_a_spare_link_to_a_file_no_longer_at_its_library_path_is_left(conn, old, caplog):
    safe = _safety(old)
    os.link(old, safe / "spare")
    _made(conn, safe / "spare", old)
    old.unlink()
    old.write_bytes(b"another picture")

    swap.look_again(conn, "secret")

    assert os.listdir(safe) == ["spare"]
    assert "left for a person" in caplog.text


@pytest.mark.parametrize("deleted_here", [True, False], ids=["now", "long-ago"])
def test_a_new_account_of_a_deleted_name_takes_over_no_swap(monkeypatch, conn, plex, deleted_here):
    create_user(conn, "boss", "pw", enforce_policy=False)
    if deleted_here:
        create_user(conn, "alice", "pw", enforce_policy=False)
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    if deleted_here:
        gone = conn.execute("SELECT id FROM admin_users WHERE username = 'alice'").fetchone()[0]
        assert delete_user(conn, gone, current_username="boss")
    create_user(conn, "alice", "pw", enforce_policy=False)

    monkeypatch.setattr(swap, "_sleep", finish(fake))
    done = run(conn)

    assert done.step == "done"
    assert requests_of(conn, "alice") == []
    assert conn.execute("SELECT COUNT(*) FROM user_download_requests").fetchone()[0] == 0
    [line] = conn.execute("SELECT detail FROM audit_log WHERE action = 'downloaded'").fetchone()
    assert shown_detail("downloaded", line) == "Asked for a copy of 'Film' without Dolby Vision"


def test_a_copy_deleted_by_hand_in_the_client_is_closed_and_waits_for_a_new_press(
    monkeypatch, conn, plex
):
    fake = film_engine()
    pressed_film(monkeypatch, conn, plex, fake)
    monkeypatch.setattr(swap, "_sleep", lambda s: fake.delete_in_client(fake.queue()[0].ref))
    run(conn)

    swap.look_again(conn, "secret")

    after = swap.load(conn, "401")
    assert after.step == "not_in_arr" and coming(fake) == []
    # Told as with no swap under way, so that the pages offer one again.
    assert swap.state(after)["step"] is None


def test_a_press_is_not_stopped_by_an_indexer_that_is_resting(monkeypatch, conn, plex):
    fake = plain_film_engine()
    fake.offer(release(FILM, "Film.2020.2160p.WEB-A"))
    # The engine's own way of taking a release, from an indexer that is backing off.
    world = World(conn)
    world.status.record_failure(world.indexer_ids[0], "made-up failure", minimum_backoff=_HOUR)
    ctx = world.movie_ctx()
    runner = SimpleNamespace(
        verdict_for=lambda found, **_: (Verdict(world.release(ctx, name=found.name)), ctx)
    )
    live = LiveEngine(
        SimpleNamespace(mode="on", connect=lambda: conn, grabber=world.grabber(), runner=runner)
    )
    monkeypatch.setattr(fake, "grab", live.grab)
    pressed_film(monkeypatch, conn, plex, fake, dolby_vision=False)

    assert run(conn, follow=False).step == "downloading"


@pytest.mark.parametrize(
    ("refusal", "said"),
    [
        (EngineUnavailable(news_server.PROBLEM), "An admin has to look at the downloads first."),
        # A viewer may read it, so it names no folder.
        (LibraryAway("/media/films is not there"), "The disk this title is on isn’t connected."),
        (LibraryWaking("/media/films is slow"), "The disk this title is on isn’t answering yet."),
        (
            LibraryAsks("/media/anime is empty", Asks("anime", "settings")),
            "The anime folder is empty. It waits",
        ),
        # A viewer may read it, so it names no indexer.
        (
            PickNotServed("Alpha did not hand over that copy."),
            "The indexer didn’t hand over that copy.",
        ),
    ],
)
def test_a_grab_that_could_not_be_made_says_why_and_is_tried_again(
    monkeypatch, conn, plex, refusal, said
):
    fake = film_engine()

    def refuse(*_a, **_k):
        raise refusal

    monkeypatch.setattr(fake, "grab", refuse)
    pressed_film(monkeypatch, conn, plex, fake)

    after = run(conn)

    assert after.step == "retry" and said in after.reason
    assert "mediaman tries again every day" in after.reason
