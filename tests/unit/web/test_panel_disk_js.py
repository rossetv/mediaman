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
        "ids": [str(i) for i in range(count)],
        "sooner": [str(i) for i in range(count)],
        "bytes": 96 * G,
        "sooner_bytes": 96 * G,
        "today": {"count": count, "bytes": 96 * G},
        "titles": [{"title": t, "bytes": G} for t in ("Monsoon Hotel", "Neon Pastoral", "Opal")][
            :count
        ],
        "held": [],
        "stopped": [],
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
        "line": {
            "disks": [{"key": "films", "titles": 9, "items": [_title()]}],
            "summary": {"titles": 9},
        },
    }
    return run_harness(HARNESS, scenario, json.dumps({**base, **given}))


def test_typing_asks_once_after_a_pause_and_says_which_titles_would_go() -> None:
    got = _run("typing")

    assert got["early"] == 0
    # All that has to go for the number typed, not only what goes sooner for it.
    assert got["asks"] == [{"values": {"keep_free_gb": 40}, "every": True}]
    assert got["would"] == "Monsoon Hotel, Neon Pastoral and 2 more would go, 96 GB."
    assert got["save"] == "Save and evict 4"


def test_where_the_amount_makes_nothing_go_they_would_still_go_and_save_evicts_none() -> None:
    got = _run("typing", would={"any": _would(sooner=[])})

    assert got["would"] == "Monsoon Hotel, Neon Pastoral and 2 more would still go, 96 GB."
    assert got["save"] == "Save"


@pytest.mark.parametrize("today", [1, 0], ids=["another disk", "none"])
def test_a_stopped_disk_is_said_to_go_on_and_nothing_about_today(today: int) -> None:
    answer = _would(today={"count": today, "bytes": today * G}, stopped=["Films"])

    got = _run("typing", would={"any": answer})

    assert got["would"] == (
        "Eviction has stopped on the Films disk and goes on once its space comes back."
        " Its titles may then go at once."
        " Monsoon Hotel, Neon Pastoral and 2 more would go, 96 GB."
    )


def test_save_that_said_it_evicts_nothing_asks_once_something_would_go_for_it() -> None:
    got = _run("old", way="meanwhile", would={"any": _would(3, sooner=[])}, then=_would(3))

    assert got["label"] == "Save"
    assert got["asked"] == ["Save and evict 3 titles?"] and not got["saved"]


def test_an_answer_spread_over_days_says_how_many_go_today() -> None:
    got = _run("typing", would={"any": _would(today={"count": 1, "bytes": G}, about=True)})

    assert got["would"].endswith("about 96 GB. 1 of them today.")
    assert got["save"] == "Save and evict about 4"


def test_an_answer_that_is_not_sure_says_it_cannot_tell_and_promises_no_number() -> None:
    got = _run("typing", would={"any": {"known": False, "reason": "A disk can’t be read."}})

    assert got["would"] == "mediaman can’t tell what would go. A disk can’t be read."
    assert got["save"] == "Save"


@pytest.mark.parametrize("saved", [20, 1000])
def test_an_amount_over_the_most_that_is_kept_free_is_said_to_be_so(saved: int) -> None:
    got = _run("over", values={"keep_free_gb": saved})

    assert got["would"].startswith("1000 GB is the most")


def test_an_answer_for_an_older_number_is_dropped() -> None:
    got = _run("stale", would={"30": _would(1), "40": _would(0), "any": _would()})

    assert got["would"] == "Nothing would go."


def test_save_after_the_answer_goes_without_a_second_question() -> None:
    got = _run("save", answered=True)

    assert got["asked"] == []
    assert got["puts"] == [{"keep_free_gb": 40}]
    assert got["said"] == ["Keeps 40 GB free on each disk"]


@pytest.mark.parametrize("way", ["switch", "library", "answers again", "keep", "undo", "allow"])
def test_the_button_says_what_would_go_anew_once_the_answer_may_be_old(way: str) -> None:
    got = _run(
        "old",
        way=way,
        would={"any": _would(3)},
        then=_would(40, titles=_would()["titles"]),
        stats=[_stats(notices=[_limit()])],
        routes={"POST /api/media/7/keep": {"ok": True, "keep": {"action": "protected"}}},
    )

    assert got["first"] == "Save and evict 3"
    assert got["between"] == ["Save", ""]
    assert got["label"] == "Save and evict 40"
    assert got["asked"] == [] and got["saved"]


def test_the_button_says_what_would_go_anew_once_the_disks_read_otherwise() -> None:
    # As when a title was kept or deleted from a list, or by somebody else.
    got = _run(
        "old",
        way="read",
        would={"any": _would(3)},
        then=_would(2),
        stats=[_stats(), _stats(lines=2)],
    )

    assert got["first"] == "Save and evict 3" and got["label"] == "Save and evict 2"


