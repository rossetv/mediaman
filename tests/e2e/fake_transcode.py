"""Plex's transcoder as the stand-in servers answer it: a stream's start and its playlists, over
one three-second film segment."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

import requests

from tests.e2e import server as base

TRANSCODE = "/video/:/transcode/universal"
# Three seconds of H.264 and AAC in MPEG-TS, the film's one segment. Its audio and video start on
# the same timestamp: a gap at the start made hls.js before 1.6.18 seek over it, a seek Linux
# WebKit's GStreamer media can leave unfinished, so the film never plays.
FILM_TS = Path(__file__).with_name("film.ts")


def answer(url: str, params: Mapping[str, str] | None, segments: int) -> requests.Response | None:
    """Plex's answer to *url* if it is the transcoder's, the film *segments* segments long."""
    path, xml = urlsplit(url).path, "application/xml"
    if path == f"{TRANSCODE}/decision":
        return base._answer(
            200,
            '<MediaContainer><Media selected="1">'
            '<Stream id="2" streamType="2" selected="1"/></Media></MediaContainer>',
            xml,
        )
    if path == f"{TRANSCODE}/start.m3u8":
        playlist = f"#EXTM3U\nsession/{(params or {}).get('session')}/base/index.m3u8"
        return base._answer(200, playlist, "application/vnd.apple.mpegurl")
    if path.endswith("/base/index.m3u8"):
        # The same segment, again and again after a break in the timeline, for a film that
        # plays on for as long as a test needs.
        parts = [
            f"{'#EXT-X-DISCONTINUITY' + chr(10) if n else ''}#EXTINF:3.0,\n{n:05d}.ts\n"
            for n in range(segments)
        ]
        playlist = "#EXTM3U\n#EXT-X-TARGETDURATION:3\n" + "".join(parts) + "#EXT-X-ENDLIST\n"
        return base._answer(200, playlist, "application/vnd.apple.mpegurl")
    if path.endswith(".ts"):
        return base._answer(200, FILM_TS.read_bytes(), "video/mp2t")
    if "/:/timeline" in path or path.startswith(f"{TRANSCODE}/stop") or "/ping" in path:
        return base._answer(200, "<MediaContainer/>", xml)
    return None
