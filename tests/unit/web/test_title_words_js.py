"""The words of a title's page (static/js/title/words.js), over made-up answers, under node."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "title_words_harness.js"
FIXTURES = json.loads((Path(__file__).parent / "js" / "title_fixtures.json").read_text())
TITLES = FIXTURES["titles"]
STATIC = Path(__file__).resolve().parents[3] / "src/mediaman/web/static"


def _ask(*calls: list) -> list:
    result = run_node(HARNESS, json.dumps(calls))
    assert result.returncode == 0, result.stderr
    # A day and its month are held together on screen.
    return json.loads(result.stdout.replace("\xa0", " "))


def _title(name: str, **now) -> tuple[dict, dict]:
    """The answer and `now` of the made-up title *name*, with *now*'s fields changed."""
    d, at = TITLES[name]["d"], copy.deepcopy(TITLES[name]["now"])
    at.update(now)
    return d, at


def _stand(name: str, admin: bool = True, **now) -> dict:
    return _ask(["stand", *_title(name, **now), admin])[0]


def _line(name: str, admin: bool = True, **now) -> str:
    line = _ask(["line", *_title(name, **now), admin])[0]
    return line["text"] if line else ""


ROOM = {
    "state": "needs_attention",
    "stuck": "room",
    "looking": False,
    "told": None,
    "room": {"disk": "Films", "need": 3 << 30},
}


@pytest.mark.parametrize("season", [None, 1])
def test_a_copy_that_waits_for_room_is_said_to_wait_and_not_to_be_stuck(season):
    """One a person chose, and what is to replace a file they marked."""
    name = "ttl_here_show" if season else "ttl_here"
    for told in (None, "no_space"):
        copy_ = {**ROOM, "told": told, "season": season, "episode": 2 if season else None}
        admins, viewers = (_line(name, admin, copy=copy_) for admin in (True, False))
        for said in (admins, viewers):
            assert "waits for space. " in said
            assert "Looking" not in said and "stuck" not in said
        assert "3 GB more" in admins and "Films" in admins
        assert "Films" not in viewers


def test_a_season_all_here_says_beside_that_what_waits_for_space():
    """A copy a person chose and a file they marked are told alike, and neither as trouble."""
    here = {"number": 1, "status": "held", "have": 8, "out": 8, "all": 8, "coming": []}
    chosen = {**ROOM, "season": 1, "episode": 2}
    marked = {**ROOM, "state": "waiting_for_space", "stuck": None}
    rows = _ask(
        ["season", {**here, "part": None}, True, {"copy": chosen}],
        ["season", {**here, "part": marked}, True, {}],
        ["season", {**here, "part": marked}, False, {}],
    )

    assert [r["text"] for r in rows] == [
        "8 episodes · Another copy of episode 2 waits for space",
        "8 episodes · Another copy waits for space",
        "8 episodes · Another copy waits for space",
    ]
    assert [(r["mark"], r["bad"]) for r in rows[1:]] == [("here", False)] * 2


def test_a_silent_indexer_is_told_and_never_said_to_be_looked_at_now():
    part = {"state": "searching", "looking": False, "told": "unheard", "stuck": None}
    text = "The place that had a copy didn’t answer. mediaman asks it again by itself."
    assert _line("ttl_lost", item={**part, "mine": True}) == text
    assert _stand("ttl_lost", item={**part, "mine": True})["text"] == "Not found yet"
    gone = {"number": 1, "status": "asked", "have": 0, "out": 8, "all": 8, "coming": []}
    [row] = _ask(["season", {**gone, "part": part}, True, {}])
    assert row["text"] == "Not found yet"


BUTTONS = {
    "ttl_none": ("get", "Get this film"),
    "ttl_none_show": ("get", "Get the whole show"),
    "ttl_coming": ("way", "34% · 12 min left"),
    "ttl_coming_show": ("way", "34% · 12 min left"),
    "ttl_here": ("play", "Play"),
    "ttl_here_show": ("play", "Play S1 E2"),
    "ttl_evicted": ("get", "Get it back"),
    "ttl_soon_asked": ("way", "Out 14 Mar 2027"),
    "ttl_lost": ("way", "Not found yet"),
    "ttl_stuck": ("stuck", "Needs you"),
    "ttl_room": ("way", "Waiting for space"),
    "ttl_empty": ("none", ""),
    "ttl_setup": ("way", "Not looking yet"),
    "ttl_off": ("none", ""),
    "ttl_starting": ("off", "Checking…"),
    "ttl_down": ("way", "34% · On hold"),
}


def test_the_button_says_how_each_title_stands() -> None:
    said = _ask(*(["stand", *_title(name), True] for name in BUTTONS))
    assert {name: (b["mode"], b["text"]) for name, b in zip(BUTTONS, said, strict=True)} == BUTTONS


def test_room_is_said_to_be_made_only_while_titles_are_going() -> None:
    item = TITLES["ttl_room"]["now"]["item"]

    going = _stand("ttl_room", item={**item, "making": True})

    assert going["text"] == "Making room"


