"""Activity's own reading (static/js/activity.js), run under node with a made-up server."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_HARNESS = Path(__file__).parent / "js" / "activity_harness.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_activity_is_read_again_once_mediaman_is_back_and_never_for_an_error_of_its_own() -> None:
    out = json.loads(subprocess.check_output(["node", str(_HARNESS)], text=True))

    again = {"reads": 2, "failed": 1, "waited": 1, "drawn": ["<new>"]}
    assert out["lost"] == out["proxy"] == again
    left = {"reads": 1, "failed": 0, "waited": 0, "drawn": []}
    assert out["own"] == out["broken"] == left
    # Shut meanwhile, nobody waits for it.
    assert out["hidden"] == left | {"failed": 1}