def test_an_amount_left_without_save_is_gone_when_the_page_is_opened_again() -> None:
    got = _run("left")

    assert (got["field"], got["save"], got["would"], got["puts"]) == ("20", None, "", [])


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


def _lost(**more: Any) -> dict[str, Any]:
    films = _disk("films", readable=False, total_bytes=0, available_bytes=0)
    return _stats(films, _disk("tv"), **more)


def test_a_disk_that_cannot_be_read_is_read_again_well() -> None:
    got = _run("look_again", stats=[_lost(), _stats()])

    assert "The Films disk can’t be read" in got["before"]["note"]
    assert "Films" in got["before"]["disks"]
    assert got["after"]["note"] == ""


@pytest.mark.parametrize("pressed", [False, True])
def test_a_disk_that_is_not_trusted_says_why(pressed: bool) -> None:
    why = {"kind": "untrusted", "disk": "films", "reason": "the folder is empty"}
    stats = [_lost(notices=[why])]

    got = _run("look_again", stats=stats)

    assert "the folder is empty" in got["after" if pressed else "before"]["note"]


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


def test_the_way_to_the_list_counts_what_the_list_says_can_go_and_no_held_title() -> None:
    held = _disk("films", held_by="limit")
    line = {"disks": [{"key": "films", "titles": 9, "items": [_title()]}]}

    some = _run("drawn", stats=[_stats(held)], line={**line, "summary": {"titles": 4}})
    none = _run("drawn", stats=[_stats(held)], line={**line, "summary": {"titles": 0}})

    assert some["all"] == "All 4 titles"
    assert none["all"] == "See all"


def test_a_disk_that_cannot_be_read_keeps_what_was_available_when_it_was_last_read() -> None:
    last = {"at": 0, "available_bytes": 1024 * G, "total_bytes": 4096 * G}

    got = _run("drawn", stats=[_lost()], kept={"mm-disks-read": json.dumps({"/media/films": last})})

    assert "Last read " in got["disks"]
    assert "1 TB was available of 4 TB" in got["disks"]


# -- What is wrong --


@pytest.mark.parametrize(
    ("stats", "title", "label", "place"),
    [
        pytest.param({"fail": 500}, "Couldn’t load storage", "Try again", None, id="failed"),
        pytest.param({"configured": True}, "Can’t read the disks", "Look again", None, id="unread"),
        pytest.param(
            {"configured": False, "show_storage": True},
            "No library paths are set",
            "Open Libraries",
            "settings/libraries",
            id="no-folders",
        ),
        pytest.param(
            {"configured": False},
            "Connect Plex",
            "Open Connections",
            "settings/connections",
            id="no-plex",
        ),
    ],
)
def test_with_no_figures_the_page_says_why_and_offers_the_way_on(
    stats, title, label, place
) -> None:
    if "configured" in stats:
        empty = _stats(show_storage=stats.get("show_storage", False))
        empty["storage"].update(configured=stats["configured"], disks=[], total_bytes=0)
        stats = empty

    got = _run("wrong", stats=[stats], press=label)

    assert title in got["note"] and label in got["note"]
    assert got["went"] == ([place] if place else [])
    assert got["again"] == (0 if place else 1)


@pytest.mark.parametrize(
    ("downloads", "said"),
    [
        ("on", "Look after a library in Libraries to see the room on its disk."),
        ("off", "Set a folder in Libraries to see the room on its disk."),
    ],
)
def test_with_no_library_folder_the_way_to_one_is_what_this_server_offers(downloads, said) -> None:
    empty = _stats(show_storage=True)
    empty["storage"].update(configured=False, disks=[], total_bytes=0)

    got = _run("drawn", stats=[empty], downloads=downloads)

    assert said in got["note"]


def test_downloads_switched_off_on_the_server_is_why_nothing_is_evicted() -> None:
    got = _run("drawn", stats=[_stats(notices=[{"kind": "downloads_off"}])])

    assert got["say"] == "Downloads are switched off on this server, so nothing is evicted."


def test_a_disk_held_while_a_library_is_brought_in_says_so() -> None:
    got = _run("drawn", stats=[_stats(_disk("films", held_by="not_moved_in"))])

    assert got["lines"] == (
        "A library is being brought in, so nothing is evicted on the Films disk."
    )


