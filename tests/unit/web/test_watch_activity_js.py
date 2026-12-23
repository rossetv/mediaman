"""watch/activity.js runs with the real watch/space.js under node against a fake DOM: the Storage
panel's Activity tab, its periods, its graphs grown and read, and its motion."""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "watch_activity_harness.js"


@cache
def _run(scenario: str):
    result = run_node(HARNESS, scenario)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _plain(scenario: str):
    """The answer with its no-break spaces read as spaces, to check a line's words."""
    return json.loads(json.dumps(_run(scenario)).replace("\\u00a0", " "))


def test_the_tab_asks_every_two_seconds_while_on_show_and_stops_when_left():
    out = _run("polls")
    assert (out["before"], out["opened"], out["ticked"]) == (0, 1, 2)
    assert out["away"] == 2
    assert out["foot"] == {"act": True, "rule": False}  # the rule line is back on Storage


def test_a_period_asks_for_its_history_and_says_which_it_is():
    out = _run("period")
    assert out["asked"] == ["/api/activity/history?period=24h"]
    assert out["checked"] == ["24h"]
    assert out["note"] == "the last 24 hours"
    assert (
        out["max"] == "250\u00a0MB/s"
    )  # the scale fits the period's 200 MB/s, not the minute's 100


def test_the_periods_move_by_arrow_key_and_wrap_round():
    assert _run("periodKeys") == {"on": "30d", "focused": "30d"}


def test_enter_grows_a_graph_over_the_panel_and_escape_puts_it_back_before_closing_anything():
    out = _run("grow")
    assert out["grown"]["layer"] and out["grown"]["title"] == "Network"
    assert out["grown"]["held"] == [True, True, True]
    assert "act-chart--big" in out["grown"]["focused"]
    assert out["after"] == {"layer": False, "held": False, "open": True, "focused": True}


def test_the_crosshair_reads_the_values_under_the_pointer_and_goes_when_it_leaves():
    out = _run("crosshair")
    assert out["early"]["tip"] is False
    assert "10\u00a0MB/s" in out["early"]["text"]
    assert "200\u00a0MB/s" in out["late"]
    assert out["gone"] is True


def test_a_source_that_does_not_answer_is_said_in_words():
    out = _run("down")
    assert out["warn"] is True
    assert out["say"].startswith("NZBGet isn’t answering")
    assert "NZBGet isn’t answering" in out["row"]
    assert "Docker proxy" in out["quiet"]


def test_the_line_names_what_runs_when_plex_does_not_answer():
    assert _run("plexDown").endswith("aren’t counted. Downloads are running.")


def test_what_is_known_shows_while_the_sources_are_still_being_asked():
    out = _run("knownFirst")
    first = out["first"]
    assert first["skeleton"] is False
    # Nothing is said of what no source has answered for.
    assert "Asking" in first["say"] and "quiet" not in first["say"]
    assert "Asking NZBGet" in first["downloads"] and "Asking Plex" in first["watching"]
    assert "Nothing to do" not in first["work"] and first["quiet"] == ""
    assert "Asking" not in out["then"]["say"] + out["then"]["downloads"] + out["then"]["watching"]


def test_what_is_known_does_not_stay_as_being_asked_once_the_answer_fails():
    out = _run("knownThenLost")
    assert "Couldn’t load activity" in out["lost"] and "Asking" not in out["lost"]
    # and the whole answer, when it comes, takes the notice away
    assert out["back"] and "Asking" not in out["back"]


def test_a_title_on_mediamans_own_player_is_someone_watching():
    out = _run("ownPlayer")
    assert out["say"] == "1 person is watching."
    assert out["sub"] == "1 person watching"
    assert "Heron Lake" in out["list"] and "mediaman player" in out["list"]


def test_with_reduced_motion_numbers_change_at_once_and_nothing_slides_in():
    out = _run("reduced")
    assert out == {"arriving": False, "frames": 0, "down": "300\u00a0MB/s"}


