"""Reduce loud sounds in the TV's Settings (static/js/tv/settings.js): a server that cannot level, and its words."""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.web.test_tv_people_app import _run


def test_on_a_server_that_cannot_level_the_tv_switch_is_off_says_why_and_sends_nothing() -> None:
    out = _run("settingsLoudUnavailable")
    assert (out["checked"], out["disabled"]) == ("false", "true")
    assert out["note"] == "Not available on this server"
    assert out["sent"] == 0


def test_the_tv_and_the_audio_sheet_describe_reduce_loud_sounds_in_the_same_words() -> None:
    js = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/js"
    described = re.compile(r"Reduce loud sounds',\s*(?:sub|note):\s*'([^']+)'")
    tv = described.findall((js / "tv/settings.js").read_text(encoding="utf-8"))
    sheet = described.findall((js / "watch/tracks.js").read_text(encoding="utf-8"))
    assert len(tv) == len(sheet) == 1
    assert tv == sheet
