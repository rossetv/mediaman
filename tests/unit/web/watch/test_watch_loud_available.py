"""Whether this server can reduce loud sounds reaches the player and the remote with the
person's settings."""

from __future__ import annotations

import pytest

from mediaman.domain.library.metadata import plex_stream
from tests.unit.web.watch.test_watch_tracks_api import alice, app  # noqa: F401


@pytest.mark.parametrize("available", [True, False])
def test_the_settings_and_a_title_s_tracks_say_whether_loud_sounds_can_be_reduced(
    alice,  # noqa: F811
    monkeypatch,
    available,
):
    monkeypatch.setattr(plex_stream, "loud_available", lambda: available)

    playback = alice.get("/api/account/playback").json()
    saved = alice.put("/api/account/playback", json={"auto_skip": False}).json()
    tracks = alice.get("/api/watch/tracks/201").json()

    assert playback["loud_available"] is available
    assert saved["loud_available"] is available
    assert tracks["defaults"]["loud_available"] is available
