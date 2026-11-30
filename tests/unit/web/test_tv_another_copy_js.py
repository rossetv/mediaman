"""tv.js under node: another copy of a film whose Dolby Vision picture cannot play on the TV."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _copy(answer: str):
    result = run_node(
        HARNESS, "player", "anotherCopy", answer, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_tv_asks_first_and_back_puts_the_question_away_with_nothing_sent() -> None:
    out = _copy("ok")
    assert out["failed"]["says"].endswith("Back Get another copy")
    assert "deletes this copy" in out["failed"]["says"] and out["failed"]["held"] == "Back"
    assert out["asked"]["says"].startswith("Replace this copy?")
    # The safe answer has the focus, and Back is that answer.
    assert out["asked"]["held"] == "Cancel"
    assert out["cancelled"] == out["failed"]
    assert out["sent"] == [{}]


@pytest.mark.parametrize(
    ("answer", "said", "retry"),
    [
        ("ok", "Another copy is on its way", False),
        ("unreachable", "couldn’t reach Radarr or Sonarr. Nothing changed.", True),
        ("no_other_copy", "Nothing changed.", True),
        ("silent", "No answer came back", False),
    ],
)
def test_what_asking_came_to_is_said_on_the_tv(answer, said, retry) -> None:
    out = _copy(answer)
    assert out["asking"]["says"].startswith("Asking for another copy")
    assert said in out["said"]["says"] and out["said"]["held"] == "Back"
    assert out["said"]["says"].endswith("Try again") is retry


def test_a_copy_deleted_but_not_requested_is_asked_for_again_with_nothing_to_delete() -> None:
    out = _copy("removed_not_requested")
    assert "The old copy is deleted" in out["said"]["says"]
    assert out["sent"] == [{}, {"nothing_to_delete": True}]
    assert out["again"]["says"].startswith("Another copy is on its way")


def test_a_tv_with_nobody_chosen_sends_the_person_to_their_phone() -> None:
    out = _copy("nobody")["failed"]
    assert (
        "on your phone or laptop" in out["says"] and "Get another copy deletes" not in out["says"]
    )


def _wait(answer: str):
    result = run_node(
        HARNESS, "player", "anotherCopyWait", answer, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_search_that_takes_a_minute_is_waited_for() -> None:
    out = _wait("slow")
    assert "Asking for another copy" in out["minute"]
    assert "Another copy is on its way" in out["after"]


def test_no_answer_at_all_says_the_copy_may_still_be_on_its_way() -> None:
    out = _wait("never")
    assert "Asking for another copy" in out["minute"]
    assert "may still be on its way" in out["after"]


def test_back_while_asking_leaves_and_the_answer_comes_as_a_word_not_the_page_back() -> None:
    result = run_node(
        HARNESS, "player", "anotherCopyLeave", node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert "Asking for another copy" in out["asking"]
    assert out["stop"] == "stop" and "Asking" not in out["stopping"]
    assert "is ready" in out["left"] and out["after"] == out["left"]
    assert out["toast"] == "Another copy is on its way" and out["errors"] == []