def test_a_viewer_is_told_no_reason_no_copy_counts_and_nothing_to_mend() -> None:
    calls = []
    for title in TITLES.values():
        calls += [["stand", title["d"], title["now"], False]]
        calls += [["line", title["d"], title["now"], False]]
        calls += [["season", s, False, title["now"]] for s in title["now"]["seasons"]]
    said = _ask(*calls)
    text = json.dumps(said)
    for hidden in (
        "password protected",
        "copies seen",
        "Looked ",
        "Needs you",
        '"act": "downloads"',
    ):
        assert hidden not in text
    assert _stand("ttl_stuck", admin=False)["text"] == "Delayed"
    assert _line("ttl_stuck", admin=False) == "An admin has to sort this one out."


@pytest.mark.parametrize(
    ("name", "asks"),
    [
        # A show nobody follows yet is asked for whole, so that later seasons come too.
        ("ttl_none_show", None),
        # One whose list is long starts at its first season that is not here.
        ("ttl_many_new", [13]),
    ],
)
def test_what_a_get_asks_for(name: str, asks: list | None) -> None:
    if name == "ttl_many_new":
        d, now = _title("ttl_many", item=None)
        d = {**d, "play": None, "in_library": False}
        now["seasons"] = [s for s in now["seasons"] if not s["part"]]
    else:
        d, now = _title(name)
    assert _ask(["stand", d, now, False])[0]["seasons"] == asks


def test_a_followed_show_is_asked_for_by_its_seasons_and_one_season_by_name() -> None:
    d, now = _title("ttl_none_show", tracked=True)
    one = copy.deepcopy(now)
    one["seasons"] = one["seasons"][:1]
    whole, single = _ask(["stand", d, now, False], ["stand", d, one, False])
    assert (whole["text"], whole["seasons"]) == ("Get the whole show", [1, 2, 3])
    assert (single["text"], single["seasons"]) == ("Get Season 1", [1])


def test_email_is_promised_before_asking_only_when_on_and_after_only_when_one_waits() -> None:
    promise = "You’ll get an email when it’s ready."
    assert _line("ttl_none") == promise
    assert _line("ttl_none", mail=None) == ""
    assert _line("ttl_none", mail="off") == "Ready emails are off for you."
    assert promise in _line("ttl_coming")
    assert promise not in _line("ttl_coming", mailed=False)
    # A notice kept from before may wait where no mail is sent any more.
    assert _line("ttl_coming", mail=None) == _line("ttl_coming", mail=None, mailed=False)
    off = _line("ttl_coming", mail="off")
    assert promise not in off and off.endswith("Ready emails are off for you.")
    item = {**TITLES["ttl_coming"]["now"]["item"], "mine": False}
    assert _line("ttl_coming", item=item) == ""


def test_looking_is_said_only_until_the_first_search_has_ended() -> None:
    item = TITLES["ttl_lost"]["now"]["item"]
    fresh = {**item, "told": None, "group": "way", "next_look": None}
    assert _stand("ttl_lost", item=fresh)["text"] == "Looking for a copy"
    assert _stand("ttl_lost")["text"] == "Not found yet"


def test_why_nothing_was_found_and_when_it_looks_next() -> None:
    assert _line("ttl_lost") == (
        "Looked 20 min ago. 14 copies seen. None fits its quality rules. Next look in 4 h."
    )
    assert _line("ttl_lost", admin=False) == "No good copy is out there yet. Next look in 4 h."
    # Nothing is promised while the download program is out.
    assert "Next look" not in _ask(["told", TITLES["ttl_lost"]["now"]["item"], True, "client"])[0]


def test_a_title_others_asked_for_is_not_said_to_be_in_ones_downloads_and_can_be_told_of_by_mail():
    item = {**TITLES["ttl_coming"]["now"]["item"], "mine": False}

    def said(mail, admin=False, name="ttl_coming", mine=False):
        d, now = _title(name, mail=mail, item={**item, "mine": mine})
        button, line = _ask(["stand", d, now, admin], ["line", d, now, admin])
        return button["listed"], line and line["link"] and line["link"]["act"], line

    listed, act, line = said("on")
    assert (listed, act, line["link"]["seasons"]) == (False, "get", None)
    assert line["text"].endswith("It was asked for already.")
    assert said("off")[:2] == said("none")[:2] == (False, "mail")
    assert said(None)[:2] == (False, None)
    # A show's press joins the seasons on their way.
    assert said("on", name="ttl_coming_show")[2]["link"]["seasons"]
    assert said("on", mine=True)[0] is said("on", admin=True)[0] is True


def test_a_season_whose_copy_waits_for_the_news_server_is_on_hold_as_in_the_list() -> None:
    part = {"state": "searching", "looking": False, "told": "news_server"}
    _, now = _title("ttl_mixed")
    none, some = [
        {**next(s for s in now["seasons"] if s["number"] == n), "part": part, "coming": []}
        for n in (5, 3)
    ]
    rows = _ask(["season", none, True, now], ["season", some, True, now], ["run", [none], now])
    assert [r["text"] for r in rows] == [
        "On hold",
        "6 of 10 here · The rest is on hold",
        "On hold",
    ]


