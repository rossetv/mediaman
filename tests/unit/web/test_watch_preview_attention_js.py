"""A preview whose download Radarr or Sonarr will not import, run under node against a fake DOM."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_preview_attention_harness.js"


def test_a_download_that_needs_attention_says_so_and_offers_no_download() -> None:
    result = run_node(HARNESS, "saysItNeedsAttention")
    assert result.returncode == 0, result.stderr

    assert json.loads(result.stdout) == {
        "film": ["Needs attention", "true"],
        "show": ["Needs attention", "true"],
    }


def test_a_download_all_in_is_importing_by_the_shared_rule() -> None:
    result = run_node(HARNESS, "importing")
    assert result.returncode == 0, result.stderr

    assert json.loads(result.stdout) == "Importing"
