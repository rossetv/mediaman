"""A title on the Asked row whose download Radarr or Sonarr will not import, run under node."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_asked_attention_harness.js"


def test_a_download_that_needs_attention_says_so_on_the_asked_row() -> None:
    result = run_node(HARNESS, "needsAttention")
    assert result.returncode == 0, result.stderr

    assert json.loads(result.stdout) == [
        ["Needs attention", "#i-triangle-exclamation"],
        ["Downloading", "#i-arrow-down"],
    ]


def test_a_download_all_in_says_importing_on_the_asked_row() -> None:
    result = run_node(HARNESS, "importing")
    assert result.returncode == 0, result.stderr

    assert json.loads(result.stdout) == [["Importing", "#i-arrow-down"]]
