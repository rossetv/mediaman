"""Tests for text subtitles the player draws itself, and for saying why Original is withheld."""

# ruff: noqa: F811

from __future__ import annotations

import logging
from dataclasses import replace
from urllib.parse import urlsplit

import defusedxml.ElementTree as ET
import pytest

from mediaman.domain.library.metadata import subtitle_files
from mediaman.domain.library.metadata.plex_watch import PlexWatch
from tests.unit.domain.library.metadata.test_subtitle_files import _calls, _fake, tiny_mkv
from tests.unit.web.watch.test_watch_stream_api import (  # noqa: F401
    TRANSCODE,
    FakeResponse,
    _item,
    alice,
    app,
    bob,
    clock,
    plex,
)

FORCED_SRT = '<Stream id="31" streamType="3" index="2" codec="srt" languageCode="eng" forced="1"/>'
FORCED_PGS = '<Stream id="32" streamType="3" index="3" codec="pgs" languageCode="eng" forced="1"/>'
BESIDE_SRT = (
    '<Stream id="33" streamType="3" codec="srt" key="/library/streams/33" languageCode="eng"'
    ' forced="1"/>'
)
AUDIO = '<Stream id="21" streamType="2" index="1" languageCode="eng" selected="1"/>'

SIDECAR = b"1\r\n00:00:02,499 --> 00:00:06,416\r\nSigns.\r\n\r\n2\r\n01:00:00,000 --> 01:00:01,000\r\nEnd.\r\n"


@pytest.fixture(autouse=True)
def _forget(monkeypatch):
    monkeypatch.setattr(subtitle_files, "_unreadable", {})


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "Film (2020).mkv"
    path.write_bytes(tiny_mkv([(2499, 6416, "Signs.")]))
    return path


@pytest.fixture
def film(monkeypatch, plex, video):
    """Title 400, whose video Plex copies and mediaman can see, with a subtitle Plex has
    selected by itself."""
    detailed = replace(_item("400"), subtitle_selected=True)
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks: detailed)
    monkeypatch.setattr(
        PlexWatch,
        "_metadata",
        lambda self, key, query="": (
            None,
            ET.fromstring(
                f'<Video><Media><Part file="{plex.file}">{plex.streams}</Part></Media></Video>'
            ),
        ),
    )
    plex.file = str(video)
    asked = plex.request

    def request(method, url, **kwargs):
        if urlsplit(url).path == "/library/streams/33.srt":
            plex.calls.append({"path": urlsplit(url).path, "params": {}})
            return FakeResponse(200, SIDECAR)
        return asked(method, url, **kwargs)

    monkeypatch.setattr(plex, "request", request)
    return detailed


@pytest.fixture
def ffmpeg(tmp_path, monkeypatch):
    return _fake(tmp_path, monkeypatch)


