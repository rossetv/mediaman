"""What is said of an episode missing between one and what Plex plays after it."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, MediaFile, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.following import NOT_KNOWN, missing_after
from mediaman.shared.time import now_utc
from tests.helpers.factories import insert_media_item

SHOW = TitleKey("tv", 601)
AIRED, UNAIRED = date(2020, 1, 1), date(2999, 1, 1)
NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)


@pytest.fixture
def engine(conn, monkeypatch):
    """A show Plex knows as ``9``: season 0 of one episode, then seasons of 4 and 2, the last
    of season 1 still to air."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    fake = FakeEngine(now=NOW)
    seasons = {0: [AIRED], 1: [AIRED, AIRED, AIRED, UNAIRED], 2: [AIRED, AIRED]}
    fake.know_show(601, "Orchard", tvdb_id=9601, seasons=seasons)
    fake.add_title(SHOW)
    insert_media_item(conn, media_type="tv", show_rating_key="9")
    conn.execute("UPDATE media_items SET tmdb_id = 601")
    conn.commit()
    current.publish(fake)
    yield fake
    current.publish(None)


def _grab(fake: FakeEngine, *episodes: tuple[int, int]) -> str:
    refs = tuple(EpisodeRef(*e) for e in episodes)
    name = "".join(f"S{s}E{n}" for s, n in episodes)
    release = Release(SHOW, name, 1, "Indexer A", name, "WEBDL-1080p", 6_000, 1, episodes=refs)
    fake.offer(release)
    return fake.grab(release)


def _have(fake: FakeEngine, *episodes: tuple[int, int]) -> None:
    for episode in episodes:
        fake.finish(_grab(fake, episode))


@pytest.mark.parametrize(
    ("have", "here", "following", "said"),
    [
        # One in the middle of the season.
        ([(1, 1), (1, 3)], (1, 1), (1, 3), "Episode 2 isn’t here."),
        # The rest of the season.
        ([(1, 1), (2, 1)], (1, 1), (2, 1), "Episode 2 isn’t here."),
        # The first of the next season.
        ([(1, 3), (2, 2)], (1, 3), (2, 2), "Season 2, episode 1 isn’t here."),
        # Nothing here later.
        ([(1, 1)], (1, 1), None, "Episode 2 isn’t here."),
    ],
)
def test_an_aired_episode_plex_passes_over_is_named(conn, engine, have, here, following, said):
    _have(engine, *have)
    assert missing_after(conn, "9", *here, following) == said


@pytest.mark.parametrize("following", [(1, 3), None])
def test_a_missing_episode_being_downloaded_is_said_to_be_on_its_way(conn, engine, following):
    _have(engine, (1, 1), *([following] if following else []))
    engine.progress(_grab(engine, (1, 2)), 3_000)
    assert missing_after(conn, "9", 1, 1, following) == "Episode 2 is on its way."


@pytest.mark.parametrize(
    ("have", "here", "following"),
    [
        # The next one, specials left out of account.
        ([(1, 1), (1, 2)], (1, 1), (1, 2)),
        # Only one still to air lies between, or after.
        ([(1, 3), (2, 1)], (1, 3), (2, 1)),
        ([(2, 2)], (2, 2), None),
        ([(1, 3)], (1, 3), (1, 4)),
        # The show is numbered otherwise in Plex: no file of these numbers in the engine.
        ([(1, 1), (1, 3)], (1, 1), (1, 9)),
        ([(1, 3)], (1, 1), (1, 3)),
        ([(1, 1)], (1, 1), (1, 3)),
    ],
)
def test_nothing_is_said_without_a_gap_that_is_certain(conn, engine, have, here, following):
    _have(engine, *have)
    assert missing_after(conn, "9", *here, following) is None


def test_one_file_of_two_episodes_is_no_gap_where_plex_lists_one_of_them(conn, engine, monkeypatch):
    _have(engine, (1, 1), (1, 2), (1, 3))
    # The fake keeps a file for each episode: here the first two share one.
    both = MediaFile("a.mkv", 1, "WEBDL-1080p", NOW, (EpisodeRef(1, 1), EpisodeRef(1, 2)))
    monkeypatch.setattr(engine, "files_of", lambda key, season=None: (both,))
    assert missing_after(conn, "9", 1, 1, (1, 3)) is None


def test_an_episode_the_engine_has_and_plex_never_lists_is_not_on_its_way_for_good(
    conn, engine, monkeypatch
):
    _have(engine, (1, 1), (1, 2), (1, 3))
    said = {}
    for age in (timedelta(hours=1), timedelta(days=30)):
        landed = MediaFile("b.mkv", 1, "WEBDL-1080p", now_utc() - age, (EpisodeRef(1, 2),))
        monkeypatch.setattr(engine, "files_of", lambda key, season=None, f=landed: (f,))
        said[age.days] = missing_after(conn, "9", 1, 1, (1, 3))
    assert said == {0: "Episode 2 is on its way.", 30: "Episode 2 isn’t here."}


@pytest.mark.parametrize("why", ["starting", "database", "off"])
def test_what_cannot_be_told_yet_is_told_apart_from_no_gap(conn, engine, monkeypatch, why):
    _have(engine, (1, 1), (1, 3))
    if why == "database":
        conn.execute("DROP TABLE media_items")
    else:
        current.publish(None)
    if why == "off":
        monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    found = missing_after(conn, "9", 1, 1, (1, 3))
    assert found is (None if why == "off" else NOT_KNOWN)
