"""A dialog of the TV app (static/js/tv/) never stays over a film, run under node beside the real tv.js."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_dialog_over_film_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("box", ["leave", "layer"])
@pytest.mark.parametrize("screen", ["film", "error", "next"])
def test_a_dialog_open_as_a_phone_plays_goes_and_back_after_the_film_asks_afresh(
    box, screen
) -> None:
    out = _run("over", box, screen)
    assert out["open"]["dialogs"] == 1
    assert out["playing"]["up"] is False
    assert (out["playing"]["dialogs"], out["playing"]["dims"]) == (0, 0)
    # The app comes back where it was before the dialog, with nothing over it.
    assert out["after"] == {
        "up": True,
        "shown": "idle",
        "dialogs": 0,
        "focused": "h2",
        "top": "home",
    }
    # One Back on Home asks to leave, as ever; Stay keeps the app, its focus where it was.
    assert out["asked"] == {"dialogs": 1, "focused": "Stay"}
    assert out["stayed"] == {"dialogs": 0, "up": True, "focused": "h2"}
    assert out["errors"] == []


def test_a_dialog_asked_for_while_a_film_plays_is_never_shown() -> None:
    out = _run("late")
    assert out["playing"] == {"up": False, "dialogs": 0}
    assert out["after"] == {"up": True, "dialogs": 0, "focused": "h1"}
    assert out["errors"] == []


def test_a_button_pressed_as_a_film_takes_the_tv_does_nothing_once_its_box_has_gone() -> None:
    out = _run("pressed")
    assert out["first"] == {"shown": "load", "asked": 1}
    assert out["went"] == 0
    assert out["after"] == {"up": True, "dialogs": 0, "dims": 0, "focused": "h1"}
    assert out["errors"] == []


def test_a_dialog_is_drawn_in_its_first_state_and_leaves_with_its_button_still_lit() -> None:
    out = _run("exit")
    assert out["open"] == {"drawn": ["tvx-dim is-in"], "rests": "tvx-dim"}
    assert out["going"] == {"dim": "tvx-dim is-out", "lit": "Go", "ring": 0}
    assert out["gone"] is True and out["errors"] == []