@pytest.mark.parametrize(
    ("notice", "words", "links"),
    [
        (
            {"kind": "no_folder", "libraries": ["1", "2"]},
            "2 libraries have no folder set, so nothing in them is evicted.",
            [["Libraries", "/?you=settings/libraries"]],
        ),
        (
            {"kind": "plex_server", "reason": "Plex is another server."},
            "mediaman is deleting nothing. Plex is another server.",
            [["Connections", "/?you=settings/connections"]],
        ),
        (
            {"kind": "stopped", "disk": "films", "name": "Films", "waiting": ["Opal", "Windward"]},
            "Eviction has stopped on the Films disk",
            [],
        ),
    ],
)
def test_each_thing_wrong_has_its_line_and_the_way_to_put_it_right(notice, words, links) -> None:
    got = _run("wrong", stats=[_stats(notices=[notice])])

    (line,) = got["lines"]
    assert words in line and got["links"] == links
    if notice["kind"] == "stopped":
        assert "Opal and Windward are waiting." in line


@pytest.mark.parametrize(
    ("over", "words"),
    [
        ({"title": None}, "The Films disk has evicted its 250 GB for today. It goes on by itself"),
        (
            {"goes_on": False, "need_bytes": 300 * G},
            "Paper Lanterns waits: it needs 300 GB on the Films disk, more than the 250 GB a day.",
        ),
        (
            {"title": None, "goes_on": False, "next_bytes": 260 * G},
            "The next title to go on the Films disk is 260 GB, more than the 250 GB a day.",
        ),
    ],
)
def test_a_limit_hold_says_whether_it_goes_on_by_itself_or_what_is_too_big(over, words) -> None:
    got = _run("act", stats=[_stats(notices=[_limit(**over)])], would={"any": {"known": False}})

    assert got["before"]["lines"].startswith(words)
    assert ("by itself" in got["before"]["lines"]) is (over == {"title": None})


_STOPPED = {"kind": "stopped", "disk": "films", "name": "Films", "title": None, "reason": None}
_ALLOW = ("Allow 250 GB more today", "POST /api/eviction/allow", _limit())
_CHECK = ("Check the disk again", "POST /api/eviction/check-again", _STOPPED)


@pytest.mark.parametrize(
    ("act", "answer", "said", "errors"),
    [
        (_ALLOW, {"allowed_gb": 250}, ["Allowed 250 GB more today on Films."], []),
        (_ALLOW, {"fail": 409}, ["The daily limit is off, so nothing needs allowing."], []),
        (
            _ALLOW,
            {"fail": 409, "error": "limit_changed", "message": "Nothing was allowed."},
            [],
            ["Nothing was allowed."],
        ),
        (_CHECK, {"ok": True}, ["Films is fine again."], []),
        (_CHECK, {"fail": 409}, ["Films is not stopped any more."], []),
    ],
)
def test_allowing_more_and_checking_a_disk_say_what_came_of_it(act, answer, said, errors) -> None:
    press, url, notice = act

    got = _run("act", stats=[_stats(notices=[notice])], routes={url: answer}, press=press)

    assert [words.replace("\u00a0", " ") for words in got["said"]] == said
    assert got["errors"] == errors


@pytest.mark.parametrize("act", [_ALLOW, _CHECK])
def test_a_password_turned_down_sends_nothing_and_says_nothing(act) -> None:
    press, _url, notice = act

    got = _run("act", stats=[_stats(notices=[notice])], press=press, confirms=False)

    assert [p[1] for p in got["posts"] if "/eviction/" in p[1]] == []
    assert got["said"] == got["errors"] == []


def test_an_undo_of_a_keep_given_up_leaves_the_title_kept_and_says_nothing() -> None:
    routes = {"POST /api/media/7/keep": {"ok": True, "keep": {"action": "protected"}}}

    got = _run("keep", routes=routes, confirms=False)

    assert got["after"] == ["Monsoon Hotel stays for 30 days"] and got["errors"] == []
    assert [url for url, _ in got["posts"]] == ["/api/media/7/keep"]


def test_room_being_made_is_told_with_its_progress_and_read_every_two_seconds() -> None:
    making = {
        "kind": "making_room",
        "disk": "films",
        "name": "Films",
        "title": "Paper Lanterns",
        "evicted": 2,
        "freed_bytes": 20 * G,
        "need_bytes": 10 * G,
    }
    stats = [_stats(notices=[making])]

    assert _run("drawn", stats=stats)["lines"] == (
        "Making room for Paper Lanterns: 2 titles evicted, 20 GB freed, 10 GB still short."
    )
    assert _run("poll", stats=stats) == [1, 1, 1]
    assert _run("poll") != [1, 1, 1]


# -- The settings --


