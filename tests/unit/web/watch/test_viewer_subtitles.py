"""A viewer account plays with drawn subtitles: the route that serves them is theirs, for their own stream."""

# ruff: noqa: F811

from __future__ import annotations

import pytest

from mediaman.config import Config
from mediaman.main import create_app
from mediaman.platform.db import set_connection
from tests.unit.web.watch.test_watch_stream_api import PLEX_URL, TOKEN, clock, plex  # noqa: F401
from tests.unit.web.watch.test_watch_text_subtitles import (  # noqa: F401
    AUDIO,
    FORCED_SRT,
    ffmpeg,
    film,
    video,
)


@pytest.fixture
def real_app(conn, secret_key, plex, film, ffmpeg):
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
    set_connection(conn)
    application = create_app()
    application.state.config = Config(secret_key=secret_key)
    application.state.db = conn
    return application


def test_a_viewer_gets_the_cues_of_their_own_stream_and_no_one_elses(
    real_app, conn, viewer_client, plex
):
    plex.streams = AUDIO + FORCED_SRT
    mine = viewer_client(real_app, conn, username="mine")
    other = viewer_client(real_app, conn, username="other")
    started = mine.post(
        "/api/watch/stream",
        json={"rating_key": "400", "quality": "original", "text_subtitles": True},
        headers={"Origin": "http://testserver"},
    )
    assert started.status_code == 200, started.text
    answer = started.json()

    got = mine.get(answer["subtitle_vtt"], params={"from": 420})

    assert got.status_code == 200
    assert "In it." in got.text
    assert other.get(answer["subtitle_vtt"]).status_code == 410
