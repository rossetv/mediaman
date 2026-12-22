"""The TV's player over the app: its controls, the Audio & subtitles panel, the remote's keys and
a phone taking the TV over, run through the real tv.js and tv/tracks.js against a fake server."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(
        HARNESS, "player", scenario, *args, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_controls_offer_tracks_and_the_next_episode_only_where_there_are_some() -> None:
    out = _run("controls")
    assert out["full"] == [
        "10Back 10 seconds",
        "Pause",
        "10Forward 10 seconds",
        "Audio & subtitles",
        "Next episode",
        "Stop",
    ]
    # With nobody chosen on the TV the tracks route would refuse, and a film has no next episode.
    assert out["bare"] == ["10Back 10 seconds", "Pause", "10Forward 10 seconds", "Stop"]


def test_a_track_picked_in_the_panel_is_sent_for_this_play_and_the_panel_goes() -> None:
    out = _run("pick")
    assert out["opened"][0] == "tk-o on f English5.1"
    assert "tk-o on Off" in out["opened"]
    assert out["moved"][1] == "tk-o f FrenchStereo"
    assert out["sent"] == [{"play_id": "p1", "audio": "2"}]
    assert out["gone"] and out["polled"]
    assert out["ov"] == "ov"


def test_subtitles_picked_in_their_column_are_sent_as_subtitles() -> None:
    assert _run("pickSubtitles") == [{"play_id": "p1", "subtitle": "31"}]


def test_the_panel_says_which_subtitles_give_up_the_original() -> None:
    assert _run("subtitleSides", "cues") == ["Forced · Plays converted"]
    # A TV that draws no subtitles converts for every one: none is set apart.
    assert _run("subtitleSides", "none") == ["Forced"]


def test_a_refused_change_keeps_the_panel_and_says_why() -> None:
    out = _run("refused")
    assert out["open"] and "isn’t there any more" in out["said"]


def test_an_audio_plex_refused_is_said_with_the_old_one_kept_and_the_next_pick_goes_on() -> None:
    out = _run("keptOld")
    assert out["said"] == "That audio can’t be played. Kept the one you had."
    assert out["options"][:2] == ["tk-o on English5.1", "tk-o f FrenchStereo"]
    assert out["sent"][-1] == {"play_id": "p3", "audio": "2"}


def test_a_refused_change_answered_after_the_panel_went_is_said_all_the_same() -> None:
    out = _run("keptOld", "closed")
    assert not out["open"] and out["toast"] == "That audio can’t be played. Kept the one you had."


def test_the_panel_says_a_change_to_someone_elses_play_is_for_this_play_only() -> None:
    out = _run("whose")
    assert out["other"] == (
        "Audio and subtitles for this play only; tobias’ stay as they are."
        " Quality, kept as maren’s on this TV."
    )
    assert out["own"] == (
        "maren’s audio and subtitles, kept for Glass Orchard. Quality, kept as maren’s on this TV."
    )
    # An episode's choice is kept for the whole show; the name is written as everywhere on the TV.
    assert out["episode"].startswith(
        "maren’s audio and subtitles, kept for every episode of Glass Orchard."
    )


def test_the_controls_go_while_the_panel_is_over_them() -> None:
    assert _run("under") == {"open": "ov tk-on", "closed": "ov"}


def test_a_back_key_the_browser_also_turns_into_history_back_is_taken_once() -> None:
    assert _run("backOnce") == {"before": "ov", "after": "ov hide", "prevented": True}


def test_back_in_the_browsers_history_never_leaves_the_page_while_a_film_is_up() -> None:
    out = _run("entries")
    assert out["playing"] >= 1 and out["after"] >= 1 and out["still"]


@pytest.mark.parametrize("how", ["key", "popstate"])
def test_back_closes_the_panel_and_leaves_the_film_and_its_controls(how: str) -> None:
    out = _run("back", how)
    assert out == {"gone": True, "sent": 0, "ov": "ov", "held": "b3"}


def test_the_remotes_rewind_key_and_a_named_next_track_key_work() -> None:
    assert _run("keys") == {"back": 10, "asked": ["next"]}


@pytest.mark.parametrize("how", ["flag", "none", "false"])
def test_back_held_down_in_the_player_is_one_back(how: str) -> None:
    # Whether or not the browser marks the repeats: the controls go, and the film plays on.
    out = _run("backHeld", how)
    assert out == {"before": "ov", "after": "ov hide", "asked": [], "playing": True}


def test_arrows_step_at_once_with_the_controls_away_and_a_few_times_a_second_held() -> None:
    out = _run("arrowsHidden")
    assert out["hidden"] == "ov hide"
    # The step, with the controls and the seek's bubble, the focus where it was.
    assert out["first"] == {"step": 10, "ov": "ov seeking", "focus": out["focus"]}
    assert 3 <= out["held"]["steps"] <= 6 and out["held"]["focus"] == out["focus"]
    # Held, every step is ten seconds: the arrows never speed up as the skip buttons do.
    assert out["held"]["sizes"] == [10]
    # Its repeats seek nothing while held; let go, the film goes where the run ended, once.
    assert out["held"]["seeks"] == 0 and out["held"]["went"] == out["held"]["run"]
    # Let go, the arrows move along the controls again, and seek nothing.
    assert out["shown"]["seeks"] == 0 and out["shown"]["focus"] != out["focus"]


def test_a_browsers_own_back_reaches_the_player() -> None:
    out = _run("popstate")
    assert out == {"before": "ov", "after": "ov hide", "playing": True}


def test_a_click_on_the_bar_goes_to_that_place() -> None:
    assert _run("seek") == {"to": 720, "playing": True}


def test_the_seek_bubble_says_where_a_run_of_steps_went_and_how_far_in_all() -> None:
    out = _run("seekBubble")
    # 10 + 10 + 10 + 30 + 30: the fourth step of a run is 30 s.
    assert out["on"]["ov"] == "ov seeking" and out["on"]["run"] == "+1:30"
    minutes, seconds = out["from"].split(":")
    assert out["on"]["to"] == "{}:{:02d}".format(*divmod(int(minutes) * 60 + int(seconds) + 90, 60))
    assert out["gone"] == "ov"
    # A new run, back, counts from where it began, with a true minus sign.
    assert out["back"]["run"] == "−10 s" and out["back"]["ov"] == "ov seeking"


def test_a_run_s_total_is_its_steps_and_not_the_film_playing_on_between_them() -> None:
    # 3 x 10 + 4 x 30 + 5 x 60, over almost five seconds of play.
    assert _run("seekBubble")["long"] == "+7:30"


def _number(value: str) -> float:
    return float(re.search(r"-?[\d.]+", value)[0])


@pytest.mark.parametrize("press", ["paused", "played"])
def test_controls_drawn_anew_as_ok_pauses_or_plays_start_where_they_were(press: str) -> None:
    """The bar, the knob and the focus are set before anything is laid out, so that none of them
    moves in from nowhere: only the overlay's own state then changes."""
    out = _run("pauseCarries")
    done = out[press]
    read = next(i for i, step in enumerate(done) if step.endswith(" read"))
    first = {}
    for step in done[:read]:
        node, what, value = step.split(" ", 2)
        first.setdefault((node, what), value)
    assert abs(_number(first[("pr", "transform")]) - _number(out["before"]["pr"])) < 0.001
    assert abs(_number(first[("kn", "transform")]) - _number(out["before"]["kn"])) < 1
    assert first[("b1", "class")] == "b f"
    # The overlay drawn anew is in the state it was in until that first layout.
    assert first[("ov", "class")] == ("ov" if press == "paused" else "ov paused")


