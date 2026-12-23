"""One read serves two parts of a page that want the same figures at once (core/api.js)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).parent / "js" / "api_shared_reads_harness.js"


@pytest.fixture(scope="module")
def seen():
    result = subprocess.run(
        ["node", str(HARNESS)], capture_output=True, text=True, check=False, timeout=30
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_two_who_ask_at_once_are_answered_by_one_request(seen) -> None:
    assert seen["joinsAReadUnderWay"] == [1, 1, 1]
    assert seen["aPlainReadJoinsOneAskedAsRecent"] == 1


def test_an_answer_of_moments_ago_serves_only_who_asked_for_a_recent_one(seen) -> None:
    assert seen["takesAnAnswerOfMomentsAgoAndNoOlder"] == [1, 2]
    assert seen["aPlainReadNeverTakesAnAnswerAlreadyIn"] == 2
    assert seen["plainReadsStayApart"] == 2


def test_a_page_long_open_holds_only_so_many_answers(seen) -> None:
    # the newest is still there for the asking; the oldest of seventeen has gone
    assert seen["keepsOnlySoMany"] == [0, 1]


def test_after_a_write_or_a_failure_the_server_is_asked_again(seen) -> None:
    assert seen["asksAgainAfterAWrite"] == 3
    assert seen["asksAgainAfterAFailure"] == 2


def test_checking_a_connection_changes_nothing_so_the_read_is_still_shared(seen) -> None:
    assert seen["aConnectionCheckLeavesTheReads"] == 1
