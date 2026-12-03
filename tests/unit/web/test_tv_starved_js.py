"""tv.js under node: a picture that freezes again each time its stream is loaded anew, told apart
by what the video holds past where it stands: nothing, as when Plex stops sending, or more, as
when the picture itself does not play on."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_starved_harness.js"


def _run(what: str, held: str):
    result = run_node(HARNESS, what, held, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_an_original_starved_of_its_stream_is_started_again_as_it_is_never_converted() -> None:
    out = _run("original", "none")
    assert out["asks"] and not out["converted"] and out["kept"] is None
    assert out["waiting"].startswith("Plex stopped sending the picture")


def test_a_converted_stream_starved_of_its_stream_waits_on_rather_than_saying_it_cant_play() -> (
    None
):
    out = _run("converted", "none")
    assert out["erredAt"] is None or out["erredAt"] > 200
    assert out["waiting"].startswith("Plex stopped sending the picture") and out["kept"] is None


def test_a_stream_that_never_comes_back_ends_on_why_not_on_the_tvs_picture() -> None:
    out = _run("converted", "none")
    assert "This stopped coming" in out["ended"]
    assert "couldn’t get the rest of it from Plex" in out["ended"]
    assert "open the picture" not in out["ended"]


def test_a_converted_picture_that_freezes_with_more_of_it_in_hand_says_it_cant_play() -> None:
    out = _run("converted", "ahead")
    assert "open the picture" in out["ended"] and "stopped coming" not in out["ended"]


def test_an_original_that_freezes_with_more_of_it_in_hand_is_converted_for_this_play() -> None:
    out = _run("original", "ahead")
    assert out["converted"] and out["kept"] is None


@pytest.mark.parametrize(
    ("error", "title", "said"),
    [
        ("cut_off", "This stopped coming", "couldn’t get the rest of it from Plex"),
        ("not_coming", "This didn&rsquo;t start", "couldn’t get it from Plex"),
    ],
)
def test_a_tv_page_opened_again_says_why_a_play_was_given_up_on(error, title, said) -> None:
    says = _run("reloaded", error)["says"]
    assert title in says and said in says
    assert "open the picture" not in says and "can&rsquo;t play here" not in says
