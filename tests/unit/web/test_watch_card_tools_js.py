"""watch/card-tools.js run under node against a fake DOM: Escape and a card's open levels, and lines
of words under a level's name."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "card_tools_escape_harness.js"
COVER = Path(__file__).parent / "js" / "card_tools_cover_harness.js"


def test_escape_shuts_the_levels_unless_a_layer_over_them_took_it() -> None:
    result = subprocess.run(["node", str(HARNESS)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["first"] == {"opened": True, "open": False, "taken": True}
    assert out["takenBefore"] == {"opened": True, "open": True, "taken": True}


def test_on_a_touch_screen_a_card_s_name_stands_over_its_buttons_for_sight_alone() -> None:
    result = subprocess.run(["node", str(COVER)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    named = json.loads(result.stdout)["named"]
    assert named == {"cls": "card-over__name", "says": "Fieldwork", "hidden": "true"}


def test_a_line_gives_way_to_a_level_s_name_only_where_its_words_reach_under_it() -> None:
    result = subprocess.run(["node", str(COVER)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["opened"] and out["shut"]
    assert out["lines"] == ["line-1"]
    # A name the page does not draw, too narrow for its words or too small a poster, covers nothing.
    assert out["invisible"] == out["undrawn"] == []
