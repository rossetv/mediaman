"""Titles on the Asked row still downloading, one Radarr or Sonarr will not import among them,
run under node."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_asked_attention_harness.js"


def test_a_download_that_needs_attention_is_said_on_the_asked_row_s_way_line() -> None:
    result = run_node(HARNESS, "needsAttention")
    assert result.returncode == 0, result.stderr

    assert json.loads(result.stdout) == {
        "said": "2 on their way, 1 needs attention, see Downloading",
        "warn": ["1 needs attention"],
        "cards": 0,
    }


def test_a_download_all_in_is_on_its_way_with_nothing_to_fix() -> None:
    result = run_node(HARNESS, "importing")
    assert result.returncode == 0, result.stderr

    assert json.loads(result.stdout) == {
        "said": "1 on its way, see Downloading",
        "warn": [],
        "cards": 0,
    }
