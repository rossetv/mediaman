"""The panel's Disk space page: what typing shows, what a switch asks, and what stands where a disk
needs the person."""

from __future__ import annotations

import json
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_disk_harness.js"
TEMPLATE = (Path(__file__).parents[3] / "src/mediaman/web/templates/panes/_p_disk.html").read_text(
    encoding="utf-8"
)
G = 1 << 30
_VOID = {"input", "br", "img"}


class _Specs(HTMLParser):
    """The pane's markup as the ``[tag, attrs, *children]`` lists the fake page is built from."""

    def __init__(self) -> None:
        super().__init__()
        self.root: list[Any] = []
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node: list[Any] = [tag, {k: v or "" for k, v in attrs}]
        self.stack[-1].append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        if tag not in _VOID:
            self.stack.pop()


def _markup() -> list[Any]:
    specs = _Specs()
    specs.feed("".join(line.strip() for line in TEMPLATE.splitlines()))
    return specs.root


def _disk(key: str, **over: Any) -> dict[str, Any]:
    disk = {
        "key": key,
        "path": key.title(),
        "folders": [f"/media/{key}"],
        "readable": True,
        "state": "ok",
        "held_by": None,
        "total_bytes": 4000 * G,
        "free_bytes": 500 * G,
        "keep_free_bytes": 100 * G,
        "reclaimable_bytes": 1000 * G,
        "evictable_bytes": 1000 * G,
        "available_bytes": 1400 * G,
        "stays_bytes": 2500 * G,
        "kinds": {"movie": {"size_bytes": 3000 * G, "reclaimable_bytes": 1000 * G}},
    }
    return {**disk, **over}


def _stats(*disks: dict[str, Any], notices: Any = (), **more: Any) -> dict[str, Any]:
    disks = disks or (_disk("films"),)
    readable = [d for d in disks if d["readable"]]
    storage = {
        "configured": True,
        "readable": True,
        "would_be": False,
        "disks": list(disks),
        "kinds": {
            "movie": {
                "size_bytes": 3000 * G,
                "reclaimable_bytes": 1000 * G,
                "titles": 9,
                "disks": ["films"],
            },
        },
        **{
            f"{name}_bytes": sum(d[f"{name}_bytes"] for d in readable)
            for name in ("total", "free", "available", "reclaimable")
        },
    }
    return {
        "mode": "on",
        "storage": storage,
        "notices": list(notices),
        "last_evicted": None,
        **more,
    }


def _would(count: int = 4, **over: Any) -> dict[str, Any]:
    answer = {
        "known": True,
        "about": False,
        "count": count,
        "bytes": 96 * G,
        "today": {"count": count, "bytes": 96 * G},
        "titles": [{"title": t, "bytes": G} for t in ("Monsoon Hotel", "Neon Pastoral", "Opal")][
            :count
        ],
        "held": [],
    }
    return {**answer, **over}


def _title(name: str = "Monsoon Hotel") -> dict[str, Any]:
    return {
        "media_item_id": "7",
        "title": name,
        "show_title": None,
        "season_number": None,
        "kind": "movie",
        "size_bytes": 38 * G,
        "poster_url": "",
        "last_watched_at": None,
        "untouched_at": "2024-01-01T00:00:00+00:00",
    }


def _run(scenario: str, **given: Any) -> Any:
    values = {"eviction_mode": "on", "keep_free_gb": 20, **given.pop("values", {})}
    base: dict[str, Any] = {
        "markup": _markup(),
        "stored": values,
        "stats": [_stats()],
        "would": {"any": _would()},
        "line": {"disks": [{"key": "films", "titles": 9, "items": [_title()]}]},
    }
    return run_harness(HARNESS, scenario, json.dumps({**base, **given}))


def test_typing_asks_once_after_a_pause_and_says_which_titles_would_go() -> None:
    got = _run("typing")

    assert got["early"] == 0
    assert got["asks"] == [{"keep_free_gb": 40}]
    assert got["would"] == "Monsoon Hotel, Neon Pastoral and 2 more would go, 96 GB."
    assert got["save"] == "Save and evict 4"