@pytest.mark.parametrize(
    ("values", "evict", "hidden"),
    [
        ({"eviction_mode": "trial"}, "false", ["keep-row", "only-on", "limit-row"]),
        ({"daily_limit_on": False}, "true", ["limit-row"]),
        ({"daily_limit_on": True}, "true", []),
    ],
)
def test_only_the_rows_the_switches_call_for_are_shown(values, evict, hidden) -> None:
    got = _run("switches", values=values)

    assert got == {"evict": evict, "hidden": hidden}


_ROOTS = "MEDIAMAN_DELETE_ROOTS: /media/films"
# The compose file may have the key already, and two of it do not load.
_PUT_LINE = (
    "Where mediaman runs, add this line, in place of the one of that name if there is one,"
    " and restart it."
)


def test_the_line_to_add_for_permission_is_folded_away_behind_show_how() -> None:
    got = _run("permit", permission={"state": "none", "line": _ROOTS})

    assert got == {"folded": True, "open": True, "line": _ROOTS, "copied": [], "how": _PUT_LINE}


def test_copy_puts_the_permission_line_on_the_clipboard() -> None:
    got = _run("permit", permission={"state": "none", "line": _ROOTS}, copy=True)

    assert got["copied"] == [_ROOTS]


# -- Several disks --


def _listed(number: int, name: str, total: int = 4000, state: str = "ok", **over: Any) -> dict:
    disk = {
        "id": number,
        "name": name,
        "path": f"/disks/{name.lower()}",
        "total": total * G,
        "free": 500 * G,
        "by_kind": {"movie": {"bytes": 3000 * G, "may_go": 1000 * G}},
        "shared": True,
        "can_stop": True,
        "state": state,
        "errors": False,
        "moving": None,
        "emptying": None,
        "away": None,
        "gone": None,
        "speed": None,
    }
    return {**disk, **over}


def _pool(*disks: dict[str, Any], shared: bool = True) -> dict[str, Any]:
    return {"shared": shared, "disks": list(disks)}


_SINCE = "2020-12-12T20:46:00"


def _away(number: int = 2, name: str = "Passport", **over: Any) -> dict[str, Any]:
    away = {
        "since": _SINCE,
        "asked": True,
        "answer": None,
        "counts_on": "2020-12-19T20:46:00",
        "can_go": True,
        "restart": False,
        "was": "in_use",
        **over,
    }
    return _listed(number, name, 3000, "away", away=away)


def _on_disks(*listed: dict[str, Any], **more: Any) -> dict[str, Any]:
    """A page over *listed*, the readings carrying the ids of those that are there."""
    there = [_disk(d["name"].lower(), id=d["id"]) for d in listed if d["state"] != "away"]
    return {"pool": _pool(*listed), "stats": [_stats(*there, **more)]}


def test_several_disks_are_cards_that_open_each_disks_page_the_fastest_first() -> None:
    last = {"title": "Windward", "at": _SINCE, "for_title": None, "keep_free_disk": "Media"}

    got = _run(
        "pooled",
        **_on_disks(
            _listed(1, "Flash", 1500, speed=2_500_000_000),
            _listed(2, "Media", 12000, speed=212_000_000),
            last_evicted={**last, "keep_free_bytes": 20 * G},
        ),
    )

    assert [(c["name"], c["href"]) for c in got["cards"]] == [
        ("Flash", "/?you=storage/disk/1"),
        ("Media", "/?you=storage/disk/2"),
    ]
    assert got["add"]
    assert got["say"].startswith("The dimmer part goes only when no disk has room.")
    assert got["sub"] == "Deletes the longest untouched titles when no disk has room."
    assert got["last"].endswith("Windward, to keep 20 GB free")


@pytest.mark.parametrize("late", [False, True], ids=["", "the settings are read first"])
@pytest.mark.parametrize(
    ("fast", "keeps"),
    [
        (["Flash"], "Flash also keeps up to 100 GB free for new titles."),
        (["Flash", "Media"], "The fastest disks also keep up to 200 GB free for new titles."),
    ],
)
def test_where_room_is_kept_for_new_titles_what_it_says_goes_when_the_disks_are_full(
    fast: list[str], keeps: str, late: bool
) -> None:
    listed = [_listed(1, "Flash", 1500), _listed(2, "Media", 2000), _listed(3, "Archive", 12000)]
    last = {"title": "Windward", "at": _SINCE, "for_title": None, "for_new": True}
    given = _on_disks(*listed, last_evicted=last)
    for disk in given["stats"][0]["storage"]["disks"]:
        disk["for_new_bytes"] = 100 * G if disk["path"] in fast else 0

    got = _run("pooled", **given, late=late)

    assert got["say"].startswith("The dimmer part goes only when the disks are full.")
    assert got["sub"] == "Deletes the longest untouched titles when the disks are full."
    assert got["would"] == keeps
    assert got["last"].endswith("Windward, to keep room for new titles")


