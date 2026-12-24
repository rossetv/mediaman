"""The Downloads panel run under node on the made-up answers of downloads_rows.json."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "downloads_list_harness.js"


@cache
def _run(scenario: str):
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_each_moment_stands_as_rows_with_what_is_not_found_under_what_comes() -> None:
    seen = _run("moments")
    one = seen["one/admin"]
    assert one["rows"] == ["The Lantern Coast, 2025|12 min, ready in 12 minutes|Ready around 18:22"]
    assert one["open"] == ["movie-101"]
    assert one["buttons"] == ["Stop", "Open the film"]
    assert seen["looking/admin"]["heads"] == ["Not found yet"]
    assert seen["looking/admin"]["rows"][0] == (
        "Copper Orchard, 2016|Still looking|None fits your rules. Looks again tomorrow at 16:10"
    )
    # One not out yet says its date; only those looked for wait behind a chevron.
    assert seen["looking/admin"]["rows"][3] == "Winter Parcel, 2026|At home from 14\xa0Jan|"
    assert "Winter Parcel, 2026" not in seen["looking/admin"]["chevrons"]
    assert len(seen["looking/admin"]["chevrons"]) == 3
    assert seen["mixed/admin"]["heads"] == ["Not found yet"]
    assert seen["broken/admin"]["buttons"] == ["Look now", "Stop looking", "Open the film"]
    assert seen["mend/admin"]["rows"][1] == "Red Quarter, 2024|Making room|11 GB still to free"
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
    assert seen["one/member"]["buttons"] == ["Take back", "Open the film"]


def test_a_copy_chosen_by_hand_is_named_so_and_one_never_fetched_is_not_called_broken() -> None:
    coming, lost = _run("hand")
    assert coming[0].startswith("The copy you chose")
    assert "Another copy" not in coming[0]
    assert "couldn’t be fetched" in lost[0]
    assert "couldn’t be fetched" in " ".join(lost[1:])
    assert not any("broken" in words for words in lost)


def test_a_row_opens_in_place_one_at_a_time_and_shows_the_season_s_numbers() -> None:
    seen = _run("inside")
    assert seen["tiles"] == ["there plays"] * 3 + ["arriving"] * 6
    assert seen["notes"] == ["All ready around 18:50 · Mia asked · 1 of 13 GB"]
    assert seen["poster"] == "Play episode 1, Northern Desk"
    assert (seen["closed"], seen["one"], seen["none"]) == ([], ["tv-201"], [])
    assert seen["atKey"] == ["movie-102"]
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
    assert seen["done"] == ["Ready", "/watch/play/5", ["Play", "Open the film"]]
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


def test_many_waiting_their_turn_fold_into_one_row() -> None:
    seen = _run("fold")
    assert seen == {"rows": 5, "more": "15 more, waiting their turn", "all": 20}


def test_look_now_is_pressed_once_and_never_claimed_with_no_searches_left() -> None:
    seen = _run("look")
    assert seen["busy"] == "Looking…"
    assert seen["after"] == ["Look now", ["Looking for Copper Orchard now."], 1]
    assert seen["spent"] == [["Searches are used up until 02:00. It goes on by itself."], 0]


def test_the_copies_of_a_title_open_in_the_pane_and_escape_returns_to_its_row() -> None:
    seen = _run("copies")
    assert seen["asked"] == ["tv-201", 1, 9]
    assert (seen["title"], seen["wide"], seen["box"]) == ("Copies", True, True)
    assert seen["back"] == ["Downloads", False, True, "Other copies", "closed"]
    assert seen["chosen"] == ["Finding it…", "Downloads"]
    assert "Other copies" not in seen["without"]


def test_unreached_keeps_the_rows_signed_out_drops_them_and_the_first_moment_waits() -> None:
    seen = _run("unreached")
    assert seen["lost"] == [["Can’t reach mediaman"], ["movie-101"]]
    # A server that answers wrongly is not downloads standing still: the row keeps its time.
    assert seen["broken"][1] == "12 min, ready in 12 minutes"
    assert seen["signedOut"] == [["You’re signed out"], []]
    assert seen["first"] == ["One moment"]
    assert seen["drawn"] == [["One moment"], []]


def test_back_and_escape_give_the_focus_back_and_leave_nothing_drawn_with_motion_reduced() -> None:
    # Shut, hidden at once, and the focus where it was.
    assert _run("shut") == {"back": [False, True, True], "escape": [False, True, True]}
