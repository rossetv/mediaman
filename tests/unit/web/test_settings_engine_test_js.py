"""The Engine section's held downloads and test run, run under node against a small fake DOM."""

from __future__ import annotations

from tests.unit.web.test_settings_engine_indexers_js import _run


def test_held_downloads_are_said_by_title_with_a_way_to_downloads() -> None:
    assert _run("heldDownloads") == {
        "lines": [
            "S06E01, S06E04 and 3 more of Example Show: no room",
            "S01E01 and S01E02 of Another Show: no room",
            "Example Film: no folder",
        ],
        "link": "/downloads",
    }


def test_a_refused_start_clears_the_steps_of_the_run_before() -> None:
    got = _run("refusedStart")
    assert got["before"] == 1
    assert got["after"] == 0 and got["hidden"] is True
    assert got["said"] == "No download client is on."
