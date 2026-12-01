"""Text subtitles a TV draws over the picture itself, read with its ticket."""

# The fixtures of test_tv are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app_factory import _TEMPLATE_DIR
from mediaman.services.media_meta import subtitle_files
from mediaman.web.routes import cast
from mediaman.web.routes import tv as tv_routes
from mediaman.web.routes.watch import stream_api, tracks_api
from tests.unit.services.media_meta.test_subtitle_files import _fake, tiny_mkv
from tests.unit.web import test_tv
from tests.unit.web.test_tv import (  # noqa: F401
    PLEX_URL,
    TOKEN,
    _play,
    _tv_of,
    amy,
    clock,
    home,
    lookups,
    person,
    plex,
    tv,
)

SRT = '<Stream id="31" streamType="3" index="2" codec="srt" languageCode="eng"/>'
PGS = '<Stream id="32" streamType="3" index="3" codec="pgs" languageCode="eng"/>'


@pytest.fixture(autouse=True)
def _forget(monkeypatch):
    monkeypatch.setattr(subtitle_files, "_unreadable", {})


@pytest.fixture
def app(app_factory, conn, plex, lookups, tmp_path, monkeypatch):
    video = tmp_path / "Film (2024).mkv"
    video.write_bytes(tiny_mkv([(2499, 6416, "Signs.")]))
    _fake(tmp_path, monkeypatch)
    monkeypatch.setattr(
        test_tv,
        "MEDIA",
        f'<Media width="1920" height="1080" bitrate="9000"><Part id="7" file="{video}">'
        '<Stream id="11" streamType="1" codec="hevc" bitDepth="8"/>'
        '<Stream id="21" streamType="2" index="1" selected="1" displayTitle="English"/>'
        f"{SRT}{PGS}</Part></Media>",
    )
    for key, value in (
        ("plex_url", PLEX_URL),
        ("plex_token", TOKEN),
        ("plex_libraries", '["1"]'),
    ):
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


def _playing(tv, amy, home, subtitle: str, *, draws: bool = True, **decodes) -> dict:
    tv.poll(decodes={"text_subtitles": draws, **decodes})
    resp = _play(amy, home, subtitle=subtitle)
    assert resp.status_code == 200, resp.text
    return tv.poll()["play"]


def _vtt(tv, play: dict, track: str = "31", at: int = 0):
    url = play["url"].replace("index.m3u8", f"subtitles/{track}.vtt")
    return tv.client.get(f"{url}?from={at}")


def test_a_tv_that_draws_text_has_a_text_subtitle_left_out_of_the_picture(tv, amy, home, plex):
    play = _playing(tv, amy, home, "31")

    assert (play["subtitle"], play["subtitle_burned"], play["subtitle_window_s"]) == (
        "31",
        False,
        300,
    )
    assert (play["text_subtitles"], play["subtitle_why"]) == (["31"], None)
    decided = plex.decision()
    assert decided["subtitles"] == "none" and "subtitleStreamID" not in decided
    # The ticket is the TV's alone: the owner's devices are not shown a subtitle's address.
    assert "subtitle_vtt" not in play
    assert "/api/cast/" not in str(_tv_of(amy, home))


@pytest.mark.parametrize(("subtitle", "draws"), [("32", True), ("31", False)])
def test_an_image_subtitle_or_a_tv_that_draws_none_has_the_subtitle_burned_in(
    tv, amy, home, plex, subtitle, draws
):
    play = _playing(tv, amy, home, subtitle, draws=draws)

    assert (play["subtitle"], play["subtitle_burned"], play["subtitle_window_s"]) == (
        subtitle,
        True,
        None,
    )
    decided = plex.decision()
    assert (decided["subtitles"], decided["subtitleStreamID"]) == ("burn", subtitle)


def test_the_tv_reads_the_drawn_subtitles_cues_with_its_ticket(tv, amy, home):
    play = _playing(tv, amy, home, "31")

    resp = _vtt(tv, play, at=0)

    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/vtt")
    assert resp.headers["access-control-allow-origin"] == "*"
    # A TV told to wait reads how long from another origin.
    assert "Retry-After" in resp.headers["access-control-expose-headers"]
    assert "00:04:58.000 --> 00:04:59.000" in resp.text


@pytest.mark.parametrize("ask", ["made_up", "image_track", "replaced"])
def test_a_subtitle_is_refused_to_a_bad_ticket_a_track_not_drawn_and_a_replaced_play(
    tv, amy, home, ask
):
    play = _playing(tv, amy, home, "31")
    if ask == "made_up":
        play["url"] = "/api/cast/not-a-ticket/index.m3u8"
    if ask == "replaced":
        _play(amy, home, rating_key="102", subtitle="31", confirm=True)
        assert tv.poll()["play"]["url"] != play["url"]

    resp = _vtt(tv, play, track="32" if ask == "image_track" else "31")

    assert resp.status_code == 404
    assert resp.headers["access-control-allow-origin"] == "*"