def test_with_motion_a_new_figure_rolls_in_and_the_sections_come_in():
    out = _run("motion")
    assert out["arriving"] is True
    assert out["frames"] > 0
    assert out["down"] == "300\u00a0MB/s"  # the new figure, written once


def test_a_graph_breaks_between_the_readings_either_side_of_a_gap_and_stays_as_drawn():
    out = _run("gap")
    assert out["runs"] == 2
    assert out["ends"] == [117, 180]  # readings 39 and 60, 3 px apart each
    assert out["same"] is True  # the window slid on; nothing drawn was drawn again


def test_an_answer_on_its_way_when_the_tab_is_hidden_does_not_ask_again():
    assert _run("hidden") == {"asked": 0}


def test_a_card_taller_than_its_graph_stays_inside_the_pane_so_every_row_shows():
    out = _run("tipFits")
    assert out["roomy"] == "6.0px"  # room below: it hangs from the top of its graph as usual
    assert out["tight"] == "-76.0px"  # 300 + 64 high of a 400 pane: lifted until its foot fits
    assert out["tall"] == "-14.0px"  # never above the pane's own top edge


def test_the_crosshair_reads_the_reading_nearest_the_pointer_and_its_tip_turns_back_at_the_right():
    out = _run("slot")
    assert "200\u00a0MB/s" in out["mid"]["text"]  # x 149 is nearest reading 50, at 150 px
    assert out["mid"]["hair"] == "translateX(150.0px)"
    assert out["left"] == "translateX(12.0px)"  # beside the pointer
    assert out["right"] == "translateX(208.0px)"  # 300 px less 12 and the tip's 80


def test_a_line_starts_at_its_first_reading_and_says_beside_it_from_when():
    out = _run("starts")
    assert out["first"] == 150  # half an hour into the hour, not before
    assert out["note"] == "Collecting since 11:30"
    assert out["aside"] is True


def test_a_24_hour_tooltip_says_the_day_of_a_point_that_is_not_today():
    out = _run("day")
    assert out["before"] == "Fri 27\u00a0Nov, 12:43"  # reading 3, in en-GB and UTC
    assert out["today"] == "12:00"


def test_a_24_hour_tooltip_keeps_the_locales_own_order_and_commas_for_the_day():
    assert _run("dayUs")["before"].startswith("Fri, Nov\u00a027, 12:43")


def test_with_the_servers_size_set_memory_is_in_gb_and_free_and_the_rest_add_up():
    out = _run("sized")
    assert out["note"] == "Server\u00a0·\u00a010 cores\u00a0·\u00a016\u00a0GB"
    assert out["tile"] == "of 16 GB"
    assert dict(out["keys"]) == {
        "Plex": "1.0 GB",  # 6.25% of 16 GB
        "NZBGet": "600 MB",
        "mediaman": "140 MB",
        "Everything else": "6.3 GB",  # 8 GB in use, less what the apps use
        "Free": "8.0 GB",
    }
    assert out["ticks"][-1] == "0 GB"


def test_without_it_the_server_and_plex_are_shares_and_nothing_is_turned_into_gb():
    out = _run("shares")
    assert out["note"] == ""
    assert out["tiles"][1:] == ["of the server", "of the server"]
    assert out["fig"] == "50%"
    assert out["keys"] == [["Plex", "6%"], ["Everything else", "44%"], ["Free", "50%"]]
    # The size comes from Docker: there is nothing to set.
    assert "memory" in out["quiet"] and "Settings" not in out["quiet"]


def test_a_cpu_figure_plex_left_out_reads_as_a_dash_and_plex_is_not_said_to_be_down():
    out = _run("unknown")
    assert "Plex isn’t answering" not in out["say"]
    assert (out["tile"], out["fig"]) == ("—", "—")
    assert dict(out["keys"])["Plex"] == "—"
    assert out["nan"] is False


