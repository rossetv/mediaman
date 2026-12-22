"""Swapping a title's file for a copy that plays through the download engine, when it is on:
the old file stays until the engine has put the new one in, and nothing asks Radarr or Sonarr."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime

import pytest

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition import swap
from mediaman.domain.engine.api import EpisodeRef, EventKind, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.migrate.rekey import REKEYED_KEY
from tests.unit.domain.acquisition.test_swap import FakePlex

NOW = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)
FILM = TitleKey("movie", 603)
SHOW = TitleKey("tv", 700)


class _Boom:
    def __getattr__(self, name: str):
        raise AssertionError(f"the engine was asked for {name}")


def _no_arr(*args, **kwargs):
    raise AssertionError("an arr client was built")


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


def file_of(fake: FakeEngine, key: TitleKey, episode: EpisodeRef | None = None) -> str:
    return next(f.path for f in fake.files_of(key) if episode is None or episode in f.episodes)


@pytest.fixture
def plex(monkeypatch):
    found = FakePlex()
    monkeypatch.setattr(swap, "build_plex_from_db", lambda conn, secret: found)
    return found


@pytest.fixture(autouse=True)
def _world(monkeypatch, conn):
    monkeypatch.setattr(swap, "now_utc", lambda: NOW)
    monkeypatch.setattr(swap, "_sleep", _no_wait)
    monkeypatch.setattr(swap, "build_radarr_from_db", _no_arr)
    monkeypatch.setattr(swap, "build_sonarr_from_db", _no_arr)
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
    monkeypatch.setattr(arr_or_engine, "_published", [engine])
    if ready:
        conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, ?)", (REKEYED_KEY, "x"))
        conn.commit()


def press(
    conn, key="401", *, arr_id, episode_id=None, media_id=None, service="radarr", dolby_vision=True
):
    swap.press(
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


def test_the_copy_replaces_the_file_through_the_engine_and_the_title_then_refuses_dolby_vision(
    monkeypatch, conn, plex
):
    fake = film_engine()
    switch_on(monkeypatch, conn, fake)
    plex.files["401"] = lambda: file_of(fake, FILM)
    press(conn, arr_id=fake.ids_of(FILM).title)
    # The download is followed until the engine puts it in.
    monkeypatch.setattr(swap, "_sleep", lambda s: fake.finish(fake.queue()[0].ref))

    swap.run(conn, "secret", "401")

    done = swap.load(conn, "401")
    new = file_of(fake, FILM)
    assert (done.step, done.done_count) == ("done", 1)
    # Neither Dolby Vision copy was taken; the grab took the file's place, as only a
    # replacement may when the film has its file.
    assert "HDR10" in new
    assert done.old_file_id == fake.ids_of(FILM).files[new]
    assert fake.title_for("movie", tmdb_id=603).overrides.dolby_vision_allowed is False
    assert plex.scanned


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

    swap.run(conn, "secret", "201", follow=False)

    coming = swap.load(conn, "201")
    assert coming.step == "downloading"
    # The season and the two-episode copies, ranked first, would replace other files too.
    assert coming.release == "Show.S01E07.2160p.HDR10"
    assert coming.episode_ids == (ids.episodes[EpisodeRef(1, 7)],)
    assert [q.release_name for q in fake.queue() if q.ref == coming.download_id] == [coming.release]
    # Refused before the copy lands, so that no pick of the engine's own takes it meanwhile.
    assert fake.title_for("tv", tmdb_id=700).overrides.dolby_vision_allowed is False


def test_a_failed_download_is_tried_again_with_the_old_file_left_alone(monkeypatch, conn, plex):
    fake = film_engine()
    switch_on(monkeypatch, conn, fake)
    old = file_of(fake, FILM)
    plex.files["401"] = lambda: file_of(fake, FILM)
    press(conn, arr_id=fake.ids_of(FILM).title)
    monkeypatch.setattr(swap, "_sleep", lambda s: fake.fail(fake.queue()[0].ref, "broken"))

    swap.run(conn, "secret", "401")

    after = swap.load(conn, "401")
    assert (after.step, after.download_id) == ("retry", None)
    assert "failed" in after.reason
    assert file_of(fake, FILM) == old


def test_a_row_that_names_another_engine_title_is_closed_and_nothing_is_grabbed(
    monkeypatch, conn, plex
):
    fake = film_engine()
    switch_on(monkeypatch, conn, fake)
    plex.files["401"] = lambda: file_of(fake, FILM)
    press(conn, arr_id=fake.ids_of(FILM).title + 100)

    swap.run(conn, "secret", "401")

    after = swap.load(conn, "401")
    assert after.step == "not_in_arr" and "Radarr" not in after.reason
    assert not [q for q in fake.queue() if q.release_name]


def test_while_the_engine_starts_no_swap_moves_and_no_arr_is_asked(monkeypatch, conn):
    switch_on(monkeypatch, conn, None)
    press(conn, arr_id=55)

    swap.run(conn, "secret", "401")
    swap.look_again(conn, "secret")

    assert swap.load(conn, "401").step == "looking"


def test_until_the_rows_are_moved_to_the_engines_ids_no_swap_moves(monkeypatch, conn):
    # Before the move the row's 55 is Radarr's id, which names another title to the engine.
    switch_on(monkeypatch, conn, _Boom(), ready=False)
    press(conn, arr_id=55)

    swap.run(conn, "secret", "401")
    swap.look_again(conn, "secret")

    assert swap.load(conn, "401").step == "looking"


def test_in_shadow_the_swap_still_goes_through_radarr(monkeypatch, conn):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "shadow")
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])
    monkeypatch.setattr(swap, "build_radarr_from_db", lambda conn, secret: None)
    press(conn, arr_id=55)

    swap.run(conn, "secret", "401")

    after = swap.load(conn, "401")
    assert after.step == "not_in_arr" and "Radarr isn’t set up" in after.reason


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


def plain_film_engine() -> FakeEngine:
    """The engine tracking the film with a file from a release that plays everywhere."""
    fake = FakeEngine(now=NOW)
    fake.know_movie(603, "Film", year=2020)
    fake.add_title(FILM)
    fake.offer(release(FILM, "Film.2020.2160p.HDR10-GRP"))
    fake.run_searches()
    fake.finish(fake.queue()[0].ref)
    return fake


@pytest.mark.parametrize("release_names", [True, False], ids=["release kept", "file name only"])
def test_the_release_the_file_came_from_is_not_grabbed_again_under_another_spelling(
    monkeypatch, conn, plex, release_names
):
    fake = plain_film_engine()
    twin = replace(release(FILM, "film 2020 2160p hdr10 grp"), guid="elsewhere")
    fake.offer(twin)
    fake.offer(release(FILM, "Film.2020.2160p.WEB-OTHER"))
    switch_on(monkeypatch, conn, _Seen(fake, release_names=release_names))
    plex.files["401"] = lambda: file_of(fake, FILM)
    press(conn, arr_id=fake.ids_of(FILM).title, dolby_vision=False)

    swap.run(conn, "secret", "401", follow=False)

    assert swap.load(conn, "401").release == "Film.2020.2160p.WEB-OTHER"


def _failed_then(fake: FakeEngine, then: Release):
    """Fail the swap's download, the engine fetching *then* in its place as a replacement."""

    def sleep(seconds):
        coming = next(q for q in fake.queue() if q.release_name)
        fake.fail(coming.ref, "broken")
        fake.grab(then, replace_existing=True)

    return sleep


