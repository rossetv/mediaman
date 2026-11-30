"""The TV app's top bar and pointer tip (static/js/tv/shell.js), run beside the real tv.js under
node, against a fake TV browser."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_shell_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(HARNESS, scenario, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("typed", ["", "1"])
@pytest.mark.parametrize("code", ["27", "8", "461", "10009"])
def test_back_from_search_leaves_the_focus_drawn_on_its_tab_and_down_goes_on_to_home(
    code, typed
) -> None:
    out = _run("backFromSearch", code, typed)
    assert out["onSearch"] == "search"
    assert out["back"] == {"top": "home", "focused": "tva-search", "drawn": True, "lit": False}
    assert out["down"] == "h1"
    assert out["errors"] == []


def test_a_new_screen_opened_while_the_tip_is_new_leaves_it_up_and_one_after_puts_it_away() -> None:
    out = _run("tipCarried")
    assert out["shown"] == 1
    assert out["early"] == {"top": "detail", "tips": 1}
    assert out["later"] == {"top": "home", "tips": 0}
    assert out["errors"] == []