def test_a_season_with_episodes_that_wait_for_a_check_is_not_said_to_be_all_here() -> None:
    _, now = _title("ttl_mixed")
    held = {**next(s for s in now["seasons"] if s["number"] == 2), "checks": 2}

    row, episode = _ask(
        ["season", held, True, now], ["episode", {"number": 9, "state": "check"}, held, now]
    )

    assert (row["mark"], row["text"]) == ("part", "8 of 10 here · 2 wait for a check")
    assert "check" in episode


def test_episodes_the_guide_lists_no_longer_are_told_apart_and_leave_the_season_whole() -> None:
    _, now = _title("ttl_mixed")
    whole = next(s for s in now["seasons"] if s["status"] == "held")

    def said(unlisted: int, sought: int, **at: object) -> str:
        season = {**whole, "unlisted": unlisted, "sought": sought, **at}
        return _ask(["unlisted", season, {**now, "outage": at.get("outage")}])[0]

    assert said(6, 6) == (
        "6 more are no longer in the episode guide. mediaman still looks for them."
    )
    assert said(1, 1) == "1 more is no longer in the episode guide. mediaman still looks for it."
    assert said(6, 4).endswith("guide. mediaman still looks for 4 of them.")
    # Nothing looks for them.
    alone = "6 more are no longer in the episode guide."
    assert (said(6, 0), said(6, 6, outage="off")) == (alone, alone)
    assert (said(0, 0), said(6, 0, refusal="removed")) == ("", "")
    [row] = _ask(["season", {**whole, "unlisted": 6, "sought": 6}, True, now])
    assert row["mark"] == "here"


def test_episodes_that_wait_for_a_check_are_told_beside_whatever_else_is_so_of_the_season() -> None:
    _, now = _title("ttl_mixed")
    seasons = {s["number"]: s for s in now["seasons"]}
    looked = {"state": "searching", "looking": True, "told": None}
    told = _ask(
        ["season", {**seasons[14], "part": None, "all": 0, "out": 0, "checks": 8}, True, now],
        ["season", {**seasons[3], "part": looked, "coming": [], "checks": 2}, True, now],
        ["season", {**seasons[6], "part": looked, "checks": 1}, True, now],
    )
    assert [r["text"] for r in told] == [
        "8 episodes · All wait for a check",
        "6 of 12 here · The rest is looked for · 2 wait for a check",
        "Looking for a copy · 1 waits for a check",
    ]


def test_a_title_that_is_in_place_offers_the_mail_of_the_season_that_came() -> None:
    d, now = _title("ttl_none_show", mail="on")
    now["item"] = {
        **TITLES["ttl_coming_show"]["now"]["item"], "state": "almost_ready", "arriving": True,
        "mine": False, "season": 2,
    }  # fmt: skip
    (line,) = _ask(["line", d, now, False])
    assert line["link"]["seasons"] == [2]


def test_a_season_an_admin_deleted_is_told_so_and_an_admin_may_get_it_back() -> None:
    d, now = _title("ttl_here_show")
    now["seasons"] = [{**s, "airs": None} for s in now["seasons"][:1]]
    gone = {
        **now["seasons"][0], "number": 9, "status": "not_asked", "asked": False, "askable": True,
        "refusal": "removed", "have": 0, "part": None, "evicted": None,
    }  # fmt: skip
    now["seasons"].append(gone)
    line, row, theirs = _ask(
        ["line", d, now, True],
        ["season", gone, True, now],
        ["season", {**gone, "askable": False}, False, now],
    )
    assert line["text"] == "Season 9 was deleted by an admin."
    assert line["link"] == {"act": "get", "text": "Get it back", "seasons": [9]}
    assert (row["text"], row["press"]["act"]) == ("Deleted by an admin", "get")
    assert (theirs["text"], theirs["press"]) == ("Deleted by an admin", None)


def _deleted(now: dict, *numbers: int) -> dict:
    """*now* of a show followed, with none of it here and *numbers* of it deleted by an admin."""
    seasons = [
        {**now["seasons"][0], "number": n, "refusal": "removed" if n in numbers else None}
        for n in (1, 2, 3)
    ]
    return {**now, "tracked": True, "seasons": seasons}


def test_the_button_of_a_show_leaves_out_what_an_admin_deleted_unless_nothing_else_is_left() -> (
    None
):
    d, now = _title("ttl_none_show")
    some, one, whole = _ask(
        ["stand", d, _deleted(now, 2), True],
        ["stand", d, _deleted(now, 2, 3), True],
        ["stand", d, _deleted(now, 1, 2, 3), True],
    )
    assert (some["text"], some["seasons"]) == ("Get 2 seasons", [1, 3])
    assert (one["text"], one["seasons"]) == ("Get Season 1", [1])
    assert (whole["text"], whole["seasons"]) == ("Get it back", [1, 2, 3])
    (line,) = _ask(["line", d, _deleted(now, 2), True])
    assert line["text"].startswith("2 seasons now")


