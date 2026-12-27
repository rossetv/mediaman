"""The sheet of a title's page and what it draws again in place (static/js/title/sheet.js), under
node."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "title_sheet_harness.js"


def _run() -> dict:
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_focus_goes_to_the_title_when_what_a_confirm_was_opened_from_is_drawn_away() -> None:
    out = _run()
    assert (out["page"], out["sheet"]) == ("the title", "On disk")


def test_a_quiet_view_has_no_close_button_and_is_painted_over_in_place() -> None:
    assert _run()["quiet"] == {"painted": 2, "same": True, "buttons": 0, "named": "Seasons"}
