"""The title overlay following what changes around it: a refused lookup, a downloader slow
to answer, run under node against the fake DOM."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "watch_detail_follow_harness.js"


def _run(scenario: str) -> dict:
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_refused_lookup_says_there_are_too_many_not_that_something_broke() -> None:
    out = _run("tooMany")
    assert out["why"] == "Too many lookups for now. Try again in a while."
    assert out["retry"] is True


def test_nothing_is_asked_for_until_the_server_has_answered_and_it_is_read_again_till_then() -> (
    None
):
    out = _run("arrSlow")
    assert out["first"]["text"] == "Checking…" and out["first"]["disabled"]
    assert 2000 in out["waits"]
    # Still silent: the next read waits twice as long.
    assert out["second"]["disabled"]
    assert 4000 in out["waitsThen"] and 2000 not in out["waitsThen"]
    assert out["third"]["text"] == "Waiting its turn"
    assert out["asks"] == 3


def test_a_server_that_never_answers_is_read_a_few_times_and_then_get_is_offered() -> None:
    out = _run("arrSilent")
    assert out["beforeLast"]["disabled"]
    assert out["asks"] == 4
    assert out["primary"]["text"] == "Get this film" and not out["primary"]["disabled"]
    # Pressed, it asks as ever and its own error says what failed.
    assert out["posts"] == ["/api/search/download"]
    assert "Radarr did not answer" in out["error"]


def test_a_press_in_downloads_has_the_open_title_read_at_once_and_its_own_is_told_once() -> None:
    out = _run("pressedInDownloads")
    assert out["before"][1] == 0
    assert out["after"] == 1
    assert (out["heard"], out["own"]) == (["title"], 1), "its own telling does not come back to it"