@pytest.mark.parametrize("refusal", [None, "removed"])
def test_a_show_partly_here_offers_a_season_only_while_asking_works(refusal: str | None) -> None:
    d, now = _title("ttl_here_show")
    here = {**now["seasons"][0], "airs": None}
    now["seasons"] = [here, {
        **here, "number": 9, "status": "not_asked", "asked": False, "askable": True,
        "refusal": refusal, "have": 0, "part": None, "evicted": None,
    }]  # fmt: skip
    outages = [None, "paused", "off", "starting", "engine", "unavailable"]
    lines = _ask(*(["line", d, {**now, "outage": o}, True] for o in outages))
    assert [bool(line["link"]) for line in lines] == [True, True, False, False, False, False]
    assert len({line["text"] for line in lines}) == 1


def test_a_season_that_only_waits_for_plex_says_that_a_mail_will_come() -> None:
    d, now = _title("ttl_none_show", mail="on", mailed=True)
    came = {**now["seasons"][0], "number": 1, "status": "held", "asked": True, "askable": False}
    now["seasons"] = [came, {**now["seasons"][0], "number": 2}]
    item = {
        **TITLES["ttl_coming_show"]["now"]["item"], "state": "almost_ready", "arriving": True,
        "season": 1,
    }  # fmt: skip
    mine, theirs = _ask(
        ["line", d, {**now, "item": {**item, "mine": True}}, False],
        ["line", d, {**now, "item": {**item, "mine": False}, "mailed": False}, False],
    )
    assert "You’ll get an email" in mine["text"] and mine["link"] is None
    assert theirs["link"]["text"] == "Email me when it’s ready"
    assert theirs["link"]["seasons"] == [1]


def _copy(**more) -> dict:
    """A better copy of a film or season at 34%, of a title that plays."""
    return {
        **TITLES["ttl_coming"]["now"]["item"], "copy": "better", "state": "downloading",
        "percent": 34, "minutes": 12, "play": "/play/501", **more,
    }  # fmt: skip


def test_a_copy_on_its_way_says_how_the_copy_stands_and_never_play() -> None:
    assert _line("ttl_here", copy=_copy()) == "A better copy: 34% · 12 min left."
    assert _line("ttl_here", copy=_copy(state="queued")) == "A better copy: Up next."


def test_a_season_whose_copy_is_to_be_replaced_says_so_in_its_row() -> None:
    d, now = _title("ttl_here_show", copy=_copy(season=1))
    one, two = _ask(*(["season", s, True, now] for s in now["seasons"][:2]))
    assert one["text"].endswith("A better copy: 34% · 12 min left")
    assert "copy" not in two["text"]


def _one_coming(part: dict, coming: list = (), **now_more) -> tuple[dict, dict]:
    """A show that plays with one more season on its way, as *part* says."""
    d, now = _title("ttl_here_show", **now_more)
    held = {**now["seasons"][0], "airs": None}
    now["seasons"] = [held, {
        **held, "number": 3, "status": "asked", "asked": True, "have": 0, "coming": list(coming),
        "part": {"percent": None, "minutes": None, "looking": False, "told": None, "day": None,
                 "stuck": None, **part},
    }]  # fmt: skip
    return d, now


@pytest.mark.parametrize(
    ("part", "outage", "said"),
    [
        ({"state": "searching", "looking": True}, None, "Season 3 is being looked for."),
        (
            {"state": "searching", "looking": True}, "client",
            "Season 3 is being looked for. NZBGet isn’t answering.",
        ),
        (
            {"state": "downloading", "percent": 34}, "paused",
            "Season 3 is on hold. NZBGet is paused.",
        ),
        ({"state": "queued"}, None, "Season 3 is on its way."),
    ],
)  # fmt: skip
def test_a_season_is_on_its_way_only_while_something_brings_it(part, outage, said) -> None:
    d, now = _one_coming(part, outage=outage)
    (line,) = _ask(["line", d, now, True])
    assert line["text"] == said


def _replaced(numbers: list[int], **part) -> tuple[dict, dict]:
    """A show that plays, all of whose Season 1 is here while files of it are to be replaced."""
    d, now = _title("ttl_here_show")
    now["seasons"] = [{
        **now["seasons"][0], "status": "held", "have": 30, "out": 30, "all": 30, "coming": [],
        "airs": None, "part": {
            "state": "stuck", "percent": None, "minutes": None, "looking": False,
            "told": "none_taken", "day": None, "stuck": None, "replacing": numbers, **part,
        },
    }]  # fmt: skip
    return d, now


