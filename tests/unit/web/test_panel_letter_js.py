"""The next weekly email, drawn inside the panel without a frame."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_letter_harness.js"


def _run(**args: Any) -> Any:
    return run_harness(HARNESS, "draw", json.dumps(args))


def test_the_small_picture_of_the_mail_keeps_its_own_rules_as_a_sheet_and_is_inert() -> None:
    out = _run(viewport=1800, room=268, button=True)

    # the header lets no <style> element in, so none may reach the page
    assert out["sheet"].endswith(".pg{color:red}\n.cd{}")
    assert out["text"] == "Monsoon Hotel"
    assert out["body"] == ["pg", "margin:0"]
    assert out["inert"] is True


def test_the_mail_on_its_own_page_can_be_read_and_its_links_lead_nowhere() -> None:
    out = _run(viewport=1800, room=600)

    assert out["inert"] is False
    assert out["links"] == 0


def test_the_mail_is_scaled_into_a_small_box_and_left_to_its_own_layout_on_a_phone() -> None:
    small = _run(viewport=1800, room=272)
    assert (small["width"], small["zoom"]) == ("544px", "0.5")

    phone = _run(viewport=390, room=358)
    assert (phone["width"], phone["zoom"]) == ("", "")