def test_with_one_disk_every_sentence_and_the_card_stay_and_a_disk_can_be_added() -> None:
    got = _run("pooled", **_on_disks(_listed(1, "Films")))

    assert got["add"]
    assert got["cards"][0]["href"] is None
    assert "when a disk needs room" in got["say"]
    assert got["sub"] == "Deletes the longest untouched titles when a disk runs short."


@pytest.mark.parametrize(
    ("over", "av", "line"),
    [
        pytest.param(
            {"state": "moving", "moving": {"title": "Dockside", "season": 2, "to": "Media"}},
            "available of",
            "Moving Dockside, Season 2 to Media",
            id="moving",
        ),
        pytest.param(
            {"state": "emptying", "emptying": {"percent": 34}},
            "available of",
            "Moving its titles to the other disks, 34%",
            id="emptying",
        ),
        pytest.param(
            {"state": "empty"}, "available of", "Empty. You can unplug it now.", id="empty"
        ),
        pytest.param(
            {"errors": True},
            "available of",
            "Giving errors, so no new titles go there",
            id="errors",
        ),
        pytest.param(
            {"errors": True, "state": "moving", "moving": {"title": "Dockside", "to": "Media"}},
            "available of",
            "Giving errors, so no new titles go there",
            id="errors while a title moves",
        ),
        pytest.param(
            {"errors": True, "state": "empty"},
            "available of",
            "Empty. You can unplug it now.",
            id="errors and empty",
        ),
        pytest.param(
            {"errors": True, "state": "emptying", "emptying": {"percent": 34}},
            "available of",
            "Moving its titles to the other disks, 34%",
            id="errors and emptying",
        ),
        pytest.param(
            {
                "state": "gone",
                "gone": {"at": _SINCE, "by": "week", "kept": 2, "partly": 1, "others": 7},
            },
            "Counted as gone",
            "On 12 December, after a week away. 2 kept titles and 1 season that is partly on other"
            " disks come back by themselves, the other 7 when somebody asks for them.",
            id="gone",
        ),
    ],
)
def test_a_card_says_the_one_thing_that_holds_of_its_disk(over, av, line) -> None:
    got = _run("pooled", **_on_disks(_listed(1, "Media", 12000), _listed(2, "Passport", **over)))

    card = got["cards"][1]
    assert av in card["av"]
    assert card["line"] == line


_OPEN = " here. Open it to use it for everything."


@pytest.mark.parametrize(
    ("over", "line"),
    [
        ({"holds": ["movie"]}, "Only films go" + _OPEN),
        ({"holds": ["anime", "movie"]}, "Only films and anime go" + _OPEN),
        ({"holds": ["tv"]}, "Only TV goes" + _OPEN),
        ({"holds": ["movie"], "can_share": False}, ""),
        ({"holds": ["movie"], "shared": True}, ""),
        (
            {"holds": ["movie"], "state": "moving", "moving": {"title": "Dockside", "to": "Media"}},
            "Moving Dockside to Media",
        ),
        ({"holds": ["movie"], "errors": True}, "Giving errors, so no new titles go there"),
    ],
    ids=["films", "two kinds", "one kind", "cannot be", "shared", "moving", "errors"],
)
def test_a_card_says_that_its_disk_holds_only_some_kinds_where_that_can_change(over, line) -> None:
    disk = _listed(2, "Passport", **{"shared": False, "can_share": True, **over})

    got = _run("pooled", **_on_disks(_listed(1, "Media", 12000), disk))

    assert got["cards"][1]["line"] == line


def test_one_disk_alone_is_not_said_to_hold_only_some_kinds() -> None:
    disk = _listed(1, "Films", shared=False, can_share=True, holds=["movie"])

    got = _run("pooled", **_on_disks(disk))

    assert "Only" not in got["cards"][0]["line"]


def test_a_finished_page_is_left_out_of_the_way_back() -> None:
    got = _run("done", **_on_disks(_listed(1, "Media")))

    assert got == [["storage", {"replace": True, "past": True}]]


@pytest.mark.parametrize(
    ("kept", "others", "said"),
    [
        (1, 1, " 1 kept title comes back by itself, the other one when somebody asks for it."),
        (2, 0, " 2 kept titles come back by themselves."),
        (0, 7, " 7 titles come back when somebody asks for them."),
        (0, 1, " 1 title comes back when somebody asks for it."),
        (0, 0, ""),
    ],
    ids=["one of each", "kept alone", "none kept", "one, not kept", "nothing"],
)
def test_the_gone_card_says_what_comes_back_and_when(kept: int, others: int, said: str) -> None:
    gone = {"at": _SINCE, "by": "week", "kept": kept, "partly": 0, "others": others}
    passport = _listed(2, "Passport", state="gone", gone=gone)

    got = _run("pooled", **_on_disks(_listed(1, "Media", 12000), passport))

    assert got["cards"][1]["line"] == "On 12 December, after a week away." + said