def test_a_download_line_never_breaks_on_its_dots():
    sub = _run("unpacking")["sub"]
    assert "\u00a0\u00b7\u00a0imported once it’s done" in sub
    assert " \u00b7 " not in sub


def test_a_download_being_unpacked_is_not_drawn_as_busy():
    out = _run("unpacking")
    assert out["sub"].endswith("imported once it’s done")
    assert out["cls"] == "act-sub__val"


def _read(scenario: str):
    """What the scenario shows, with the no-break space between a figure and its unit as a space."""
    return json.loads(json.dumps(_run(scenario)).replace("\\u00a0", " "))


def test_the_queue_says_what_is_to_go_rounded_to_a_whole_gb_never_cut_down():
    out = _read("queue")
    assert out["head"] == "NZBGet · 6 in the queue · 2 GB to go"  # 1.86 GB, not "1 GB"
    assert out["under"] == "NZBGet · 1 in the queue · 1 GB to go"  # not "1024 MB"


def test_a_time_left_is_rounded_to_the_minute_before_it_is_split_into_hours():
    subs = _read("queue")["subs"]
    assert subs[0].endswith(" · 2 h left")  # 7190 s, not "1 h 60 min"
    assert subs[1].endswith(" · 1 h left")  # 3590 s, not "60 min"
    assert subs[2].endswith(" · 58 min left")  # 3500 s
    assert subs[3].endswith(" · 2 h left")  # an exact hour has no "0 min"


def test_a_finished_download_gives_no_time_left():
    subs = _read("queue")["subs"]
    assert subs[4] == "10.0 GB of 10.0 GB"
    assert subs[5].endswith("GB") and "left" not in subs[5]  # more done than its size


def test_last_asked_turns_to_hours_at_the_hour_and_never_says_60_min():
    assert _read("asked") == {
        "3560": "Last asked 59 min ago",
        "3580": "Last asked 1 hour ago",
        "5400": "Last asked 2 hours ago",
    }


def test_a_small_cpu_share_reads_under_a_tenth_not_zero_and_rounds_up_to_whole():
    assert _read("smallCpu") == {"0.02": "<0.1%", "0.06": "0.1%", "0.97": "1%", "0.5": "0.5%"}


def _honest(label: str) -> bool:
    """A round figure in the unit it names: whole KB, MB under a thousand, or GB, the last two
    to at most a half."""
    m = re.fullmatch(r"(\d+)(\.5)? (KB|MB|GB)/s", label)
    if m is None:
        return False
    if m[3] == "MB":
        return int(m[1]) < 1000
    return m[3] == "GB" or (not m[2] and int(m[1]) % 50 == 0)


def test_every_network_scale_reads_as_a_round_figure_down_up_and_halfway():
    for seen in _read("scales"):
        labels = [seen["top"], seen["up"], *seen["ticks"][:2], seen["ticks"][3]]
        assert all(_honest(t) for t in labels), seen
        assert seen["ticks"][0] == seen["top"]


def test_the_cpu_and_memory_graphs_scale_to_the_peak_not_to_the_whole_machine():
    assert _read("stackScales") == [["20%", "2 GB"], ["40%", "8 GB"], ["100%", "16 GB"]]


def test_with_up_not_known_no_up_scale_is_shown():
    out = _read("noUp")
    assert out["small"] is True
    assert out["ticks"][3] == ""


def test_needs_you_shows_only_what_waits_on_an_admin_and_says_when_nothing_does():
    out = _run("needsYou")
    indexer = "No indexer can be reached, so nothing new will download."
    assert [indexer, "Needs you"] in out["all"]
    assert ["The download engine is starting. Try again in a minute.", ""] in out["all"]
    assert out["needs"] == [[indexer, "Needs you"]]
    assert out["checked"] == "true"
    assert out["calm"][0][0] == "Nothing needs you"
    assert out["back"] > 1 and out["focused"] == "all"