def test_the_seek_bubble_stays_inside_the_bar_and_points_at_the_knob() -> None:
    out = _run("bubbleEnds")
    for end, inside in (("start", 120), ("end", 1680 - 120)):
        knob = _number(out[end]["tip"])
        bubble, tail = _number(out[end]["bubble"]), _number(out[end]["tail"])
        # Half the bubble's width from the bar's end, its 20 px pointer centred over the knob.
        assert knob + bubble == pytest.approx(inside), end
        assert bubble + tail == -10, end


def test_the_bar_shows_what_the_browser_holds_from_where_the_film_plays() -> None:
    out = _run("buffered")
    assert out["held"] == "scaleX(0.1500)"  # 432 of 2880 s
    assert out["elsewhere"] == "scaleX(0.0000)"


def test_the_time_left_has_a_true_minus_sign() -> None:
    assert _run("buffered")["left"].startswith("−")


def test_a_phone_taking_over_is_told_and_the_tv_comes_back_to_the_same_screen() -> None:
    out = _run("takeover", "phone")
    assert out["during"]["toast"] == "tvx-toast on"
    assert out["during"]["said"] == (
        "<b>tobias</b> sent <em>Dune &#60;Part Two&#62;</em> from their phone"
    )
    # The app's screens are out of the page while the film plays.
    assert "tv-page" in out["during"]["page"].split() and not out["during"]["up"]
    assert set(out["page"].split()) == {"tv-still", "is-app"}
    assert out["up"] and out["top"] == "detail"
    assert out["focused"] and out["refocused"] == out["focused"]