@pytest.mark.parametrize(
    ("numbers", "part", "row", "line"),
    [
        (
            [1, 2], {},
            "30 episodes · Another copy of 2 episodes waits its turn",
            "Another copy of 2 episodes of Season 1 is looked for when its turn comes.",
        ),
        (
            [4], {"looking": True},
            "30 episodes · Looking for another copy of episode 4",
            "Looking for another copy of Season 1, episode 4.",
        ),
    ],
)  # fmt: skip
def test_a_season_that_is_all_here_never_reads_as_not_found(numbers, part, row, line) -> None:
    for admin in (True, False):
        d, now = _replaced(numbers, **part)
        said, under = _ask(["season", now["seasons"][0], admin, now], ["line", d, now, admin])
        assert (said["mark"], said["text"]) == ("here", row)
        assert under["text"] == line


def test_a_season_that_lacks_episodes_speaks_before_one_that_is_all_here() -> None:
    d, now = _replaced([1])
    lacks = {**now["seasons"][0], "number": 2, "status": "asked", "have": 0}
    lacks["part"] = {**lacks["part"], "replacing": []}
    now["seasons"].append(lacks)
    (line,) = _ask(["line", d, now, True])
    assert line["text"].startswith("Season 2: ")


def test_a_stuck_season_says_which_of_its_episodes_and_why_in_a_sentence() -> None:
    why = "Season 3, episode 11 runs 54 minutes, so it may hold two episodes."
    d, now = _one_coming({"state": "needs_attention", "stuck": "other", "why": why})
    line, row = _ask(["line", d, now, True], ["season", now["seasons"][1], True, now])
    said = "Episode 11 runs 54 minutes, so it may hold two episodes."
    assert line["text"] == f"Season 3 is stuck. {said}"
    assert row["text"] == f"Needs you. {said}"


def test_a_season_that_comes_in_several_downloads_is_told_of_all_of_them() -> None:
    each = [{"n": n, "percent": p} for n, p in ((1, 41), (2, 12), (3, None))]
    # The first lands in 12 minutes, and all of them in 40.
    part = {"state": "downloading", "percent": 17, "minutes": 12, "left": 40, "several": 3}
    d, now = _one_coming(part, each)
    line, row = _ask(["line", d, now, True], ["season", now["seasons"][1], True, now])
    assert line["text"] == "Season 3 is on its way: 17%, 40 min left."
    assert row["text"] == "17% · 40 min left"
    # One of them stands still, so there is no time for all.
    d, now = _one_coming({**part, "left": None}, each)
    line, row = _ask(["line", d, now, True], ["season", now["seasons"][1], True, now])
    assert line["text"] == "Season 3 is on its way: 17%, the next episode in 12 min."
    assert "min" not in row["text"]
    part = {"state": "downloading", "percent": 41, "minutes": 12}
    pack = [{"n": n, "percent": 41} for n in (1, 2, 3)]
    d, now = _one_coming(part, pack)
    (row,) = _ask(["season", now["seasons"][1], True, now])
    assert row["text"] == "41% · 12 min left"


def test_the_season_told_of_stays_while_another_one_s_episode_is_put_in_its_place() -> None:
    d, now = _one_coming({"state": "downloading", "percent": 41})
    now["seasons"].append({**now["seasons"][1], "number": 5, "part": {
        **now["seasons"][1]["part"], "state": "almost_ready",
    }})  # fmt: skip
    (line,) = _ask(["line", d, now, True])
    assert line["text"].startswith("Season 3 is on its way")


def test_the_bar_of_a_season_is_the_season_s_and_not_that_of_its_next_episode() -> None:
    part = {"state": "downloading", "percent": 80, "minutes": 1}
    d, now = _one_coming(part, [{"n": 1, "percent": 80}, {"n": 2, "percent": 0}])
    season = {**now["seasons"][1], "all": 4, "out": 4}
    before = _ask(["season", season, True, now])[0]["pct"]
    landed = {**season, "status": "partly_held", "have": 1, "coming": [{"n": 2, "percent": 0}]}
    after = _ask(["season", landed, True, now])[0]["pct"]
    more = {**landed, "coming": [{"n": 2, "percent": 48}]}
    assert (before, after, _ask(["season", more, True, now])[0]["pct"]) == (20, 25, 37)


def test_a_film_that_stands_still_for_the_news_server_says_so() -> None:
    item = {**TITLES["ttl_coming"]["now"]["item"], "told": "news_server"}
    assert _line("ttl_coming", item=item).startswith("NZBGet gets nothing from its news server.")
    assert _line("ttl_coming", False, item=item).startswith("An admin has to look")


def test_a_show_is_checked_while_mediaman_starts_as_a_film_is() -> None:
    film = _stand("ttl_starting")
    d, now = _title("ttl_none_show", outage="starting", seasons=[])
    (show,) = _ask(["stand", d, now, True])
    assert (show["mode"], show["text"]) == (film["mode"], film["text"]) == ("off", "Checking…")


def test_an_admin_is_promised_the_mail_where_the_size_of_a_film_is_not_known() -> None:
    d, now = _title("ttl_none", mail="on")
    (line,) = _ask(["line", d, now, True, {"low": None, "high": None, "free": None}])
    assert line["text"] == "You’ll get an email when it’s ready."


