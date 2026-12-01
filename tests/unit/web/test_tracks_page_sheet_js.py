"""The Add a language sheet over a title's page marks the page while it is open, so that what
stands at the foot (the toasts) can make way, and unmarks it however it closes."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tracks_page_sheet_harness.js"


def test_the_page_is_marked_while_the_sheet_is_open_and_unmarked_however_it_closes() -> None:
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    for way, seen in json.loads(result.stdout).items():
        assert seen == {
            "before": False,
            "open": {"marked": True, "shown": True},
            "after": False,
            "closed": True,
        }, way
