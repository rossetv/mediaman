"""A file whose picture ends before its sound, inside its final credits: a play kept there has
ended, and a TV that reads past the end of the picture sees the title end."""

# The fixtures of test_tv are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

from xml.etree.ElementTree import SubElement

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.library.metadata.plex_watch import PlexWatch
from mediaman.domain.tv.players import COUNTDOWN_SECONDS
from mediaman.web.routes import cast
from mediaman.web.routes import tv as tv_routes
from mediaman.web.routes.watch import stream_api, tracks_api
from tests.unit.web.test_cast import PLEX_URL, TOKEN, FakeResponse
from tests.unit.web.test_tv import (  # noqa: F401
    Tv,
    _play,
    _restart,
    _resume,
    _still_showing,
    clock,
    home,
    lookups,
    person,
    plex,
)

# Film 101 is 6000 seconds long, its final credits from 5000; film 102 has no credits marker.
# Episodes are 2880 seconds long, their final credits from 2600.
FILM, UNMARKED_FILM, EPISODE = "101", "102", "501"
CREDITS_FROM = {FILM: 5000, EPISODE: 2600}
IN_THE_CREDITS = {FILM: 5100, EPISODE: 2700}
BEFORE_THE_CREDITS = 3000
# In the film's last tenth, which counts as watched.
NEAR_THE_END = 5700
# One TS packet and no PAT, as Plex sends once the picture has ended.
PAST_THE_PICTURE = bytes([0x47, 0x41, 0x01, 0x10]).ljust(188, b"\xff")


@pytest.fixture
def app(app_factory, conn, plex, lookups, monkeypatch):
    fake_metadata = PlexWatch._metadata

    def metadata(self, key, query=""):
        root, node = fake_metadata(self, key, query)
        if key != UNMARKED_FILM:
            start = CREDITS_FROM[EPISODE if key[0] == "5" else FILM]
            SubElement(
                node,
                "Marker",
                type="credits",
                final="1",
                startTimeOffset=str(start * 1000),
                endTimeOffset=node.get("duration"),
            )
        return root, node

    monkeypatch.setattr(PlexWatch, "_metadata", metadata)
    for key, value in (("plex_url", PLEX_URL), ("plex_token", TOKEN), ("plex_libraries", '["1"]')):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES (?, ?, 0, datetime('now'))",
            (key, value),
        )
    conn.commit()
    return app_factory(
        tv_routes.router,
        stream_api.router,
        tracks_api.router,
        cast.router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_TEMPLATE_DIR))},
    )


@pytest.fixture
def tv(app) -> Tv:
    return Tv(app)


@pytest.fixture
def amy(person):
    return person("amy")


def _failed_at(tv, amy, home, rating_key: str, place: float) -> None:
    _play(amy, home, rating_key)
    tv.poll("playing", place)
    tv.poll("error", place)
    assert tv.poll()["play"]["state"] == "failed"


def _goes_on_to_the_next_episode(tv, clock) -> None:
    play = tv.poll()["play"]
    assert (play["state"], play["url"]) == ("upnext", None)
    clock.now += COUNTDOWN_SECONDS
    assert tv.ask("auto").status_code == 200
    play = tv.poll()["play"]
    assert (play["rating_key"], play["state"]) == ("502", "loading")


def test_try_again_in_an_episode_s_final_credits_goes_on_to_the_next_episode(tv, amy, home, clock):
    _failed_at(tv, amy, home, EPISODE, IN_THE_CREDITS[EPISODE])

    assert tv.ask("again").status_code == 200
    _goes_on_to_the_next_episode(tv, clock)


def test_try_again_in_a_film_s_final_credits_shows_its_end(tv, amy, home):
    _failed_at(tv, amy, home, FILM, IN_THE_CREDITS[FILM])

    assert tv.ask("again").status_code == 200
    play = tv.poll()["play"]
    assert (play["state"], play["url"]) == ("ended", None)


