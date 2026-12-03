"""MM.api.messageOf on the bodies a failed request can carry."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).parent / "js" / "api_message_harness.js"


def _message(body: dict) -> str:
    out = subprocess.run(
        ["node", str(HARNESS), json.dumps(body)], capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout)


@pytest.mark.parametrize(
    ("body", "said"),
    [
        ({"message": "Too many."}, "Too many."),
        ({"detail": "Not allowed here."}, "Not allowed here."),
        (
            {"detail": [{"loc": ["body", "tmdb_id"], "msg": "field required", "type": "missing"}]},
            "FALLBACK",
        ),
        ({"detail": ""}, "FALLBACK"),
        ({}, "FALLBACK"),
    ],
)
def test_a_failure_is_worded_from_its_message_or_a_plain_detail_never_a_list(body, said) -> None:
    assert _message(body) == said
