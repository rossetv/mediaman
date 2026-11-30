"""A collection film whose download Radarr or Sonarr will not import, run under node."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_collection_attention_harness.js"


def test_a_film_whose_download_needs_attention_counts_as_asked_for_not_in_the_library() -> None:
    result = run_node(HARNESS, "needsAttention")
    assert result.returncode == 0, result.stderr

    out = json.loads(result.stdout)
    assert out["name"] == "The Saga · 7 films · 1 in the library"
    assert "Already asked for: Film 3, Film 5" in out["out"]