def test_a_failed_download_the_engine_retries_is_followed_to_the_engines_replacement(
    monkeypatch, conn, plex
):
    fake = film_engine()
    seen = _Seen(fake, retrying=True)
    switch_on(monkeypatch, conn, seen)
    plex.files["401"] = lambda: file_of(fake, FILM)
    press(conn, arr_id=fake.ids_of(FILM).title)
    then = release(FILM, "Film.2020.2160p.WEB-NEXT")
    fake.offer(then)
    sleeps = iter([_failed_then(fake, then), lambda s: fake.finish(fake.queue()[0].ref)])
    monkeypatch.setattr(swap, "_sleep", lambda s: next(sleeps)(s))

    swap.run(conn, "secret", "401")

    done = swap.load(conn, "401")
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
    switch_on(monkeypatch, conn, _Seen(fake, retrying=True))
    plex.files["401"] = lambda: file_of(fake, FILM)
    press(conn, arr_id=fake.ids_of(FILM).title)
    fake.offer(then)
    fake.offer(release(FILM, "Film.2020.2160p.WEB-LAST"))
    sleeps = iter([_failed_then(fake, then), lambda s: fake.finish(fake.queue()[0].ref)])
    monkeypatch.setattr(swap, "_sleep", lambda s: next(sleeps)(s))

    swap.run(conn, "secret", "401")

    done = swap.load(conn, "401")
    assert (done.step, done.done_count) == ("done", 1)
    assert file_of(fake, FILM).endswith("Film.2020.2160p.WEB-LAST.mkv")
    assert [e.release_name for e in fake.events(kinds=(EventKind.CANCELLED,))] == [then.name]
