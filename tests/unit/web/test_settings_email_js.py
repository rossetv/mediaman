"""Settings > Email says when the next weekly email goes, what it lacks and who gets it.

The real script runs under node against a small fake DOM, at Saturday 12 December 2026.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

_run = partial(run_harness, Path(__file__).parent / "js" / "settings_email_harness.js")


def test_who_gets_it_lists_every_user_and_why_one_does_not() -> None:
    out = _run("everyone")

    assert out["people"] == [
        ["amy", "amy@example.com", "Gets it"],
        ["bob", "bob@example.com", "Turned off"],
        ["cy", "No address", "Doesn’t get it"],
        ["dee", "Shares amy’s address", "Gets it"],
    ]
    assert out["count"] == 1


def test_a_list_of_people_that_could_not_load_says_so_and_loads_on_try_again() -> None:
    out = _run("peopleFail")

    assert "Couldn’t load who gets it." in out["failed"]
    assert out["retried"] == [["amy", "No address", "Doesn’t get it"]]


def test_the_next_date_follows_the_saved_day_and_not_the_one_being_chosen() -> None:
    out = _run("schedule")

    assert out["loaded"] == "Monday 14 December, 09:00"
    assert out["standing"]["date"] == "14\u00a0Dec"
    assert out["typed"] == out["loaded"]
    assert out["saved"] == "Thursday 17 December, 09:00"
    # told when it changes, and only then
    assert out["told"] == ["Monday", "Monday", "Thursday"]
    assert out["several"] == "Mon, Thu, 09:00"


def test_an_email_that_cannot_be_sent_yet_links_to_what_it_lacks() -> None:
    out = _run("lacking")

    assert out["mail"] == {
        "head": "Not set up",
        "to": "#intg-email",
        "say": "Set up email",
        "goes": False,
    }
    assert out["address"] == {
        "head": "Not set up",
        "to": "#setg-connections",
        "say": "Add a Web address",
        "goes": False,
    }