def _play(client, streams: str, plex, *, text: bool = True, **extra):
    plex.streams = AUDIO + streams
    body = {"rating_key": "400", "quality": "original", **extra}
    if text:
        body["text_subtitles"] = True
    resp = client.post("/api/watch/stream", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _plays_original(answer) -> bool:
    return answer["quality"] == "original"


def test_a_forced_text_subtitle_picked_by_itself_keeps_original_and_is_drawn(
    alice, plex, film, ffmpeg
):
    answer = _play(alice, FORCED_SRT, plex)

    assert (answer["quality"], answer["subtitle"], answer["subtitle_burned"]) == (
        "original",
        "31",
        False,
    )
    assert (answer["original_why"], answer["subtitle_why"]) == (None, None)
    sid = answer["stream_id"]
    assert answer["subtitle_vtt"] == f"/api/watch/stream/{sid}/subtitles/31.vtt"
    assert (answer["subtitle_window_s"], answer["text_subtitles"]) == (300, ["31"])
    asked = [c["params"] for c in plex.calls if "subtitles" in c["params"]]
    assert {p["subtitles"] for p in asked} == {"none"}
    assert not any("subtitleStreamID" in p for p in asked)


def test_an_image_subtitle_is_burned_and_says_so_where_original_would_play(
    alice, plex, film, ffmpeg
):
    answer = _play(alice, FORCED_PGS, plex)

    assert not _plays_original(answer)
    assert (answer["subtitle"], answer["subtitle_burned"], answer["subtitle_vtt"]) == (
        "32",
        True,
        None,
    )
    assert answer["original_why"] == "image_subtitles"


def test_subtitles_off_for_one_start_play_the_original_and_keep_nothing(alice, plex, film, ffmpeg):
    answer = _play(alice, FORCED_PGS, plex, subtitle="off")

    assert _plays_original(answer)
    assert (answer["subtitle"], answer["subtitle_burned"]) == (None, False)
    # The next start, of this or the next episode, has its forced subtitle again.
    again = _play(alice, FORCED_PGS, plex)
    assert (again["subtitle"], again["subtitle_burned"]) == ("32", True)


def test_a_start_names_no_subtitle_but_off(alice):
    resp = alice.post(
        "/api/watch/stream", json={"rating_key": "400", "quality": "original", "subtitle": "32"}
    )
    assert resp.status_code == 422


def test_an_image_subtitle_plex_would_not_burn_in_is_not_blamed_for_the_original_withheld(
    alice, plex, film, ffmpeg, monkeypatch
):
    asked = plex.request

    def request(method, url, *, params=None, **kwargs):
        # Plex ignores the subtitle it was asked to burn in.
        params = {k: v for k, v in (params or {}).items() if k != "subtitleStreamID"}
        return asked(method, url, params=params, **kwargs)

    monkeypatch.setattr(plex, "request", request)

    answer = _play(alice, FORCED_PGS, plex)

    assert (answer["subtitle"], answer["subtitle_burned"]) == (None, False)
    assert answer["original_why"] is None


def test_a_player_that_draws_no_subtitles_has_a_text_one_burned_as_before(
    alice, plex, film, ffmpeg
):
    answer = _play(alice, FORCED_SRT, plex, text=False)

    assert (answer["subtitle_burned"], answer["subtitle_vtt"]) == (True, None)
    assert not _plays_original(answer)
    assert answer["text_subtitles"] == []


def test_a_window_of_the_subtitle_comes_as_webvtt_at_the_titles_own_times(
    alice, plex, film, ffmpeg, video
):
    answer = _play(alice, FORCED_SRT, plex)

    resp = alice.get(answer["subtitle_vtt"], params={"from": 420})

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/vtt")
    assert resp.headers["cache-control"] == "private, max-age=3600"
    assert resp.text == "WEBVTT\n\n00:05:01.250 --> 00:05:03.000\nIn it.\n\n"
    asked = _calls(ffmpeg)[0]
    source = asked.index("-i")
    assert asked[source + 1] == f"file:{video}"
    assert asked[asked.index("-map") + 1] == "0:2"
    # Beside -copyts, only an end given to the output stops ffmpeg reading the rest of the file.
    assert "-t" not in asked and asked.index("-to") > source


def test_a_subtitle_beside_the_video_comes_whole_from_plex(alice, plex, film):
    answer = _play(alice, BESIDE_SRT, plex)

    assert (answer["subtitle_burned"], answer["subtitle_window_s"]) == (False, None)
    resp = alice.get(answer["subtitle_vtt"])

    assert resp.text == (
        "WEBVTT\n\n00:00:02.499 --> 00:00:06.416\nSigns.\n\n01:00:00.000 --> 01:00:01.000\nEnd.\n\n"
    )
    assert [c["path"] for c in plex.calls if c["path"].startswith("/library/streams")] == [
        "/library/streams/33.srt"
    ]


def test_the_subtitle_is_refused_to_another_person_and_for_a_track_not_drawn(
    alice, bob, plex, film, ffmpeg
):
    answer = _play(alice, FORCED_SRT + FORCED_PGS, plex)
    sid = answer["stream_id"]

    assert bob.get(answer["subtitle_vtt"]).status_code == 410
    assert alice.get(f"/api/watch/stream/{sid}/subtitles/32.vtt").status_code == 404
    assert alice.get(f"/api/watch/stream/{sid}/subtitles/99.vtt").status_code == 404
    assert _calls(ffmpeg) == []


def test_a_text_subtitle_in_a_file_mediaman_cannot_see_is_burned_and_says_why(
    alice, plex, film, ffmpeg, tmp_path
):
    plex.file = str(tmp_path / "elsewhere" / "Film (2020).mkv")

    answer = _play(alice, FORCED_SRT, plex)

    assert (answer["subtitle_burned"], answer["subtitle_vtt"]) == (True, None)
    assert (answer["subtitle_why"], answer["original_why"]) == (
        "subtitle_unreadable",
        "subtitle_unreadable",
    )


def test_a_subtitle_ffmpeg_cannot_read_says_so_and_burns_from_the_next_start(
    alice, plex, film, tmp_path, monkeypatch
):
    _fake(tmp_path, monkeypatch, fail=True)
    answer = _play(alice, FORCED_SRT, plex)

    resp = alice.get(answer["subtitle_vtt"])

    assert (resp.status_code, resp.json()["error"]) == (422, "subtitle_unreadable")
    again = _play(alice, FORCED_SRT, plex)
    assert (again["subtitle_burned"], again["subtitle_why"]) == (True, "subtitle_unreadable")


@pytest.mark.parametrize(
    ("media", "decodes", "why"),
    [
        (
            {"plain_h264": False, "video_codec": "hevc", "dovi_profile": 5},
            {"hevc_ts": True},
            "dolby_vision",
        ),
        (
            {"plain_h264": False, "video_codec": "hevc", "bit_depth": 10},
            None,
            "browser_cannot_play",
        ),
        ({}, None, "plex_converts"),
    ],
    ids=["dolby vision", "hevc", "plex converts"],
)
def test_original_withheld_says_why(alice, plex, film, monkeypatch, media, decodes, why):
    changed = replace(film, media=replace(film.media, **media))
    monkeypatch.setattr(PlexWatch, "get_item", lambda self, key, marks: changed)
    if why == "plex_converts":
        plex.video_decision = "transcode"

    answer = _play(alice, "", plex, text=False, decodes=decodes)

    assert not _plays_original(answer)
    assert answer["original_why"] == why


def test_an_original_that_fails_to_start_is_withheld_from_that_person_alone(
    alice, bob, plex, film, monkeypatch, caplog
):
    asked = plex.request
    failing = {"left": 1}

    def request(method, url, **kwargs):
        params = kwargs.get("params") or {}
        if (
            urlsplit(url).path == f"{TRANSCODE}/start.m3u8"
            and "videoResolution" not in params
            and failing["left"]
        ):
            failing["left"] -= 1
            return FakeResponse(500)
        return asked(method, url, **kwargs)

    monkeypatch.setattr(plex, "request", request)

    with caplog.at_level(logging.INFO):
        first = _play(alice, "", plex, text=False)
    again = _play(alice, "", plex, text=False)
    other = _play(bob, "", plex, text=False)

    assert (first["quality"], first["original_why"]) == ("1080p-8000", "start_failed")
    assert (again["quality"], again["original_why"]) == ("1080p-8000", "start_failed")
    assert (other["quality"], other["original_why"]) == ("original", None)
    said = [r.getMessage() for r in caplog.records if "did not start" in r.getMessage()]
    assert said and "Plex answered HTTP 500" in said[0]
