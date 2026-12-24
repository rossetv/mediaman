"""The TV app's Settings and Who's watching when the server fails an answer they ask for
(static/js/tv/settings.js, people.js), under node against a fake server."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_people_refresh_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_failed_first_read_of_the_switches_is_asked_again_without_a_word() -> None:
    out = _run("settingsReadRetries")
    assert out["first"] == {"posts": 1, "waiting": [True, True, True]}
    assert out["posts"] == 3
    assert (out["checked"], out["waiting"]) == (["true", "false", "true"], [False, False, False])
    assert "Couldn’t load" not in out["said"] and out["toast"] == ""


def test_when_the_switches_cannot_be_read_they_say_so_and_a_press_asks_again() -> None:
    out = _run("settingsReadFails")
    assert out["failed"]["posts"] == 3
    assert out["failed"]["said"].count("Couldn’t load") == 3
    # It stops asking by itself.
    assert out["stops"] == 3
    assert out["posts"] == 4
    assert (out["checked"], out["waiting"]) == (["true", "false", "true"], [False, False, False])
    assert "Couldn’t load" not in out["said"]


def test_a_failed_refresh_of_the_people_leaves_the_list_on_settings_drawn() -> None:
    out = _run("settingsKeepsPeople")
    assert out["before"] == ["amy", "bob"]
    assert out["after"] == ["amy", "bob"]
    assert out["swap"] is None


def test_a_failed_refresh_leaves_the_faces_and_the_focus_on_whos_watching_and_asks_again() -> None:
    out = _run("whoKeepsFaces")
    assert out["first"] == {"top": "who", "picks": ["amy", "bob"], "focused": "amy"}
    later = out["later"]
    assert (later["picks"], later["focused"], later["retried"]) == (["amy", "bob"], "bob", True)
    assert "answering" not in later["said"]
    assert (out["healed"], out["focused"]) == (["amy", "bob", "cy"], "bob")


def test_with_nobody_known_whos_watching_says_the_server_is_not_answering_then_draws_them() -> None:
    out = _run("nothingKnown")
    assert "mediaman didn’t answer. Trying again by itself." in out["said"]
    assert out["retried"] is True
    assert out["picks"] == ["amy", "bob"]


@pytest.mark.parametrize("which", ["same", "other"])
def test_a_switchs_answer_that_comes_after_a_later_press_never_turns_a_switch_back(
    which: str,
) -> None:
    out = _run("settingsCrossed", which)
    assert out["shown"] == out["server"]
    assert "wasn’t saved" not in out["toast"]


def test_a_press_that_failed_after_a_later_press_on_another_switch_says_so() -> None:
    out = _run("settingsCrossed", "failed")
    assert out["shown"] == out["server"] == {"auto_skip": True, "reduce_loud": True}
    assert "wasn’t saved" in out["toast"]
