"""The sheet of a title's page and what it draws again in place (static/js/title/sheet.js), under
node."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "title_sheet_harness.js"


def test_focus_goes_to_the_title_when_what_a_confirm_was_opened_from_is_drawn_away() -> None:
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"page": "the title", "sheet": "On disk"}
