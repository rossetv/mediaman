"""tv.js and its Audio & subtitles panel under node: the quality of what plays, picked on the TV."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"
QUALITIES = [
    # A word joiner after the hyphen: "Wi-Fi" never breaks across two lines.
    "AutomaticConverted, smoother on weak Wi-\u2060Fi",
    "1080p8 Mbps",
    "720p4 Mbps",
    "480p1.5 Mbps",
]


def _pick(how: str):
    result = run_node(
        HARNESS, "player", "pickQuality", how, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    ("how", "original"),
    [
        ("plain", "OriginalAs it is, where the TV plays it"),
        ("converted", "OriginalPlays as Automatic on this TV"),
        ("unlevelled", "OriginalCan’t level its sound: turn off Reduce loud sounds"),
    ],
)
def test_the_panel_offers_the_remotes_qualities_and_sends_the_one_picked(how, original) -> None:
    out = _pick(how)
    assert out["wide"] == "tk tk-wide"
    assert out["opened"] == ["tk-o on " + original] + ["tk-o " + q for q in QUALITIES]
    assert out["moved"][1] == "tk-o f " + QUALITIES[0]
    assert out["sent"] == [{"play_id": "p1", "quality": "auto"}] and out["gone"]


def test_a_film_with_no_tracks_to_choose_still_offers_its_quality() -> None:
    out = _pick("bare")
    assert "Audio & subtitles" in out["offered"]
    # The focus starts on the quality it plays at.
    assert out["opened"][-1] == "tk-o on f 480p1.5 Mbps"
    assert out["sent"] == [{"play_id": "p1", "quality": "medium"}]