@pytest.mark.parametrize(
    ("stuck", "goes_on"),
    [("disk", "once the disk is back"), ("room", "once there is"), ("admin", "sort this one out")],
)
def test_a_viewer_is_told_whether_what_is_held_up_goes_on_by_itself(stuck, goes_on) -> None:
    item = {**TITLES["ttl_stuck"]["now"]["item"], "stuck": stuck}
    assert goes_on in _line("ttl_stuck", False, item=item)
    d, now = _one_coming({"state": "needs_attention", "stuck": stuck})
    line, row = _ask(["line", d, now, False], ["season", now["seasons"][1], False, now])
    assert goes_on in line["text"] and goes_on in row["text"]


def test_specials_are_and_a_season_is() -> None:
    d, now = _one_coming({"state": "searching", "looking": True})
    now["seasons"][1]["number"] = 0
    searched = _ask(["line", d, now, True])[0]["text"]
    now["seasons"][1]["part"].update(state="queued", looking=False)
    assert searched == "Specials are being looked for."
    assert _ask(["line", d, now, True])[0]["text"] == "Specials are on their way."


def test_the_rest_of_a_season_is_on_hold_while_nothing_can_be_asked_of_the_downloader() -> None:
    d, now = _title("ttl_mixed", outage="engine", item=None)
    partly = next(s for s in now["seasons"] if s["status"] == "partly_held")
    partly.update(part=None, coming=[], asked=True, stopped=0, airs=None)
    (row,) = _ask(["season", partly, True, now])
    assert row["text"].endswith("The rest is on hold")


def test_a_title_that_cannot_be_asked_for_now_says_why() -> None:
    assert "switched off" in _line("ttl_off")
    assert _line("ttl_off", admin=False) == "This isn’t in the library yet."
    assert _line("ttl_starting") == ""
    assert "starting up" in _line("ttl_starting", stalled=True)
    assert _stand("ttl_starting", stalled=True)["text"] == "Get this film"
    assert _line("ttl_coming", lost=True) == "Can’t reach mediaman. It tries again by itself."
    assert _line("ttl_setup") == TITLES["ttl_setup"]["now"]["setup"]


SEASONS = {
    1: ("off", "Evicted yesterday to make room for Saltmarsh", "Get back"),
    2: ("here", "8 episodes", None),
    3: ("part", "6 of 10 here · Episode 7 is coming, 71%", None),
    4: ("dl", "34% · 12 min left", None),
    5: ("lost", "Not found yet", None),
    6: ("wait", "Up next", None),
    7: ("room", "Waiting for space. It carries on by itself", None),
    8: ("bad", "Needs you. The download is password protected.", "Downloads"),
    9: ("dl", "Nearly there", None),
    10: ("off", "Out 14 Mar 2027", "Get it then"),
    11: ("off", "Deleted by an admin", None),
    12: ("off", "Can’t be asked for yet", None),
    13: ("part", "5 of 8 here · The rest isn’t fetched", None),
    14: ("lost", "Couldn’t find it", None),
    15: ("off", "8 episodes", "Get"),
    16: ("wait", "Out 14 Mar 2027", None),
    17: ("part", "6 of 10 here · The next one airs on 2 January 2027", None),
}


def test_each_season_says_how_it_stands_and_holds_at_most_one_press() -> None:
    now = TITLES["ttl_mixed"]["now"]
    seasons = [s for s in now["seasons"] if s["number"] in SEASONS]
    rows = _ask(*(["season", s, True, now] for s in seasons))
    said = {
        s["number"]: (r["mark"], r["text"], r["press"] and r["press"]["text"])
        for s, r in zip(seasons, rows, strict=True)
    }
    assert said == SEASONS


def test_a_held_download_reads_on_hold_and_never_stuck() -> None:
    now = TITLES["ttl_mixed"]["now"]
    downloading = now["seasons"][4]
    row = _ask(["season", downloading, True, {**now, "outage": "paused"}])[0]
    assert (row["text"], row["bad"]) == ("34% · On hold", False)


def test_a_fold_of_alike_seasons_says_how_they_all_stand_without_counting() -> None:
    now = TITLES["ttl_mixed"]["now"]
    by = {s["number"]: s for s in now["seasons"]}
    later = {**by[1], "evicted": {"said": "Evicted on 3 Mar to make room."}}
    runs = [[by[2]] * 2, [by[15]] * 2, [by[1]] * 2, [by[1], later], [by[6], by[7]], [by[5]] * 2]
    said = _ask(*(["run", run, now] for run in runs))
    assert [r["text"] for r in said] == [
        "All here",
        "Not here",
        "Evicted yesterday",
        "Evicted",
        "On their way",
        "Not found yet",
    ]


def test_a_missing_episode_says_whether_it_is_coming() -> None:
    now = TITLES["ttl_mixed"]["now"]
    season = now["seasons"][3]
    missing = [
        *FIXTURES["season"]["missing"],
        {"number": 7, "day": "2026-11-01", "state": "moving"},
    ]
    said = _ask(*(["episode", m, season, now] for m in missing))
    assert said == [
        "Looking for it",
        "On its way",
        "Out 2 Jan 2027",
        "Not fetched",
        "71% · on its way",
    ]


