"""A TV and an episode missing before what Plex plays next."""

# ruff: noqa: F811 - tests take the fixtures of test_tv by their names

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.engine.live import lost as engine_lost
from mediaman.domain.library.metadata.plex_watch import PlexEpisode, PlexWatch
from tests.helpers.factories import insert_media_item
from tests.helpers.fake_engine import FakeEngine
from tests.unit.web.test_tv import (  # noqa: F401 - fixtures
    _command,
    _play,
    _restart,
    _resume,
    _tv_of,
    amy,
    app,
    clock,
    home,
    lookups,
    person,
    plex,
    tv,
)

SHOW = TitleKey("tv", 601)


@pytest.fixture
def engine(conn, monkeypatch):
    """The show of the episodes Plex has here, six aired, each with a file but the fifth."""
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    fake = FakeEngine(now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    fake.know_show(601, "Orchard", tvdb_id=9601, seasons={1: [date(2020, 1, 1)] * 6})
    fake.add_title(SHOW)
    for number in (1, 2, 3, 4, 6):
        fake.finish(_grab(fake, number))
    insert_media_item(conn, media_type="tv", show_rating_key="9")
    conn.execute("UPDATE media_items SET tmdb_id = 601")
    conn.commit()
    current.publish(fake)
    yield fake
    current.publish(None)


def _grab(fake: FakeEngine, number: int) -> str:
    name = f"S1E{number}"
    episodes = (EpisodeRef(1, number),)
    release = Release(SHOW, name, 1, "Indexer A", name, "WEBDL-1080p", 6_000, 1, episodes=episodes)
    fake.offer(release)
    return fake.grab(release)


@pytest.fixture
def follows(monkeypatch):
    """What Plex plays after the episode on: the sixth, until told otherwise; None for none."""
    found: list[int | None] = [6]

    def next_episode(self, key):
        if found[0] is None:
            return None
        return PlexEpisode(str(500 + found[0]), found[0], "Windfall", 2880, None, season_index=1)

    monkeypatch.setattr(PlexWatch, "next_episode", next_episode)
    return found


def test_nothing_plays_by_itself_across_a_gap(tv, home, amy, clock, engine, follows):
    _play(amy, home, "504")
    play = tv.poll("ended", 2880)["play"]
    assert (play["state"], play["upnext_in_s"]) == ("upnext", None)
    assert (play["missing"], play["next"]["rating_key"]) == ("Episode 5 isn’t here.", "506")
    clock.now += 60
    assert tv.ask("auto").status_code == 409
    assert _command(amy, home, "next").status_code == 200
    assert _tv_of(amy, home)["play"]["rating_key"] == "506"


def test_an_episode_landed_meanwhile_is_offered_near_the_end(tv, home, amy, engine, follows):
    follows[0] = None
    engine.progress(_grab(engine, 5), 3_000)
    _play(amy, home, "504")
    play = tv.poll("playing", 100)["play"]
    assert (play["next"], play["missing"]) == (None, "Episode 5 is on its way.")
    follows[0] = 5
    assert tv.poll("playing", 2000)["play"]["next"] is None
    tv.poll("playing", 2750)
    play = tv.poll()["play"]
    assert (play["next"]["rating_key"], play["missing"]) == ("505", None)
    # Looked up once: what Plex says later is not asked for.
    follows[0] = None
    tv.poll("playing", 2800)
    assert tv.poll()["play"]["next"]["rating_key"] == "505"


def test_one_found_only_at_the_end_is_offered_for_a_press(tv, home, amy, clock, engine, follows):
    follows[0] = None
    _play(amy, home, "504")
    follows[0] = 5
    tv.poll("ended", 2880)
    play = tv.poll()["play"]
    assert (play["state"], play["upnext_in_s"]) == ("upnext", None)
    assert play["next"]["rating_key"] == "505"
    clock.now += 60
    assert tv.ask("auto").status_code == 409


def test_a_held_countdown_starts_nothing_by_itself(tv, home, amy, clock, follows):
    _play(amy, home, "504")
    assert tv.poll("ended", 2880)["play"]["upnext_in_s"] == 10
    assert tv.ask("hold").status_code == 200
    play = tv.poll()["play"]
    assert (play["state"], play["upnext_in_s"]) == ("upnext", None)
    clock.now += 60
    assert tv.ask("auto").status_code == 409


def test_a_gap_not_known_as_the_episode_began_is_looked_for_again_near_the_end(
    tv, home, amy, engine, follows
):
    current.publish(None)  # as just after a restart
    _play(amy, home, "504")
    assert tv.poll("playing", 100)["play"]["missing"] is None
    current.publish(engine)
    tv.poll("playing", 2750)
    play = tv.poll("ended", 2880)["play"]
    assert (play["missing"], play["upnext_in_s"]) == ("Episode 5 isn’t here.", None)
    assert tv.ask("auto").status_code == 409


def test_a_second_look_that_cannot_tell_keeps_the_gap_already_known(tv, home, amy, engine, follows):
    _play(amy, home, "504")
    current.publish(None)
    tv.poll("playing", 2750)
    assert tv.poll("ended", 2880)["play"]["missing"] == "Episode 5 isn’t here."


def test_a_near_look_that_cannot_tell_does_not_use_up_the_look(
    tv, home, amy, clock, engine, follows
):
    current.publish(None)
    _play(amy, home, "504")
    tv.poll("playing", 2750)  # near the end already, the engine still starting
    current.publish(engine)
    clock.now += 30
    tv.poll("playing", 2780)
    play = tv.poll("ended", 2880)["play"]
    assert (play["missing"], play["upnext_in_s"]) == ("Episode 5 isn’t here.", None)


def test_looks_that_cannot_tell_are_spaced_and_end(tv, home, amy, clock, engine, monkeypatch):
    current.publish(None)
    asked = []
    monkeypatch.setattr(PlexWatch, "next_episode", lambda self, key: asked.append(key))
    _play(amy, home, "504")
    tv.poll("playing", 2750)
    tv.poll("playing", 2751)
    assert len(asked) == 2  # as it began, and once near the end: not with every poll
    for _ in range(12):
        clock.now += 30
        tv.poll("playing", 2800)
    assert len(asked) == 7


@pytest.mark.parametrize("engine_up", [True, False])
def test_the_card_of_a_gap_comes_back_after_a_restart(
    tv, home, amy, clock, monkeypatch, plex, engine, follows, engine_up
):
    _play(amy, home, "504")
    ticket = tv.poll("ended", 2880)["resume"]
    _restart(monkeypatch, plex, clock)
    if not engine_up:
        current.publish(None)
    tv.poll()
    assert _resume(tv, ticket).status_code == 200  # no video, so the TV knows no place
    play = tv.poll()["play"]
    assert (play["rating_key"], play["state"], play["upnext_in_s"]) == ("504", "upnext", None)
    assert (play["missing"], play["next"]["rating_key"]) == ("Episode 5 isn’t here.", "506")
    assert (play["url"], play["start_s"]) == (None, 2880)


def test_a_pause_from_the_phone_holds_the_countdown(tv, home, amy, clock, follows):
    _play(amy, home, "504")
    assert tv.poll("ended", 2880)["play"]["upnext_in_s"] == 10
    assert _command(amy, home, "pause").status_code == 200
    play = tv.poll()["play"]
    assert (play["state"], play["upnext_in_s"]) == ("upnext", None)
    clock.now += 60
    assert tv.ask("auto").status_code == 409


def test_an_episode_on_a_disk_that_is_away_is_not_what_plays_next(
    tv, home, amy, engine, follows, monkeypatch
):
    monkeypatch.setattr(engine_lost, "away", lambda _c, _key: frozenset({EpisodeRef(1, 6)}))
    _play(amy, home, "504")
    play = tv.poll("ended", 2880)["play"]
    assert (play["next"], play["upnext_in_s"]) == (None, None)