def test_an_answer_spread_over_days_says_how_many_go_today() -> None:
    got = _run("typing", would={"any": _would(today={"count": 1, "bytes": G}, about=True)})

    assert got["would"].endswith("about 96 GB. 1 of them today.")
    assert got["save"] == "Save and evict about 4"


def test_an_answer_that_is_not_sure_says_it_cannot_tell_and_promises_no_number() -> None:
    got = _run("typing", would={"any": {"known": False, "reason": "A disk can’t be read."}})

    assert got["would"] == "mediaman can’t tell what would go. A disk can’t be read."
    assert got["save"] == "Save"


def test_an_answer_for_an_older_number_is_dropped() -> None:
    got = _run("stale", would={"30": _would(1), "40": _would(0), "any": _would()})

    assert got["would"] == "Nothing would go."


def test_save_after_the_answer_goes_without_a_second_question() -> None:
    got = _run("save", answered=True)

    assert got["asked"] == []
    assert got["puts"] == [{"keep_free_gb": 40}]
    assert got["said"] == ["Keeps 40 GB free on each disk"]


@pytest.mark.parametrize("way", ["switch", "library", "back"])
def test_the_button_says_what_would_go_anew_once_the_answer_may_be_old(way: str) -> None:
    got = _run("old", way=way, would={"any": _would(3)}, then=_would(40, titles=_would()["titles"]))

    assert got["first"] == "Save and evict 3"
    assert got["between"] == ["Save", ""]
    assert got["label"] == "Save and evict 40"
    assert got["asked"] == [] and got["saved"]


def test_save_asks_where_more_would_go_than_the_button_says() -> None:
    more = _would(40, titles=_would()["titles"])

    got = _run("old", way="meanwhile", would={"any": _would(3)}, then=more)

    assert got["label"] == "Save and evict 3"
    assert got["asked"] == ["Save and evict 40 titles?"] and not got["saved"]


@pytest.mark.parametrize("then", [{"silent": True}, {"fail": 500}, {"known": False}])
def test_save_asks_where_the_server_does_not_say_what_would_go(then: dict[str, Any]) -> None:
    got = _run("old", way="meanwhile", would={"any": _would(3)}, then=then)

    assert got["asked"] == ["Save without knowing what would go?"] and not got["saved"]


def test_save_pressed_before_the_answer_is_asked_and_turned_down_sends_nothing() -> None:
    got = _run("save", answered=False)

    assert len(got["asked"]) == 1
    assert got["puts"] == []
    assert got["field"] == "20"


def test_switching_eviction_on_asks_first_and_a_no_leaves_it_off() -> None:
    got = _run("switch_on", yes=False, values={"eviction_mode": "off"})

    assert got == {"asked": 1, "puts": [], "on": "false", "keepRow": True}


def test_switching_eviction_on_saves_only_that_setting_once_said_yes() -> None:
    got = _run("switch_on", yes=True, values={"eviction_mode": "off"})

    assert got["puts"] == [{"eviction_mode": "on"}]
    assert got["keepRow"] is False


def _lost() -> dict[str, Any]:
    return _stats(_disk("films", readable=False, total_bytes=0, available_bytes=0), _disk("tv"))


def test_a_disk_that_cannot_be_read_is_read_again_well() -> None:
    got = _run("look_again", stats=[_lost(), _stats()])

    assert "The Films disk can’t be read" in got["before"]["note"]
    assert "Films" in got["before"]["disks"]
    assert got["after"]["note"] == ""


def test_a_disk_that_cannot_be_read_and_is_looked_at_in_vain_says_so() -> None:
    got = _run("look_again", stats=[_lost()])

    assert "Still can’t be read. Looked at " in got["after"]["note"]
    assert got["waited"] == 1


def test_the_figures_count_the_disks_that_can_be_read() -> None:
    got = _run("drawn", stats=[_lost()])

    assert got["fig"] == "1.37 TB available of 3.91 TB on Tv"
    assert "Can’t be read" in got["key"]


def _limit(**over: Any) -> dict[str, Any]:
    notice = {
        "kind": "limit",
        "disk": "films",
        "name": "Films",
        "title": "Paper Lanterns",
        "need_bytes": 8 * G,
        "next_bytes": None,
        "allow_gb": 250,
        "goes_on": True,
        "seen": {"day": "2026-12-12", "allowed_bytes": 0, "allow_gb": 250},
    }
    return {**notice, **over}


