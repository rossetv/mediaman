"""What a press on an admin's card of a title's page does once it is answered, undone or refused
(static/js/title/manage.js, sheet.js, watch/admin.js), under node."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "title_card_press_harness.js"


_run = partial(run_harness, HARNESS)


def test_a_film_deleted_after_the_password_has_its_page_read_again() -> None:
    assert _run("filmDeletedWithThePassword") == {
        "before": 0,
        "refreshed": 1,
        "sent": 2,
        "toasts": ["Gone"],
    }


def test_a_question_gives_the_focus_back_to_its_button_as_drawn_since() -> None:
    assert _run("openerDrawnAnew") == {"replaced": True, "onIt": True, "sent": []}