@pytest.mark.parametrize(
    ("by", "restart", "shown"),
    [("week", False, True), ("person", False, False), ("person", True, True)],
    ids=["by itself", "somebody said so", "said so, and Plex reads it again"],
)
def test_the_card_of_a_disk_somebody_counted_as_gone_goes(by, restart, shown) -> None:
    gone = {"at": _SINCE, "by": by, "kept": 0, "partly": 0, "others": 7, "restart": restart}
    passport = _listed(2, "Passport", state="gone", gone=gone)

    got = _run("pooled", **_on_disks(_listed(1, "Media", 12000), passport))

    assert ("Passport" in [c["name"] for c in got["cards"]]) is shown
    assert "Passport" not in got["note"] and "Passport" not in got["fig"]


@pytest.mark.parametrize(
    ("away", "line", "asked"),
    [
        ({}, "Its titles are back once it is. Nothing is deleted.", True),
        ({"asked": False}, "Its titles are back once it is. Nothing is deleted.", False),
        ({"answer": "coming"}, "You said it is coming back, so mediaman waits.", False),
        ({"was": "empty", "asked": False}, "Empty. It leaves the list by itself.", False),
        (
            {"replaced": True, "answer": "coming"},
            "Another disk is mounted in its place, and can be added once this one is gone for good.",
            False,
        ),
        (
            {"restart": True},
            "Passport is back, but mediaman can’t see it yetRestart mediaman and it is there again.",
            False,
        ),
    ],
)
def test_a_disk_that_is_away_is_asked_about_only_until_answered(away, line, asked) -> None:
    got = _run("pooled", **_on_disks(_listed(1, "Media", 12000), _away(**away)))

    card = got["cards"][1]
    assert card["line"] == line and card["bar"] == "Away"
    assert ("Is Passport coming back?" in got["note"]) is asked
    assert got["fig"].endswith(", without Passport")


def test_the_question_gives_the_day_it_counts_as_gone_and_coming_back_is_sent() -> None:
    disks = _on_disks(_listed(1, "Media", 12000), _away())

    got = _run("pooled", **disks)
    sent = _run("answer", press="Coming back", **disks)

    assert "counts it as gone on Saturday 19 December at 20:46." in got["note"]
    assert got["buttons"] == ["Coming back", "Gone for good"]
    assert sent["posts"] == [["/api/disks/2/coming"]]


_MAY_GO = " the longest untouched titles on your other disks go."
# "them" would read as the titles that leave, named just before.
_SHORT = "If there is no room for what is downloaded again,"


@pytest.mark.parametrize(
    ("counts", "last"),
    [
        (
            {"kept": 1, "partly": 0, "others": 7, "evicts": True},
            f"{_SHORT}{_MAY_GO}",
        ),
        (
            {"kept": 0, "partly": 2, "others": 0, "evicts": True},
            f"{_SHORT}{_MAY_GO}",
        ),
        (
            {"kept": 0, "partly": 0, "others": 7, "evicts": True},
            "Nothing on your other disks changes.",
        ),
        (
            {"kept": 1, "partly": 0, "others": 7, "evicts": False},
            f"{_SHORT} it waits until there is.",
        ),
        (
            {"kept": 2, "partly": 0, "others": 7, "evicts": False},
            f"{_SHORT} it waits until there is.",
        ),
    ],
    ids=["a kept title", "seasons partly elsewhere", "nothing again", "one, no eviction", "two"],
)
def test_gone_for_good_says_what_it_does_to_the_other_disks(counts, last) -> None:
    got = _run(
        "answer",
        press="Gone for good",
        routes={"GET /api/disks/2/gone": counts},
        **_on_disks(_listed(1, "Media", 12000), _away()),
    )

    assert got["sheet"]["text"].endswith(f". {last}")


@pytest.mark.parametrize("yes", [False, True])
def test_gone_for_good_says_what_becomes_of_the_titles_before_it_does_anything(yes: bool) -> None:
    counts = {"kept": 2, "partly": 0, "others": 7, "evicts": True}

    got = _run(
        "answer",
        press="Gone for good",
        yes=yes,
        routes={"GET /api/disks/2/gone": counts},
        **_on_disks(_listed(1, "Media", 12000), _away()),
    )

    assert got["sheet"]["danger"] and got["sheet"]["text"] == (
        "2 kept titles are downloaded again by themselves. The other 7 leave the library until"
        f" somebody asks for them. {_SHORT}{_MAY_GO}"
    )
    assert got["posts"] == ([["/api/disks/2/gone"]] if yes else [])


