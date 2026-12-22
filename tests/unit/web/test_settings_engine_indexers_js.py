"""The Indexers form's date field, run under node against a small fake DOM."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "settings_engine_harness.js"


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_clear_empties_the_expiry_date_without_focusing_it_and_so_opening_a_picker() -> None:
    assert _run("clearExpiry") == {"value": "", "dateFocused": False, "heldInForm": True}