def test_the_app_stays_in_the_page_while_it_fades_out_over_a_film() -> None:
    assert _run("appFadesOut")["kept"] >= 150


def test_a_film_the_tv_started_itself_brings_no_toast() -> None:
    assert _run("takeover", "tv")["during"]["toast"] == "tvx-toast"


@pytest.mark.parametrize("how", ["", "quick", "marked"])
def test_back_hides_the_controls_then_stops_and_the_app_is_back_on_its_screen_and_card(
    how: str,
) -> None:
    # A quick second press is a press, not taken for the first one held down.
    out = _run("backFromScreen", how)
    assert out["before"] == "ov"
    assert out["hid"] == {"ov": "ov hide", "asked": 0}
    assert out["asked"] == ["stop"]
    assert out["up"] and out["top"] == "detail" and out["refocused"] == out["focused"] == "d2"


def test_back_from_a_phones_film_with_no_app_screen_opens_the_apps_home() -> None:
    out = _run("backFromNowhere")
    assert not out["left"] and out["asked"] == ["stop"]
    assert out["up"] and out["top"] == "home"


def test_back_on_a_tv_without_the_app_brings_the_controls_and_stops_nothing() -> None:
    assert _run("backNoApp") == {"hidden": "ov hide", "shown": "ov", "asked": 0}


@pytest.mark.parametrize("key_first", ["1", ""])
def test_an_apps_back_and_the_leave_of_full_screen_it_made_are_one_back(key_first: str) -> None:
    assert _run("fullLeftAppBack", key_first) == {"made": []}


def test_a_keyless_leave_of_full_screen_in_a_film_brings_its_controls_and_stops_nothing() -> None:
    out = _run("fullLeftPlaying")
    assert (out["hidden"], out["shown"]) == ("ov hide", "ov")
    assert out["asked"] == [] and out["made"] == []


@pytest.mark.parametrize("how", ["title", "ref"])
def test_episodes_stops_the_episode_and_opens_its_shows_title_screen_once(how: str) -> None:
    out = _run("episodes", how)
    assert out["buttons"][-2:] == ["Episodes", "Stop"]
    assert out["asked"] == ["stop"]
    assert out["up"] and out["top"] == "title" and out["titles"] == ["title show-5"]


def test_a_film_has_no_episodes_button() -> None:
    assert "Episodes" not in _run("episodes", "film")["buttons"]


def test_back_on_are_you_still_watching_continues() -> None:
    out = _run("stillBack")
    assert "Are you still watching?" in out["shown"] and out["asked"] == ["next"]


def test_a_seek_into_the_last_credits_offers_the_next_episode_without_a_countdown() -> None:
    out = _run("seekCredits")
    assert out["card"]["says"].startswith("Next episode S1")
    assert out["card"]["focused"] == "b1" and not out["card"]["counts"]
    # Seeking back out of the credits takes the card away.
    assert "Watch credits" not in out["after"] and "Pause" in out["after"]


def test_a_track_plex_gives_no_name_is_named_by_its_language() -> None:
    names = _run("trackNames")
    assert names[:2] == ["tk-o on f Japanese5.1", "tk-o Track 2Stereo"]
    # Plex's name repeats the layout the line under it says: the language alone stands for it.
    assert names[2] == "tk-o FrenchStereo"


def test_the_panel_stays_open_as_the_picture_restarts_and_says_plex_refused_the_change() -> None:
    out = _run("keptAcrossRestart")
    assert out["during"] and out["open"]
    assert out["said"] == "That audio can’t be played. Kept the one you had."
    assert out["toast"] == "tvx-toast"
    assert not out["other"]


def test_a_long_track_list_fades_where_there_is_more() -> None:
    assert _run("fades") == {
        "top": "tk-view is-down",
        "mid": "tk-view is-up is-down",
        "end": "tk-view is-up",
    }


def test_the_panel_does_not_jump_where_focus_scrolls_despite_prevent_scroll() -> None:
    assert _run("focusScroll") == [0, 0, 0]


@pytest.mark.parametrize("how", ["still", "drift", "click"])
def test_a_pointer_held_over_a_long_track_list_moves_neither_the_focus_nor_the_list(how) -> None:
    out = _run("pickerHeld", how)
    assert out["errors"] == []
    assert out["lit"] == [out["was"]] == [4] and out["shifts"] == [0]