def test_the_search_row_names_the_first_titles_counts_the_rest_and_opens_them():
    out = _plain("searching")
    assert out["many"]["first"] == (
        "Searching for 7 titlesHeron LakeThe Long CoastKestrel Pointand 4 more"
    )
    assert out["many"]["links"] == [
        ["Heron Lake", "tmdb-movie-11", "/#title=tmdb-movie-11"],
        ["The Long Coast", "tmdb-tv-22", "/#title=tmdb-tv-22"],
        ["Kestrel Point", "tmdb-movie-33", "/#title=tmdb-movie-33"],
        # The rest are opened where every search is listed.
        ["and 4 more", None, "/downloads"],
    ]
    assert out["one"]["first"] == "Searching for The Long Coast"
    assert out["one"]["links"] == [["The Long Coast", "tmdb-tv-22", "/#title=tmdb-tv-22"]]
    assert out["unnamed"] == {"first": "Searching for 3 titles", "links": []}


def test_a_line_that_counts_titles_leads_to_all_of_them():
    assert _run("seeAll") == [["See all 12", "/storage"]]


def test_a_title_to_press_is_not_redrawn_while_a_download_moves_on():
    out = _run("searching")
    assert out["moved"] == ["25%", "75%"]
    assert out["stayed"] is True


def test_a_line_says_its_reason_and_two_alike_stay_two():
    out = _plain("alike")
    assert out["first"] == [
        ["Salt Road needs attention", "Needs you"],
        ["Salt Road needs attention", "Needs you"],
        ["Heron Lake is waiting for space", "Needs you · Free some space"],
        ["Making room for Kestrel Point", "Evicting titles"],
    ]
    assert out["then"] == out["first"] + [["Eviction has stopped", "Needs you"]]


def test_as_live_moves_on_each_point_keeps_its_place_and_the_window_slides_by_one_transform():
    out = _run("steady")
    # One new at the right; the oldest is kept until it has slid off the left edge.
    assert out["after"][:-1] == out["before"]
    assert out["moved"] == -10  # two seconds of a 300 px minute
    assert out["slide"] == [0, -10] and out["linear"] == "linear"


def test_with_reduced_motion_the_window_steps_once_an_answer():
    assert _run("stepped") == {"moved": -10, "slides": 0}


def test_the_scale_holds_while_its_peak_is_in_the_window_and_shrinks_once_it_has_gone():
    assert _read("scaleHolds") == ["750 MB/s"] * 4 + ["25 MB/s"]


def test_the_crosshair_stands_on_the_nearest_reading_and_stays_on_it_as_the_window_slides():
    out = _read("hoverTime")
    assert out["near"]["when"] == "11:59:35"  # reading 17, not the even 11:59:36
    assert "27 MB/s" in out["near"]["tip"]
    assert out["near"]["hair"] == "translateX(175.0px)"
    assert out["after"]["when"] == "11:59:35"
    assert out["after"]["hair"] == "translateX(165.0px)"


def test_the_arrow_keys_move_a_graph_s_crosshair_from_reading_to_reading():
    assert _run("keys") == {"back": "11:59:58", "home": "11:59:00", "end": "12:00:00"}


def test_a_period_on_its_way_or_failed_says_so_over_the_graph():
    out = _run("waits")
    assert out["loading"] == "Loading the last hour…"
    assert out["failed"] == "Can’t load the last hour\u00a0·\u00a0trying again"


def test_another_period_fades_in_once_and_nothing_is_eased_from_the_old_graph():
    assert _run("fade") == {"frames": 0, "fades": 3}


def test_a_screen_reader_hears_a_graph_s_value_now_and_its_peak():
    assert "Down now 200 MB/s, at most 200 MB/s at 11:30." in _read("summary")


