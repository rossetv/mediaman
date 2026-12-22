"""title/more.js under node: what the More sheet says of another copy and of the languages, and
what it sends."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "title_more_harness.js"


def _run(scenario: str):
    result = run_node(HARNESS, scenario, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_another_copy_of_a_poor_file_is_sent_once_and_asked_after_only_while_seen() -> None:
    out = _run("poor")
    assert out["subs"] == ["English · no subtitles", "Get another copy"]
    # The words for a file that plays, not for one that cannot.
    assert "looks or sounds wrong" in out["offer"]
    assert "can’t play" not in out["offer"]
    # A press as the view comes is the row's second, not a yes; a double press sends once.
    assert out["tooSoon"] == 0
    assert out["sent"] == 1
    assert out["running"][0] == "Look for a copy"
    assert out["askedAfterShut"] == 0


def test_a_new_copy_that_did_not_play_either_may_be_asked_for_again() -> None:
    out = _run("done")
    assert "The new copy is in" in out["said"]
    assert out["sent"] == 1
    # The swap done before is not taken for the new one: the new one is shown and followed.
    assert len(out["running"]) == 3
    assert out["followed"] == 1


def test_a_title_swapped_as_often_as_allowed_offers_no_further_press() -> None:
    out = _run("spent")
    assert "replaced twice" in out["said"]
    assert not out["pressable"]


def test_the_languages_take_the_sheets_place_and_what_they_add_reaches_the_line() -> None:
    out = _run("languages")
    assert out["log"] == ["sheet closed", "chooser by the opener"]
    assert out["before"] == "English · no subtitles"
    assert out["after"] == "English · subtitles in English"


def test_a_season_has_its_languages_alone_for_all_its_episodes() -> None:
    out = _run("season")
    assert out["rows"] == ["Languages and subtitles"]
    assert out["lost"] == ["Not found in Plex."]
    # No copy is swapped for a season, so none is asked after.
    assert out["asked"] == 0
    assert out["log"] == ["sheet closed", "chooser by the opener"]
    assert out["given"] == {"name": "Season 3", "keys": ["42", "43"]}


def test_only_the_last_titles_opened_are_kept() -> None:
    assert _run("many") == {"kept": 60}