def test_a_drifting_pointer_takes_no_option_from_the_one_keys_moved_to() -> None:
    out = _run("pickerHeld", "keyed")
    assert out["errors"] == []
    # Two down from the fifth, its list moved by the keys and by nothing after.
    assert out["lit"] == [out["was"]] == [6] and out["shifts"] == [416]


def test_a_drifting_pointer_neither_takes_the_controls_focus_nor_keeps_them_up() -> None:
    out = _run("controlsHeld")
    assert (out["over"], out["keyed"], out["seen"]) == ([1], [0], ["0"])
    assert "hide" in out["ov"]


def test_pairing_another_person_from_the_app_asks_for_no_press_to_unlock_sound() -> None:
    said = _run("pairedInApp")
    assert "Each of you can start, pause and stop" in said
    assert "Press OK" not in said


def test_unpairing_from_the_app_goes_straight_to_the_unpaired_screen() -> None:
    out = _run("unpairInApp")
    # The remote-only screen the app covered is not left to fade out over the next one.
    assert out["leaving"] == ""
    assert out["said"].startswith("mediaman This TV was unpaired")


def test_tracks_plex_refused_are_answered_with_the_usual_ones_not_a_try_again() -> None:
    out = _run("usualTracks")
    assert out["buttons"] == ["Play with my usual tracks", "Back"]
    assert "Try again" not in out["said"]
    # It asks, rather than saying it already plays them.
    assert "usual audio and subtitles instead?" in out["said"]
    assert out["asked"] == ["again"]


@pytest.mark.parametrize(
    ("card", "both"),
    [
        # A countdown is held first, as a pause would, and gone on from by the key pressed again.
        ("next", ["hold", "next"]),
        ("still", ["next"]),
    ],
)
def test_play_on_the_next_episode_or_still_watching_card_is_its_first_answer(
    card: str, both: list[str]
) -> None:
    assert _run("playKeyOn", card) == {"play": ["next"], "both": both}


def test_a_column_the_focus_leaves_shows_its_ticked_option_again() -> None:
    out = _run("columnLeft")
    assert out["down"][1] != ""
    assert out["left"][1] == ""


def test_a_track_plex_gives_no_name_is_named_in_its_own_language_as_plex_names_others() -> None:
    names = _run("unnamed")
    assert any("Deutsch" in o for o in names) and not any("German" in o for o in names)


def test_subtitles_go_by_their_language_in_its_own_words_not_their_format_when_unshared() -> None:
    names = _run("subtitleNames")
    assert any(o.endswith("Français") for o in names)
    assert any("English" in o and "Hard of hearing" in o for o in names)
    assert any(o.endswith("Unknown") for o in names)
    assert not any(re.search(r"SRT|PGS|ASS|\(", o) for o in names), names


def test_subtitles_that_would_read_the_same_are_told_apart_by_format_then_by_place() -> None:
    assert _run("subtitleTwins") == [
        "Off",
        "EnglishTrack 1",
        "EnglishPGS",
        "EnglishTrack 3",
        "Français",
    ]


def test_a_file_that_listens_after_the_first_poll_is_given_it_at_once() -> None:
    assert _run("lateListener") == ["Living room"]


