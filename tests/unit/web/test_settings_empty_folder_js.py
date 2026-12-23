"""An empty library folder on Quality & Files (static/js/settings/files/folders.js)."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "settings_empty_folder_harness.js"


def test_a_folder_mediaman_cannot_write_to_is_said_so_with_a_way_to_try_again():
    result = run_node(HARNESS, "unwritable")
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)

    assert "can’t write to this folder. Check its permissions" in seen["asked"]
    assert "Try again" in seen["asked"] and "Is its disk connected?" not in seen["asked"]
    assert seen["calls"] == [["POST", "/api/engine/roots/4/connected"]]


def test_an_empty_folder_is_asked_about_and_the_yes_is_sent():
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)

    assert "Is its disk connected?" in seen["asked"]
    assert "Plex still lists 3 titles in this folder." in seen["asked"]
    # On its own, for the page to put at its top, and open while it waits.
    assert seen["before"] == {"shut": False, "inTheBlock": False}
    assert seen["calls"] == [["POST", "/api/engine/roots/4/connected"]]
    # It folds away with its words still in it, so what is below does not jump.
    assert seen["shut"] and "Is its disk connected?" in seen["left"]
    # The yes is confirmed, and the keyboard stays where the question was.
    assert len(seen["told"]) == 1 and "/media/films" in seen["told"][0]
    assert seen["focused"]
