"""Whether this server can reduce loud sounds reaches the TV's Settings."""

# The fixtures of test_tv_device_app are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

import pytest

from mediaman.domain.library.metadata import plex_stream
from tests.unit.web.test_tv import clock, lookups, person, plex  # noqa: F401
from tests.unit.web.test_tv_device_app import amy, app, bob, home, tv  # noqa: F401


@pytest.mark.parametrize("available", [True, False])
def test_the_tv_settings_say_whether_loud_sounds_can_be_reduced(tv, home, monkeypatch, available):
    monkeypatch.setattr(plex_stream, "loud_available", lambda: available)
    assert tv.post("settings", {}).json()["loud_available"] is available


@pytest.mark.parametrize("available", [True, False])
def test_what_the_tv_plays_says_whether_loud_sounds_can_be_reduced(
    tv, home, monkeypatch, available
):
    monkeypatch.setattr(plex_stream, "loud_available", lambda: available)
    tv.post("play", {"rating_key": "101"})
    assert tv.poll("playing", 300)["play"]["loud_available"] is available