def test_room_is_a_range_and_a_warning_only_where_it_may_not_fit() -> None:
    gb = 1024**3
    fits, tight, unknown = _ask(
        ["room", {"low": 7 * gb, "high": 20 * gb, "free": 410 * gb}],
        ["room", {"low": 50 * gb, "high": 90 * gb, "free": 40 * gb}],
        ["room", {"low": None, "high": None, "free": None}],
    )
    assert fits == "Usually 7 to 20 GB. 410 GB is free."
    assert tight == "Usually 50 to 90 GB, and 40 GB is free. It may have to wait for room."
    assert unknown == ""


def test_the_words_keep_to_what_an_old_tv_browser_runs() -> None:
    js = re.sub(r"/\*.*?\*/|//[^\n]*", "", (STATIC / "js/title/words.js").read_text(), flags=re.S)
    assert not any(
        new in js
        for new in ("=>", "const ", "let ", "`", ".includes(", ".forEach(", ".find(", "Object.")
    )
    assert "document" not in js


def test_a_film_that_is_not_out_waits_for_its_day_and_is_never_said_to_be_searched_for() -> None:
    assert _stand("ttl_none", airs="2027-03-14")["text"] == "Get it when it’s out"
    assert _line("ttl_none", airs="2027-03-14", mail=None) == "Out 14 March 2027."
    # Asked for, the list still says it is being searched for where the day is over a year off.
    assert _stand("ttl_lost", airs="2028-05-01")["text"] == "Out 1 May 2028"
    assert _line("ttl_lost", airs="2028-05-01", mailed=False) == (
        "It’s looked for by itself once it’s out."
    )


def test_a_followed_show_says_new_seasons_come_by_themselves() -> None:
    said = "New seasons come by themselves."
    assert _line("ttl_here_show", follows=True) == said
    assert _line("ttl_here_show") == ""


def test_a_show_s_line_says_which_episode_another_copy_is_of() -> None:
    copy_of = {**TITLES["ttl_coming"]["now"]["item"], "copy": "another", "season": 2, "episode": 3}
    assert _line("ttl_here_show", copy=copy_of) == (
        "Another copy of Season 2, episode 3: 34% · 12 min left."
    )


def test_a_title_the_library_cannot_play_says_why_and_promises_nothing() -> None:
    d, now = _title("ttl_here")
    lines = _ask(
        ["line", {**d, "play": None, "plex_error": "unreachable"}, now, False],
        ["line", {**d, "play": None}, now, False],
    )
    assert lines[0]["text"].startswith("Can’t reach Plex")
    assert lines[1] is None


def _coming(number: int, state: str = "queued", **part) -> dict:
    """A season of which nothing is here yet, on its way."""
    base = TITLES["ttl_mixed"]["now"]["seasons"][4]
    return {**base, "number": number, "part": {**base["part"], "state": state, **part}}


def test_a_season_comes_first_only_where_more_follow_it_and_specials_never_does() -> None:
    assert "comes first" not in _line("ttl_none_show", seasons=[_coming(2)])
    assert "comes first" not in _line("ttl_none_show", seasons=[_coming(0), _coming(1)])
    assert "Season 1 comes first." in _line("ttl_none_show", seasons=[_coming(1), _coming(2)])


def test_a_season_with_one_episode_downloading_says_that_it_is_one() -> None:
    season = _coming(4, "downloading", percent=71, minutes=4)
    one = {**season, "coming": [{"n": 3, "percent": 71}]}
    now = TITLES["ttl_mixed"]["now"]
    alone, whole = _ask(
        ["season", one, False, now], ["season", {**season, "coming": []}, False, now]
    )
    assert alone["text"] == "Episode 3 · 71% · 4 min left"
    assert whole["text"] == "71% · 4 min left"
    held = now["seasons"][2]
    assert "episode 3, 71%" in _line("ttl_mixed", seasons=[held, one])


def test_a_copy_in_doubt_is_asked_about_as_downloads_asks_whatever_is_here() -> None:
    kept = {"download": "1", "file": "a.mkv", "videos": 1, "bytes": 1, "replaces": [1], "more": 0,
            "why": "its name says Windward (1998)", "found": False}  # fmt: skip
    item = {**TITLES["ttl_stuck"]["now"]["item"], "stuck": "doubt", "title": "Windward (2019)"}
    for name in ("ttl_stuck", "ttl_here"):
        said = _line(name, item={**item, "kept": kept})
        assert said.startswith("Is this Windward (2019)? mediaman isn’t sure: its name says")
    told = "A copy was found that may be another title’s. An admin has to look at it first."
    assert _line("ttl_stuck", False, item=item) == told


#: A search that only waits its turn, as the server tells of one never made and of one made before.
_UNMADE = {"state": "searching", "looking": False, "told": "turn"}
_MADE = {"state": "searching", "looking": False, "told": None}