@pytest.mark.parametrize(
    ("would", "title", "posts"),
    [
        pytest.param(
            {"fits": True},
            None,
            [["/api/disks/2/stop", {"evict": False, "seen": "s1"}]],
            id="fits",
        ),
        pytest.param(
            {"fits": False, "kept_fit": True, "short": 2000 * G, "evicts": 30},
            "The other disks have too little room",
            [["/api/disks/2/stop", {"evict": True, "seen": "s1"}]],
            id="too-little-room",
        ),
        pytest.param(
            {"fits": False, "kept_fit": True, "short": 2000 * G, "evicts": 0, "stays": 3},
            "The other disks have too little room",
            [["/api/disks/2/stop", {"evict": True, "seen": "s1"}]],
            id="nothing-can-be-deleted",
        ),
        pytest.param(
            {"fits": False, "kept_fit": False, "may_evict": True},
            "What has to stay on Archive doesn’t fit on the other disks",
            [],
            id="kept-too-large",
        ),
        pytest.param(
            {"fits": False, "kept_fit": False, "may_evict": True, "stays": 3},
            "The other disks have too little room",
            [],
            id="nothing-can-be-deleted-and-none-fits",
        ),
        pytest.param(
            {"fits": False, "kept_fit": False, "may_evict": False, "short": 2000 * G},
            "The other disks have too little room",
            [],
            id="nothing-to-evict",
        ),
    ],
)
def test_stopping_a_disk_with_errors_evicts_only_once_said_yes(would, title, posts) -> None:
    got = _run(
        "answer",
        press="Stop using this disk",
        yes=title is not None and bool(posts),
        routes={"GET /api/disks/2/stop": {**would, "seen": "s1"}},
        **_on_disks(_listed(1, "Media", 12000), _listed(2, "Archive", errors=True)),
    )

    assert (got["sheet"] or {}).get("title") == title
    assert got["posts"] == posts
    if stays := would.get("stays"):
        said = (
            f"nothing is evicted: about {stays} titles stay"
            if posts
            else "No title on Archive fits on them, and nothing can be deleted from Archive"
        )
        assert said in got["sheet"]["text"]


@pytest.mark.parametrize(
    ("over", "said"),
    [
        ({}, "It may be failing."),
        (
            {"state": "emptying", "emptying": {"percent": 3}},
            "It may be failing. mediaman is moving what it can still read to the other disks.",
        ),
        (
            {"state": "emptying", "emptying": {"percent": 99, "rest_moved": True}},
            "It may be failing. You can unplug it now.",
        ),
        ({"state": "empty"}, "It may be failing. You can unplug it now."),
    ],
    ids=["the only one that can serve", "emptying", "the rest has moved", "empty"],
)
def test_a_disk_with_errors_that_cannot_be_stopped_says_how_it_stands(over, said) -> None:
    disk = _listed(2, "Archive", errors=True, can_stop=False, **over)

    got = _run("pooled", **_on_disks(_listed(1, "Media", 12000), disk))

    assert "Archive is giving errors" in got["note"] and said in got["note"]
    assert "Stop using it" not in got["note"]
    assert got["buttons"] == []


@pytest.mark.parametrize(
    ("shared", "said"), [(True, True), (False, False)], ids=["shared", "a folder each"]
)
def test_leave_to_delete_is_said_by_the_folders_the_server_names(shared, said) -> None:
    listed = (_listed(1, "Media", no_leave=[]), _listed(2, "Archive", no_leave=["/disks/a/films"]))
    disks = {**_on_disks(*listed), "pool": _pool(*listed, shared=shared)}

    # Setup finds nothing wrong: it knows one folder for each library.
    got = _run("pooled", permission={"state": "ok", "line": None}, **disks)

    assert ("may not delete in /disks/a/films" in got["lines"]) is said


def test_the_note_of_shared_disks_says_to_put_the_line_in_place_of_the_old() -> None:
    listed = (_listed(1, "Media", no_leave=[]), _listed(2, "Archive", no_leave=["/disks/a/films"]))
    pool = {**_pool(*listed), "delete_line": _ROOTS}

    got = _run(
        "pooled", permission={"state": "ok", "line": None}, **{**_on_disks(*listed), "pool": pool}
    )

    assert _PUT_LINE in got["lines"]


def test_a_disk_just_added_shows_no_made_up_figure() -> None:
    listed = (_listed(1, "Media", 12000), _listed(2, "Garage", total=0, free=0))
    disks = {"pool": _pool(*listed), "stats": [_stats(_disk("media", id=1))]}

    card = _run("pooled", **disks)["cards"][1]

    assert (card["name"], card["av"], card["bar"]) == ("Garage", "", None)


