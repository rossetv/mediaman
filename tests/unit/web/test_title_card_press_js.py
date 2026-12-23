"""What a press on an admin's card of a title's page does once it is answered, undone or refused
(static/js/title/manage.js, sheet.js, watch/admin.js), under node."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "title_card_press_harness.js"


def _run(scenario: str):
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_film_deleted_after_the_password_has_its_page_read_again() -> None:
    assert _run("filmDeletedWithThePassword") == {
        "before": 0,
        "refreshed": 1,
        "sent": 2,
        "toasts": ["Gone"],
    }


def test_a_keep_looking_that_could_not_be_turned_off_is_on_again_and_says_why() -> None:
    assert _run("keepLookingNotStopped") == {
        "off": "false",
        "after": "true",
        "toasts": ["The download engine is starting."],
        "refreshed": 0,
    }


def test_undo_of_a_quality_shows_the_old_one_on_the_card_again() -> None:
    out = _run("qualityUndone")
    assert out["set"] == "Quality4K"
    assert out["before"] != out["set"]
    assert out["after"] == out["before"]


def test_a_question_gives_the_focus_back_to_its_button_as_drawn_since() -> None:
    assert _run("openerDrawnAnew") == {"replaced": True, "onIt": True, "sent": []}
