"""The badge of a Watch card whose download Radarr or Sonarr will not import, run under node."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_browse_attention_harness.js"


def test_a_download_that_needs_attention_is_badged_in_the_queued_look() -> None:
    result = run_node(HARNESS, "needsAttention")
    assert result.returncode == 0, result.stderr

    text, classes = json.loads(result.stdout)
    assert text == "Needs attention"
    assert "watch-badge--queued" in classes.split()


def test_a_download_all_in_is_badged_importing_by_the_shared_rule() -> None:
    result = run_node(HARNESS, "importing")
    assert result.returncode == 0, result.stderr

    assert json.loads(result.stdout) == "Nearly there"
