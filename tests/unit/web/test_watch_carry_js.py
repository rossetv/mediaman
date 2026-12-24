"""How a preview becomes its title's page under a scroll, run under node against a fake DOM."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "watch_carry_harness.js"


_run = partial(run_harness, HARNESS)


def test_a_staging_that_fails_part_way_leaves_the_page_as_it_was() -> None:
    assert _run("throwsAfterStaging") == {
        "threw": True,
        "carried": False,
        "cardCarried": False,
        "ghost": 0,
        "plate": 0,
        "shade": 0,
        "title": "Fieldwork One",
        "words": 0,
    }


def test_the_words_carried_into_the_sheet_have_a_thumb_mask_of_their_own() -> None:
    out = _run("ghostMask")
    assert len(set(out["ids"])) == len(out["ids"]) == 2
    assert out["ref"] == f"url(#{out['own']})"


def test_the_admins_card_and_the_cards_line_are_carried_with_the_rest() -> None:
    assert _run("adminCard") == {"aside": True, "line": True}
