"""What Downloads says of a disk that a title waits for."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node


def test_a_waiting_title_says_of_its_disk_what_disk_space_says_of_it() -> None:
    ran = run_node(Path(__file__).parent / "js" / "downloads_room_harness.js")

    assert ran.returncode == 0, ran.stderr
    said = json.loads(ran.stdout)
    assert "Films 30 GB available of 4000 GB" in said