def test_the_times_under_a_graph_fall_on_round_boundaries_and_slide_with_it():
    out = _run("ticks")
    assert out["live"] == [["11:59:00", 0], ["11:59:20", 100], ["11:59:40", 200], ["12:00:00", 300]]
    assert [t for t, _ in out["1h"]] == ["11:00", "11:15", "11:30", "11:45", "12:00"]
    assert ["Sat", 150] in out["24h"]  # midnight is named by its day
    # A label that would cross either edge is not shown at all, never cut in two.
    assert out["liveShown"] == ["11:59:20", "11:59:40"]
    assert out["1hShown"] == ["11:15", "11:30", "11:45"]


def test_a_new_time_label_is_measured_with_its_fade_off_so_one_outside_never_flashes():
    out = _run("labelFirstLook")
    assert out["measured"] and set(out["measured"]) == {"none"}
    assert out["after"] == [""]  # the fade is back once it is laid out


def test_a_label_is_shown_only_once_it_is_whole_from_where_the_slide_starts_to_its_end():
    out = _run("cutLabel")
    # 12:00:00 ends answer 3's slide whole, at 270 px, but starts it 10 px further right, cut.
    assert out["shown"] == [False, False, False, True]
    # Drawn anew at 200 px wide, the slide before it no longer counts.
    assert out["wider"] is True


def test_the_same_answer_drawn_again_after_a_long_jump_keeps_the_newest_reading_at_the_edge():
    assert _run("sameEnd") == {"slid": 300, "again": 300}


def test_a_grown_graph_s_name_for_a_screen_reader_starts_its_sentence_with_a_capital():
    assert ", the last minute. Now 50%" in _run("bigSaid")


def test_a_bucket_still_filling_is_never_drawn_and_appears_once_at_its_final_value():
    out = _read("partial")
    assert (out["first"], out["then"]) == (100, 101)
    assert out["kept"] is True  # nothing drawn before moved when it came
    assert out["tops"] == ["250 MB/s", "250 MB/s"]  # its 5 GB/s so far set no scale
    assert out["tails"] == 0


def test_a_reading_with_none_beside_it_is_drawn_as_a_dot_you_can_see():
    line = _run("lone")["line"]
    radii = sorted(float(r) for r in re.findall(r"a([\d.]+) ", line))
    assert radii[-1] == 1  # a ring 1 px out, not a speck
    # One within half the thinnest 1.5 px stroke as well, so the dot has no hollow centre.
    assert radii[0] <= 0.75


def test_a_period_s_first_graph_is_drawn_at_its_own_scale_with_one_fade_and_no_stretch():
    assert _run("firstDraw") == {"stretches": 0, "fades": 3}


def test_a_day_mark_under_the_month_graph_keeps_its_day_and_month_together():
    marks = _run("dayMarks")
    assert marks and all(re.fullmatch(r"\d{1,2}\u00a0[A-Za-z]{3}", m) for m in marks)


def test_the_window_slides_on_without_a_jump_when_the_paths_are_laid_out_again():
    assert _run("reanchor") == []


def test_times_stay_on_local_quarter_hours_and_days_through_a_clock_change():
    out = _run("clockChange")
    assert out["spring"]["1h"] == [
        ["00:30", 0],
        ["00:45", 75],
        ["02:00", 150],
        ["02:15", 225],
        ["02:30", 300],
    ]
    assert out["autumn"]["1h"] == [
        ["01:30", 0],
        ["01:45", 75],
        ["01:00", 150],
        ["01:15", 225],
        ["01:30", 300],
    ]
    assert out["spring"]["24h"] == [["12:00", 63], ["18:00", 138], ["Sun", 213], ["06:00", 275]]
    assert out["autumn"]["24h"] == [["12:00", 50], ["18:00", 125], ["Sun", 200], ["06:00", 288]]


def test_a_graph_with_nothing_to_draw_says_so_in_a_sentence_of_its_own():
    assert _read("emptySaid") == "Network, the last hour. Nothing recorded yet. Show larger"


