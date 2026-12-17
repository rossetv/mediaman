"""The AI budget's pop-up script, run under node over the notice the page carries."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "ai_budget_harness.js"


def _run(scenario: str) -> Any:
    result = run_node(HARNESS, scenario, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_pop_up_leads_to_settings_from_anywhere_else() -> None:
    out = _run("elsewhere")
    assert [t["action"] for t in out["toasts"]] == ["View in Settings"]


def test_no_pop_up_covers_settings_with_a_way_to_settings() -> None:
    out = _run("inSettings")
    assert out == {"toasts": [], "posts": []}