@pytest.mark.parametrize(
    ("waits", "said"), [(_UNMADE, "Not looked for yet"), (_MADE, "Not found yet")]
)
def test_a_search_that_only_waits_is_not_said_to_be_looking_on_any_part_of_the_page(waits, said):
    film = {**TITLES["ttl_lost"]["now"]["item"], **waits, "group": "looking"}
    _, now = _title("ttl_mixed")
    season = {s["number"]: s for s in now["seasons"]}[5]
    season["part"] = {**season["part"], **waits}
    missing = {"number": 1, "day": "2026-01-02", "state": "looking", "title": "One"}

    button = _stand("ttl_lost", item=film)["text"]
    line = _line("ttl_lost", item=film)
    row, run, episode = _ask(
        ["season", season, True, now], ["run", [season], now], ["episode", missing, season, now]
    )

    assert button == said
    for words in (line, row["text"], run["text"], episode):
        assert "Looking" not in words
    assert "Looked 20 min ago." in line and "Next look in 4 h." in line
    assert episode == "Wanted"


def test_a_copy_that_only_waits_its_turn_is_not_said_to_be_looked_for_now():
    _, now = _title("ttl_mixed")
    season = {s["number"]: s for s in now["seasons"]}[2]
    copy_ = {"copy": "better", "season": 2, "episode": None, "state": "searching", "looking": False}

    [said] = _ask(["copyOf", season, True, {**now, "copy": copy_}])
    [asked] = _ask(["copyOf", season, True, {**now, "copy": {**copy_, "looking": True}}])

    assert "Looking" not in said and "turn" in said
    assert asked.startswith("Looking for a better copy")


def test_a_title_that_only_waits_for_a_yes_is_not_said_to_be_lost_or_without_a_good_copy() -> None:
    asks = {"folder": "films", "page": "settings/files/library-7"}
    part = {"state": "given_up", "looking": False, "told": None, "asks": asks}
    _, now = _title("ttl_mixed")
    none, some = [
        {**next(s for s in now["seasons"] if s["number"] == n), "part": part, "coming": []}
        for n in (5, 3)
    ]
    item = {"state": "searching", "looking": False, "told": "none_taken", "asks": asks}

    rows = _ask(["season", none, True, now], ["season", some, True, now], ["run", [none], now])
    [told] = _ask(["told", {**item, "seen": {"n": 3, "why": None}}, True, ""])

    assert [r["text"] for r in rows] == [
        "On hold",
        "6 of 10 here · The rest is on hold",
        "On hold",
    ]
    assert told == "The films folder is empty. Say whether its disk is connected."


def test_a_held_episode_says_why_it_does_not_play_whatever_comes_of_its_season() -> None:
    season = {"number": 1, "part": {"state": "downloading"}, "coming": [{"n": 1, "percent": 40}]}
    episode = {"number": 1, "state": "unset", "why": "Plex isn’t set up"}

    [said] = _ask(["episode", episode, season, {}])

    assert said == "Plex isn’t set up"


def test_a_film_plex_keeps_from_playing_is_told_why_and_is_not_got_again() -> None:
    plex = {"note": "It waits for Plex.", "badge": "Can’t play yet"}

    for admin in (True, False):
        assert _stand("ttl_none", admin, plex=plex)["mode"] == "none"
        assert _line("ttl_none", admin, plex=plex) == "It waits for Plex."
    arrived = TITLES["ttl_coming"]["now"]["item"]
    assert _stand("ttl_coming", item=arrived, plex=plex)["mode"] == "none"


def test_a_film_whose_file_is_lost_is_got_again_while_asking_works() -> None:
    plex = {"note": "Its file is lost.", "badge": "Can’t play yet", "request": {"url": "/x"}}

    for admin in (True, False):
        button = _stand("ttl_none", admin, plex=plex)
        assert (button["mode"], button["text"]) == ("get", "Get it again")
        assert _line("ttl_none", admin, plex=plex) == "Its file is lost."
    assert _stand("ttl_none", outage="unavailable", plex=plex)["mode"] == "none"


def test_a_show_that_cannot_play_is_still_offered_the_seasons_it_lacks() -> None:
    plex = {"note": "It waits for Plex.", "badge": "Can’t play yet"}
    lacked = TITLES["ttl_none_show"]["now"]["seasons"][1]
    held = {**TITLES["ttl_none_show"]["now"]["seasons"][0], "status": "held", "askable": False}

    button = _stand("ttl_none_show", seasons=[held, lacked], tracked=True, plex=plex)
    nothing = _stand("ttl_none_show", seasons=[held], tracked=True, plex=plex)

    assert (button["mode"], button["seasons"]) == ("get", [lacked["number"]])
    assert nothing["mode"] == "none"


def test_a_film_that_plays_another_films_file_keeps_its_play_and_is_told_so() -> None:
    plex = {"note": "Plex has it wrong.", "badge": "Needs you"}

    assert _stand("ttl_here", plex=plex)["mode"] == "play"
    assert _line("ttl_here", plex=plex) == "Plex has it wrong."
