"""The AI budget's pop-up script, run under node over the notice the page carries."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "ai_budget_harness.js"


_run = partial(run_harness, HARNESS, timeout=60)


def test_the_pop_up_leads_to_settings_from_anywhere_else() -> None:
    out = _run("elsewhere")
    assert [t["action"] for t in out["toasts"]] == ["View in Settings"]
    assert out["went"] == ["settings/ai"]


def test_no_pop_up_covers_settings_with_a_way_to_settings() -> None:
    out = _run("inSettings")
    assert out == {"toasts": [], "posts": [], "went": []}
