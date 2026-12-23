"""What a title's page says while the downloader is out or has no room
(static/js/title/words.js), over made-up answers, under node."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "title_words_harness.js"
TITLES = json.loads((Path(__file__).parent / "js" / "title_fixtures.json").read_text())["titles"]


def _said(name: str, admin: bool, outage: str | None) -> tuple[str, str]:
    """The button's mode and the line under it of the made-up title *name*."""
    d, now = TITLES[name]["d"], copy.deepcopy(TITLES[name]["now"])
    now["outage"] = outage
    result = run_node(HARNESS, json.dumps([["stand", d, now, admin], ["line", d, now, admin]]))
    assert result.returncode == 0, result.stderr
    button, line = json.loads(result.stdout)
    return button["mode"], line["text"] if line else ""


def test_a_download_program_that_does_not_answer_is_said_of_what_waits_on_it() -> None:
    assert _said("ttl_coming", True, "client") == (
        "way",
        "Nothing is moving. The download program isn’t answering.",
    )
    # A viewer is told no more than that downloads are not available.
    assert _said("ttl_coming", False, "unavailable") == (
        "way",
        "Downloads aren’t available right now. Nothing is lost. They go on once downloads are back.",
    )


def test_a_film_not_asked_for_can_be_asked_for_while_the_download_program_is_out() -> None:
    mode, line = _said("ttl_none", True, "client")
    assert mode == "get"
    assert "Nothing is moving" not in line


def test_a_viewer_can_ask_while_nothing_moves_and_is_told_that_it_waits() -> None:
    mode, line = _said("ttl_none", False, "waiting")
    assert (mode, "Nothing is moving" in line) == ("get", False)
    assert _said("ttl_coming", False, "waiting") == (
        "way",
        "Nothing is moving right now. You can still ask for things. "
        "They come once downloads go on.",
    )


def test_nothing_can_be_asked_for_while_mediaman_s_downloader_is_out() -> None:
    assert _said("ttl_none", True, "engine") == (
        "off",
        "Nothing is moving. mediaman’s downloader isn’t answering.",
    )


def test_a_film_waiting_for_room_says_it_needs_nobody() -> None:
    assert _said("ttl_room", False, None) == (
        "way",
        "It carries on by itself as soon as there is room.",
    )