def test_try_again_before_the_credits_starts_where_it_was(tv, amy, home):
    _failed_at(tv, amy, home, FILM, BEFORE_THE_CREDITS)

    assert tv.ask("again").status_code == 200
    assert tv.poll()["play"]["start_s"] == BEFORE_THE_CREDITS


def test_a_restart_in_an_episode_s_final_credits_goes_on_to_the_next_episode(
    tv, amy, home, plex, monkeypatch, clock
):
    _play(amy, home, EPISODE)
    lost = tv.poll("playing", IN_THE_CREDITS[EPISODE])["play"]["play_id"]
    _restart(monkeypatch, plex, clock)

    _still_showing(tv, lost, position_s=IN_THE_CREDITS[EPISODE] + 1)
    _goes_on_to_the_next_episode(tv, clock)


def test_a_restart_near_the_end_of_a_film_with_no_credits_marker_goes_on_from_its_place(
    tv, amy, home, plex, monkeypatch, clock
):
    _play(amy, home, UNMARKED_FILM)
    lost = tv.poll("playing", NEAR_THE_END)["play"]["play_id"]
    _restart(monkeypatch, plex, clock)

    play = _still_showing(tv, lost, position_s=NEAR_THE_END + 1)["play"]
    assert (play["start_s"], play["state"]) == (NEAR_THE_END + 1, "loading")


def test_a_ticket_kept_in_a_film_s_final_credits_shows_its_end(
    tv, amy, home, plex, monkeypatch, clock
):
    _play(amy, home, FILM)
    ticket = tv.poll("playing", IN_THE_CREDITS[FILM])["resume"]
    _restart(monkeypatch, plex, clock)
    assert tv.poll()["play"] is None

    assert _resume(tv, ticket, position_s=IN_THE_CREDITS[FILM] + 1).status_code == 200
    play = tv.poll()["play"]
    assert (play["state"], play["url"]) == ("ended", None)


def _read_past_the_picture(tv, amy, home, plex, monkeypatch) -> None:
    """An episode plays on the TV, which reads ahead to segment 151, of ten seconds each: the
    first with no picture."""
    plex.playlist = (
        "#EXTM3U\n#EXT-X-TARGETDURATION:10\n"
        + "".join(f"#EXTINF:10.0,\n{n:05d}.ts\n" for n in range(288))
        + "#EXT-X-ENDLIST\n"
    )
    fake_request = plex.request

    def request(method, url, **kwargs):
        if url.endswith("/base/00151.ts"):
            return FakeResponse(200, PAST_THE_PICTURE)
        return fake_request(method, url, **kwargs)

    monkeypatch.setattr(plex, "request", request)
    _play(amy, home, rating_key="501")
    url = tv.poll("playing", 1490)["play"]["url"]
    assert tv.client.get(url).status_code == 200
    assert tv.client.get(url.replace("index.m3u8", "seg/00151.ts")).status_code == 404


def test_a_tv_held_up_where_the_picture_ends_sees_the_episode_end(tv, amy, home, plex, monkeypatch):
    _read_past_the_picture(tv, amy, home, plex, monkeypatch)

    play = tv.poll("buffering", 1500.1)["play"]

    assert (play["state"], play["url"]) == ("upnext", None)


def test_a_tv_that_has_read_past_the_picture_plays_on_to_where_it_ends(
    tv, amy, home, plex, monkeypatch
):
    _read_past_the_picture(tv, amy, home, plex, monkeypatch)

    # Inside segment 150, the last that may hold a picture.
    play = tv.poll("playing", 1505)["play"]

    assert play["state"] == "playing" and play["url"] is not None


def test_a_tv_that_fails_where_the_picture_ends_sees_the_episode_end(
    tv, amy, home, plex, monkeypatch
):
    _read_past_the_picture(tv, amy, home, plex, monkeypatch)

    play = tv.poll("error", 1500.4)["play"]

    assert (play["state"], play["url"]) == ("upnext", None)
