"""The Downloads panel run under node on the made-up answers of downloads_rows.json."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_harness, run_node

HARNESS = Path(__file__).parent / "js" / "downloads_list_harness.js"


@cache
def _run(scenario: str):
    return run_harness(HARNESS, scenario)


def _given(scenario: str, *args: object):
    ran = run_node(HARNESS, scenario, *(json.dumps(a) for a in args))
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout)


def _row(key: str, state: str = "looking", **more: object) -> dict:
    return {
        "key": key, "kind": "film", "title": key, "year": 2026, "href": f"/t/{key}", "poster_url": "",
        "mine": True, "who": [], "state": state, "percent": 0, "left": None, "size": None,
        "why": "", "hand": False, "hand_broken": False, "none": "", "since": None, "next_look": None,
        "season": None, "ready": 0, "of": 0, "seasons": [], "play": None, "press": "stop",
        "look": state == "looking", "copies": True, "eps": [], **more,
    }  # fmt: skip


def _show(*eps: tuple[int, int, str], **more: object) -> dict:
    listed = [
        {"season": s, "n": n, "name": "", "state": state, "play": "/watch/p" if state == "there" else None}
        for s, n, state in eps
    ]  # fmt: skip
    seasons = sorted({e[0] for e in eps})
    return _row("tv-1", kind="show", seasons=seasons, eps=listed, **more)


def test_each_moment_stands_as_one_row_of_posters() -> None:
    seen = _run("moments")
    one = seen["one/admin"]
    assert one["rows"] == ["The Lantern Coast, 2025|12 min, ready in 12 minutes"]
    assert one["open"] == ["movie-101"]
    assert one["buttons"] == ["Open the film", "Stop"]
    assert one["groups"] == [["On the way", "58.2\u00a0MB/s"]]
    assert seen["looking/admin"]["groups"] == [["On the way", ""]]
    assert seen["looking/admin"]["rows"][0] == "Copper Orchard, 2016|Looks again: Tomorrow"
    # One not out yet says its date, and in words for a screen reader.
    assert seen["looking/admin"]["rows"][3] == "Winter Parcel, 2026|14\xa0JanAt home from 14\xa0Jan"
    assert [words for words, _ in seen["mixed/admin"]["groups"]] == ["On the way"]
    assert seen["mend/admin"]["rows"][1] == "Red Quarter, 2024|Making room"
    assert seen["empty/admin"]["empty"] == ["Nothing to wait for"]
    assert seen["disk/admin"]["notes"] == ["The disk is full"]
    assert seen["quota/admin"]["notes"] == ["Today’s searches are used up"]


def test_a_member_is_told_of_no_copies_no_speed_and_not_what_comes_by_itself() -> None:
    seen = _run("moments")
    assert seen["fix/admin"]["quiet"] == ["A better file for Harbour Lights is coming by itself"]
    assert seen["one/admin"]["speed"] == ["58.2\u00a0MB/s"]
    for name, told in seen.items():
        if name.endswith("/member"):
            assert (told["quiet"], told["speed"]) == ([], []), name
            assert not {"Stop", "See the copies", "Other copies", "Look now"} & set(told["buttons"])
    assert seen["one/member"]["buttons"] == ["Open the film", "Take back"]


def test_a_copy_chosen_by_hand_is_named_so_and_one_never_fetched_is_not_called_broken() -> None:
    coming, lost = _run("hand")
    assert coming[0].startswith("Downloading.")
    assert coming[1].split(" · ")[2:4] == ["The copy you chose", "The old one still plays"]
    assert "Another copy" not in " ".join(coming)
    assert "couldn’t be fetched" in lost[0]
    assert not any("broken" in words for words in lost)


def test_on_arriving_one_title_is_open_a_failed_one_first_until_it_is_closed() -> None:
    rows = [
        _row("movie-1", "looking", title="Larkfield"),
        _row("movie-2", "downloading", title="The Salt Road", poster_url="/api/poster/2"),
        _row("movie-3", "getting", title="Comet", failure="bad", poster_url="/api/poster/3"),
    ]
    seen = _given("arrive", rows)

    assert seen["order"] == ["movie-3", "movie-2", "movie-1"]
    assert seen["first"] == seen["afresh"] == ["movie-3"]
    assert seen["closed"] == seen["none"] == []
    assert seen["named"] == ["movie-2"]


def test_a_title_s_poster_is_marked_to_travel_from_its_tile() -> None:
    rows = [_row("movie-1", title="The Salt Road", poster_url="/api/poster/1"), _row("movie-2")]

    assert _given("arrive", rows)["art"] == ["poster-the-salt-road"]


def test_find_something_ends_in_the_search_field() -> None:
    assert _run("find") is True


def test_a_poster_opens_its_tray_one_at_a_time_and_shows_the_season_s_numbers() -> None:
    seen = _run("inside")
    assert seen["tiles"] == ["there plays"] * 3 + ["arriving"] * 6
    assert seen["notes"] == ["All ready around 18:50 · 1 of 13 GB · Mia asked"]
    assert seen["poster"] == "Play episode 1, Northern Desk"
    assert (seen["arrived"], seen["one"], seen["none"]) == (["movie-101"], ["tv-201"], [])
    # The episodes are asked for only while the panel is open.
    assert seen["asked"] == "/api/downloads/strip?panel=1"
    assert seen["shut"] == "/api/downloads/strip"


def test_an_open_panel_is_read_for_every_few_seconds_and_a_shut_one_is_not() -> None:
    seen = _run("pace")
    assert seen["open"] >= 3
    assert seen["shut"] <= 1


def test_a_season_s_time_is_all_of_it_only_where_all_of_it_comes_by_then() -> None:
    assert _run("whole") == {
        "all": "All ready around 18:50",
        "missing": "6 of 9 ready around 18:50",
        "inLine": "What’s coming is ready around 18:50",
        "later": "What’s coming is ready around 18:50",
    }


def test_what_is_under_one_s_eyes_keeps_its_place_and_says_ready_until_the_panel_is_shut() -> None:
    seen = _run("kept")
    assert seen["after"] == [*seen["before"], "movie-999"]
    assert seen["same"] and seen["focus"]
    assert seen["open"] == [seen["before"][1]]
    assert seen["done"] == ["Ready", "/watch/play/5", ["Play", "Open the film"], ["Play"]]
    assert seen["before"][0] not in seen["again"]


def test_a_first_read_that_fails_is_told_and_gives_way_when_one_answers() -> None:
    seen = _run("refused")
    assert seen["once"][:3] == [["One moment"], [], []]
    assert seen["twice"][1:] == [["Downloads aren’t available right now"], [], []]
    assert seen["answered"][1:] == [[], [], ["movie-101"]]
    assert seen["signedOut"] == [["You’re signed out"], []]


def test_stop_goes_out_at_the_press_and_undo_asks_for_just_what_it_stopped() -> None:
    seen = _run("stop")
    film, season, member = seen["film"], seen["season"], seen["member"]
    assert (film["atOnce"], film["said"]) == (False, ["Stopped The Lantern Coast."])
    assert film["again"] == [["/api/watch/manage/tmdb-movie-101/wanted", {"wanted": True}]]
    assert film["back"] == ["movie-101"]
    assert season["said"] == ["Stopped. The 4 that are ready stay."]
    assert season["row"] is None
    assert season["posted"] == [
        "/api/downloads/tv-201/stop",
        {"seasons": [1], "episodes": [[1, n] for n in range(4, 10)]},
    ]
    assert season["again"] == [
        [
            "/api/watch/manage/tmdb-tv-201/wanted",
            {"wanted": True, "season": 1, "episodes": [4]},
        ]
    ]
    assert member["said"] == ["You no longer ask for The Lantern Coast."]
    assert member["posted"][0] == "/api/downloads/movie-101/forget"
    assert member["again"][0][0] == "/api/search/download"


def test_a_stop_that_comes_too_late_says_so() -> None:
    seen = _run("stop")
    assert seen["late"]["said"] == ["Too late to stop The Lantern Coast. It is already here."]
    assert seen["late"]["row"] == "Ready"
    assert seen["importing"]["said"] == [
        "Too late to stop The Lantern Coast. It is being put in place."
    ]
    assert seen["importing"]["row"] == "12 min, ready in 12 minutes"


def test_what_comes_by_itself_is_one_line_that_opens_to_the_episode_and_its_stop() -> None:
    seen = _run("quiet")
    assert seen["closed"] == "false"
    assert seen["lines"] == [
        "Season 2, episode 5, Salt. Done in 2 minutes. The one you have plays until then."
    ]
    assert seen["posted"] == [
        "/api/downloads/tv-202%3Acopy/stop",
        {"seasons": [2], "episodes": [[2, 5]]},
    ]
    assert seen["said"] == ["Stopped. The one you have stays."]


def test_look_now_keeps_its_place_until_a_list_says_the_look_is_over() -> None:
    before = _row("movie-1", none="rules", next_look="2030-01-01T10:00:00+00:00")
    # A pressed look starts the title's searches over, so the list calls it one being found.
    during = _row("movie-1", "finding")
    nothing = {**before, "next_look": "2030-02-02T10:00:00+00:00"}
    got = _row("movie-1", "downloading", percent=40)
    seen = _given("looks", before, during, nothing, got, {**during, "found": True})
    idle = ["Other copies", "Look now", "Open the film", "Stop looking"]
    finding = ["Other copies", "Open the film", "Stop"]
    place = [["On the way", ["movie-1"]]]
    busy = {
        "groups": place,
        "tiles": ["Other copies", "Looking…", "Open the film", "Stop looking"],
        "when": "Looking…",
    }
    assert seen["before"]["groups"] == place
    assert seen["before"]["tiles"] == idle
    assert seen["answered"] == seen["looking"] == seen["still"] == seen["unanswered"] == busy
    assert seen["held"] == [seen["main"], "true"]
    assert seen["posted"] == 1
    assert (seen["nothing"]["groups"], seen["nothing"]["tiles"]) == (place, idle)
    assert seen["nothing"]["when"] not in (seen["before"]["when"], "Looking…")
    assert seen["later"]["tiles"] == finding
    assert seen["found"]["groups"] == [["On the way", ["movie-1"]]]
    assert seen["waiting"]["groups"] == [["On the way", ["movie-1"]]]
    assert seen["waiting"]["when"] == "Starting soon"
    path, stopped = seen["stopped"]
    assert path == "/api/downloads/movie-1/stop"
    assert stopped["tiles"] == finding
    assert seen["unread"]["tiles"] == idle
    assert seen["refused"][0]["tiles"] == finding
    assert seen["refused"][1] == "Not now."


def test_many_waiting_their_turn_fold_into_one_row() -> None:
    seen = _run("fold")
    assert seen == {"rows": 5, "more": "15 more, waiting their turn", "all": 20}


def test_look_now_is_pressed_once_and_never_claimed_with_no_searches_left() -> None:
    seen = _run("look")
    assert seen["busy"] == "Looking…"
    assert seen["answered"] == "Looking…"
    assert seen["after"] == ["Look now", [], 1]
    assert seen["spent"] == [["Searches are used up until 02:00. It goes on by itself."], 0]


def test_other_copies_leads_to_its_own_place_and_a_chosen_one_is_on_its_way() -> None:
    seen = _run("copies")
    assert (seen["to"], seen["words"]) == ("downloads/copies/tv-201", "Other copies")
    assert seen["chosen"] == "Finding it…"
    assert "Other copies" not in seen["without"]


def test_unreached_keeps_the_rows_signed_out_drops_them_and_the_first_moment_waits() -> None:
    seen = _run("unreached")
    assert seen["lost"] == [["Can’t reach mediaman"], ["movie-101"]]
    # A server that answers wrongly is not downloads standing still: the row keeps its time.
    assert seen["broken"][1] == "12 min, ready in 12 minutes"
    assert seen["signedOut"] == [["You’re signed out"], []]
    assert seen["first"] == ["One moment"]
    assert seen["drawn"] == [["One moment"], []]


def test_what_was_opened_comes_back_with_the_person_and_is_gone_once_the_panel_shuts() -> None:
    seen = _run("kept_open")
    assert seen["afresh"] == ["movie-107"] != seen["put"]
    assert seen["put"] == seen["left"] != []


_PRESSES = [
    _row("movie-ready", "ready", press="", play="/watch/p", copies=False, look=False),
    _row("movie-coming", "downloading", percent=5, left=600),
    _row("movie-late", "placing", press="", copies=False),
    _row("movie-rules", none="rules"),
    _row("movie-nothing", none="nothing"),
    _row("movie-broken", none="nothing", hand_broken=True),
    _row("movie-unfetched", hand_unfetched=True),
    _row("movie-unknown"),
    _row("movie-nocopies", none="rules", copies=False),
    _row("movie-nolook", none="nothing", look=False),
    _row("movie-out", "later", comes="At home from 3\xa0Feb", look=False, copies=False),
]


def test_each_title_offers_what_it_did_with_the_one_most_wanted_first_and_stop_last() -> None:
    seen = _given("presses", "admin", _PRESSES)
    told = {key: (v["buttons"], v["main"]) for key, v in seen.items() if key != "groups"}
    film, stop = "Open the film", "Stop looking"
    assert told == {
        "movie-ready": (["Play", film], ["Play"]),
        "movie-coming": (["Other copies", film, "Stop"], []),
        "movie-late": ([film], []),
        "movie-rules": (["Other copies", "Look now", film, stop], ["Other copies"]),
        "movie-nothing": (["Look now", "Other copies", film, stop], ["Look now"]),
        "movie-broken": (["Other copies", "Look now", film, stop], ["Other copies"]),
        "movie-unfetched": (["Other copies", "Look now", film, stop], ["Other copies"]),
        "movie-unknown": (["Look now", "Other copies", film, stop], ["Look now"]),
        "movie-nocopies": (["Look now", film, stop], []),
        "movie-nolook": (["Other copies", film, stop], []),
        "movie-out": ([film, "Stop waiting"], []),
    }


def test_the_tray_stands_under_six_across_and_on_a_phone_under_the_whole_row() -> None:
    rows = [_row(f"movie-{n}", "downloading", percent=5) for n in range(1, 9)]
    wide, narrow = _given("tray", rows, False), _given("tray", rows, True)
    keys = [r["key"] for r in rows]

    def shelf(open_key: str, across: int) -> list[str]:
        line = min((keys.index(open_key) // across + 1) * across, len(keys))
        return [*keys[:line], f"tray:{open_key}", *keys[line:]]

    for across, seen in ((6, wide), (len(keys), narrow)):
        assert seen["closed"] == []
        for step in seen["orders"]:
            assert step["order"] == shelf(step["key"], across), (across, step["key"])
            assert step["trays"] == [step["key"]]
            assert (step["expanded"], step["controls"]) == ("true", f"dl-t-{step['key']}")
        # Another of the same line changes what the tray holds; of another line it is another.
        assert [step["same"] for step in seen["orders"]] == (
            [False, True, False, True] if across == 6 else [False, True, True, True]
        )
        assert seen["shut"] == [[], None]
        # Only a title that goes holds the presses, not a tray that shuts.
        assert (seen["held"], seen["gone"]) == (0, 1)


def test_a_poll_that_moves_the_open_title_keeps_its_tray_and_the_keyboard() -> None:
    rows = [
        _row("movie-1", "downloading"),
        _row("movie-2", "downloading"),
        _row("movie-9", none="rules"),
    ]
    seen = _given("moves", rows)
    moved = seen["moved"]
    assert seen["openRows"] == ["movie-9"]
    assert moved["order"] == ["movie-1", "movie-2", "movie-9", "tray:movie-9"]
    assert (moved["focus"], moved["inTray"]) == ("Stop", True)


def test_what_stands_above_the_reader_does_not_push_the_page() -> None:
    rows = [_row(f"movie-{n}", "downloading") for n in range(1, 4)]
    seen = _given("stays", rows)
    assert seen == {"before": 100, "after": 250}


def test_an_opened_tray_is_brought_into_sight_without_losing_its_poster() -> None:
    rows = [_row(f"movie-{n}", "downloading") for n in range(1, 7)]
    # Up to the foot; no further than the poster allows; back down to a poster above the view.
    assert _given("brought", rows) == [112, 392, -58]


def test_a_show_shows_one_season_at_a_time_from_the_first_that_lacks_an_episode() -> None:
    show = _show(
        (1, 1, "there"), (2, 1, "there"), (2, 2, "missing"), (3, 1, "missing"), none="rules"
    )
    seen = _given("seasons", [show], "admin")
    assert seen["first"]["pills"] == [
        ["Season 1all 1", "false"], ["Season 21 of 2", "true"], ["Season 30 of 1", "false"],
    ]  # fmt: skip
    assert seen["first"]["episodes"] == 2
    # The season chosen stays through a poll, and is forgotten at the next opening.
    assert seen["other"]["pills"][0][1] == "true" and seen["other"]["episodes"] == 1
    assert seen["sameNode"]
    assert seen["again"] == seen["first"]
    one = _given("seasons", [_show((1, 1, "there"), (1, 2, "there"))], "admin")
    assert one["first"]["pills"] == []


def test_missing_episodes_are_not_said_to_be_unmade_where_no_copy_fits_the_rules() -> None:
    run = [(2, 1, "there")] + [(2, n, "missing") for n in range(8, 23)]
    later = "2030-01-01T10:00:00+00:00"

    def note(who: str, eps: list, **more: object) -> list[str]:
        return _given("seasons", [_show(*eps, **more)], who)["first"]["note"]

    rules = note("admin", run, none="rules", next_look=later)
    assert rules == [
        "Episodes 8–22: no copy fits your rules; mediaman looks again on 1 January 2030."
    ]
    assert note("admin", [(2, 8, "missing")], none="rules") == [
        "Episode 8: no copy fits your rules; mediaman keeps looking."
    ]
    assert note("admin", run, none="nothing") == [
        "Episodes 8–22 aren’t out there yet; mediaman keeps looking."
    ]
    # Where the reason is not known, or not told, nothing is claimed of what is out.
    here = "Episodes 8–22 aren’t here yet; mediaman keeps looking."
    assert note("admin", run) == [here]
    assert note("member", run, none="rules") == [here]
    assert note("member", run, none="nothing") == [here]


_LINES = [_row(f"movie-{n}", "downloading", percent=5) for n in range(1, 7)]


def test_the_second_tap_of_a_double_tap_presses_nothing_in_the_tray_it_brought() -> None:
    assert _given("double", _LINES) == {"double": 0, "later": 1}


def test_a_closing_tray_stays_put_and_the_posters_after_it_are_not_moved() -> None:
    assert _given("closing", _LINES) == {
        "grid": [
            "movie-1", "movie-2", "movie-3", "movie-4", "movie-5", "movie-6", "tray:movie-1",
        ],
        "moved": [],
    }  # fmt: skip


def test_a_failed_stop_reopens_the_tray_with_why_and_the_next_press_clears_it() -> None:
    seen = _run("failed")
    assert seen["open"] == ["movie-101"]
    assert seen["error"] == ["NZBGet didn’t answer."]
    assert seen["toasted"] == []
    assert seen["next"] == []


def test_a_stop_refused_after_another_title_was_opened_is_still_said() -> None:
    seen = _run("failedElsewhere")
    assert seen["open"] == [seen["second"]]
    assert seen["said"] == [f"{seen['title']}: NZBGet said no."]


def test_look_now_shows_that_it_looks_and_then_that_nothing_was_found() -> None:
    row = _row("movie-1", none="rules", since="2026-01-01T00:00:00+00:00")
    seen = _given("nothing", [row], {"last_look": "2100-01-01T00:00:00+00:00"})
    assert seen["busy"] == ["Looking…", "Looking for a copy now."]
    assert seen["after"] == ["Still looking", "Looked just now: still none that fits."]
    assert seen["toasts"] == []


def test_the_tray_shows_the_step_and_what_each_episode_does_and_a_viewer_no_sizes() -> None:
    size = {"done": 10 * 1073741824, "total": 14 * 1073741824}
    film = _row("movie-1", "placing", percent=100, step="unpacking", step_percent=63, size=size)
    show = _show((1, 1, "there"), (1, 2, "arriving"), (1, 3, "waiting"), state="downloading")
    show["eps"][1].update(percent=57, left=360, batch=0)
    admin = _given("states", "admin", [film, show])
    assert admin["movie-1"]["pill"] == "Unpacking"
    assert admin["movie-1"]["steps"] == [
        ["done", "Downloaded14 GB"], ["now", "Unpacking the files63%"],
        ["next", "Add it to your library"], ["next", "Show it in Plex"],
    ]  # fmt: skip
    assert admin["tv-1"]["tiles"] == ["there", "arriving 57", "waiting"]
    assert admin["tv-1"]["agenda"] == ["Now|Episode 2|6 min", "Next|Episode 3"]
    viewer = _given("states", "member", [{**film, "size": None}])["movie-1"]
    assert viewer["steps"][0] == ["done", "Downloaded"]
    old = _given("states", "admin", [_row("movie-2", "placing", percent=100)])["movie-2"]
    assert (old["pill"], old["steps"]) == ("", [])
    assert old["said"] == ["Downloaded. It’s being put in its place."]


def test_a_title_that_goes_leaves_no_node_behind() -> None:
    assert _given("goes", _LINES[:3]) == {"titles": 2, "trays": 0}


def test_a_better_copy_that_is_here_says_it_waits_for_whoever_watches() -> None:
    seen = _run("watched")
    assert seen["head"] == ["A better file for Harbour Lights is here and waits"]
    assert seen["rows"][0].endswith("It takes the old one’s place once nobody is watching.")


def test_the_next_show_s_tray_starts_from_its_own_progress() -> None:
    eps = [{"season": 1, "n": 1, "name": "", "state": "arriving", "play": None, "percent": 80}]
    step = {"state": "placing", "step": "unpacking", "step_percent": 40}
    for state in ({"state": "downloading", "percent": 50}, step):
        rows = [_row(key, kind="show", eps=eps, seasons=[1], **state) for key in ("tv-1", "tv-2")]
        seen = _given("swap", rows)
        assert seen["drawn"] and seen["kept"] == 0, state


def test_a_refused_stop_of_a_better_file_is_said() -> None:
    (said,) = _run("refusedCopy")
    assert "NZBGet said no." in said


def test_a_poster_s_bar_adds_no_number_to_its_button_s_name() -> None:
    seen = _run("posterBars")
    assert seen and set(seen) == {"true"}
