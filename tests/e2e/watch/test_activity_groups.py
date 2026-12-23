"""Activity over every state the stand-in has: a title stands in one line at a time, but for what
moves, which is said besides."""

from __future__ import annotations

from typing import Any

import pytest

from tests.e2e.watch import states
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def _in_two(lines: list[dict[str, Any]]) -> dict[str, list[str]]:
    """The titles listed in one of *lines* that another of them says as well."""
    found = {}
    for entry in (e for e in lines if e["to"] == "downloads"):
        for title in entry["names"]:
            also = [
                e["id"]
                for e in lines
                if e is not entry and title in " ".join([e["title"] or "", e["why"], *e["names"]])
            ]
            if also:
                found[title] = [entry["id"], *also]
    return found


def test_no_title_stands_in_two_lines_at_once_whatever_the_state(watch_app: WatchApp) -> None:
    twice, counted, by_a_disk = {}, 0, 0
    for state in (s for s in states.STATES if s not in states.FRESH):
        watch_app.state(state)
        said = watch_app.get_json("/api/activity", who="amy")
        lines = said["needs"] + said["now"]
        listed = [e for e in lines if e["to"] == "downloads" and e["names"]]
        counted += sum(len(e["names"]) for e in listed)
        by_a_disk += sum(e["kind"] == "disk" and e["title"] is not None for e in lines)
        # What moves is named though it needs an answer, or room, but not as looked for too.
        still = [e for e in lines if not (e["kind"] == "downloading" and e.get("live"))]
        for some in (still, [e for e in listed if e in said["now"]]):
            twice |= {(state, title): where for title, where in _in_two(some).items()}

    assert twice == {}
    # There were titles on their way, and disks that hold some up, to tell of.
    assert counted and by_a_disk
