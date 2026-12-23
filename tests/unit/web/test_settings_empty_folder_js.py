"""An empty library folder on Quality & Files (static/js/settings/files/folders.js)."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "settings_empty_folder_harness.js"


def test_an_empty_folder_is_asked_about_and_the_yes_is_sent():
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)

    assert "Is its disk connected?" in seen["asked"]
    assert seen["calls"] == [["POST", "/api/engine/roots/4/connected"]]
    assert not seen["stillAsks"]
    # The yes is confirmed, and the keyboard stays by the folder.
    assert len(seen["told"]) == 1 and "/media/films" in seen["told"][0]
    assert seen["focused"] == "stxf-pick"