def test_a_download_held_by_the_limit_says_which_limit_would_start_it_and_allows_more() -> None:
    held = {"any": _would(held=[{"disk": "films", "title": "Paper Lanterns", "limit_gb": 260}])}

    got = _run(
        "act", stats=[_stats(notices=[_limit()])], would=held, press="Allow 250 GB more today"
    )

    assert got["before"]["lines"].startswith(
        "Paper Lanterns waits: the Films disk has evicted its 250 GB for today. "
        "260 GB a day would let it start."
    )
    assert [
        "POST",
        "/api/eviction/allow",
        {"disk_key": "films", "seen": _limit()["seen"]},
    ] in got["posts"]


def test_a_stopped_disk_is_checked_again_from_its_line() -> None:
    stopped = {"kind": "stopped", "disk": "films", "name": "Films", "title": None, "reason": None}

    got = _run("act", stats=[_stats(notices=[stopped])], press="Check the disk again")

    assert ["POST", "/api/eviction/check-again", {"disk_key": "films"}] in got["posts"]


def test_with_nothing_wrong_there_is_no_line_and_nothing_to_allow() -> None:
    got = _run("act")

    assert got["before"]["lines"] == ""
    assert got["posts"] == []


def test_keep_offers_each_length_and_undo_takes_off_that_keep_alone() -> None:
    routes = {"POST /api/media/7/keep": {"ok": True, "keep": {"action": "protected"}}}

    got = _run("keep", routes=routes)

    assert got["items"] == [
        ["7 days", True],
        ["30 days", True],
        ["90 days", True],
        ["forever", True],
    ]
    assert got["said"] == ["Monsoon Hotel stays for 30 days"]
    assert got["posts"] == [
        ["/api/media/7/keep", {"duration": "30 days", "read_action": "none"}],
        ["/api/media/7/unprotect", {"read": {"action": "protected"}}],
    ]


def test_a_keep_of_a_title_already_being_deleted_says_that_it_may_be_gone() -> None:
    late = {"keep": {"action": "protected"}, "deletion_running": True, "message": "Too late."}

    got = _run("keep", routes={"POST /api/media/7/keep": late})

    assert got["said"] == ["Too late."]
    assert len(got["posts"]) == 1  # no Undo


def test_a_refused_keep_is_not_told_as_kept() -> None:
    got = _run("keep", routes={"POST /api/media/7/keep": {"fail": 500}})

    assert got["said"] == [] and len(got["errors"]) == 1


def test_everything_that_changes_something_rests_while_mediaman_is_not_answering() -> None:
    got = _run("changes", stats=[_stats(notices=[_limit()])])

    assert {
        "Keep free on each disk, in GB",
        "Save and evict 4",
        "Keep Monsoon Hotel",
        "Allow 250 GB more today",
        "Automatic eviction",
        "Only evict what can be downloaded again",
        "Limit evictions per day",
        "Most per disk each day, in GB",
    } <= set(got)


def test_the_page_says_what_goes_next_what_went_and_where_it_may_delete() -> None:
    got = _run(
        "drawn",
        values={"plex_libraries": ["1"], "disk_thresholds": {"1": {"path": "/media/films"}}},
        permission={"state": "ok", "line": None},
        stats=[
            _stats(
                last_evicted={
                    "title": "Windward",
                    "at": "2020-01-02T10:00:00+00:00",
                    "for_title": None,
                    "keep_free_disk": "Films",
                    "keep_free_bytes": 100 * G,
                }
            )
        ],
    )

    assert "Monsoon HotelFilm, 38 GBNever watched" in got["next"]
    assert got["all"] == "All 9 titles"
    assert got["last"].endswith("Windward, to keep 100 GB free on Films")
    assert "In /media/films" in got["perm"]


def test_a_disk_that_cannot_be_read_keeps_what_was_available_when_it_was_last_read() -> None:
    last = {"at": 0, "available_bytes": 1024 * G, "total_bytes": 4096 * G}

    got = _run("drawn", stats=[_lost()], kept={"mm-disks-read": json.dumps({"/media/films": last})})

    assert "Last read " in got["disks"]
    assert "1 TB was available of 4 TB" in got["disks"]
