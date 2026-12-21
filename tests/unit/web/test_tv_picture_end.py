"""A file whose picture ends before its sound, inside its final credits: a play kept there starts
again from the start, and a TV that reads past the end of the picture sees the title end."""

# The fixtures of test_tv are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

from xml.etree.ElementTree import SubElement

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.library.metadata.plex_watch import PlexWatch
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

# The film is 6000 seconds long, its final credits from 5000; it counts as watched from 5400
# without them.
IN_THE_CREDITS = 5100
BEFORE_THE_CREDITS = 3000
# One TS packet and no PAT, as Plex sends once the picture has ended.
PAST_THE_PICTURE = bytes([0x47, 0x41, 0x01, 0x10]).ljust(188, b"\xff")


@pytest.fixture
def app(app_factory, conn, plex, lookups, monkeypatch):
    fake_metadata = PlexWatch._metadata

    def metadata(self, key, query=""):
        root, node = fake_metadata(self, key, query)
        SubElement(
            node,
            "Marker",
            type="credits",
            final="1",
            startTimeOffset="5000000",
            endTimeOffset="6000000",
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


def _failed_at(tv, amy, home, place: float) -> None:
    _play(amy, home)
    tv.poll("playing", place)
    tv.poll("error", place)
    assert tv.poll()["play"]["state"] == "failed"


def test_try_again_in_the_final_credits_starts_the_title_from_the_start(tv, amy, home):
    _failed_at(tv, amy, home, IN_THE_CREDITS)

    assert tv.ask("again").status_code == 200
    assert tv.poll()["play"]["start_s"] == 0


def test_try_again_before_the_credits_starts_where_it_was(tv, amy, home):
    _failed_at(tv, amy, home, BEFORE_THE_CREDITS)

    assert tv.ask("again").status_code == 200
    assert tv.poll()["play"]["start_s"] == BEFORE_THE_CREDITS


def test_a_restart_in_the_final_credits_picks_up_from_the_start(
    tv, amy, home, plex, monkeypatch, clock
):
    _play(amy, home)
    lost = tv.poll("playing", IN_THE_CREDITS)["play"]["play_id"]
    _restart(monkeypatch, plex, clock)

    assert _still_showing(tv, lost, position_s=IN_THE_CREDITS + 1)["play"]["start_s"] == 0


def test_a_ticket_kept_in_the_final_credits_picks_up_from_the_start(
    tv, amy, home, plex, monkeypatch, clock
):
    _play(amy, home)
    ticket = tv.poll("playing", IN_THE_CREDITS)["resume"]
    _restart(monkeypatch, plex, clock)
    assert tv.poll()["play"] is None

    assert _resume(tv, ticket, position_s=IN_THE_CREDITS + 1).status_code == 200
    assert tv.poll()["play"]["start_s"] == 0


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