def _copies(scenario: str, *args: str):
    result = run_node(
        HARNESS, "copies", scenario, *args, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_tv_tells_what_its_browser_decodes_less_what_did_not_play_on_it_lately() -> None:
    assert _copies("told") == {
        # A sort kept for more than a week is tried again.
        "failed": ["h264-4k"],
        "h264_level": 42,
        "hevc_ts": False,
        "hevc_mp4": True,
        "main10": False,
        "uhd": False,
        "hdr": False,
        "dv5": False,
        "ac3": False,
        "eac3": False,
        "eac3_fmp4": False,
    }


@pytest.mark.parametrize(("version", "after"), [("1.7.4", True), ("1.5.20", False)])
def test_a_tv_on_hls_js_tells_hevc_in_mpeg_ts_once_an_hls_js_that_demuxes_it_has_come(
    version, after
) -> None:
    assert _copies("hlsHevc", version) == {"before": False, "after": after}


def test_the_tv_tells_the_dolby_sound_its_browser_decodes() -> None:
    assert _copies("sound", "own") == {"ac3": True, "eac3": True, "eac3_fmp4": True}
    assert _copies("sound", "none") == {"ac3": False, "eac3": False, "eac3_fmp4": False}


def test_a_dolby_copy_with_no_sound_decoded_is_asked_for_again_in_stereo_once_and_kept() -> None:
    out = _copies("silent", "0", "proven")
    [asked] = out["first"]
    assert (asked["what"], asked["paused"]) == ("again", False)
    sound = ("ac3", "eac3", "eac3_fmp4")
    assert [asked["decodes"][k] for k in sound] == [False, False, False]
    assert out["kept"].startswith("surround@")
    assert out["after"] == 1
    assert [out["told"][k] for k in sound] == [False, False, False]
    assert "surround" not in out["told"]["failed"]


def test_a_count_that_never_rose_on_this_tv_is_not_taken_for_no_sound() -> None:
    out = _copies("silent", "0")
    assert (out["first"], out["kept"], out["counts"], out["told"]["eac3"]) == ([], None, None, True)


def test_a_proof_kept_from_sound_not_sent_as_dolby_is_forgotten_and_its_stereo_runs_out_alone() -> (
    None
):
    out = _copies("silent", "0", "old")
    assert out["oldCounts"] is None
    assert (out["first"], out["counts"]) == ([], None)
    # Stereo already kept stays until its days are up.
    assert "surround@" in out["kept"] and out["firstTold"]["eac3"] is False


def test_a_count_seen_rising_on_surround_sound_is_remembered_for_the_plays_after() -> None:
    assert _copies("counted", "6")["counts"]


def test_a_count_seen_rising_on_stereo_sound_is_not_taken_as_proof_for_dolby() -> None:
    assert _copies("counted", "2")["counts"] is None


@pytest.mark.parametrize("sent", ["none", "aac", "old"])
def test_a_count_rising_on_a_surround_track_not_sent_as_dolby_proves_nothing(sent) -> None:
    # Converted by the server (none), sent as many-channel AAC, or from a server that does not say.
    assert _copies("counted", "6", sent)["counts"] is None


@pytest.mark.parametrize("bytes_", ["4096", "none"])
def test_a_dolby_copy_whose_sound_decodes_or_is_not_counted_stays_as_it_is(bytes_) -> None:
    out = _copies("silent", bytes_)
    assert (out["first"], out["kept"], out["told"]["eac3"]) == ([], None, True)


def test_an_original_the_browser_cannot_decode_is_asked_for_converted_once_and_kept() -> None:
    out = _copies("error", "3")
    [asked] = out["first"]
    assert (asked["what"], asked["paused"], asked["decodes"]["failed"]) == (
        "again",
        False,
        ["hevc-mp4"],
    )
    assert out["kept"].startswith("hevc-mp4@")
    # Once: a second error of the same play is a stream's like any other.
    assert out["after"] == 1
    assert out["failed"] == ["hevc-mp4"]


@pytest.mark.parametrize(
    ("code", "when"),
    [
        ("2", "described"),
        # A native player's word for a playlist that did not come, before any stream was read.
        ("4", "early"),
    ],
)
def test_an_original_that_fails_on_the_network_is_loaded_again_and_its_sort_not_kept(
    code, when
) -> None:
    out = _copies("error", code, when)
    assert (out["first"], out["kept"]) == ([], None)


def test_a_format_refused_once_the_stream_was_read_is_kept_as_not_decoded() -> None:
    out = _copies("error", "4", "described")
    assert len(out["first"]) == 1
    assert out["kept"].startswith("hevc-mp4@")


def test_segments_that_come_with_nothing_played_are_no_fault_of_the_original() -> None:
    assert _copies("buffered") == {"asks": [], "kept": None}


@pytest.mark.parametrize(
    ("what", "asked", "kept"),
    [("silent", 1, True), ("picture", 0, False), ("converted", 0, True)],
)
def test_an_original_that_shows_no_picture_is_asked_for_converted_and_one_that_does_is_cleared(
    what, asked, kept
) -> None:
    out = _copies("noPicture", what)
    assert len(out["asks"]) == asked
    assert out["kept"].startswith("hevc-mp4@") is kept


def test_a_converted_stream_that_errors_is_loaded_again_and_nothing_is_kept() -> None:
    assert _copies("convertedError") == {"asks": [], "kept": None}


@pytest.mark.parametrize(("how", "left"), [("sort", ["h264"]), ("all", [])])
def test_a_tv_told_to_forget_a_sort_it_kept_as_failing_says_once_that_it_forgot(how, left) -> None:
    out = _copies("forget", how)
    assert out["before"] == ["hevc-mp4", "h264"]
    # The first poll after says so, with what is left; those after it say nothing more.
    assert out["after"][0] == [left, True]
    assert all(entry == [None, False] for entry in out["after"][1:])
    assert len(out["after"]) > 1


def test_an_original_that_keeps_stalling_is_asked_again_converted_and_not_kept_as_failed() -> None:
    out = _copies("stalls")
    assert [a["what"] for a in out["asks"]] == ["again"]
    assert out["kept"] is None


@pytest.mark.parametrize("how", ["seeks", "apart"])
def test_waits_after_a_seek_or_a_long_play_apart_do_not_convert_an_original(how) -> None:
    assert _copies("stallsNotCounted", how)["asks"] == []


@pytest.mark.parametrize(
    "why",
    [
        "image_subtitles",
        "too_big_to_level",
        "subtitle_unreadable",
        "no_details",
        # Known before it starts that this TV, or Plex, converts it: nothing failed.
        "browser_cannot_play",
        "dolby_vision",
        "plex_converts",
    ],
)
def test_a_play_converted_as_expected_says_nothing_of_a_fallback(why) -> None:
    assert not _copies("said", f"why:{why}")["shown"]
    assert _copies("said", "why:start_failed")["shown"]


def test_an_original_that_failed_to_start_says_so_unless_a_quality_was_picked_by_hand() -> None:
    said = _copies("said", "server")
    assert said["shown"] and said["text"].endswith("Original didn’t play on this TV. Playing 1080p")
    assert not _copies("said", "hand")["shown"]
    assert not _copies("said", "original")["shown"]


@pytest.mark.parametrize("play", ["new", "same"])
def test_an_original_that_fails_here_says_so_on_the_converted_play_that_replaces_it(play) -> None:
    out = _copies("fellBack", play)
    assert out["asked"] == ["again"]
    assert out["shown"] and out["text"].endswith("Original didn’t play on this TV. Playing 1080p")


@pytest.mark.parametrize("how", ["copy", "start"])
def test_a_later_play_of_a_title_whose_original_failed_does_not_say_so_again(how) -> None:
    assert _copies("fellBackLater", how) == {"first": True, "gone": True, "later": False}


def test_titles_the_server_failed_to_start_played_in_turn_say_so_once_each() -> None:
    assert _copies("startFailedInTurn") == [True, True, False]


def test_an_original_that_failed_here_is_said_on_the_play_that_runs_after_a_retry() -> None:
    out = _copies("fellBackRetried")
    assert out["shown"] and out["text"].endswith("Original didn’t play on this TV. Playing 1080p")


def test_the_notice_names_the_quality_the_server_converted_to_over_the_picture_width() -> None:
    said = _copies("said", "named")
    assert said["text"].endswith("Playing 720p")


def test_what_the_tv_decodes_is_told_once_then_only_after_a_gap_a_restart_or_a_change() -> None:
    out = _copies("once")
    assert out["start"][0] and not any(out["start"][1:]) and len(out["start"]) > 1
    # A failed poll may be mediaman going down: the next that is answered tells it all again.
    assert out["failed"][0] and not any(out["failed"][1:])
    # The first answer from a new run of mediaman is followed by a poll that tells it.
    assert out["restarted"][:2] == [False, True] and not any(out["restarted"][2:])
    assert out["sort"].count(True) == 1 and out["last"] == ["hevc-mp4"]


@pytest.mark.parametrize(
    ("how", "told"),
    [
        ("hdr", True),
        ("sdr", False),
        # Chrome before 98, as on LG's webOS, knows no dynamic-range query: Main 10 stands for HDR.
        ("old", True),
        ("old8", False),
    ],
)
def test_hdr_is_told_from_the_display_or_on_an_older_browser_from_main10(how, told) -> None:
    out = _copies("hdr", how)
    assert out["told"] is told
    # An HDR copy that does not decode is asked for converted, its sort told as failed.
    assert out["failed"] == [["hevc-10-hdr-mp4"]]


def test_a_tv_whose_settings_turn_hdr_and_surround_off_says_it_decodes_neither() -> None:
    off = _copies("switched", "off")
    assert off["first"] is True
    assert [off[k] for k in ("hdr", "ac3", "eac3", "eac3_fmp4")] == [False] * 4
    on = _copies("switched", "on")
    assert [on[k] for k in ("hdr", "ac3", "eac3", "eac3_fmp4")] == [True] * 4
