"""Activity over every state the stand-in has: a title stands in one line at a time."""

from __future__ import annotations

import pytest

from tests.e2e.watch import states
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def test_no_title_stands_in_two_lines_at_once_whatever_the_state(watch_app: WatchApp) -> None:
    twice, counted, by_a_disk = {}, 0, 0
    for state in (s for s in states.STATES if s not in states.FRESH):
        watch_app.state(state)
        said = watch_app.get_json("/api/activity", who="amy")
        lines = said["needs"] + said["now"]
        listed = [e for e in lines if e["to"] == "downloads" and e["names"]]
        counted += sum(len(e["names"]) for e in listed)
        by_a_disk += sum(e["kind"] == "disk" and e["title"] is not None for e in lines)
        for entry in listed:
            for title in entry["names"]:
                also = [
                    e["id"]
                    for e in lines
                    if e is not entry
                    and title in " ".join([e["title"] or "", e["why"], *e["names"]])
                ]
                if also:
                    twice[state, title] = [entry["id"], *also]

    assert twice == {}
    # There were titles on their way, and disks that hold some up, to tell of.
    assert counted and by_a_disk