def test_a_paint_that_throws_shows_the_graphs_broken_logs_once_and_the_asking_goes_on():
    out = _run("paintThrows")
    assert out["asked"] == 3  # both broken answers, then the one that mends it
    assert out["logged"] == 1
    assert all(
        c == {"broken": True, "note": "Can’t show this graph\u00a0·\u00a0trying again"}
        for c in out["broken"]
    )
    assert all(c == {"broken": False, "note": None} for c in out["mended"])
    assert out["down"] == "300 MB/s"
    # A screen reader hears it too, and the graph's summary is back once it mends.
    assert all("Can’t show this graph" in said for said in out["brokenSaid"])
    assert all("Can’t" not in said and " now " in said.lower() for said in out["mendedSaid"])


def test_a_401_handed_back_stops_the_asking_and_says_signed_out_not_unreachable():
    out = _run("signedOut")
    assert (out["asked"], out["waiting"]) == (0, 0)
    assert out["foot"] == "Signed out\u00a0·\u00a0sign in again"
    assert out["graph"] is True  # what was drawn stays; no failure screen over it


def test_a_401_before_anything_has_come_takes_the_skeleton_down_and_says_signed_out():
    out = _run("signedOutFirst")
    assert out["skeleton"] is False
    assert out["say"].startswith("Signed out")
    assert out["foot"] == "Signed out\u00a0·\u00a0sign in again"


def test_the_asking_goes_on_after_a_fetch_that_fails_before_the_first_answer_and_after():
    out = _plain("askingGoesOn")
    assert out["before"] == {"asked": 2, "say": "Couldn’t load activity"}
    assert out["drawn"] is True
    assert out["after"] == 3  # the answer that mends it, then two more that fail
    assert out["foot"] == "Can’t reach mediaman · retrying"


def test_the_failure_notice_is_not_rebuilt_while_the_asking_keeps_failing():
    assert _run("failureKept") == {"same": True}


def test_try_again_is_busy_while_it_asks_and_ready_again_in_place_when_it_fails():
    out = _run("retryBusy")
    assert out["busy"] == {"busy": "true", "disabled": "true", "more": 0}
    assert out["after"] == {"busy": None, "disabled": None}
    assert (out["sameAlert"], out["sameButton"], out["focused"]) == (True, True, True)


def test_try_again_that_brings_the_figures_leaves_the_focus_on_its_tab():
    assert _run("retryComes") == {"drawn": True, "focus": "space-tab-activity"}


def test_a_new_figure_is_written_once_and_rolls_in_from_the_side_it_moved_from():
    out = _run("roll")
    assert out["rise"] == ["translateY(4px)"]
    assert out["same"] == 0  # the same figure again is left alone
    assert out["fall"] == ["translateY(-4px)"]
    assert out["texts"] == ["300 MB/s", "50 MB/s"]  # no value between, frame by frame


def test_a_bar_segment_takes_its_new_share_at_once_and_eases_there_by_transform():
    out = _run("barSlide")
    assert out["share"] == 40
    # Plex went from 10% of the bar's sum to 40%: drawn at its new width, scaled from its old.
    assert out["plex"] == [["translateX(0.00px) scaleX(0.2500)", "none"]]
    assert out["moved"] >= 2  # the segments after it slide over as well


def test_nothing_on_the_activity_tab_transitions_a_property_that_lays_the_page_out():
    css = (
        Path(__file__).parents[3] / "src/mediaman/web/static/css/_watch_activity.css"
    ).read_text()
    layout = re.compile(
        r"\b(flex(-grow|-basis)?|width|height|left|right|top|bottom|margin\S*|padding\S*)\b"
    )
    for rule in re.findall(r"transition:\s*([^;}]+)", css):
        for part in rule.split(","):
            assert not layout.match(part.strip()), part
