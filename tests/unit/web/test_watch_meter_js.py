"""The top bar's storage meter: what it says, and when it asks again."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "watch_meter_harness.js"
T = 1 << 40


def _stats(**over: Any) -> dict[str, Any]:
    storage = {
        "readable": True,
        "would_be": False,
        "level": "warn",
        "disks": [{}],
        "total_bytes": 16 * T,
        "free_bytes": 4 * T,
        "reclaimable_bytes": 6 * T,
        "available_bytes": 10 * T,
    }
    return {"storage": storage, "show_storage": True, "reading": False, "outdated": False, **over}


def _read(*answers: dict[str, Any] | None, waits: tuple[int, ...] = ()) -> list[dict[str, Any]]:
    args = json.dumps({"answers": list(answers), "waits": list(waits)})
    return run_harness(HARNESS, "read", args)


def test_the_meter_says_what_is_available_and_warns() -> None:
    (got,) = _read(_stats())

    assert got["busy"] is None
    assert got["text"] == "10 TB available"
    assert got["label"] == "Storage: 10 TB available of 16 TB: 4 TB free and 6 TB reclaimable"
    assert got["cls"] == "space-meter space-meter--warn"


def test_with_no_answer_it_says_so_and_asks_again_until_it_has_figures() -> None:
    first, later, after = _read(None, _stats(), waits=(2000, 60000))

    assert first["text"] == "Can’t load storage"
    assert later["text"] == "10 TB available"
    assert after["asks"] == later["asks"] == 2


def test_figures_being_read_are_asked_for_again() -> None:
    first, later = _read(_stats(reading=True), _stats(), waits=(2000,))

    assert (first["asks"], later["asks"]) == (1, 2)
