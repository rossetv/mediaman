"""The header's Downloads control, the home page's row and the Downloads panel tell of the same
titles in the same words: run under node against a fake DOM, over made-up answers."""

from __future__ import annotations

import json
import subprocess
from functools import cache
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "downloads_header_harness.js"

# What the header and a card have no room for in full.
_IN_FULL = {"Finding…": "Finding it…"}


@cache
def _run(scenario: str) -> dict:
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _word(short: str) -> str:
    word = short.split(" ready · ")[-1]
    return _IN_FULL.get(word, word)


def test_header_card_and_panel_say_the_same_word_of_the_same_title() -> None:
    moments = _run("moments")
    assert len(moments) == 32
    assert moments["one member"]["went"] == ["downloads"]
    cards = heads = 0
    for name, seen in moments.items():
        states = {key: state for key, state, _ in seen["states"]}
        for key, line in seen["cards"].items():
            # A poster looked for says when, and its heading says why.
            if key in seen["rows"] and states.get(key) not in ("looking", "later"):
                assert _word(line) == seen["rows"][key], (name, key)
                cards += 1
        coming = [key for key, state, _ in seen["states"] if state not in ("looking", "later")]
        if seen["header"]["mode"] == "on":
            assert _word(seen["header"]["word"]) == seen["rows"][coming[0]], name
            heads += 1
    # Not passed by comparing nothing.
    assert cards > 20
    assert heads > 10


def test_the_header_tells_how_many_and_the_soonest_in_full() -> None:
    header = _run("moments")["three admin"]["header"]
    assert header == {
        "mode": "on",
        "word": "Almost ready",
        "n": "3",
        "label": "Downloads. 3 coming, the soonest: Almost ready",
    }
    one = _run("moments")["one member"]["header"]
    assert (one["word"], one["n"]) == ("12 min", "")
    assert one["label"] == "Downloads. The Lantern Coast: 12 minutes"


def test_the_header_rests_over_what_comes_by_itself_or_is_only_looked_for() -> None:
    moments = _run("moments")
    rest = {"mode": "", "word": "", "n": "", "label": "Downloads"}
    for name in ("fix admin", "looking admin", "broken member", "empty admin", "out admin"):
        assert moments[name]["header"] == rest, name


def test_the_header_says_that_everything_is_stopped_or_that_mediaman_is_not_there() -> None:
    moments = _run("moments")
    assert moments["disk admin"]["header"] == {
        "mode": "stopped",
        "word": "On hold",
        "n": "",
        "label": "Downloads. On hold, 2 waiting",
    }
    assert moments["away member"]["header"] == {
        "mode": "off",
        "word": "Offline",
        "n": "",
        "label": "Downloads. mediaman can’t be reached",
    }


def test_a_show_that_comes_only_partly_is_not_said_to_be_plainly_ready() -> None:
    out = _run("partly_ready")
    assert out["toasts"] == ["Small Hours: 3 of 6 ready"]
    assert out["header"]["label"] == "Downloads. Small Hours: 3 of 6 ready"


def test_one_of_their_own_that_comes_is_ready_for_a_moment_while_the_panel_is_shut() -> None:
    out = _run("ready")
    assert out["shut"] == {
        "mode": "ready",
        "word": "Ready",
        "n": "",
        "label": "Downloads. Film a is ready",
    }
    assert out["after"]["mode"] == ""
    # With the panel open it says it itself.
    assert out["open"]["mode"] == ""
    assert out["toasts"] == ["Film a is ready"]