@pytest.fixture
def copies(plex):
    """Plex copies the video where it burns no subtitle into it."""
    plex.video_decision, plex.subtitle_decision = "copy", ""


def test_a_drawn_subtitle_keeps_the_original_picture(tv, amy, home, plex, copies):
    play = _playing(tv, amy, home, "31", hevc_ts=True)

    assert (play["quality"], play["copied"], play["original_why"]) == ("original", "hevc", None)


def test_an_image_subtitle_withholds_an_original_the_tv_plays_and_says_why(tv, amy, home):
    play = _playing(tv, amy, home, "32", hevc_ts=True)

    assert (play["copied"], play["original_why"]) == (None, "image_subtitles")


def test_a_converted_play_tells_the_tv_the_quality_it_plays_at(tv, amy, home):
    play = _playing(tv, amy, home, "32", hevc_ts=True)

    assert play["quality"] == "original"
    assert play["played_quality"] == "best"


def test_a_tv_that_cannot_decode_the_video_is_told_why_its_original_was_converted(tv, amy, home):
    play = _playing(tv, amy, home, "31")

    assert (play["copied"], play["played_quality"]) == (None, "best")
    assert play["original_why"] == "browser_cannot_play"


def test_an_original_plex_would_not_copy_is_told_the_start_failed(tv, amy, home, plex):
    plex.video_decision, plex.subtitle_decision = "transcode", ""

    play = _playing(tv, amy, home, "31", hevc_ts=True)

    assert (play["copied"], play["played_quality"]) == (None, "best")
    assert play["original_why"] == "start_failed"


def test_a_subtitle_segment_of_an_mp4_original_that_fell_back_is_timed_as_mpeg_ts(
    tv, amy, home, plex
):
    plex.video_decision, plex.subtitle_decision = "transcode", ""
    play = _playing(tv, amy, home, "31", hevc_mp4=True)
    url = play["url"].replace("index.m3u8", "subtitles/31.vtt")

    window = tv.client.get(f"{url}?from=0&ts=1")

    assert play["played_quality"] == "best"
    assert window.status_code == 200 and "X-TIMESTAMP-MAP" in window.text


def test_a_sort_the_tv_kept_as_failing_is_said_as_one_it_cannot_play(tv, amy, home):
    play = _playing(tv, amy, home, "31", hevc_ts=True, failed=["hevc"])

    assert (play["copied"], play["original_failed"]) == (None, "hevc")
    assert play["original_why"] == "browser_cannot_play"


FRENCH = '<Stream id="33" streamType="3" codec="srt" languageCode="fra" key="/library/streams/33"/>'


@pytest.fixture
def french(monkeypatch):
    """The title has a French subtitle beside the video too."""
    monkeypatch.setattr(test_tv, "MEDIA", test_tv.MEDIA.replace(PGS, PGS + FRENCH))


def _starts(plex) -> int:
    return sum(path.endswith("/start.m3u8") for path, _ in plex.calls)


def _subtitles(amy, home, subtitle: str):
    resp = test_tv._command(amy, home, "subtitles", subtitle=subtitle)
    assert resp.status_code == 200, resp.text
    return resp


@pytest.mark.parametrize("subtitle", ["33", "off"])
def test_a_drawn_subtitle_changed_to_another_text_one_or_none_keeps_the_stream(
    tv, amy, home, plex, french, subtitle
):
    play = _playing(tv, amy, home, "31")
    starts = _starts(plex)

    _subtitles(amy, home, subtitle)

    now = tv.poll()["play"]
    assert (now["play_id"], now["url"], _starts(plex)) == (play["play_id"], play["url"], starts)
    assert (now["subtitle"], now["subtitle_burned"], now["subtitle_window_s"]) == (
        None if subtitle == "off" else subtitle,
        False,
        None,
    )
    # The phone's change is acked once its TV has the poll that carries it.
    assert tv.kinds == ["load"]
    assert _tv_of(amy, home)["play"]["subtitle"] == now["subtitle"]


def test_a_subtitle_swapped_in_place_stays_as_the_play_restarts_for_its_quality(
    tv, amy, home, plex, french
):
    play = _playing(tv, amy, home, "31")
    _subtitles(amy, home, "33")

    assert test_tv._command(amy, home, "quality", quality="low").status_code == 200

    now = tv.poll()["play"]
    assert now["play_id"] != play["play_id"] and now["subtitle"] == "33"


def test_a_subtitle_that_must_be_burned_in_restarts_the_play(tv, amy, home, plex):
    play = _playing(tv, amy, home, "31")
    starts = _starts(plex)

    _subtitles(amy, home, "32")

    now = tv.poll()["play"]
    assert now["play_id"] != play["play_id"] and _starts(plex) == starts + 1
    assert (now["subtitle"], now["subtitle_burned"]) == ("32", True)