@pytest.mark.parametrize(
    ("state", "line"),
    [
        ("working", "Setting it up"),
        ("waiting", "Waiting for NZBGet to finish downloading"),
        ("needs_you", "It needs you. Open it to see why."),
    ],
)
def test_a_disk_being_set_up_has_a_card_that_leads_to_its_steps(state: str, line: str) -> None:
    disks = _on_disks(_listed(1, "Media", 12000))
    disks["pool"]["adding"] = [{"id": 9, "name": "Garage", "state": state}]

    card = _run("pooled", **disks)["cards"][-1]

    assert (card["name"], card["line"], card["href"]) == ("Garage", line, "/?you=storage/add/what")


@pytest.mark.parametrize("shared", [False, True], ids=["a folder each", "shared"])
def test_an_unplugged_disk_keeps_its_warning_unless_something_else_tells_of_it(
    shared: bool,
) -> None:
    away = _away(asked=False)
    listed = (_listed(1, "Media", 12000, shared=shared), {**away, "shared": shared})
    readings = (_disk("media", id=1), _disk("passport", id=2, readable=False))

    got = _run("pooled", pool=_pool(*listed, shared=shared), stats=[_stats(*readings)])

    assert ("The Passport disk can’t be read" in got["note"]) is not shared
    assert (", without Passport" in got["fig"]) is shared


def test_an_answered_question_passes_the_focus_on_to_the_next() -> None:
    disks = _on_disks(_listed(1, "Media", 12000), _away())
    then = [_listed(1, "Media", 12000), _away(2, asked=False, answer="coming"), _away(3, "Flash")]

    assert _run("comingBack", then=_pool(*then), **disks) == "Coming back"


@pytest.mark.parametrize(
    ("state", "order", "speed"),
    [
        ("away", ["Flash", "Passport", "Media", "Shelf"], "Fast, 690 MB/s"),
        ("gone", ["Flash", "Media", "Shelf", "Passport"], ""),
    ],
)
def test_the_cards_go_measured_then_not_measured_then_gone_each_with_its_speed(
    state: str, order: list[str], speed: str
) -> None:
    passport = {**_away(3), "state": state, "total": 0, "size": 3000 * G, "speed": 690_000_000}
    passport["gone"] = {"at": _SINCE, "restart": False, "by": "week"} if state == "gone" else None

    got = _run(
        "pooled",
        **_on_disks(
            _listed(4, "Shelf", 16000),
            _listed(2, "Media", 12000, speed=212_000_000),
            _listed(1, "Flash", 1500, speed=2_500_000_000),
            passport,
        ),
    )

    assert [c["name"] for c in got["cards"]] == order
    said = {c["name"]: c["speed"] for c in got["cards"]}
    assert (said["Passport"], said["Shelf"]) == (speed, "Not measured yet")


@pytest.mark.parametrize(
    ("over", "reading", "said"),
    [
        ({}, {}, "Keeps 100 GB free"),
        ({}, {"for_new_bytes": 50 * G}, "Keeps up to 150 GB free"),
        ({}, {"held_by": "downloads_off"}, ""),
        ({"errors": True}, {}, ""),
        ({"state": "emptying", "emptying": {"percent": 34}}, {}, ""),
    ],
    ids=["as set", "with room for new titles", "nothing is evicted", "errors", "emptying"],
)
def test_each_card_says_what_its_disk_keeps_free_where_it_keeps_any(
    over: dict[str, Any], reading: dict[str, Any], said: str
) -> None:
    given = _on_disks(_listed(1, "Flash", **over), _listed(2, "Media"))
    given["stats"][0]["storage"]["disks"][0].update(reading)

    cards = {c["name"]: c["keeps"] for c in _run("pooled", **given)["cards"]}

    assert cards["Flash"] == said


def test_the_way_titles_go_stands_over_several_disks_and_not_over_one() -> None:
    flash = _listed(1, "Flash", speed=2_500_000_000)
    media = _listed(2, "Media", speed=212_000_000)
    several = _on_disks(flash, media)
    several["pool"]["tiers"] = [[1], [2]]
    one = _on_disks(flash)
    one["pool"]["tiers"] = [[1]]

    assert _run("pooled", **several)["way"].startswith("New titles go to Flash first.")
    assert _run("pooled", **one)["way"] is None


def test_the_only_disk_gets_its_speed_when_the_list_comes_after_the_figures() -> None:
    disks = _on_disks(_listed(1, "Films", speed=212_000_000))

    (card,) = _run("pooled", **disks, latePool=True)["cards"]

    assert card["speed"] == "Medium, 212 MB/s"
