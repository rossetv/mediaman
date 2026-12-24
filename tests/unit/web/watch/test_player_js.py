"""player.js in a fake DOM: quality switches, the next-episode card, keys and controls.

Each test renders the real player markup, runs player.js on it through
``player_harness.js`` under node, and checks what the person would see.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import jinja2
import pytest

from mediaman.domain.library.metadata.plex_quality import quality_rows
from mediaman.domain.library.metadata.plex_watch import PlexItem
from tests.helpers.node_batch import run_node

REPO = Path(__file__).resolve().parents[4]
HARNESS = Path(__file__).with_name("player_harness.js")
# The page's own markup, without the site chrome around it.
_ENV = jinja2.Environment(
    loader=jinja2.ChoiceLoader(
        [
            jinja2.DictLoader(
                {
                    "base.html": "<title>{% block title %}{% endblock %}</title>"
                    "{% block content %}{% endblock %}"
                }
            ),
            jinja2.FileSystemLoader(REPO / "src/mediaman/web/templates"),
        ]
    ),
    autoescape=True,
)

EPISODE = {
    "item": {
        "rating_key": "501",
        "title": "The Long Coast",
        "subtitle": "S2 · E4",
        "duration_s": 3000.0,
        "show_key": "77",
    },
    "start_s": 0,
    "back_href": "/watch/show/77",
    "next": {"href": "/watch/play/502", "label": "S2 · E5 · High Tide", "show_key": "77"},
    "show_href": "/show/the-long-coast-77/season-2",
    "qualities": quality_rows(
        PlexItem("episode", "501", "Low Water", "", None, 3000, "2", None, False)
    ),
}
MOVIE = {
    **EPISODE,
    "item": {**EPISODE["item"], "show_key": None},
    "next": None,
    "show_href": None,
    "back_href": "/watch/movie/501",
}


def _markup(tmp_path_factory, context: dict[str, Any]) -> Path:
    html = _ENV.get_template("watch_player.html").render(**context)
    path = tmp_path_factory.mktemp("player") / "player.html"
    path.write_text(html)
    return path


@pytest.fixture(scope="module")
def markup(tmp_path_factory) -> Path:
    return _markup(tmp_path_factory, EPISODE)


@pytest.fixture(scope="module")
def last_episode(tmp_path_factory) -> Path:
    return _markup(tmp_path_factory, {**EPISODE, "next": None})


def run(
    markup: Path,
    scenario: str,
    *,
    reduced: bool = False,
    saved: dict[str, str] | None = None,
    plays: str | None = None,
    pages: dict[str, Path] | None = None,
) -> Any:
    args = [str(markup), scenario] + (["reduced"] if reduced else [])
    args += [json.dumps(saved)] if saved or plays else []
    args += [plays] if plays else []
    others = json.dumps({href: str(path) for href, path in (pages or {}).items()})
    done = run_node(HARNESS, *args, env={"PLAYER_PAGES": others})
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_a_quality_switch_holds_the_last_frame_until_the_new_stream_plays(markup):
    out = run(markup, "quality_switch")
    assert out["whileLoading"]["hold"] == {"shown": True, "drewVideo": True}
    assert out["afterManifest"]["hold"]["shown"] is True
    assert out["afterPlaying"]["hold"]["shown"] is False


@pytest.mark.parametrize("way", ["told", "untold", "never"])
def test_the_last_frame_stays_until_the_new_one_is_on_screen_and_then_fades(markup, way):
    out = run(markup, "hold_released", plays=way)
    assert (out["seeking"], out["seeked"]) == (True, True)
    assert (out["seen"], out["fading"], out["after"]) == (False, True, True)


def test_the_last_frame_stays_when_another_quality_is_picked_before_it_is_seen(markup):
    assert run(markup, "hold_released", plays="told")["again"] is True


def test_a_quality_switch_shows_loading_rather_than_pause(markup):
    out = run(markup, "quality_switch")
    loading = out["whileLoading"]
    assert loading["loading"] is True
    assert loading["play"]["busy"] == "true"
    assert loading["play"]["icon"] is None
    assert loading["play"]["ring"] is True
    assert out["afterPlaying"]["play"] == {
        "label": "Pause",
        "busy": None,
        "icon": "#i-pause",
        "ring": False,
    }


def test_a_held_frame_is_marked_until_the_new_stream_plays(markup):
    # The stylesheet keeps the centre spinner back for a moment under .is-held.
    out = run(markup, "quality_switch")
    assert out["whileLoading"]["loading"] is True
    assert out["whileLoading"]["held"] is True
    assert out["afterManifest"]["held"] is True
    assert out["afterPlaying"]["held"] is False


def test_a_plain_stall_still_shows_the_centre_spinner(markup):
    out = run(markup, "stall")
    assert out == {"loading": True, "held": False}


def test_a_refused_quality_goes_back_to_the_one_that_played_and_keeps_the_frame(markup):
    out = run(markup, "quality_refused")
    assert out["beforePlaying"]["qualities"] == ["auto", "low", "low", "auto"]
    assert out["beforePlaying"]["hold"]["shown"] is True
    assert out["afterPlaying"]["hold"]["shown"] is False
    assert out["checked"] == "best"
    assert out["saved"] == "auto"
    assert [t["kind"] for t in out["toasts"]] == ["error"]
    assert "Best" in out["toasts"][0]["text"]


@pytest.mark.parametrize(
    ("stored", "plays", "ticked", "pill"),
    [
        # Never chosen: the original, where it is offered.
        (None, "original", "original", "Original · 1080p"),
        ("auto", "720p-4000", "auto", "Automatic · 720p"),
        ("original", "original", "original", "Original · 1080p"),
        ("1080p-10000", "1080p-10000", "1080p-10000", "1080p High"),
        # Not offered for this title: the nearest lower one.
        ("1080p-20000", "1080p-10000", "1080p-10000", "1080p High"),
        ("720p-3000", "480p-1500", "480p-1500", "480p · 1.5 Mbps"),
        # Choices of an earlier version of the page.
        ("best", "best", "1080p-8000", "1080p Low"),
        ("low", "low", "480p-1500", "480p · 1.5 Mbps"),
    ],
)
def test_the_menu_lists_what_the_server_offers_and_ticks_what_plays(
    markup, stored, plays, ticked, pill
):
    out = run(markup, "quality_menu", saved={"mediaman.watch.quality": stored}, plays=plays)
    offered = ["original", "auto", "1080p-10000", "1080p-8000", "720p-4000", "480p-1500"]
    assert out["ids"] == offered
    assert (out["ticked"], out["pill"]) == ([ticked], pill)
    # A phone shows the middle of the pill alone: the original is named there.
    if plays == "original":
        assert out["narrow"] == "Original"
    assert out["starts"] == [stored or "original"]
    # What plays in its place never replaces the choice.
    assert out["saved"] == stored


def test_an_original_never_chosen_that_the_title_lacks_plays_as_automatic(markup):
    out = run(markup, "quality_no_original", saved={"mediaman.watch.quality": None})
    assert out["starts"] == ["original"]
    assert (out["ticked"], out["pill"], out["saved"]) == (["auto"], "Automatic · 1080p", None)
    assert out["notes"] == ["Original isn’t available for this file."]


def test_an_original_too_big_to_level_says_how_to_have_it(markup):
    notes = run(markup, "quality_too_big", saved={"mediaman.watch.quality": None})
    assert notes == ["Too big to level the sound: turn off Reduce loud sounds for Original."]
    assert (
        run(markup, "quality_no_original", saved={"mediaman.watch.quality": None})["ids"][0]
        == "auto"
    )


def test_the_player_says_what_this_browser_decodes(markup):
    out = run(markup, "original_decodes", plays="mediaError")
    assert out["decodes"] == {
        "failed": [],
        "h264_level": 41,
        # hls.js makes MP4 of HEVC in MPEG-TS, so the browser plays one where it plays the other.
        "hevc_ts": True,
        "hevc_mp4": True,
        "main10": True,
        "uhd": False,
        "hdr": False,
        "dv5": False,
    }


@pytest.mark.parametrize(
    ("scenario", "hevc_ts"), [("airplay_decodes", True), ("airtv_decodes", False)]
)
def test_safari_takes_hevc_in_mpeg_ts_unless_an_airplay_tv_plays_it(markup, scenario, hevc_ts):
    """hls.js plays HEVC in MPEG-TS in Safari; an Apple TV over AirPlay plays HEVC in MP4 alone."""
    decodes = run(markup, scenario)
    assert (decodes["hevc_ts"], decodes["hevc_mp4"]) == (hevc_ts, True)


@pytest.mark.parametrize(
    ("scenario", "starts"),
    [("away_airplay_copied_ts", [True, False]), ("away_airplay_copied_mp4", [True])],
)
def test_an_airplay_tv_chosen_over_hevc_in_mpeg_ts_is_given_a_stream_it_plays(
    markup, scenario, starts
):
    assert run(markup, scenario, saved=ELSEWHERE, plays="mms") == starts


def test_the_original_row_is_asked_again_when_an_airplay_tv_is_chosen_and_let_go(markup):
    out = run(markup, "away_airplay_original_row", saved=ELSEWHERE, plays="mms")
    assert out == {
        "before": [],
        "onTv": ["This browser can’t show its picture"],
        "back": [],
        "told": [True, False, True],
    }


@pytest.mark.parametrize(("how", "kept"), [("mediaError", True), ("networkError", False)])
def test_an_original_whose_picture_fails_is_kept_as_one_this_browser_does_not_decode(
    markup, how, kept
):
    out = run(markup, "original_decodes", plays=how)
    assert out["next"] == "1080p-8000"
    assert (out["kept"] or "").startswith("hevc-10@") is kept
    assert out["failed"] == (["hevc-10"] if kept else [])


def test_an_original_kept_as_failing_here_stays_offered_and_picked_is_tried_again(markup):
    out = run(markup, "original_failed_here", saved={"mediaman.watch.quality": None})
    assert (out["ids"][0], out["ticked"], out["notes"]) == ("original", ["auto"], [])
    assert (out["asked"], out["failed"], out["kept"]) == ("original", [], "")


def test_an_original_kept_as_failing_here_says_why_on_its_row_and_is_not_said_to_have_failed_again(
    markup,
):
    out = run(markup, "original_failed_here_said", saved={"mediaman.watch.quality": None})
    assert out["line"] == ["This browser can’t show its picture"]
    assert out["ticked"] == ["auto"]
    # This play never tried it.
    assert out["toasts"] == []


def test_a_sort_kept_as_not_decoded_that_plays_is_kept_no_more(markup):
    assert run(markup, "original_decodes_plays") == ""


def test_automatic_says_what_it_plays(markup):
    out = run(markup, "quality_menu", plays="720p-4000")
    assert out["auto"] == "720p · 4 Mbps"
    out = run(markup, "quality_menu", saved={"mediaman.watch.quality": "best"}, plays="best")
    assert out["auto"] == "Adjusts to your connection"


def test_a_saved_choice_the_server_does_not_know_plays_automatic_and_stays_saved(markup):
    out = run(markup, "quality_unknown", saved={"mediaman.watch.quality": "8k-dolby"})
    assert out["starts"] == ["8k-dolby", "auto"]
    assert (out["ticked"], out["saved"], out["message"]) == (["auto"], "8k-dolby", False)


def test_choosing_what_automatic_already_plays_starts_nothing(markup):
    out = run(markup, "quality_same")
    assert out["starts"] == ["auto"]
    assert (out["ticked"], out["saved"]) == (["1080p-8000"], "1080p-8000")


def test_an_original_the_browser_cannot_play_becomes_what_automatic_would_pick(markup):
    out = run(markup, "original_unplayable")
    assert out["starts"] == ["auto", "original", "1080p-8000"]
    assert (out["ticked"], out["saved"]) == (["1080p-10000"], "original")
    assert [(t["kind"], t["text"]) for t in out["toasts"]] == [
        ("info", "Original didn’t play on this browser. Playing 1080p")
    ]


def test_an_original_failing_before_anything_loaded_leaves_for_automatics_own_pick(markup):
    # hls.js reports a starting guess until a segment loads: it must not pick the step down.
    assert run(markup, "original_fails_early")["starts"] == ["auto", "original", "1080p-8000"]


@pytest.mark.parametrize("why", ["start_failed", "image_subtitles", "left"])
def test_an_original_refused_for_this_play_adapts_to_the_connection_as_automatic_does(markup, why):
    saved = {"mediaman.watch.quality": "original"}
    out = run(markup, "original_refused_adapts", saved=saved, plays=why)
    first = ["original", "1080p-8000"] if why == "left" else ["original"]
    assert out["first"] == first
    assert out["down"] == [*first, "720p-4000"]
    assert out["up"] == [*out["down"], "1080p-8000"]
    # Only for this play: the viewer's own choice stays Original.
    assert out["saved"] == "original"


def test_a_failed_change_of_tracks_is_an_error_though_a_notice_that_only_told_came_before(markup):
    saved = {"mediaman.watch.quality": "original"}
    out = run(markup, "track_failure_after_notice", saved=saved)
    assert [kind for kind, _ in out] == ["info", "error"]
    assert out[1][1].startswith("Couldn’t change the audio.")


def test_an_original_left_to_the_viewers_own_settings_says_how_to_have_it_on_its_row(markup):
    out = run(markup, "original_kept_note", saved={"mediaman.watch.quality": "original"})
    assert out == [
        "Original isn’t available with these subtitles. Turn them off for Original.",
    ]


def test_an_original_that_keeps_stalling_gives_way_to_what_automatic_would_pick(markup):
    out = run(markup, "original_stalls", saved={"mediaman.watch.quality": None})
    assert out["afterOne"] == ["original"]
    assert out["starts"] == ["original", "1080p-8000"]
    assert [(t["kind"], t["text"]) for t in out["toasts"]] == [
        ("info", "Original didn’t play on this browser. Playing 1080p")
    ]
    # For this play only: what the person chose is not changed.
    assert out["saved"] is None


def test_a_start_the_server_converted_says_so_once_and_stays_converted(markup):
    out = run(markup, "original_converted_by_server", saved={"mediaman.watch.quality": None})
    assert out["starts"] == ["original", "1080p-8000"]
    assert [t["kind"] for t in out["toasts"]] == ["info"]
    assert "Playing 1080p" in out["toasts"][0]["text"]
    assert (out["ticked"], out["saved"]) == (["1080p-8000"], None)


@pytest.mark.parametrize(
    ("why", "line"),
    [
        ("dolby_vision", "Dolby Vision 5 · this browser can’t show it"),
        ("browser_cannot_play", "This browser can’t show its picture"),
    ],
)
def test_an_original_this_browser_cannot_show_is_said_on_its_row_alone_as_it_was_never_tried(
    markup, why, line
):
    out = run(markup, "original_row_cannot_show", saved={"mediaman.watch.quality": None}, plays=why)
    assert out["line"] == [line]
    assert out["ticked"] == ["1080p-8000"]
    assert (out["toasts"], out["notes"]) == ([], [])


def test_the_notice_that_the_original_was_converted_is_marked_for_the_foot_of_the_player(markup):
    out = run(markup, "original_converted_by_server", saved={"mediaman.watch.quality": None})
    assert out["toasts"][0]["classes"] == ["player-notice"]


def test_an_original_that_plays_as_it_is_says_so_on_its_row_and_at_the_foot_of_the_menu(markup):
    out = run(markup, "original_row_direct", plays="plain", saved={"mediaman.watch.quality": None})
    assert out["sub"] == ["Direct Play · 1080p"]
    assert out["notes"] == ["Original plays the file as stored, so the server does no conversion."]


def test_an_original_whose_sound_is_levelled_never_says_it_has_no_conversion(markup):
    out = run(
        markup, "original_row_direct", plays="levelled", saved={"mediaman.watch.quality": None}
    )
    assert out["sub"] == ["Direct Stream · 1080p · sound levelled"]
    assert out["notes"] == ["Original plays the picture as stored, and levels only the sound."]


def test_an_original_row_names_its_picture_format_after_its_size(markup):
    out = run(markup, "original_row_picture", plays="plain", saved={"mediaman.watch.quality": None})
    assert out == ["Direct Play · 4K Dolby Vision"]


def test_an_original_that_failed_here_is_no_longer_said_to_play_as_it_is(markup):
    out = run(markup, "original_stalls", saved={"mediaman.watch.quality": None})
    assert out["notes"] == [] and out["direct"] == []


@pytest.mark.parametrize("why", ["start_failed", "image_subtitles"])
def test_an_original_the_server_converted_is_not_said_to_play_as_it_is(markup, why):
    out = run(markup, "original_row_direct", plays=why, saved={"mediaman.watch.quality": None})
    assert out["sub"] == []
    assert not any("does no conversion" in note for note in out["notes"])


def test_a_conversion_the_server_made_is_said_once_though_no_original_is_listed(markup):
    out = run(markup, "original_dropped_by_server", saved={"mediaman.watch.quality": None})
    assert len(out["starts"]) == 2
    assert [t["kind"] for t in out["toasts"]] == ["info"]


@pytest.mark.parametrize("why", ["image_subtitles", "cannot_level", "plex_converts"])
def test_an_original_never_tried_here_is_not_said_to_have_failed_on_this_browser(markup, why):
    saved = {"mediaman.watch.quality": None}
    out = run(markup, "original_off_by_setting", saved=saved, plays=why)
    assert out["toasts"] == []


def test_automatic_steps_down_when_playback_keeps_stalling_and_not_for_seeks(markup):
    out = run(markup, "auto_steps")
    assert out["afterSeeks"] == out["afterOne"] == out["afterFarApart"] == ["auto"]
    assert out["afterTwo"]["starts"] == ["auto", "720p-4000"]
    assert out["afterTwo"]["ticked"] == ["auto"]
    assert out["afterTwo"]["pill"] == "Automatic · 720p"
    assert out["afterTwo"]["saved"] == "auto"
    assert out["shortWait"] == ["auto", "720p-4000"]
    assert out["longWait"] == out["atTheBottom"] == ["auto", "720p-4000", "480p-1500"]


def test_automatic_steps_up_late_and_later_still_when_that_stalled(markup):
    out = run(markup, "auto_steps")
    assert out["notYet"] == out["slowLine"] == out["longWait"]
    assert out["up"] == [*out["longWait"], "720p-4000"]
    assert out["downAgain"] == [*out["up"], "480p-1500"]
    assert out["damped"] == out["downAgain"]
    assert out["upAgain"] == [*out["downAgain"], "720p-4000"]


def test_automatic_goes_straight_to_what_a_slow_connection_can_carry(markup):
    assert run(markup, "auto_jumps") == ["auto", "480p-1500"]


def test_automatic_steps_down_when_the_video_cannot_even_start(markup):
    out = run(markup, "auto_never_starts", plays="1080p-8000")
    assert out == {"once": ["auto"], "twice": ["auto", "720p-4000"]}
    saved = {"mediaman.watch.quality": "1080p-8000"}
    out = run(markup, "auto_never_starts", saved=saved, plays="1080p-8000")
    assert out["twice"] == ["1080p-8000"]


def test_automatic_gives_up_with_a_message_when_nothing_can_be_loaded(markup):
    out = run(markup, "never_loads")
    assert (out["message"], out["retry"]) == (True, True)
    assert "480p-1500" in out["starts"]
    assert len(out["starts"]) < 8


def test_automatic_gives_up_with_a_message_when_its_steps_are_refused(markup):
    out = run(markup, "never_loads", plays="refused")
    assert (out["message"], out["retry"]) == (True, True)
    assert "720p-4000" in out["starts"]
    assert len(out["starts"]) < 8


def test_automatic_gives_up_with_a_message_when_each_step_down_fails(markup):
    out = run(markup, "step_fails")
    assert out["message"] is True
    assert "720p-4000" in out["starts"]
    assert len(out["starts"]) < 12


def test_an_original_that_was_left_is_not_gone_back_to(markup):
    saved = {"mediaman.watch.quality": "original"}
    out = run(markup, "never_loads", saved=saved)
    assert (out["message"], out["retry"]) == (True, True)
    # Gone to what Automatic would pick, and down as it goes down; never back to the original.
    assert out["starts"] == ["original", "1080p-8000", "720p-4000", "480p-1500", "480p-1500"]
    out = run(markup, "original_left", saved=saved)
    assert out["starts"] == ["original", "original", "1080p-8000", "720p-4000", "1080p-8000"]
    assert (out["ticked"], out["saved"]) == (["1080p-10000"], "original")
    assert "Staying on 1080p · 8 Mbps" in out["toasts"][-1]["text"]


def test_a_connection_that_fails_under_an_original_that_played_gets_one_more_try(markup):
    saved = {"mediaman.watch.quality": "original"}
    out = run(markup, "original_restarts", saved=saved, plays="networkError")
    assert out["once"] == ["original"] * 3
    assert out["twice"] == ["original"] * 3 + ["1080p-8000"]
    out = run(markup, "original_restarts", saved=saved, plays="mediaError")
    assert out["once"] == ["original", "original", "1080p-8000"]


def test_the_quality_that_failed_can_be_picked_to_start_it_again(markup):
    out = run(markup, "pick_after_failure")
    assert out == {"started": ["1080p-8000"], "message": False}


def test_the_ticked_quality_picked_under_an_error_tries_again(markup):
    out = run(markup, "pick_ticked")
    assert out == {"ticked": "auto", "started": ["auto"], "message": False, "final": [2, True]}


def test_automatic_picked_replaces_a_saved_choice_the_server_does_not_know(markup):
    saved = {"mediaman.watch.quality": "4320p-90000"}
    out = run(markup, "pick_over_unknown", saved=saved)
    assert out == {"before": "4320p-90000", "saved": "auto", "starts": 2}


def test_automatic_never_steps_above_what_it_began_with(markup):
    assert run(markup, "up_waits")["atItsTop"] == 1


def test_a_stall_that_is_over_in_time_steps_nowhere(markup):
    out = run(markup, "up_waits")
    assert (out["afterAShortStall"], out["down"]) == (1, 2)


def test_automatic_steps_up_neither_near_the_end_nor_under_an_open_menu(markup):
    out = run(markup, "up_waits")
    assert (out["nearTheEnd"], out["menuOpen"]) == (2, 2)


def test_a_step_up_that_is_refused_waits_longer_for_the_next_try(markup):
    out = run(markup, "up_waits")
    assert out["refused"] == ["1080p-8000", "720p-4000"]
    assert (out["waitsLonger"], out["again"]) == (0, ["1080p-8000"])


def test_a_frame_refused_late_by_the_stream_before_turns_nothing_off(markup):
    assert run(markup, "frame_trouble")["newStream"] is True


def test_a_frame_that_came_sets_the_wait_after_a_refusal_back(markup):
    assert run(markup, "frame_trouble")["waitedAgain"] == 1


def test_a_frame_that_cannot_be_shown_turns_the_previews_off(markup):
    out = run(markup, "frame_trouble")
    assert (out["shown"], out["afterError"]) == (True, False)


def test_a_page_left_while_it_loads_saves_and_stops_its_stream(markup):
    out = run(markup, "cancelled")
    assert (out["starts"], out["after"]) == (1, 1)
    assert [b["url"] for b in out["left"]] == ["/api/watch/stream/s1/stop"]
    assert out["left"][0]["body"]["position_s"] == 105


def test_a_connection_that_failed_goes_on_with_its_stream(markup):
    out = run(markup, "cancelled")
    assert (out["restarted"], out["stopped"]) == (1, [])


def test_each_quality_the_person_tries_may_be_refused_without_ending_the_video(markup):
    assert run(markup, "picks_refused") == {"message": False, "starts": 7}


def test_a_picked_quality_never_changes_by_itself(markup):
    saved = {"mediaman.watch.quality": "1080p-8000"}
    assert run(markup, "fixed_stalls", saved=saved) == ["1080p-8000"]
    # Nor when a stall that Automatic was waiting out goes on after the pick.
    assert run(markup, "picked_in_stall") == {"starts": ["auto"], "saved": "1080p-8000"}


def test_a_refused_step_goes_back_without_a_word(markup):
    out = run(markup, "auto_refused")
    assert out["starts"] == ["auto", "720p-4000", "auto"]
    assert (out["ticked"], out["saved"], out["toasts"]) == (["auto"], "auto", [])


def test_cancel_waits_for_the_card_to_leave_then_returns_focus(markup):
    out = run(markup, "upnext_cancel")
    assert out["shown"]["hidden"] is False
    assert out["afterClick"] == {"hidden": False, "leaving": True}
    assert out["afterExit"] == {"hidden": True, "leaving": False, "focus": True}
    assert out["href"] == "/watch/play/1"


@pytest.mark.parametrize("what", ["skip", "bubble", "menu", "message"])
def test_what_goes_plays_its_exit_and_then_hides(markup, what):
    out = run(markup, "exits")[what]
    there = {"hidden": False, "leaving": False, "inert": False}
    assert out["before"] == there
    # Out of reach at once.
    assert out["going"] == {"hidden": False, "leaving": True, "inert": True}
    assert out["still"] is True
    assert out["after"] == {"hidden": True, "leaving": False, "inert": False}


@pytest.mark.parametrize("what", ["skip", "bubble", "menu", "card", "message"])
def test_what_is_shown_again_as_it_goes_stays(markup, what):
    out = run(markup, "shown_again")[what]
    assert out == {"left": True, "hidden": False, "leaving": False, "inert": False}


@pytest.mark.parametrize("what", ["skip", "bubble", "menu", "message"])
def test_under_reduced_motion_what_goes_hides_at_once(markup, what):
    out = run(markup, "exits", reduced=True)[what]
    assert out["going"] == {"hidden": True, "leaving": False, "inert": False}


def test_a_menu_opened_again_as_it_goes_is_there_at_once(markup):
    out = run(markup, "exits")
    assert out["back"] == {"hidden": False, "leaving": False, "inert": False}
    assert out["focus"] is True


def test_the_countdown_fill_lasts_the_countdown(markup):
    assert run(markup, "upnext_cancel")["shown"]["fill"] == "10s"


def test_cancel_under_reduced_motion_hides_the_card_at_once(markup):
    out = run(markup, "upnext_cancel", reduced=True)
    assert out["afterClick"]["hidden"] is True


@pytest.mark.parametrize("way", ["click", "touch", "escape"])
def test_a_stop_during_the_countdown_stays_at_the_end_and_never_replays(markup, way):
    out = run(markup, "upnext_stops")
    assert out[way] == {"counting": "Play", "replayed": 0, "leaving": True, "after": "Play"}
    assert out["href"] == "/watch/play/1"


@pytest.mark.parametrize("how", ["tab", "refocus"])
def test_space_on_cancel_the_person_reached_cancels_it_and_does_not_replay(markup, how):
    out = run(markup, "upnext_cancel_refocused", plays=how)
    assert out == {"asked": True, "replayed": 0, "leaving": True}


@pytest.mark.parametrize(
    ("holds", "goes"), [("pause", "play"), ("pause", "button"), ("space", "space"), ("k", "k")]
)
def test_a_pause_holds_the_countdown_until_play_or_the_same_key(markup, holds, goes):
    out = run(markup, "session_held", plays=f"{holds},{goes}")
    assert (out["before"]["counts"], out["held"]["card"], out["held"]["counts"]) == (
        True,
        True,
        False,
    )
    assert (out["held"]["went"], out["went"], out["replayed"]) == (False, True, 0)


def test_a_pause_again_leaves_a_held_countdown_held(markup):
    out = run(markup, "session_held", plays="pause,pause")
    assert (out["went"], out["replayed"]) == (False, 0)


@pytest.mark.parametrize("way", ["play", "button"])
def test_play_during_the_countdown_goes_on_to_the_next_episode(markup, way):
    out = run(markup, "session_held", plays=f",{way}")
    assert (out["went"], out["replayed"]) == (True, 0)


@pytest.mark.parametrize("holds", ["pause", "space"])
def test_a_count_begun_over_the_credits_is_held_after_the_video_s_end(markup, holds):
    out = run(markup, "session_held", plays=f"{holds},play,credits")
    assert (out["before"]["card"], out["before"]["counts"]) == (True, True)
    assert (out["held"]["card"], out["held"]["counts"], out["held"]["went"]) == (True, False, False)
    assert out["went"] is True


def test_hls_js_runs_in_the_page_s_own_worker_file_and_lets_go_of_what_has_played(markup):
    out = run(markup, "hls_config")
    assert out["worker"] is True
    assert out["path"] == out["named"]
    assert out["path"].startswith("/static/")
    assert out["backBuffer"] == 90


def test_after_the_countdown_only_play_itself_replays(markup):
    out = run(markup, "upnext_stops")
    assert (out["pictureReplays"], out["buttonReplays"]) == (0, 1)


def test_space_pauses_after_the_mouse_pressed_a_control(markup):
    out = run(markup, "space")
    assert out["afterMouse"] == {"skippedOnce": True, "paused": True}
    assert out["afterMenu"] == {"paused": True, "menuClosed": True}
    assert out["afterSlider"] == {"paused": True}


def test_space_presses_the_control_tab_reached(markup):
    assert run(markup, "space")["afterTab"] == {"skipped": 10, "paused": False}


def test_controls_hide_after_a_mouse_press_and_a_key_but_stay_for_tab(markup):
    assert run(markup, "idle") == {"afterMouse": True, "afterTab": False, "afterOptionTab": False}


def test_a_seek_while_the_playlist_loads_moves_where_the_video_starts(markup):
    assert run(markup, "early_seek") == {"whilePlaylistLoads": 20, "beforeVideo": 30}


@pytest.mark.parametrize("pointer", ["mouse", "touch"])
def test_a_press_away_from_an_open_menu_only_closes_it(markup, pointer):
    out = run(markup, "click_away")
    assert out[pointer] == {"wasOpen": True, "open": False, "paused": False, "idle": False}
    assert out["next"] == {"paused": True}


def test_play_under_an_error_tries_again(markup):
    out = run(markup, "error_retry")
    assert out["shown"] is True
    assert out["afterPlay"] == {"started": 1, "shown": False, "busy": "true"}


def test_try_again_hands_its_focus_to_play(markup):
    out = run(markup, "error_retry")
    assert (out["retryFocused"], out["focusOnPlay"]) == (True, True)


def test_play_is_off_under_an_error_no_new_try_can_mend(markup):
    assert run(markup, "error_final") == {
        "text": "No longer available.",
        "retry": False,
        "playDisabled": True,
        "focusOnBack": True,
    }


def test_a_file_plex_has_under_another_title_is_said_once_with_no_try_again(markup):
    out = run(markup, "another_title")
    # The very words of the TV and the remote.
    assert out["text"] == "Plex has this file under the wrong title."
    assert (out["starts"], out["retry"]) == (1, False)


def test_volume_and_mute_carry_to_the_next_video(markup):
    out = run(
        markup,
        "volume",
        saved={"mediaman.watch.volume": "0.6", "mediaman.watch.muted": "true"},
    )
    start = out["start"]
    assert (start["volume"], start["muted"], start["mute"]) == (0.6, True, "Unmute")
    kept = {"mediaman.watch.quality": "auto", "mediaman.watch.volume": "0.25"}
    assert out["unmuted"] == {**kept, "mediaman.watch.muted": "false"}
    assert out["muted"] == {**kept, "mediaman.watch.muted": "true"}


@pytest.mark.parametrize("stored", ["loud", "7", "-1", "", "NaN"])
def test_a_saved_volume_that_makes_no_sense_is_ignored(markup, stored):
    start = run(markup, "volume", saved={"mediaman.watch.volume": stored})["start"]
    assert (start["volume"], start["muted"]) == (1, False)


def test_the_seek_bar_answers_the_keys_of_a_slider(markup):
    assert run(markup, "seek_keys") == {
        "ArrowUp": 10,
        "ArrowDown": -10,
        "PageUp": 60,
        "PageDown": -60,
    }


def test_a_key_on_the_seek_bar_shows_for_a_moment_where_it_led(markup):
    out = run(markup, "seek_key_bubble")
    assert out["elsewhere"] is False
    assert out["ArrowRight"] == {"shown": True, "time": "10:20", "frame": 124, "stale": False}
    assert out["PageUp"] == {"shown": True, "time": "11:20", "frame": 136, "stale": False}
    # A second key starts the moment again.
    assert (out["ArrowRightStill"], out["PageUpStill"], out["gone"]) == (True, True, True)
    # The mark of the pointer is the mouse's alone.
    assert (out["marker"], out["underMouse"]) == (False, "25:00")


def test_full_screen_is_an_icon_that_follows_the_state(markup):
    out = run(markup, "fullscreen")
    enter = {"icon": "#i-expand", "label": "Full screen", "title": "Full screen (F)", "text": ""}
    leave = {
        "icon": "#i-compress",
        "label": "Exit full screen",
        "title": "Exit full screen (F)",
        "text": "",
    }
    assert out["start"] == out["left"] == enter
    assert out["entered"] == out["enteredWebkit"] == leave


def test_the_button_f_and_a_double_click_ask_for_full_screen_but_a_double_tap_does_not(markup):
    out = run(markup, "fullscreen")
    assert (out["asked"], out["askedAfterTouch"]) == (3, 3)


PIP_OFF = {
    "hidden": False,
    "icon": "#i-pip",
    "label": "Picture in picture",
    "title": "Picture in picture (P)",
    "listed": True,
}
PIP_ON = {
    **PIP_OFF,
    "icon": "#i-pip-exit",
    "label": "Exit picture in picture",
    "title": "Exit picture in picture (P)",
}


def test_picture_in_picture_is_asked_by_button_and_by_p_and_its_icon_follows(markup):
    out = run(markup, "pip_standard")
    assert out["start"] == out["left"] == PIP_OFF
    assert out["entered"] == PIP_ON
    assert (out["asked"], out["exits"]) == (2, 1)


def test_on_an_iphone_picture_in_picture_is_the_video_s_presentation_mode(markup):
    out = run(markup, "webkitpip_mode")
    assert out["start"] == out["left"] == PIP_OFF
    assert (out["mode"], out["back"]) == ("picture-in-picture", "inline")
    assert out["entered"] == PIP_ON


def test_a_browser_that_cannot_float_the_video_shows_no_picture_in_picture(markup):
    out = run(markup, "no_pip")
    assert (out["hidden"], out["listed"]) == (True, False)


def test_m_mutes_and_the_arrows_step_the_volume_and_show_it_on_the_slider(markup):
    out = run(markup, "volume_keys")
    assert out["title"] == "Mute (M)"
    assert out["down"] == {"volume": 0.85, "muted": False, "text": "85%", "nudged": True}
    assert out["later"]["nudged"] is False
    assert out["muted"]["muted"] is True
    assert out["mutedTitle"] == "Unmute (M)"
    # Muted, the step starts from the level that was set aside.
    assert out["upFromMuted"] == {"volume": 0.9, "muted": False, "text": "90%", "nudged": True}
    assert out["mutedAgain"] is True
    assert out["top"] == 1


def test_the_arrows_after_mute_unmute_to_the_old_level_and_never_sit_unmuted_at_nothing(markup):
    out = run(markup, "volume_after_mute")
    assert out["upAtFull"] == {"volume": 1, "muted": False}
    assert out["downFromMuted"] == {"volume": 0.45, "muted": False}
    assert out["toNothing"] == {"volume": 0, "muted": True}


def test_escape_closes_a_panel_first_then_leaves_like_the_back_arrow_but_not_from_full_screen(
    markup,
):
    out = run(markup, "escape_leaves")
    assert out["panelOpenAfter"] is False
    assert out["leftWithPanel"] is False
    assert out["leftInFullscreen"] is False
    assert out["leftOutside"] is True


def test_the_arrows_up_and_down_stay_the_seek_bar_s_and_the_menu_s_own(markup):
    out = run(markup, "volume_keys")
    assert out["onSeek"] == {"volume": 1, "moved": -10}
    assert out["inMenu"] == 1


@pytest.mark.parametrize("reduced", [False, True])
def test_a_question_mark_opens_the_list_of_keys_and_it_closes_by_key_and_button(markup, reduced):
    out = run(markup, "keys_sheet", reduced=reduced)
    assert out["before"]["shown"] is False
    assert out["open"] == {"shown": True, "hidden": False, "focus": "Close"}
    for closed in ("closed", "escaped", "clicked"):
        assert out[closed]["shown"] is False
        assert out[closed]["focus"] == "Forward 10 seconds"
        # With less motion it goes at once, without an exit to play.
        assert out[closed]["hidden"] is reduced


def test_the_lock_screen_shows_the_show_s_poster_and_its_buttons_steer_the_player(markup):
    out = run(markup, "session_actions")
    assert out["meta"]["artwork"] == [{"src": "/api/poster/77"}]
    assert out["actions"] == [
        "nexttrack",
        "pause",
        "play",
        "seekbackward",
        "seekforward",
        "seekto",
    ]
    assert (out["paused"], out["played"]) == (True, True)
    assert (out["forward"], out["backward"]) == (110, 80)
    # A scrub moves the video once, where it stops; a single place at once.
    assert out["seeks"] == [720, 1500]
    assert out["opened"] == ["/watch/play/502?next=later"]


def test_the_lock_screen_s_bar_is_told_the_length_place_and_rate(markup):
    out = run(markup, "session_actions")
    assert out["atStart"] == {"duration": 3000, "playbackRate": 1, "position": 100}
    assert out["afterSeek"] == {"duration": 3000, "playbackRate": 1, "position": 1500}
    assert out["rate"] == 2


def test_a_film_s_lock_screen_has_no_next_track_and_shows_its_own_poster(film):
    out = run(film, "session_actions")
    assert out["meta"]["artwork"] == [{"src": "/api/poster/501"}]
    assert out["next"] is False


def test_the_volume_slider_says_its_level_in_a_whole_percentage(markup):
    out = run(
        markup, "volume", saved={"mediaman.watch.volume": "0.666", "mediaman.watch.muted": "false"}
    )
    assert (out["startText"], out["unmutedText"], out["mutedText"]) == ("67%", "25%", "Muted")
    out = run(markup, "volume", saved={"mediaman.watch.muted": "true"})
    assert out["startText"] == "Muted"


def test_the_clock_and_bar_reach_the_end_by_the_files_own_length(markup):
    out = run(markup, "ended_clock")
    assert out["playing"]["remaining"] != "-0:00"
    assert out["ended"] == {"remaining": "0:00", "left": "100%"}


def test_the_volume_track_fills_to_the_volume_heard(markup):
    out = run(markup, "volume", saved={"mediaman.watch.volume": "0.6"})
    assert (out["start"]["fill"], out["unmutedFill"], out["mutedFill"]) == ("60%", "25%", "0%")


def test_the_bar_shows_frames_at_once_and_while_the_mouse_moves_along_it(markup):
    out = run(markup, "frame_hover")
    assert out["atOnce"] == [60]
    assert out["first"] == {"shown": True, "time": "5:00", "frame": 60, "stale": False}
    # 800 ms of movement: one at once, then one about every 300 ms, where the mouse is by then.
    assert len(out["moving"]) == 3
    assert out["moving"] == sorted(out["moving"])
    # What shows meanwhile is the nearest there is.
    assert (out["near"]["frame"], out["near"]["stale"]) == (out["moving"][-1], True)
    # And the place the mouse came to rest at.
    assert (out["trailing"], out["rested"]["frame"], out["rested"]["stale"]) == (84, 84, False)


def test_one_frame_is_asked_for_at_a_time_and_none_that_is_kept(markup):
    out = run(markup, "frame_hover")
    assert len(out["oneInFlight"]) == 1
    assert out["latest"] == [*out["oneInFlight"], 240]
    assert out["arrived"] == {"shown": True, "time": "20:00", "frame": 240, "stale": False}
    assert (out["nearest"]["frame"], out["nearest"]["stale"]) == (84, True)
    assert out["kept"] == {"shown": True, "time": "7:00", "frame": 84, "stale": False}
    assert out["keptAsked"] == 0


def test_looking_along_the_bar_moves_neither_the_video_nor_what_a_screen_reader_hears(markup):
    out = run(markup, "frame_hover")
    assert (out["now"], out["nowAfter"], out["position"]) == ("30", "30", 30)


def test_the_preview_stays_after_a_click_while_the_mouse_is_still_on_the_bar(markup):
    out = run(markup, "bar_left")
    assert (out["mouse"], out["left"], out["droppedOff"]) == (True, False, False)
    assert (out["touch"], out["pen"]) == (False, False)


@pytest.mark.parametrize("way", ["frame_hover", "bar_clicked"])
def test_a_mouse_that_rests_on_the_bar_hides_preview_and_controls_while_it_plays(markup, way):
    out = run(markup, way)
    rested = out["restedOnBar"] if way == "frame_hover" else out
    shown = {"idle": False, "bubble": True}
    assert (rested["paused"], rested["atFirst"]) == (shown, shown)
    assert rested["later"] == {"idle": True, "bubble": False}
    assert rested["moved"] == shown


def test_the_preview_goes_as_the_mouse_leaves_the_bar(markup):
    out = run(markup, "frame_hover")
    assert (out["left"]["shown"], out["idleAfter"]) == (False, True)


def test_a_finger_on_the_bar_shows_frames_and_lets_go_at_the_place_shown(markup):
    out = run(markup, "frame_drag")
    assert out["before"] is False
    assert (out["during"]["shown"], out["during"]["time"], out["duringAt"]) == (True, "10:00", 30)
    assert out["asked"] == [60, 120]
    assert (out["after"], out["at"]) == (False, 600)


def test_only_the_newest_frames_are_kept(markup):
    assert run(markup, "frame_many") == {"kept": 60}


@pytest.mark.parametrize(
    ("missing", "asked", "shown"),
    [
        # A frame that is not there is not asked for again.
        ("one", [60, 120], 120),
        ("between", [60, 120, 180, 240], 240),
        # A video may be a little longer than its frames.
        ("last", [599, 598, 596, 240], 240),
    ],
)
def test_a_frame_that_is_missing_leaves_the_others(markup, missing, asked, shown):
    out = run(markup, "frame_missing", plays=missing)
    assert out == {"asked": asked, "on": True, "shown": shown}


def test_two_frames_that_are_missing_turn_the_previews_off(markup):
    out = run(markup, "frame_missing", plays="two")
    assert out == {"asked": [60, 120], "on": False, "shown": None}


def test_a_stream_that_is_gone_shows_the_time_alone_until_the_next_stream(markup):
    out = run(markup, "frame_refused", plays="410")
    assert out["first"] == {"shown": True, "time": "5:00", "frame": None, "stale": True}
    assert out["atOnce"] == out["longerAfter"] == 1
    # It is no reason to start the stream again.
    assert out["starts"] == 1
    assert out["newStream"] == 1


@pytest.mark.parametrize("status", ["429", "502", "503"])
def test_frames_are_asked_for_less_and_less_while_they_are_refused(markup, status):
    out = run(markup, "frame_refused", plays=status)
    assert (out["atOnce"], out["after"]) == (1, 2)
    assert (out["longer"], out["longerAfter"]) == (2, 3)


def test_a_title_without_previews_asks_for_none_and_shows_the_time(markup):
    out = run(markup, "frame_none")
    assert (out["shown"], out["time"], out["frame"], out["asked"]) == (True, "5:00", None, [])


def test_the_bar_marks_chapters_intro_and_credits(markup):
    out = run(markup, "chapters")
    # Chapters 4 px after another, or at either end of the bar, get no gap.
    assert out["gaps"] == [100, 500]
    assert out["bands"] == [["2%", "3%"], ["80%", "1.6666666666666667%"], ["90%", "10%"]]
    # The last reaches the end of the bar, which needs no cut there.
    assert out["uncut"] == [[], ["90%"]]
    assert out["bubble"] == ["Cold open", "1:30 · Intro"]


def test_the_chapters_menu_names_the_current_chapter_and_goes_to_the_one_chosen(markup):
    out = run(markup, "chapters")
    assert out["hidden"] is False
    assert [" ".join(r.split()) for r in out["rows"]][:3] == [
        "Cold open 0:00",
        "Arrival 5:00",
        "<b>Chase</b> 5:12",
    ]
    assert out["start"] == {
        "ticked": ["0"],
        "name": "Chapters: Cold open",
        "spoken": "0:30 of 50:00, Cold open",
    }
    assert (out["focus"], out["at"], out["menuOpen"]) == ("0", 1500, "false")
    assert out["after"] == {
        "ticked": ["3"],
        "name": "Chapters: Home",
        "spoken": "25:00 of 50:00, Home",
    }
    assert out["stillSpoken"] == out["after"]["spoken"]


def test_a_new_quality_that_comes_without_chapters_keeps_those_known(markup):
    assert run(markup, "chapters")["kept"] == [5, 3]


def test_the_bar_is_cut_once_where_a_chapter_meets_an_intro_or_the_credits(markup):
    # 2385 s and 2690 s fall 5 px and 3 px short of the credits' bands at 800 and 900 px; 1010 s
    # is 3 px after 1000 s; the chapter at 0 and the one at 2990 s sit on the bar's ends.
    assert run(markup, "chapter_cuts")["cuts"] == [200, 333, 800, 900]


def test_a_chapter_cut_snaps_to_the_nearest_edge_of_an_intro_on_a_narrow_bar(markup):
    # The intro's end, 1 px away, not its start, 7 px away; and 1500 s is at 215 px.
    assert run(markup, "chapter_cuts_narrow") == [17, 215]


def test_a_chapter_plex_named_by_its_number_says_where_it_stands(markup):
    out = run(markup, "chapter_cuts")
    assert (out["pill"], out["name"]) == ("Chapter 1 of 7", "Chapters: Chapter 1 of 7")
    assert out["bubble"] == "Chapter 2 of 7"


def test_a_single_chapter_is_not_shown(markup):
    assert run(markup, "chapters_one") == {"hidden": True, "gaps": 0, "title": True}


def test_chapter_pictures_are_asked_for_as_rows_come_into_view_two_at_a_time(markup):
    out = run(markup, "chapter_pictures")
    # Nothing before the menu opens; then every row is watched within the list.
    assert (out["before"], out["watched"]) == (0, [5, True])
    assert out["first"] == ["chapter/0.jpg", "preview/60"]
    assert out["second"] == ["chapter/0.jpg", "preview/60", "chapter/2.jpg"]
    # A picture the server is too busy for is asked for again after a rest.
    assert (out["busy"], out["again"]) == (3, ["chapter/2.jpg"])
    # Opened again, the rows it has seen are not asked for again.
    assert out["reopened"] == 5


def test_a_chapter_without_a_picture_shows_the_frame_of_its_start_and_else_a_tile(markup):
    out = run(markup, "chapter_pictures")
    assert out["fallback"] == ["preview/62"]
    assert out["shown"] == [
        "blob:/api/watch/stream/a1/chapter/0.jpg",
        "blob:/api/watch/stream/a1/preview/60",
        None,
        None,
        None,
    ]


def test_the_chapters_menu_opens_on_the_chapter_that_plays_and_its_rows_rise_from_there(markup):
    out = run(markup, "chapter_current")
    assert (out["current"], out["focus"]) == (["3"], "3")
    # Row 3 lies whole in the list, which starts on a row's top edge (row 2's), never part way
    # down one that the fade at its top would half hide.
    assert out["scroll"] == 2 * 68
    assert out["rise"] == ["0", "0", "0", "1", "2"]


def test_the_chapters_menu_opens_with_only_the_foot_of_a_row_under_its_top_fade(markup):
    # Row 1's top is 28 px above the list's, so the fade there dims its foot and row 2 is whole
    # below it; row 3, the one that plays, is clear of both fades.
    assert run(markup, "chapter_current_tall") == 68 - 28


def test_an_open_menu_gives_a_toast_the_room_it_measures_and_else_the_toast_waits(markup):
    out = run(markup, "toast_over_menu")
    # The toast's foot at 73 px and a gap of 8 take 51 px off the menu's top at 30 px.
    assert (out["room"], out["shown"]) == ("709px", "")
    # Too little would be left of the menu: the toast is hidden until it closes.
    assert out["tall"] == ["", "hidden"]


def test_a_box_that_slides_in_under_a_toast_is_measured_again_where_it_comes_to_rest(markup):
    # Off the screen while it slides, it is clear; at rest its top at 30 px is under the toast.
    out = run(markup, "toast_then_sliding_box")
    assert out == {"heard": ["", "709px"], "unheard": ["", "709px"]}


def test_a_menu_that_would_open_past_the_left_of_the_window_is_moved_in(markup):
    out = run(markup, "menu_inside")
    assert {k: out[k] for k in ("clipped", "fits", "chooser")} == {
        "clipped": "-22px",
        "fits": "",
        "chooser": "-143px",
    }


def test_a_menu_opened_on_a_phone_on_its_side_clears_its_notch_and_the_title(markup):
    out = run(markup, "menu_clear")
    # 12 px from the notch (47 px), and 12 px under the title, whose foot is at 120.
    assert out == {"marginRight": "-39px", "maxHeight": "164px"}


def test_a_menu_that_would_open_past_the_right_of_the_window_is_moved_in_clear_of_a_notch(markup):
    # Its right at 1100, the window 1000 wide, 10 px of notch and 12 px of edge: 122 px in.
    assert run(markup, "menu_short_right")["marginRight"] == "122px"


def test_a_menu_in_a_short_window_keeps_a_few_rows_and_a_deeper_view_is_measured_again(markup):
    out = run(markup, "languages_short_menu")
    # 14 px would be left under the title: it keeps its head and two rows.
    assert out["short"] == {"maxHeight": "132px"}
    # Where two rows would not fit under the top of the window, it reaches 12 px from it, no further.
    assert out["tiny"] == {"maxHeight": "104px"}
    assert out["roomy"] == {"maxHeight": ""}
    # The first view fits under the title; the deeper one, 396 px from a foot at 296, does not.
    assert out["deeper"] == {"first": "", "deeper": "164px", "deep": True}


def test_an_open_menu_is_kept_inside_a_window_that_narrows_or_turns(markup):
    out = run(markup, "menu_inside")
    assert out["turned"] == {"resize": "-52px", "orientationchange": "", "chooser": "-22px"}


def test_k_typed_into_the_language_search_neither_plays_nor_pauses(markup):
    out = run(markup, "languages_search_k")
    assert out["taken"] == [False, False]
    assert out["paused"] is False
    assert out["view"] == out["before"]


def test_k_plays_and_pauses_and_c_opens_audio_and_subtitles_on_the_track_that_plays(markup):
    out = run(markup, "keys_k_c")
    assert (out["k"], out["kAgain"]) == (True, False)
    assert out["c"] == [True, "true"]
    assert (out["closed"], out["cAgain"]) == (False, True)


def test_the_note_to_press_play_makes_way_for_audio_and_subtitles_and_comes_back(markup):
    out = run(markup, "press_note_and_chooser")
    assert out["before"] == ["Press Play to start."]
    assert out["open"] == []
    assert out["closed"] == ["Press Play to carry on from 0:30."]


def test_conversions_of_one_height_say_which_of_them_each_is(markup):
    out = run(markup, "quality_same_height")
    assert out["names"] == [
        "Original (1080p)",
        "Automatic",
        "1080p",
        "720p High",
        "720p Medium",
        "720p Low",
        "480p",
    ]


def test_the_intro_and_the_credits_can_be_skipped_by_button_and_by_key(markup):
    out = run(markup, "skip")
    assert (out["before"], out["sBefore"]) == (None, 59)
    assert (out["intro"], out["sIntro"], out["introGone"]) == ("Skip intro", 150, None)
    # Nothing left worth skipping.
    assert out["introLastSecond"] is None
    assert (out["credits"], out["creditsTo"], out["href"]) == (
        "Skip credits",
        2450,
        "/watch/play/1",
    )


def test_where_the_person_skips_by_themselves_the_intro_counts_down_then_is_skipped(markup):
    out = run(markup, "skip_count")
    assert out["intro"] == ["Skipping intro in 5 · Cancel", True]
    assert out["later"] == ["Skipping intro in 3 · Cancel", "0.400"]
    # On the video's own time: a page left waiting with nothing playing skips nothing.
    assert (out["waits"], out["skippedTo"]) == (63, 150)


def test_a_press_during_the_count_keeps_the_credits_and_a_second_press_skips_them(markup):
    out = run(markup, "skip_count")
    assert out["credits"] == "Skipping credits in 5 · Cancel"
    assert out["kept"] == ["Skip credits", False, 2401]
    assert out["keptLater"] == ["Skip credits", False, 2410]
    assert out["pressed"] == 2450
    # The last credits are the next episode's card's: no count of their own.
    assert out["last"] == ["Next episode", False]


def test_escape_keeps_the_intro_and_one_stepped_into_is_not_counted(markup):
    out = run(markup, "skip_count_keys")
    assert (out["before"], out["escaped"]) == (True, [False, "Skip intro"])
    assert out["after"] == [False, 70]
    assert out["stepped"][:2] == [False, "Skip credits"]


def test_skip_never_acts_by_itself_or_takes_the_focus(markup):
    out = run(markup, "skip")
    assert (out["plays"], out["focusKept"]) == (61, True)
    # The button goes away under the focus: it moves to Play.
    assert out["focusAfter"] is True


def test_the_skip_button_goes_quiet_after_a_while(markup):
    out = run(markup, "skip")
    assert (out["quietEarly"], out["quiet"]) == (False, True)


def test_the_last_credits_lead_to_the_next_episode_with_this_one_at_its_end(markup):
    out = run(markup, "skip")
    assert (out["last"], out["hrefAfter"]) == ("Next episode", "/watch/play/502")
    assert out["sInMenu"] == "/watch/play/1"
    # Saved as watched with the stop; the page left after it says nothing of the place,
    # and coming back to it starts where it was left.
    assert (out["saved"], out["beacons"], out["backAt"]) == ([3000], 0, 2710)


def test_the_last_credits_with_nothing_next_go_to_the_end(last_episode):
    out = run(last_episode, "skip_last")
    assert out == {"label": "Skip credits", "at": 2999, "hidden": True, "href": "/watch/play/1"}


def at_credits(markup: Path, season: dict[str, Path], how: str, autoplay: str = "true") -> Any:
    saved = {"mediaman.watch.autoplay": autoplay}
    return run(markup, "credits_next", saved=saved, plays=how, pages=season)


@pytest.mark.parametrize("how", ["go", "stall"])
def test_the_last_credits_count_down_to_the_next_episode_saved_as_watched(markup, season, how):
    out = at_credits(markup, season, how)
    assert out["before"]["card"] is False
    assert out["credits"] == {"card": True, "counts": True, "skip": None}
    assert out["line"] == "S2 · E5 · High Tide"
    assert "S2 · E5 · High Tide" in out["said"]
    # A stall in the credits is no reason to stop the count, and the focus stays where it was.
    assert (out["after"]["counts"], out["focusKept"]) == (True, True)
    assert (out["went"], out["saved"]) == (True, [3000])


def test_watch_credits_keeps_them_playing_with_the_next_episode_button_and_counts_at_the_end(
    markup, season
):
    out = at_credits(markup, season, "watch")
    assert out["cancel"] == "Watch credits"
    assert out["after"] == {"card": False, "counts": False, "skip": "Next episode"}
    assert (out["went"], out["saved"]) == (False, [])
    assert out["end"] == {"card": True, "counts": True, "skip": None}


def test_played_into_the_last_credits_the_count_waits_until_their_first_names_are_seen(
    markup, season
):
    out = at_credits(markup, season, "land")
    offered = {"card": False, "counts": False, "skip": "Next episode"}
    counting = {"card": True, "counts": True, "skip": None}
    assert out["seconds"] == [offered, offered, offered, counting, counting]
    # Over the counting card S goes on at once.
    assert out["sWent"] is True


@pytest.mark.parametrize("how", ["pause", "back"])
def test_a_pause_or_a_jump_out_of_the_credits_stops_the_count(markup, season, how):
    out = at_credits(markup, season, how)
    assert out["after"]["card"] is False
    assert out["went"] is False


def test_the_credits_count_again_when_they_play_on_after_a_pause(markup, season):
    assert at_credits(markup, season, "pause")["again"]["counts"] is True


def test_in_the_system_s_full_screen_player_the_count_waits_for_the_end(markup, season):
    out = at_credits(markup, season, "native")
    assert (out["credits"]["card"], out["went"], out["mode"]) == (False, False, "fullscreen")
    assert out["end"]["counts"] is True


def test_credits_reached_by_a_jump_count_down_only_once_they_have_played_a_while(markup, season):
    out = at_credits(markup, season, "jump")
    assert (out["at"]["card"], out["soon"]["card"]) == (False, False)
    assert out["later"] == {"card": True, "counts": True, "skip": None}


def test_without_a_credits_marker_the_count_comes_at_the_end(markup, season):
    out = at_credits(markup, season, "none")
    assert (out["credits"]["card"], out["went"]) == (False, False)
    assert out["end"]["counts"] is True


def test_with_autoplay_off_the_last_credits_only_offer_the_next_episode(markup, season):
    out = at_credits(markup, season, "go", autoplay="false")
    assert out["credits"] == {"card": False, "counts": False, "skip": "Next episode"}
    assert out["went"] is False


def test_an_error_hides_the_skip_button(markup):
    assert run(markup, "skip_error") == {"shown": True, "underError": False}


def test_a_seek_while_a_quality_starts_is_kept_when_the_server_refuses_it(markup):
    out = run(markup, "seek_then_refused")
    assert out == {"starts": ["auto", "low", "auto"], "at": 50}


def test_a_double_click_for_full_screen_leaves_the_play_state_alone(markup):
    out = run(markup, "double_click")
    assert out["playing"] is False
    assert out["menu"] == {"open": "false", "paused": False}
    # The next single click still pauses.
    assert (out["paused"], out["stillPaused"]) == (True, True)


def test_a_click_on_the_picture_under_an_error_does_not_try_again(markup):
    out = run(markup, "double_click")
    assert (out["error"], out["retries"]) == (True, 0)
    assert out["wantsToPlay"]["busy"] == "true"


def _episode(n: int) -> dict[str, Any]:
    return {
        **EPISODE,
        "item": {
            "rating_key": str(500 + n),
            "title": "The Long Coast",
            "subtitle": f"S2 · E{n}",
            "duration_s": 2700.0 + n,
            "show_key": "77",
        },
        "next": {"href": f"/watch/play/{501 + n}", "label": f"S2 · E{n + 1}", "show_key": "77"},
        "back_href": f"/watch/show/77?season={n}",
        "show_href": "/show/the-long-coast-77/season-2",
    }


@pytest.fixture(scope="module")
def season(tmp_path_factory) -> dict[str, Path]:
    """The pages of the episodes that follow the one open, by address."""
    return {f"/watch/play/{500 + n}": _markup(tmp_path_factory, _episode(n)) for n in range(2, 24)}


@pytest.fixture(scope="module")
def unknown_next(tmp_path_factory) -> Path:
    return _markup(tmp_path_factory, {**EPISODE, "next": None, "next_state": "unknown"})


@pytest.fixture(scope="module")
def in_place(markup, season) -> Any:
    return run(markup, "next_in_place", saved={"mediaman.watch.quality": "low"}, pages=season)


def test_the_next_episode_takes_over_in_the_same_page_and_video(in_place):
    assert (in_place["href"], in_place["urls"]) == ("/watch/play/1", ["/watch/play/502"])
    assert (in_place["sameVideo"], in_place["volume"], in_place["oldDestroyed"]) == (
        True,
        0.4,
        True,
    )
    assert (in_place["start"]["rating_key"], in_place["start"]["quality"]) == ("502", "low")


def test_the_old_stream_is_saved_and_stopped_before_the_new_one_starts(in_place):
    assert in_place["early"] == 0
    stop, page, start = in_place["order"]
    assert (stop.endswith("/stop"), page, start) == (
        True,
        "/watch/play/502?next=later",
        "/api/watch/stream",
    )
    assert in_place["stop"]["position_s"] == 2997


def test_the_page_shows_what_the_next_episode_s_own_page_says(in_place):
    assert (in_place["title"], in_place["heading"], in_place["subtitle"]) == (
        "The Long Coast · mediaman",
        "The Long Coast",
        "S2 · E2",
    )
    assert in_place["media"] == {
        "title": "S2 · E2",
        "artist": "The Long Coast",
        "artwork": [{"src": "/api/poster/77"}],
    }
    assert (in_place["nextHref"], in_place["max"]) == ("/watch/play/503", "2702")
    assert in_place["back"] == "/watch/show/77?season=2"


def test_nothing_of_the_old_episode_is_left(in_place):
    assert in_place["before"] == {"chapters": True, "marks": 0, "menus": 0}
    assert in_place["card"] is True


def test_the_last_frame_stays_until_the_next_episode_plays(in_place):
    assert (in_place["held"]["shown"], in_place["left"]) == (True, False)


def test_only_the_new_episode_is_saved_after_the_change_with_its_own_played_time(in_place):
    saves = in_place["saves"]
    assert saves
    assert {s["stream_id"] for s in saves} == {"a2"}
    assert {s["played_s"] for s in saves} == {2}


def test_the_next_link_and_the_card_go_on_in_place_once_each(markup, season):
    out = run(markup, "next_by_hand", pages=season)
    assert (out["newTabKept"], out["stays"], out["cardLeaves"]) == (True, True, True)
    # The link under the keyboard is the new episode's, and still has the focus.
    assert out["first"] == {
        "pages": ["/watch/play/502?next=later"],
        "focus": "/watch/play/503",
        "urls": ["/watch/play/502"],
    }
    assert out["urls"] == ["/watch/play/502", "/watch/play/503"]


@pytest.mark.parametrize("answer", ["redirect", "other"])
def test_a_page_that_cannot_take_over_is_opened_with_the_old_stream_stopped(markup, answer):
    out = run(markup, "next_falls_back", plays=answer)
    assert out == {"href": "/watch/play/502", "starts": 1, "stops": 1, "beacons": 0}


@pytest.mark.parametrize("answer", ["offline", "hangs", "refused", "unopened", "plex_down"])
def test_a_next_episode_that_cannot_be_reached_is_said_and_can_be_tried_again(
    markup, season, answer
):
    out = run(markup, "next_unreached", plays=answer, pages=season)
    assert out["message"] == {"retry": True, "focus": True}
    # A page that nothing answered for is waited for first, and is the connection's fault.
    lost = answer in ("offline", "hangs", "refused")
    assert ("mediaman" if lost else "next episode") in out["text"]
    # The system's own player would hide the message.
    assert (out["mode"], out["loading"], out["goesOn"]) == ("inline", False, False)
    assert out["href"] == ("/watch/play/502" if answer == "unopened" else "/watch/play/1")
    assert out["trying"] is None
    assert out["went"] == {"starts": 1, "urls": ["/watch/play/502"], "key": "502", "message": None}


@pytest.mark.parametrize(
    ("there", "shown"),
    [
        ("still", "/api/watch/thumb/502?w=1280"),
        ("backdrop", "/api/poster/77?kind=art"),
        ("none", None),
    ],
)
def test_the_card_and_the_question_carry_a_picture_of_the_next_episode_where_there_is_one(
    markup, there, shown
):
    out = run(markup, "still", plays=there)
    assert (out["before"], out.get("between")) == (None, None)
    assert (out["card"], out["ask"]) == (shown, shown)


def test_a_page_that_never_opens_leaves_this_episode_as_it_was(markup):
    out = run(markup, "next_never_opens")
    assert (out["start"]["rating_key"], out["start"]["quality"]) == ("501", "low")


def test_a_next_episode_that_is_gone_is_not_offered_again(markup):
    assert run(markup, "next_gone") == {"message": True, "retry": False, "back": True}


def test_the_next_episode_is_named_at_once_and_this_one_again_where_it_stays(markup, season):
    out = run(markup, "next_at_once", pages=season)
    asked = {"subtitle": "S2 · E5 · High Tide", "switching": True, "held": True}
    assert out["asked"] == asked
    assert (out["unreached"]["subtitle"], out["left"]) == ("S2 · E4", "S2 · E4")
    assert (out["there"]["subtitle"], out["there"]["held"]) == ("S2 · E2", False)
    # A new quality of the same video holds its frame as it is.
    assert out["quality"] == {"subtitle": "S2 · E2", "switching": False, "held": True}


def test_the_new_stream_waits_for_the_old_to_stop_but_not_for_ever(markup, season):
    out = run(markup, "next_waits", pages=season)
    assert (out["before"], out["whileWaiting"], out["after"]) == (1, 1, ["auto", "low"])
    assert out["last"] == 3


def test_a_place_that_could_not_be_saved_at_the_change_over_is_sent_again(markup, season):
    out = run(markup, "next_unsaved", pages=season)
    stop = "/api/watch/stream/s1/stop"
    assert out["failed"] == [[stop, 120]]
    # Before the next episode is asked for, and taken, so not sent a third time.
    assert out["retried"][:2] == [stop, "/watch/play/502?next=later"]
    assert (out["body"], out["again"]) == ([stop, 120], 0)
    assert stop not in out["left"]


def test_a_place_that_could_not_be_saved_at_the_change_over_is_sent_as_the_page_is_left(markup):
    out = run(markup, "next_unsaved", plays="leaves")
    assert out["left"] == [["/api/watch/stream/s1/stop", 120]]


def test_a_stop_that_was_not_taken_is_sent_again_with_the_try_again(markup):
    out = run(markup, "fail_resent")
    [missed] = out["missed"]
    assert out["tried"] == [missed, "/api/watch/stream"]
    assert missed not in out["left"]


def test_an_old_place_never_goes_out_over_a_newer_one(markup):
    # The stream that failed is stopped without it.
    assert run(markup, "fail_unsaved") == [None, 420]


@pytest.mark.parametrize("subtitle", ["S2 · E5 · High Tide", "S2 · E5 · High Water"])
def test_the_next_episodes_title_is_said_once(markup, tmp_path_factory, subtitle):
    item = {**EPISODE["item"], "rating_key": "502", "subtitle": subtitle}
    page = _markup(tmp_path_factory, {**EPISODE, "item": item})
    out = run(markup, "next_said", pages={"/watch/play/502": page})
    assert out["item"] == "502"
    label = EPISODE["next"]["label"]
    # One renamed meanwhile is put right.
    again = [] if subtitle == label else [EPISODE["item"]["title"], subtitle]
    assert out["said"] == [label, *again]
    assert subtitle in out["shown"]


def test_what_is_pressed_while_the_next_episode_is_on_its_way_holds_for_it(markup, season):
    out = run(markup, "next_waits", pages=season)
    assert (out["paused"], out["plays"]) == ("Play", 1)


def test_a_page_left_on_the_way_starts_nothing_and_still_works_when_back(markup, season):
    out = run(markup, "next_left", pages=season)
    assert (out["left"], out["starts"], out["back"]) == ("/watch/play/1", 1, "501")
    assert out["again"] == 2


def test_nothing_held_on_the_bar_reaches_the_next_episode(markup, season):
    out = run(markup, "next_over_bar", pages=season)
    # A frame of the old episode that comes late is not shown as the new one's.
    assert (out["bubble"], out["asked"]) == (True, 2)
    assert out["startsAt"] == [0, None]


def test_automatic_goes_on_from_the_step_it_had_come_to(markup, season):
    out = run(markup, "next_stepped", pages=season)
    # Down for this episode, so down for the next, and up again when that plays well.
    assert out["starts"] == ["auto", "720p-4000", "medium", "medium", "1080p-8000"]
    assert (out["ticked"], out["pill"]) == (["auto"], "Automatic · 720p")


def test_an_original_that_could_not_play_is_tried_anew_for_the_next_episode(markup, season):
    saved = {"mediaman.watch.quality": "original"}
    out = run(markup, "next_original", saved=saved, pages=season)
    assert out["starts"] == ["original", "1080p-8000", "original"]


@pytest.mark.parametrize(
    ("then", "at", "paused"), [("plays", 120, False), ("paused", 120, True), ("seeks", 130, False)]
)
def test_a_picture_that_fails_and_is_mended_goes_on_from_its_place(markup, then, at, paused):
    out = run(markup, "media_error", plays=then)
    assert (out["at"], out["paused"], out["starts"]) == (at, paused, 1)
    # 0:00 is never saved over the place.
    assert set(out["saved"]) <= {120}
    assert out["left"] == [None if paused else at]
    assert (out["held"], out["heldAfter"]) == (True, False)


def test_the_next_link_leaves_an_error_behind(markup):
    assert run(markup, "next_after_error") == {"error": True, "after": False}


def test_the_countdown_goes_by_the_clock(markup, season):
    assert run(markup, "countdown_clock", pages=season) == {"left": "1", "went": True}


def test_it_asks_after_three_episodes_that_began_by_themselves(markup, season):
    out = run(markup, "ask", pages=season)
    # One more after the six signs of somebody, with two episodes after each: a key, a press,
    # and from outside the page a pause, play, the volume and a jump.
    assert out["asked"] == [False] * 18 + [True, False]


def test_the_question_lets_go_of_the_stream_and_comes_out_of_the_system_s_player(markup, season):
    out = run(markup, "ask", pages=season)
    assert (out["stopped"], out["started"], out["beacons"]) == (1, 0, 0)
    assert (out["modes"], out["heldBehind"], out["focus"]) == (["inline"], True, True)
    assert (out["line"], out["fullscreens"], out["skip"]) == ("Next: S2 · E20", 0, True)


def test_tab_goes_between_the_two_choices_of_the_question(markup, season):
    assert run(markup, "ask", pages=season)["tabs"] == ["back", "continue", "back"]


def test_a_page_come_back_to_with_the_question_open_starts_nothing(markup, season):
    assert run(markup, "ask", pages=season)["startedByBack"] == 0


def test_continue_watching_goes_on_in_place(markup, season):
    out = run(markup, "ask", pages=season)
    assert (out["open"], out["urlsAfter"] - out["urls"]) == (False, 1)
    assert out["cardBehind"] is False


def test_it_asks_when_nobody_was_there_for_two_hours_and_escape_goes_to_the_details(markup):
    out = run(markup, "ask_hours")
    assert (out["atEnd"], out["afterCountdown"]) == (False, True)
    assert out["href"] == "/show/the-long-coast-77/season-2"


def test_a_stream_that_drops_and_comes_back_is_no_sign_of_somebody(markup):
    out = run(markup, "ask_restarted", plays="restart")
    assert out == {"at": 1200, "asked": True}


@pytest.mark.parametrize(("seconds", "asked"), [("1.5", True), ("2.5", False), ("-2.5", False)])
def test_a_jump_is_a_sign_of_somebody_and_a_nudge_is_not(markup, seconds, asked):
    assert run(markup, "ask_restarted", plays=seconds) == {"asked": asked}


def test_a_question_the_browser_closes_leaves_the_card_as_a_way_on(markup, season):
    out = run(markup, "ask_closed", pages=season)
    assert out["staysOpen"] is True
    # Escape said to stop: nothing begins by itself after it.
    assert out["card"] == {"shown": True, "counts": False}
    assert (out["skip"], out["wentByItself"]) == (False, False)
    assert (out["replays"], out["went"]) == (1, ["/watch/play/502"])


@pytest.mark.parametrize(("way", "button"), [("off", [1, 0]), ("question", [0, 1])])
def test_space_at_a_waiting_card_does_not_play_the_episode_again_but_play_does(markup, way, button):
    out = run(markup, "upnext_waits", plays=way)
    assert (out["card"], out["space"]) == (True, [0, 0])
    assert out["button"] == button


def test_the_second_press_of_a_double_one_on_the_card_does_nothing_to_the_next_episode(
    markup, season
):
    out = run(markup, "next_pressed_twice", pages=season)
    assert out["double"] == {"plays": True, "fullscreens": 0}
    assert (out["doublePaused"], out["own"], out["across"]) == (False, 1, True)


def test_a_key_held_on_continue_does_not_pause_the_next_episode(markup, season):
    out = run(markup, "next_pressed_twice", pages=season)
    assert (out["asked"], out["focus"], out["held"]) == (True, True, True)
    # A press of its own still pauses, and a held Space does so once.
    assert (out["enter"], out["space"]) == (False, False)


def test_a_held_enter_goes_on_skipping_but_plays_or_pauses_once_and_presses_nothing_else(markup):
    assert run(markup, "key_held") == {
        "skipped": 20,
        "paused": True,
        "back": True,
        "muted": False,
        "card": False,
    }


@pytest.mark.parametrize(("goes_on", "asked"), [(True, True), (False, False)])
def test_only_a_page_opened_by_itself_carries_the_count_on(markup, goes_on, asked):
    held = json.dumps({"count": 3, "lastActivity": 0, "goes_on": goes_on})
    out = run(markup, "ask_carried", saved={"mediaman.watch.sitting": held})
    assert out == {"asked": asked, "goesOn": False}


def test_the_count_is_handed_on_to_a_page_opened_by_itself_alone(markup):
    out = run(markup, "ask_handed_on")
    assert (out["byItself"], out["byHand"]) == ([1, True], False)


@pytest.mark.parametrize(("goes_on", "asked"), [(True, 30), (False, 0)])
def test_only_a_page_opened_by_itself_was_asked_when_the_last_one_was(markup, goes_on, asked):
    held = {"count": 1, "lastActivity": 0, "goes_on": goes_on, "pressed": -30000}
    saved = {"mediaman.watch.sitting": json.dumps(held)}
    assert run(markup, "asked_at_first", saved=saved) == asked


def test_a_page_opened_by_itself_is_told_when_the_last_one_was_asked(markup):
    assert run(markup, "ask_handed_on")["pressed"] == 0


def test_leaving_full_screen_cancels_the_countdown(markup, season):
    out = run(markup, "countdown_fullscreen", pages=season)
    assert out["entered"] == {"counts": True, "leaving": False}
    assert out["left"] == {"counts": False, "leaving": True}
    assert out["went"] is False


def test_the_card_is_said_once_and_its_countdown_never_ticks_aloud(markup):
    out = run(markup, "upnext_spoken")
    # In full screen the browser keeps Escape for itself.
    said = (
        "Next episode in 10 seconds: S2 · E5 · High Tide. Enter or Escape cancels; S plays it now."
    )
    assert (out["polite"], out["before"], out["cancelled"]) == ("status", "", "")
    assert (out["counting"], out["later"], out["again"]) == (said, said, said)
    # Nothing begins by itself then, so there is nothing to cancel.
    assert out["still"] == "Next episode: S2 · E5 · High Tide"


def test_the_countdowns_card_draws_cancel_as_the_strong_button_and_play_now_as_the_quiet_one(
    markup,
):
    html = markup.read_text()
    found = re.findall(r'<button[^>]*class="([^"]*)"[^>]*(data-upnext-\w+)', html)
    buttons = {attr: cls for cls, attr in found}
    assert "player-pill--primary" in buttons["data-upnext-cancel"]
    assert "player-pill--primary" not in buttons["data-upnext-play"]


@pytest.mark.parametrize(("how", "went"), [("enter", False), ("click", True)])
def test_the_countdowns_card_has_cancel_focused_so_enter_stays_and_play_now_still_plays(
    markup, season, how, went
):
    out = run(markup, "upnext_default", plays=how, pages=season)
    assert out["focused"] is True
    assert (out["open"], out["went"]) == (False, went)


def test_on_a_touch_screen_the_card_names_no_keys_until_one_is_pressed(markup):
    out = run(markup, "upnext_spoken_touch")
    assert out["touch"] == "Next episode in 10 seconds: S2 · E5 · High Tide. Tap Cancel to stay."
    assert out["keyed"].endswith("Enter or Escape cancels; S plays it now.")


def test_autoplay_off_shows_the_next_episode_and_waits(markup):
    out = run(markup, "autoplay_off")
    assert (out["start"], out["off"], out["saved"]) == ("true", "false", "false")
    assert out["menuOpen"] == "true"
    assert out["card"] == {"hidden": False, "counts": False, "play": "Play"}
    assert (out["went"], out["wentLater"]) == (False, False)


def test_autoplay_turned_on_and_off_over_the_card_starts_and_stops_the_countdown(markup):
    out = run(markup, "autoplay_off")
    assert out["on"] == {"hidden": False, "counts": True, "play": "Play"}
    assert out["offAgain"] == {"hidden": False, "counts": False, "play": "Play"}


def test_autoplay_stays_in_reach_under_qualities_that_scroll(markup):
    out = run(markup, "menu_parts")
    assert (out["heading"], out["group"]) == ("Quality", "Quality")
    assert (out["scrolls"], out["autoplayScrolls"]) == (4, False)


def test_a_menu_fades_at_the_ends_that_have_more(markup):
    out = run(markup, "menu_parts")
    assert (out["fits"], out["top"]) == ([], ["below"])
    assert (out["middle"], out["end"]) == (["above", "below"], ["above"])


def test_the_autoplay_choice_is_kept_and_a_film_has_none(markup, tmp_path_factory):
    out = run(markup, "autoplay_saved", saved={"mediaman.watch.autoplay": "false"})
    assert out == {"checked": "false"}
    film = _markup(tmp_path_factory, MOVIE)
    assert run(film, "autoplay_film") == {"row": False}


def test_a_missing_episode_is_said_and_the_later_one_waits_for_a_press(tmp_path_factory, season):
    later = {**EPISODE["next"], "missing": "Episode 5 isn’t here."}
    gap = _markup(tmp_path_factory, {**EPISODE, "next": later})
    out = run(gap, "gap_end", pages=season)
    assert out["words"].startswith("Episode 5 isn’t here.")
    assert (out["card"], out["counts"], out["went"], out["pressed"]) == (True, False, False, True)


def test_with_nothing_here_later_the_card_says_which_episode_is_not_here(tmp_path_factory):
    said = "Episode 5 is on its way."
    end = _markup(tmp_path_factory, {**EPISODE, "next": None, "next_state": "end", "missing": said})
    out = run(end, "gap_end")
    assert (out["card"], out["words"], out["href"]) == (True, said, EPISODE["show_href"])


def test_an_episode_landed_meanwhile_is_looked_for_once_near_the_end(tmp_path_factory, markup):
    missing = {**EPISODE, "next": None, "next_state": "end", "missing": "Episode 5 is on its way."}
    pages = {"/watch/play/1?next=only": markup}
    out = run(_markup(tmp_path_factory, missing), "look_again", pages=pages)
    assert (out["early"], out["asks"], out["next"]) == (0, 1, True)


@pytest.mark.parametrize("unsure", [True, False])
def test_a_next_episode_is_looked_for_again_only_where_a_gap_could_not_be_told(
    tmp_path_factory, markup, unsure
):
    page = _markup(tmp_path_factory, {**EPISODE, "unsure": unsure})
    out = run(page, "look_again", pages={"/watch/play/1?next=only": markup})
    assert out["asks"] == int(unsure)


def test_a_second_look_that_cannot_tell_keeps_the_gap_already_said(tmp_path_factory):
    said = "Episode 5 isn’t here."
    gap = _markup(tmp_path_factory, {**EPISODE, "next": {**EPISODE["next"], "missing": said}})
    later = _markup(tmp_path_factory, {**EPISODE, "unsure": True})
    out = run(gap, "look_again", pages={"/watch/play/1?next=only": later})
    assert (out["asks"], out["said"].startswith(said)) == (1, True)


def test_a_next_episode_that_is_unknown_is_asked_for_again_and_said(unknown_next, markup):
    pages = {"/watch/play/1": unknown_next, "/found": markup}
    out = run(unknown_next, "next_unknown", pages=pages)
    assert (out["link"], out["message"], out["retry"]) == (False, True, True)
    assert "next episode" in out["text"]
    # The episode itself still plays: moving within it takes the message away.
    assert (out["streams"], out["afterSeek"]) == (0, False)
    assert out["found"] == {
        "message": False,
        "card": False,
        "link": "/watch/play/502",
        "starts": 1,
        "href": "/watch/play/1",
    }


def test_a_place_already_saved_is_not_saved_again(markup, season):
    out = run(markup, "saved_once", pages=season)
    assert (out["afterPause"], out["afterMore"]) == (0, 1)
    assert (out["stop"].endswith("/stop"), out["body"]) == (True, None)
    assert (out["after"], out["same"]) == (1, True)


def test_back_steps_through_the_history_only_where_the_app_led_here(markup) -> None:
    out = run(markup, "back")
    through = {"through": 1, "link": False, "late": "/watch/show/77"}
    link = {"through": 0, "link": True, "late": "/watch/play/1"}
    assert out == {
        "fromWatch": through,
        "reload": through,
        "newTab": link,
        "deep": link,
        "otherSite": link,
        "otherPage": link,
        "slow": {**through, "late": "/watch/play/1"},
        "slower": {**through, "late": "/watch/play/1"},
        "twice": {**through, "second": "/watch/play/1"},
        "again": {**through, "second": "/watch/show/77"},
        "onItsWay": {**through, "second": "/watch/play/1", "late": "/watch/play/1"},
        "newTabPress": link,
    }


def test_back_steps_back_to_a_title_path_but_not_to_a_pane(markup) -> None:
    assert run(markup, "backFromPaths") == [
        ["/movie/her-2013-412", 1],
        ["/show/severance-9530", 1],
        ["/show/severance-9530/season-2", 1],
        ["/movie/dune-2021-tmdb438631", 1],
        ["/profile", 0],
        ["/storage/deleted", 0],
    ]


@pytest.mark.parametrize(
    ("back_href", "through"), [("/watch/show/77", 1), ("/watch/show/77?season=3", 0)]
)
def test_back_after_the_next_episode_steps_through_unless_it_leads_to_another_season(
    tmp_path_factory, markup, back_href, through
) -> None:
    second = _markup(tmp_path_factory, {**EPISODE, "back_href": back_href})
    out = run(markup, "backAfterNext", pages={"/watch/play/502": second})
    assert out["at"] == ["/watch/play/502"]
    assert out["state"] == {"mmFrom": "/watch/show/77"}
    assert (out["through"], out["href"]) == (through, back_href)


def test_a_film_that_ends_on_a_page_that_came_by_a_link_stays_in_the_app(tmp_path_factory) -> None:
    film = {**MOVIE, "back_href": "/watch/movie/7"}
    out = run(_markup(tmp_path_factory, film), "endOfDeepLink")
    assert out == {"through": 0, "at": "/watch/movie/7"}


LOST = {"text": "Can’t reach mediaman. It tries again by itself.", "button": "Try again"}
BUSY = "The server is busy right now. Try again in a moment."
NOTICE_LOST = "The video isn’t coming. Trying again…"
STOPPED = {"text": "The video stopped loading.", "button": "Try again"}
REPLACED = {"text": "Playing somewhere else.", "button": "Play here"}


def test_a_held_arrow_moves_the_bar_at_once_and_the_video_once_when_it_is_let_go(markup):
    out = run(markup, "hold_arrow")
    assert out["held"] == {"time": "2:30", "now": "150", "left": "5%", "seeks": []}
    assert (out["early"], out["landed"], out["later"]) == ([], [150], 1)


@pytest.mark.parametrize("pointer", ["mouse", "touch"])
def test_skip_buttons_pressed_in_quick_succession_move_the_video_once(markup, pointer):
    assert run(markup, "hold_arrow")[pointer] == {"now": "620", "seeks": [620]}


def test_every_key_held_on_the_bar_moves_the_video_once(markup):
    out = run(markup, "hold_arrow")
    assert [out[k] for k in ("PageUp", "ArrowUp", "Home", "End")] == [[840], [640], [0], [2999]]


def test_presses_past_the_ends_of_the_video_stop_there_and_lose_none_after(markup):
    out = run(markup, "hold_ends")
    # 2970 is the scenario putting the video near its end.
    assert (out["start"], out["end"]) == ("0", "2999")
    assert out["seeks"] == [0, 10, 2970, 2999]


def test_presses_back_as_the_video_ends_win_over_its_end(markup):
    out = run(markup, "ends_under_press", plays="ArrowLeft")
    assert out == {"card": False, "seeks": [2985], "from": 2995, "after": False}


def test_presses_on_past_the_end_do_not_take_the_end_back(markup):
    out = run(markup, "ends_under_press", plays="ArrowRight")
    assert out == {"card": True, "seeks": [], "from": 2995, "after": True}


def test_a_press_still_to_land_is_saved_started_from_and_skipped_from(markup):
    out = run(markup, "press_not_lost")
    assert (out["saved"], out["startsAt"], out["again"]) == (123, 123, [])
    assert (out["offered"], out["skipped"], out["left"]) == ("Skip intro", [0], 10)


def test_presses_while_the_video_buffers_land_and_space_lands_one_at_once(markup):
    out = run(markup, "press_while_buffering")
    assert (out["now"], out["landed"], out["bySpace"]) == ("120", [120], [120, 130])
    assert (out["all"], out["paused"]) == ([120, 130], True)


def test_a_seek_to_what_has_not_loaded_keeps_the_frame_until_it_is_there(markup):
    out = run(markup, "seek_holds")
    assert out == {"loaded": False, "notLoaded": True, "seeked": True, "seen": False}


def test_a_segment_the_server_is_too_busy_for_is_asked_for_again_when_it_says(markup):
    out = run(markup, "busy", plays="fragLoadError")
    assert (out["early"], out["stopped"]) == ([0, 1], True)
    assert (out["after"]["loads"], out["after"]["streams"]) == ([-1], 1)
    assert (out["starts"], out["stops"], out["message"], out["notice"]) == (1, 0, None, False)


def test_a_playlist_the_server_is_too_busy_for_is_asked_for_again_when_it_says(markup):
    out = run(markup, "busy", plays="manifestLoadError")
    assert (out["early"], out["stopped"]) == ([0, 1], True)
    assert (out["after"]["streams"], out["after"]["src"]) == (2, "/p1")
    assert out["after"]["startPosition"] == 100
    assert (out["starts"], out["stops"], out["message"], out["notice"]) == (1, 0, None, False)


@pytest.mark.parametrize("how", ["offline", "gateway"])
def test_a_short_drop_keeps_the_stream_and_is_tried_again_with_longer_waits(markup, how):
    out = run(markup, "dropped", plays=how)
    assert (out["stopped"], out["triedAt"]) == (True, [1, 3, 7, 15, 23, 31, 39])
    trying = {"message": None, "destroyed": False, "notice": True, "loading": True}
    assert out["whileTrying"] == trying
    assert out["back"] == {"notice": False, "message": None}
    assert (out["starts"], out["later"]) == (1, None)


def test_a_drop_is_said_only_once_the_picture_waits_for_it_and_to_a_screen_reader(markup):
    out = run(markup, "dropped", plays="offline")
    assert (out["whilePlaying"], out["atFirst"], out["waiting"]) == (False, False, True)
    assert (out["role"], out["text"]) == ("status", NOTICE_LOST)


def test_a_silence_is_said_only_once_it_lasts_and_with_the_frame_kept(markup):
    out = run(markup, "dropped_long")
    assert (out["before"], out["message"], out["notice"]) == (None, LOST, False)
    assert (out["destroyed"], out["mode"], out["triesUnderMessage"]) == (False, "inline", 0)


def test_try_again_and_coming_online_carry_on_with_the_same_stream(markup):
    out = run(markup, "dropped_long")
    assert out["again"] == {"loads": 1, "message": None}
    assert out["messageAgain"] == LOST
    assert out["online"] == {"loads": 1, "message": None}
    assert (out["back"], out["starts"]) == (None, 1)


@pytest.mark.parametrize(
    ("silence", "said"),
    [
        ("45 full", []),
        ("100 full", []),
        ("45 dry", [NOTICE_LOST]),
        # About as long as a video that stops coming is waited for: the wait begins anew.
        ("55 dry", [NOTICE_LOST]),
        ("100 dry", [NOTICE_LOST, LOST["text"]]),
    ],
)
def test_a_silence_is_told_as_the_picture_stops_and_the_film_goes_on_by_itself(
    markup, silence, said
):
    out = run(markup, "gap", plays=silence)
    assert out == {
        "said": said,
        "tried": True,
        "message": None,
        # A segment that came is an answer of mediaman's.
        "heard": True,
        "notice": None,
        "starts": 1,
        "stayed": True,
        "paused": False,
    }


def test_leaving_during_a_drop_saves_the_place_reached(markup):
    assert run(markup, "dropped_left") == [125]


def test_coming_online_tries_at_once_and_never_plays_what_the_person_paused(markup):
    out = run(markup, "dropped_online")
    # Paused, it still has its picture: nothing is said.
    assert (out["atOnce"], out["message"], out["after"]) == (1, False, None)
    assert (out["plays"], out["paused"]) == (0, True)


@pytest.mark.parametrize("way", ["message", "asleep", "awake"])
def test_a_connection_back_after_hours_waits_for_a_press(markup, way):
    out = run(markup, "dropped_hours", plays=way)
    # It is there again, and waits: no word of trying by itself.
    assert (out["tried"], out["message"]) == (0, STOPPED)
    assert out["byPress"] == {"tried": 1, "message": None, "paused": False}
    assert out["triedOn"] == 2


def test_what_comes_by_itself_after_hours_is_paused(markup):
    out = run(markup, "dropped_hours", plays="under way")
    assert out == {"tried": 0, "message": None, "paused": True, "play": "Play"}


def test_a_next_episode_never_begins_by_itself_once_the_connection_is_back_after_hours(
    markup, season
):
    out = run(markup, "next_dropped_hours", pages=season)
    assert out == {"starts": 1, "message": STOPPED, "byPress": 2}


@pytest.mark.parametrize("how", ["offline", "gateway"])
def test_a_start_that_does_not_reach_mediaman_is_tried_again_where_it_stood(markup, how):
    out = run(markup, "start_dropped", plays=how)
    assert out["first"] == {"message": None, "held": True, "notice": True}
    assert (3 <= out["tries"] <= 8, out["waiting"], out["at"]) == (True, None, 105)
    assert out["back"] == {"message": None, "notice": False, "quality": "auto", "toasts": 0}
    assert (out["late"], out["frame"]) == (LOST, True)
    assert out["online"] == {"starts": 1, "message": None, "notice": False}


def test_a_next_episode_is_waited_for_through_a_short_drop(markup, season):
    out = run(markup, "next_dropped", plays="short", pages=season)
    assert out["first"] == {"message": None, "notice": True, "held": True}
    assert out["went"] == {"key": "502", "message": None, "notice": False}


def test_a_next_episode_out_of_reach_is_said_and_goes_on_by_itself_once_online(markup, season):
    out = run(markup, "next_dropped", plays="long", pages=season)
    assert (out["late"], out["subtitle"]) == (LOST, "S2 · E4")
    assert out["asked"] > 4
    assert out["went"] == {"key": "502", "message": None, "notice": False}


def test_what_follows_is_asked_again_through_a_drop_and_once_online(unknown_next, markup):
    out = run(unknown_next, "next_unknown_dropped", pages={"/found": markup})
    assert (out["first"], out["notice"], out["late"]) == (None, True, LOST)
    assert out["found"] == {"message": None, "card": True}


def test_a_slow_try_that_fails_once_what_follows_is_known_changes_nothing(unknown_next, markup):
    out = run(unknown_next, "next_unknown_twice", pages={"/found": markup})
    assert out == {"card": True, "tries": 2, "left": "6"}


def test_moving_back_while_what_follows_is_asked_ends_the_asking(unknown_next):
    out = run(unknown_next, "next_unknown_left")
    assert out == {"message": None, "notice": False, "asked": 1}


@pytest.mark.parametrize("way", ["fragLoadError", "manifestLoadError", "save"])
def test_a_title_started_somewhere_else_stops_here_for_good(markup, way):
    out = run(markup, "replaced", plays=way)
    assert (out["message"], out["role"], out["focus"]) == (REPLACED, "alert", True)
    assert (out["frame"], out["playing"], out["destroyed"]) == (True, False, True)
    # Nothing is saved over the place the other one is at, and nothing starts by itself.
    assert (out["told"], out["byItself"], out["still"]) == (0, 0, REPLACED)
    assert out["here"] == {"starts": 1, "at": 105, "message": None}
    assert out["button"] == "Try again"


def test_play_here_goes_on_from_where_the_other_one_got_to(markup, tmp_path_factory):
    # Played there for less than is resumed, or past the watched mark, it has no start of its own.
    elsewhere = _markup(tmp_path_factory, {**EPISODE, "start_s": 0, "place_s": 900.5})
    out = run(markup, "replaced", plays="fragLoadError", pages={"/elsewhere": elsewhere})
    assert out["here"] == {"starts": 1, "at": 900.5, "message": None}


def test_play_here_goes_on_from_this_tab_s_place_where_none_is_saved(markup, tmp_path_factory):
    elsewhere = _markup(tmp_path_factory, {**EPISODE, "start_s": 0, "place_s": None})
    out = run(markup, "replaced", plays="fragLoadError", pages={"/elsewhere": elsewhere})
    assert out["here"] == {"starts": 1, "at": 105, "message": None}


@pytest.mark.parametrize(
    ("way", "place", "at"),
    [
        # What the page loaded with is of an older viewing, and what this tab saved is its own.
        ("save", 2900.5, [110]),
        ("save", 105.0, [110]),
        ("beacon", 105.0, [115]),
        ("beacon", 110.0, [115]),
        ("save", 900.5, [900.5]),
        # Finished there, past what this one can start at.
        ("save", 3000.0, [2999]),
        ("twice", 900.5, [900.5, 905.5]),
    ],
)
def test_play_here_takes_only_a_place_the_other_one_saved(tmp_path_factory, way, place, at):
    here = _markup(tmp_path_factory, {**EPISODE, "place_s": 2900.5})
    elsewhere = _markup(tmp_path_factory, {**EPISODE, "place_s": place})
    out = run(here, "replaced_after_save", plays=way, pages={"/elsewhere": elsewhere})
    assert out == at


@pytest.mark.parametrize(
    ("follows", "place", "at"),
    [
        # Nothing follows: from the end it would leave the player at once.
        (None, 3000.0, 110),
        (None, 2999.5, 110),
        (None, 2990.0, 2990),
        ({"href": "/watch/play/502", "label": "S2 · E5"}, 3000.0, 2999),
    ],
)
def test_play_here_keeps_this_tab_s_place_where_the_title_ended_there_and_nothing_follows(
    tmp_path_factory, follows, place, at
):
    here = _markup(tmp_path_factory, {**EPISODE, "next": follows})
    elsewhere = _markup(tmp_path_factory, {**EPISODE, "next": follows, "place_s": place})
    out = run(here, "replaced_after_save", plays="save", pages={"/elsewhere": elsewhere})
    assert out == [at]


def test_a_press_as_play_here_asks_for_the_place_starts_nothing_from_this_one(
    markup, tmp_path_factory
):
    elsewhere = _markup(tmp_path_factory, {**EPISODE, "place_s": 900.5})
    out = run(markup, "replaced_pick", plays="pressed", pages={"/elsewhere": elsewhere})
    assert (len(out["starts"]), out["at"]) == (1, 900.5)


@pytest.mark.parametrize(
    ("picked", "started"), [("same", ["best"]), ("once", ["medium"]), ("twice", ["low"])]
)
def test_a_quality_picked_under_playing_somewhere_else_is_play_here_with_it(
    markup, tmp_path_factory, picked, started
):
    elsewhere = _markup(tmp_path_factory, {**EPISODE, "place_s": 900.5})
    saved = {"mediaman.watch.quality": "best"}
    out = run(markup, "replaced_pick", plays=picked, saved=saved, pages={"/elsewhere": elsewhere})
    assert out == {"starts": started, "at": 900.5, "message": None}


def test_a_stream_this_page_replaced_is_never_taken_for_another_page_s(markup):
    assert run(markup, "replaced_by_itself", plays="save") == {"message": None, "starts": 2}
    out = run(markup, "replaced_by_itself", plays="start")
    assert (out["message"], out["starts"]) == (None, 4)
    assert out["muchLater"] == {"message": None, "starts": 5}
    assert (out["later"], out["after"]) == (REPLACED["text"], 5)


@pytest.mark.parametrize("way", ["segment", "save", "never", "asked before"])
def test_a_title_started_somewhere_else_after_a_quick_pick_stops_here_at_any_moment(markup, way):
    out = run(markup, "replaced_long_after", plays=way)
    assert out == {"message": REPLACED, "starts": 0}


@pytest.mark.parametrize(("way", "asked"), [("idle", [0, 20]), ("drop", [0, 20, 21, 21])])
def test_what_the_page_starts_by_itself_says_when_it_was_asked_and_stops_where_refused(
    markup, way, asked
):
    out = run(markup, "start_refused", plays=way)
    assert (out["message"], out["frame"], out["loading"]) == (REPLACED, True, False)
    assert (out["pages"], out["asked"]) == ([True] * len(asked), asked)
    # Nothing more by itself; the person's press is asked for now, and plays here.
    assert (out["byItself"], out["here"]) == (0, {"asked": 0, "at": 105, "message": None})


@pytest.mark.parametrize(
    ("act", "ago"),
    [
        ("quality", 0),
        ("try again after a drop", 0),
        ("play here", 0),
        # Asked as it was pressed, not once the place was known.
        ("play here, its place 15 s away", 15),
        ("try again after a refusal", 0),
        ("play with no stream", 0),
        ("play on a paused video", 0),
        ("play as a start is on its way", 0),
        ("seek by a key", 0),
        ("seek by a key, long landed", 20),
        ("seek on the bar", 0),
        ("next", 0),
        ("next as it is on its way by itself", 0),
        ("next after it was out of reach", 0),
    ],
)
def test_what_the_person_presses_is_when_the_page_was_last_asked(markup, season, act, ago):
    assert run(markup, "asked_after", plays=act, pages=season)["asked"] == ago


@pytest.mark.parametrize(
    "act",
    [
        "pause",
        "pause as a start is on its way",
        "a stream that went",
        "a start tried again by itself",
        "online as a start is lost",
        "next by itself",
        "next by itself, online after a drop",
        "next by a press, online after a drop",
        "back from the page cache",
    ],
)
def test_what_the_page_does_by_itself_is_not_a_press(markup, season, act):
    out = run(markup, "asked_after", plays=act, pages=season)
    assert out["since"] >= 20
    assert out["asked"] == out["since"]


def test_a_page_back_from_the_cache_leaves_the_title_to_the_page_asked_since(markup, season):
    out = run(markup, "asked_after", plays="back from the page cache, refused", pages=season)
    assert (out["asked"], out["message"]) == (20, REPLACED)


def test_a_start_that_is_never_answered_ends_in_a_message_and_its_late_answer_is_stopped(markup):
    out = run(markup, "start_unanswered")
    # Till then it is only said to take too long, and goes on.
    assert out["early"] == {"text": START_SLOW, "button": "Try again"}
    assert out["loading"] is False
    assert out["message"] == {"text": "Can’t play this right now.", "button": "Try again"}
    assert out["after"] == {"streams": 0, "message": None, "stopped": True}


@pytest.mark.parametrize("way", ["pressed", "unpressed"])
def test_a_try_never_answered_in_a_drop_is_stopped_or_ended_and_never_plays(markup, way):
    out = run(markup, "start_unanswered_in_drop", plays=way)
    ended = way == "pressed"
    assert (out["message"], out["ended"]) == (LOST, 1 if ended else 0)
    assert out["after"] == {"streams": 0, "stopped": not ended}


@pytest.mark.parametrize("way", ["press", "online", "early"])
@pytest.mark.parametrize("then", ["answered", "failed"])
def test_a_press_or_coming_online_drops_a_start_that_hangs_and_tries_afresh(markup, way, then):
    out = run(markup, "start_hangs_in_drop", plays=f"{way} {then}")
    assert (out["message"], out["asked"]) == (None if way == "early" else LOST, 1)
    assert out["after"] == {"streams": 0, "starts": 1, "ended": 1, "message": None}


def test_tries_that_hang_never_pile_up_and_one_ended_is_not_taken_for_another_page_s(markup):
    out = run(markup, "starts_hang")
    assert (out["pressed"], out["picked"], out["notice"]) == (1, 1, NOTICE_LOST)
    assert (out["replaced"], out["starts"]) == (None, 1)


@pytest.mark.parametrize("details", ["fragLoadError", "manifestLoadError"])
def test_a_server_too_busy_for_good_is_said_once_there_is_nothing_left_to_play(markup, details):
    out = run(markup, "busy_for_good", plays=details)
    assert (out["playing"], out["early"]) == (None, None)
    busy = {"text": BUSY, "button": "Try again"}
    assert (out["message"], out["after"]) == (busy, [0, 1])
    assert (out["again"]["message"], out["again"]["starts"]) == (None, 2)


@pytest.mark.parametrize("chosen", ["auto", "1080p-8000"])
def test_a_segment_taken_after_a_refusal_is_slow_by_the_connection_however_long(markup, chosen):
    out = run(markup, "busy_once", plays="slow", saved={"mediaman.watch.quality": chosen})
    # Automatic steps down as for any stall, ten seconds after the server took the request.
    steps = chosen == "auto"
    # Never the busy server's message; a stream stepped down to that brings nothing for two
    # minutes is said to take too long to start.
    slow = {"text": START_SLOW, "button": "Try again"} if steps else None
    assert (out["early"], out["stepped"], out["message"]) == (1, 2 if steps else 1, slow)
    assert out["destroyed"] is steps


def test_a_refusal_after_one_that_was_taken_is_no_stall_of_the_connection_s(markup):
    assert run(markup, "busy_once", plays="again") == {"starts": 1}


def test_a_connection_lost_after_a_refusal_is_said_as_lost_and_comes_back(markup):
    assert run(markup, "busy_once", plays="lost") == {"message": LOST, "tried": 1}


def test_refusals_on_either_side_of_a_drop_are_not_one_long_one(markup):
    out = run(markup, "busy_once", plays="lost for a while")
    assert out == {"message": None, "starts": 1}
    # Nor is one before a drop that was said, once it is tried again.
    out = run(markup, "busy_once", plays="lost for long")
    assert out == {"message": None, "starts": 1}


@pytest.mark.parametrize("first", ["refused", "lost"])
@pytest.mark.parametrize("status", [0, 502, 504])
def test_a_drop_and_a_refusal_by_turns_end_in_a_message(markup, first, status):
    out = run(markup, "busy_and_lost", plays=f"{first} {status}")
    busy = {"text": BUSY, "button": "Try again"}
    assert out["message"] in (LOST, busy)
    assert 115 <= out["at"] <= 125
    assert (out["byItself"], out["again"]) == (0, None)


@pytest.mark.parametrize("light", ["silent", "gateway"])
def test_a_drop_that_says_nothing_is_a_lost_connection_and_comes_back(markup, light):
    out = run(markup, "silent", plays=light, saved={"mediaman.watch.quality": "auto"})
    assert (out["whilePlaying"], out["waiting"]) == (None, NOTICE_LOST)
    # The stream and what it has loaded stay, and Automatic blames no quality.
    assert (out["starts"], out["startsAtEnd"], out["destroyed"]) == (1, 1, False)
    assert (out["message"], out["play"]) == (LOST, "Play")
    assert out["saves"] == 0
    assert 60 <= out["at"] <= 95
    assert out["online"] == {"tried": 1, "message": None}
    assert out["back"] is None


def test_a_server_that_answers_light_requests_is_slow_and_not_lost(markup):
    out = run(markup, "silent_then_slow", saved={"mediaman.watch.quality": "auto"})
    assert out == {"lost": NOTICE_LOST, "slow": None, "starts": 2}


@pytest.mark.parametrize("chosen", ["auto", "1080p-8000"])
@pytest.mark.parametrize("light", ["answered", "silent", "silent bytes"])
def test_a_long_stall_is_a_drop_only_where_nothing_at_all_comes(markup, chosen, light):
    plays = light if "bytes" in light else f"{light} none"
    saved = {"mediaman.watch.quality": chosen}
    out = run(markup, "stalled_silent", plays=f"{plays} 0", saved=saved)
    if light == "silent":
        assert out == {"starts": 1, "destroyed": False, "notice": NOTICE_LOST}
        return
    steps = chosen == "auto"
    assert (out["starts"], out["destroyed"], out["notice"]) == (2 if steps else 1, steps, None)


@pytest.mark.parametrize(
    "chosen", ["1080p-8000", "original", pytest.param("auto", id="lowest step")]
)
@pytest.mark.parametrize("after", [12000, 41000])
def test_a_silence_that_begins_late_in_a_stall_is_a_drop(markup, chosen, after):
    saved = {"mediaman.watch.quality": chosen}
    for light, notice in (("silent", NOTICE_LOST), ("answered", None)):
        out = run(markup, "stalled_silent", plays=f"{light} none {after}", saved=saved)
        assert out == {"starts": 1, "destroyed": False, "notice": notice}


@pytest.mark.parametrize("chosen", ["auto", "1080p-8000"])
@pytest.mark.parametrize("after", ["0 seek", "21000 seek", "0 seeks"])
def test_a_wait_after_a_seek_is_a_drop_only_where_nothing_at_all_comes(markup, chosen, after):
    saved = {"mediaman.watch.quality": chosen}
    for light, notice in (("silent", NOTICE_LOST), ("silent bytes", None), ("answered", None)):
        plays = light if "bytes" in light else f"{light} none"
        out = run(markup, "stalled_silent", plays=f"{plays} {after}", saved=saved)
        # It says nothing of the quality, whichever way.
        assert out == {"starts": 1, "destroyed": False, "notice": notice}


@pytest.mark.parametrize("way", ["refused", "lost"])
def test_a_wait_gone_silent_once_a_refusal_or_a_drop_is_over_is_a_drop(markup, way):
    out = run(markup, "seek_then_silent", plays=way)
    assert out == {"before": None, "notice": NOTICE_LOST, "starts": 1}


def test_a_wait_that_begins_before_the_video_has_moved_on_is_looked_at_too(markup):
    assert run(markup, "waits_unmoved") == {"notice": NOTICE_LOST, "starts": 1}


@pytest.mark.parametrize(
    ("way", "then"),
    [
        ("seen", {"tried": 1, "message": None}),
        ("hidden", {"tried": 0, "message": LOST}),
        ("left", {"tried": 0, "message": LOST}),
        # Nobody may be there after hours.
        ("asleep", {"tried": 0, "message": STOPPED}),
    ],
)
def test_a_server_that_comes_back_unsaid_is_found_while_the_message_is_seen(markup, way, then):
    out = run(markup, "back_unsaid", plays=way)
    assert (out["message"], out["then"]) == (LOST, then)
    if way == "hidden":
        assert out["seen"] == {"tried": 1, "message": None}


def test_a_server_that_answers_and_still_plays_nothing_is_left_to_a_press_after_three_rounds(
    markup,
):
    out = run(markup, "back_but_failing")
    assert (out["gone"], out["rounds"], out["message"]) == (LOST, 3, STOPPED)
    # Not tried any more, until the person says so: then three rounds again.
    assert out["later"] == [0, 0]
    assert (out["pressed"], out["after"]) == ({"tried": 1, "message": None}, 3)


def test_a_server_that_played_again_is_tried_three_rounds_after_the_next_drop(markup):
    out = run(markup, "back_but_failing", plays="plays between")
    # The server answers through the second drop: only the video stopped loading.
    assert (out["before"], out["played"], out["dropped"]) == (1, None, STOPPED)
    assert (out["rounds"], out["later"]) == (3, [0, 0])


@pytest.mark.parametrize("what", ["start", "playlist"])
def test_a_slow_start_is_said_and_waited_for(markup, what):
    out = run(markup, "hung", plays=f"{what} answered")
    assert (out["early"], out["slow"]) == (None, "Still starting…")
    # Past 30 s it is said to take too long, and the start goes on under the words.
    assert (out["later"], out["message"]) == ("Still starting…", None)
    assert out["tooLong"] == {"text": START_SLOW, "button": "Try again"}
    assert out["played"] == {"notice": None, "message": None, "starts": 2}


@pytest.mark.parametrize("what", ["start", "playlist"])
def test_a_start_that_hangs_in_a_drop_is_said_soon_and_comes_back_online(markup, what):
    out = run(markup, "hung", plays=f"{what} silent")
    assert (out["early"], out["later"]) == (None, NOTICE_LOST)
    assert out["message"] == LOST
    assert 95 <= out["at"] <= 120
    # Nothing is asked to start again and again of a server that does not answer.
    assert out["unattended"] == 0
    assert out["online"] == {"tried": True, "message": None}
    assert out["back"] is None


def test_a_start_that_hung_is_taken_when_answered_and_else_asked_for_again(markup):
    out = run(markup, "hung_back", plays="answers")
    assert out == {
        "lost": NOTICE_LOST,
        "starts": 2,
        "stream": True,
        "message": None,
        "ended": 0,
    }
    out = run(markup, "hung_back", plays="never")
    assert (out["starts"], out["stream"], out["message"], out["ended"]) == (3, True, None, 1)


def test_a_move_in_a_drop_tries_at_once_and_with_short_waits_again(markup):
    assert run(markup, "seek_in_drop") == {"atOnce": 1, "next": 1}


def test_a_move_in_a_start_that_does_not_come_through_tries_at_once_from_there(markup):
    assert run(markup, "seek_in_lost_start") == {"atOnce": 1, "at": [10]}


def test_a_busy_server_is_said_once_the_picture_has_waited_for_it_a_while(markup):
    out = run(markup, "busy_said")
    assert (out["playing"], out["early"]) == (None, None)
    assert (out["busy"], out["role"]) == ("The server is busy. Trying again…", "status")
    assert (out["taken"], out["message"]) == (None, None)


def test_a_refusal_with_much_loaded_counts_only_from_when_that_has_played(markup):
    out = run(markup, "busy_then_dry")
    assert (out["dry"], out["starts"]) == (None, 1)
    assert out["late"] == BUSY


def test_a_try_taken_and_lost_again_in_a_drop_steps_nowhere(markup):
    out = run(markup, "taken_then_lost")
    assert out == {"starts": 1, "early": None, "message": LOST}


def test_a_refusal_before_a_seek_counts_for_nothing_after_it(markup):
    out = run(markup, "busy_once", plays="back")
    assert (out["message"], out["stops"]) == (None, 0)


def test_a_paused_video_with_more_loaded_never_ends_for_a_busy_server(markup):
    assert run(markup, "busy_paused") == {"message": None, "destroyed": False}


def test_a_wait_for_a_busy_server_says_nothing_of_the_quality(markup):
    assert run(markup, "busy_stalls") == {"busy": 1, "slow": 2}


def test_a_title_started_somewhere_else_at_its_end_never_goes_on_to_the_next(markup, season):
    out = run(markup, "replaced_at_end", pages=season)
    assert out == {"message": "Playing somewhere else.", "card": False, "went": False}


def test_f_and_the_arrows_work_after_the_mouse_used_the_volume_slider(markup):
    out = run(markup, "slider_keys")
    assert out["byMouse"] == {"moved": 10, "full": 1}
    # There by Tab the arrows are the slider's own.
    assert out["byTab"] == {"moved": 0, "full": 1}


def test_sound_dragged_to_nothing_comes_back_as_loud_as_it_was(markup):
    out = run(markup, "drag_to_silence")
    assert out["silent"] == {"volume": 0.7, "muted": True, "slider": 0, "name": "Unmute"}
    assert out["saved"]["mediaman.watch.volume"] == "0.7"
    assert out["back"] == {"volume": 0.7, "muted": False, "slider": 0.7, "name": "Mute"}
    assert out["up"] == {"volume": 0.4, "muted": False, "slider": 0.4, "name": "Mute"}


@pytest.fixture(scope="module")
def film(tmp_path_factory) -> Path:
    return _markup(tmp_path_factory, MOVIE)


def rating(markup: Path, what: str) -> Any:
    return run(markup, "rating", saved={}, plays=what)


def test_the_end_of_a_film_asks_once_it_is_saved_and_stays(film):
    out = rating(film, "asked")
    assert out["before"]["asks"] == 0
    ended = out["ended"]
    assert (ended["card"], ended["asks"], ended["at"]) == (True, 1, "/watch/play/1")
    assert (ended["title"], ended["said"]) == ("How was Low Water?", "How was Low Water?")
    assert (ended["thumbs"], ended["focusTaken"]) == (4, False)


def test_the_end_of_a_season_names_the_season(last_episode):
    assert rating(last_episode, "season")["ended"]["title"] == "How was season 2 of The Long Coast?"


def test_the_question_waits_for_every_save_in_flight(film):
    out = rating(film, "saving")
    assert out["saves"] == 2
    assert (out["waiting"]["asks"], out["oneLeft"]["asks"], out["ended"]["asks"]) == (0, 0, 1)


@pytest.mark.parametrize("what", ["refused", "fails", "unsaved"])
def test_with_nothing_to_ask_the_end_leads_on_at_once(film, what):
    out = rating(film, what)["ended"]
    assert (out["card"], out["at"]) == (False, "/watch/movie/501")
    assert out["asks"] == (0 if what == "unsaved" else 1)


def test_a_server_that_does_not_answer_holds_the_end_up_only_a_moment(film):
    out = rating(film, "silent")
    assert out["ended"]["at"] == "/watch/play/1"
    assert (out["after"]["card"], out["after"]["at"]) == (False, "/watch/movie/501")


@pytest.mark.parametrize("what", ["replay", "back"])
def test_going_back_or_playing_again_takes_the_question_along(film, what):
    out = rating(film, what)
    assert (out["after"]["card"], out["status"], out["late"]) == (False, "", "/watch/play/1")


def test_a_seek_back_before_the_save_is_taken_asks_nothing(film):
    out = rating(film, "backWhileAsked")
    assert (out["ended"]["card"], out["ended"]["asks"], out["late"]) == (False, 0, "/watch/play/1")


@pytest.mark.parametrize(
    "what", ["close", "escape", "rated", "ignored", "clicked", "clickedTakenBack", "keyed"]
)
def test_done_with_the_question_the_film_leads_back(film, what):
    out = rating(film, what)
    assert out.get("early", out["ended"])["at"] == "/watch/play/1"
    assert (out["after"]["card"], out["after"]["at"]) == (False, "/watch/movie/501")
    assert out.get("focus", True)


def test_a_rating_still_on_its_way_is_sent_again_to_outlive_the_page(film):
    kept = rating(film, "leave")["kept"]
    assert kept == {
        "url": "/api/watch/ratings/movie-501",
        "method": "PUT",
        "body": '{"level":2}',
        "keepalive": True,
    }


def test_a_title_that_turns_out_not_to_be_rateable_is_not_asked_about(film):
    out = rating(film, "unrateable")["ended"]
    assert (out["card"], out["said"], out["at"]) == (False, "", "/watch/movie/501")
    out = in_credits(film, "unrateable")["after"]
    assert (out["card"], out["paused"], out["at"]) == (False, False, "/watch/play/1")


def test_the_question_leaves_the_system_s_own_player(film):
    assert rating(film, "native")["mode"] == "inline"


def test_the_next_episode_comes_as_soon_with_the_question_beside_its_card(markup):
    out = rating(markup, "countdown")
    for seen in (out["ended"], out["early"]):
        assert (seen["card"], seen["upnext"]) == (True, True)
    assert out["went"] is True
    assert out["after"]["card"] is False


def test_a_rating_taken_back_on_its_way_out_is_taken_back_past_the_page(film):
    kept = rating(film, "leaveTakenBack")["kept"]
    assert (kept["method"], kept["keepalive"], kept.get("body")) == ("DELETE", True, None)


def test_a_rating_that_is_saved_is_not_sent_again_on_leaving(film):
    assert rating(film, "leaveSaved")["kept"] is None


@pytest.mark.parametrize("what", ["takenBack", "tabbed"])
def test_the_question_stays_for_a_rating_taken_back_and_for_the_keyboard_in_it(film, what):
    out = rating(film, what)["stays"]
    assert (out["card"], out["at"]) == (True, "/watch/play/1")


def test_a_message_takes_the_place_of_the_question_and_the_page_stays(film):
    out = rating(film, "message")
    assert out["message"]["text"] == "Playing somewhere else."
    assert (out["after"]["card"], out["late"]) == (False, "/watch/play/1")


def test_the_next_episode_s_question_is_not_asked_behind_picture_in_picture(markup):
    assert rating(markup, "picture")["ended"]["asks"] == 0


@pytest.mark.parametrize("what", ["next", "native"])
def test_the_next_episode_is_never_met_by_the_question(markup, what):
    out = rating(markup, what)
    assert out.get("pressed", out["after"])["card"] is False
    if what == "native":
        assert (out["ended"]["asks"], out["mode"]) == (0, "fullscreen")


def test_with_no_room_for_both_cards_the_question_waits_for_the_other_to_go(markup):
    out = rating(markup, "tightCancel")
    assert (out["ended"]["card"], out["ended"]["asks"], out["ended"]["said"]) == (False, 0, "")
    assert (out["cancelled"]["card"], out["cancelled"]["asks"]) == (True, 1)


@pytest.mark.parametrize("what", ["tightCountdown", "tightSeek"])
def test_with_no_room_the_next_episode_or_a_seek_spends_no_question(markup, what):
    assert rating(markup, what)["cancelled"]["asks"] == 0


def test_a_save_that_took_most_of_the_wait_leaves_no_time_to_spend_the_question(film):
    out = rating(film, "late")["ended"]
    assert (out["asks"], out["at"]) == (0, "/watch/movie/501")


@pytest.mark.parametrize(("what", "asks"), [("hidden", 0), ("hiddenAnswer", 1)])
def test_a_film_that_ends_in_a_hidden_page_waits_for_it_to_be_seen(film, what, asks):
    out = rating(film, what)
    assert (out["hidden"]["card"], out["hidden"]["asks"]) == (False, asks)
    assert out["hidden"]["at"] == "/watch/play/1"
    assert (out["back"]["card"], out["back"]["asks"]) == (True, 1)
    assert out["late"] == "/watch/movie/501"


def test_a_film_played_again_before_the_page_is_seen_is_not_asked_about(film):
    out = rating(film, "hiddenReplay")["back"]
    assert (out["card"], out["asks"], out["at"]) == (False, 0, "/watch/play/1")


def test_a_season_that_ends_in_a_hidden_page_asks_nothing(markup):
    out = rating(markup, "hidden")
    assert (out["hidden"]["asks"], out["back"]["asks"]) == (0, 0)


def test_escape_is_the_next_episode_s_card_s_unless_the_question_has_the_focus(markup):
    out = rating(markup, "escape")["after"]
    assert (out["card"], out["upnext"]) == (True, False)
    out = rating(markup, "escapeInCard")["after"]
    assert (out["card"], out["upnext"]) == (False, True)


def test_the_question_gives_way_to_are_you_still_watching(markup):
    out = rating(markup, "stillWatching")
    assert (out["ended"]["card"], out["after"]["card"], out["dialog"]) == (True, False, True)


def in_credits(markup: Path, what: str) -> Any:
    return run(markup, "credits", saved={}, plays=what)


def test_the_question_comes_as_the_last_credits_begin_and_the_film_plays_on(film):
    out = in_credits(film, "asked")
    assert (out["before"]["card"], out["before"]["asks"]) == (False, 0)
    seen = out["in"]
    assert (seen["card"], seen["asks"], seen["said"]) == (True, 1, "How was Low Water?")
    assert (seen["paused"], seen["at"]) == (False, "/watch/play/1")
    # The place was saved in the credits first; the person and the controls are left alone.
    assert seen["saves"][-1] >= 2700
    assert (seen["focus"], seen["quiet"], seen["beside"]) == (True, True, True)


def test_the_place_saved_as_the_credits_begin_is_never_rounded_to_before_them(film):
    assert in_credits(film, "fraction")["in"]["saves"][0] >= 2700.92


@pytest.mark.parametrize("what", ["early", "notFinal", "native", "picture"])
def test_without_credits_to_go_by_or_with_the_picture_elsewhere_the_credits_ask_nothing(film, what):
    out = in_credits(film, what)
    assert (out["in"]["card"], out["in"]["asks"]) == (False, 0)
    assert out["end"]["asks"] == 1


def test_back_from_the_system_s_own_player_the_credits_ask(film):
    out = in_credits(film, "native")
    assert (out["native"]["card"], out["after"]["card"]) == (False, True)


def test_scrubbing_over_the_credits_asks_nothing_and_playing_into_them_still_does(film):
    out = in_credits(film, "scrubbed")
    assert (out["passed"]["asks"], out["back"]["asks"]) == (0, 0)
    assert (out["after"]["card"], out["after"]["asks"]) == (True, 1)


def test_a_film_resumed_in_its_credits_is_asked_about_once_they_have_played_a_while(film):
    out = in_credits(film, "resumed")
    assert (out["passed"]["asks"], out["after"]["card"], out["after"]["asks"]) == (0, True, 1)


@pytest.mark.parametrize("what", ["rebuffer", "seekOn", "alone"])
def test_the_question_outlasts_what_happens_within_the_credits(film, what):
    after = in_credits(film, what)["after"]
    assert (after["card"], after["asks"], after["at"]) == (True, 1, "/watch/play/1")


@pytest.mark.parametrize("what", ["seekBack", "arrowBack"])
def test_going_back_before_the_credits_takes_the_question_away_for_good(film, what):
    out = in_credits(film, what)
    assert out.get("back", out["after"])["card"] is False
    assert (out["after"]["card"], out["end"]["asks"]) == (False, 1)
    assert out["end"]["at"] == "/watch/movie/501"


def test_a_question_that_comes_after_a_step_back_is_put_when_the_credits_play(film):
    out = in_credits(film, "seekWhileAsked")
    assert (out["back"]["card"], out["back"]["asks"]) == (False, 1)
    assert (out["after"]["card"], out["after"]["asks"]) == (True, 1)


def test_a_step_back_before_the_place_is_saved_spends_no_question(film):
    out = in_credits(film, "seekWhileSaved")
    assert (out["back"]["card"], out["back"]["asks"]) == (False, 0)
    assert (out["after"]["card"], out["after"]["asks"]) == (True, 1)


def test_a_film_that_ends_while_the_server_is_asked_is_asked_once(film):
    out = in_credits(film, "endWhileAsked")
    assert (out["in"]["card"], out["end"]["card"], out["end"]["asks"]) == (False, True, 1)


def test_the_arrows_move_between_the_thumbs_and_leave_the_film_alone(film):
    out = in_credits(film, "arrowOnThumb")
    assert (out["left"], out["right"], out["moved"]) == (True, True, 0)
    assert out["after"]["card"] is True


def test_a_rating_in_the_credits_closes_the_card_and_they_go_on(film):
    out = in_credits(film, "rated")
    assert (out["rated"]["card"], out["rated"]["paused"]) == (False, False)
    assert out["rated"]["at"] == "/watch/play/1"
    # Nothing is left to wait for at the end.
    assert (out["end"]["asks"], out["end"]["at"]) == (1, "/watch/movie/501")


@pytest.mark.parametrize("what", ["close", "escape"])
def test_closing_the_question_in_the_credits_neither_stops_nor_leaves(film, what):
    out = in_credits(film, what)
    assert (out["after"]["card"], out["after"]["paused"]) == (False, False)
    assert out["after"]["at"] == "/watch/play/1"
    assert (out["end"]["card"], out["end"]["asks"]) == (False, 1)


def test_the_level_given_is_there_to_be_named_until_it_is_taken_back(film):
    out = in_credits(film, "levels")
    assert (out["name"], out["none"], out["rated"]) == ("I love it", "", False)


def test_the_question_steps_over_a_skip_button_that_it_meets(film):
    out = in_credits(film, "meets")
    assert (out["above"], out["beside"]) == (True, False)


def test_space_after_a_click_on_a_thumb_is_the_film_s(film):
    out = in_credits(film, "spaceAfterClick")
    assert (out["level"], out["after"]["paused"]) == (0, True)


@pytest.mark.parametrize("what", ["asked", "stillOpen"])
def test_the_question_still_open_at_the_end_waits_as_ever_and_leads_on(film, what):
    out = in_credits(film, what)
    assert (out["end"]["card"], out["end"]["asks"], out["end"]["at"]) == (True, 1, "/watch/play/1")
    assert (out["nine"]["card"], out["late"]["at"]) == (True, "/watch/movie/501")


def test_a_question_put_at_the_end_is_not_taken_back_into_the_credits(film):
    out = in_credits(film, "endCard")
    assert (out["end"]["card"], out["sought"]["card"]) == (True, False)
    assert out["late"]["at"] == "/watch/play/1"


@pytest.mark.parametrize("what", ["scene", "sceneSkip"])
def test_a_scene_after_the_credits_is_left_alone_and_the_question_waits_for_the_end(film, what):
    out = in_credits(film, what)
    assert out["in"]["card"] is True
    assert (out["scene"]["card"], out["scene"]["paused"]) == (False, False)
    assert (out["end"]["card"], out["end"]["asks"], out["end"]["at"]) == (True, 1, "/watch/play/1")


def test_left_alone_in_the_credits_the_question_goes_and_comes_at_the_end(film):
    out = in_credits(film, "idle")
    assert (out["nearly"]["card"], out["gone"]["card"]) == (True, False)
    # Only at the end is it the last time.
    assert out["nearly"]["idle"] == "Only you see this."
    assert out["end"]["idle"] == "Only you see this. You won’t be asked again."
    assert (out["after"]["card"], out["after"]["paused"]) == (False, False)
    assert (out["end"]["card"], out["end"]["asks"], out["end"]["at"]) == (True, 1, "/watch/play/1")


@pytest.mark.parametrize("what", ["idleFocus", "idleHover", "idleHidden", "idleTouch"])
def test_the_question_stays_while_somebody_is_at_it_or_nobody_can_see_it(film, what):
    out = in_credits(film, what)
    assert out["nearly"]["card"] is True
    assert out["after"]["card"] is (what != "idleHover")


def test_a_pause_is_no_time_that_the_question_was_left_alone_for(film):
    out = in_credits(film, "idlePaused")
    assert (out["paused"]["card"], out["after"]["card"]) == (True, False)


def test_a_rating_given_before_the_scene_is_not_asked_for_again(film):
    out = in_credits(film, "sceneRated")
    assert out["scene"]["card"] is False
    assert (out["end"]["card"], out["end"]["at"]) == (False, "/watch/movie/501")


def test_the_credits_ask_nothing_in_a_hidden_page_and_at_once_on_return(film):
    out = in_credits(film, "hidden")
    assert (out["hidden"]["card"], out["hidden"]["asks"]) == (False, 0)
    assert (out["after"]["card"], out["after"]["asks"]) == (True, 1)
    # Gone back before the credits, the way into them is to be played again.
    assert in_credits(film, "hiddenBack")["after"]["asks"] == 0


def test_a_seek_from_the_end_back_into_the_credits_calls_the_way_out_off(film):
    out = in_credits(film, "endSeek")
    assert (out["sought"]["card"], out["soughtLate"]["at"]) == (True, "/watch/play/1")


@pytest.mark.parametrize(("what", "asks"), [("askFails", 2), ("saveFails", 1), ("refused", 2)])
def test_what_the_credits_could_not_ask_is_asked_once_more_at_the_end(film, what, asks):
    out = in_credits(film, what)
    assert out["in"]["card"] is False
    assert (out["end"]["card"], out["end"]["asks"]) == (True, asks)


def test_the_question_open_at_a_season_s_end_leaves_the_countdown_as_it_is(markup):
    out = in_credits(markup, "asked")
    assert (out["end"]["card"], out["end"]["upnext"], out["end"]["asks"]) == (True, True, 1)
    assert (out["nine"]["card"], out["nine"]["upnext"]) == (True, True)
    assert (out["late"]["card"], out["went"]) == (False, True)


def test_the_question_open_with_autoplay_off_stays_beside_the_next_episode(markup):
    out = run(markup, "credits", saved={}, plays="noAutoplay")
    assert (out["late"]["card"], out["late"]["upnext"], out["went"]) == (True, True, False)


def test_the_question_open_gives_way_to_are_you_still_watching(markup):
    # The count to the next episode began in the credits: it ends in the question.
    out = in_credits(markup, "stillWatching")["nine"]
    assert (out["dialog"], out["card"]) == (True, False)


# Playing elsewhere: the Play on sheet, TVs with a page of their own, AirPlay, and a way such as
# Google Cast.

ELSEWHERE = {"mediaman.watch.autoplay": "true"}


def elsewhere(markup: Path, scenario: str, mode: str = "tvs", **kwargs: Any) -> Any:
    return run(markup, scenario, saved=ELSEWHERE, plays=mode, **kwargs)


@pytest.mark.parametrize(
    ("mode", "rows"),
    [
        ("plain", ["close", "here", "tv-5", "tv-7", "tv-6", "pair"]),
        ("tvs", ["close", "here", "tv-5", "tv-7", "airplay", "tv-6", "pair"]),
        # mediaman has no TVs to look for, or not for this person.
        ("airOnly", ["close", "here", "airplay"]),
        ("offline", ["close", "here", "airplay", "again", "pair"]),
    ],
)
def test_the_sheet_lists_what_the_title_can_play_on(markup, mode, rows):
    out = elsewhere(markup, "away_sheet", mode)
    assert (out["shown"], out["rows"], out["left"]) == (True, rows, True)


def test_with_nothing_to_play_on_there_is_no_button(markup):
    assert elsewhere(markup, "away_sheet", "absent") == {"shown": False}


def test_a_tv_is_given_the_place_and_nothing_is_started_here_while_it_plays(markup):
    out = elsewhere(markup, "away_tv")
    assert out["stopped"] == [{"position_s": 30, "played_s": 0}]
    # The TV plays what was last chosen on it.
    assert out["play"] == {"url": "/api/tvs/5/play", "key": "501", "at": 30}
    assert out["sheet"] is False
    assert out["state"]["says"] == "Playing on Living room"
    # Keys, controls, a connection that comes back, the page cache and time: none starts it here.
    assert (out["starts"], out["startsThere"], out["state"]["message"]) == (1, 1, None)


def test_the_picture_of_an_episode_on_a_tv_is_asked_at_twice_the_width_it_is_drawn(markup):
    assert elsewhere(markup, "away_tv")["art"] == "/api/watch/thumb/501?w=1280"


def test_a_title_started_on_a_cast_names_its_picture_at_the_width_a_tv_draws_it(markup):
    assert elsewhere(markup, "away_title_ways", "plain")["image"] == "/api/watch/thumb/501?w=1280"


def test_the_backdrop_of_a_film_on_a_tv_is_asked_at_twice_the_width_it_is_drawn(film):
    assert elsewhere(film, "away_tv")["art"] == "/api/poster/501?kind=art&w=1280"


def test_a_film_started_on_a_cast_names_its_backdrop_at_the_width_a_tv_draws_it(markup):
    out = elsewhere(markup, "away_title_ways", "film")
    assert out["image"] == "/api/poster/501?kind=art&w=1280"


def test_brought_here_it_goes_on_at_the_tvs_place(markup):
    out = elsewhere(markup, "away_tv")
    assert (out["startsHere"], out["from"], out["after"]["away"]) == (2, 77, False)


@pytest.mark.parametrize(
    ("why", "acts"),
    [
        ("stopped", None),
        ("moved", ["Close", "Bring it here"]),
        ("lost", ["Try again", "Bring it here", "Close"]),
        ("unpaired", ["Bring it here", "Close"]),
    ],
)
def test_a_tv_that_is_over_leaves_the_place_here_and_waits_for_a_press(markup, why, acts):
    out = elsewhere(markup, "away_tv_over", why)
    assert (out["started"], out["time"], out["from"]) == (0, "1:28", 88)
    assert (out["message"] or {}).get("acts") == acts
    # Behind its card the page goes on saying where it was.
    assert out["away"] is (acts is not None)
    if acts:
        assert (out["says"], out["hint"]) == (
            "Was playing on Living room",
            "Your place is saved at 1:28.",
        )


def test_a_tv_that_picks_up_again_after_a_restart_is_followed_on(markup):
    out = elsewhere(markup, "away_tv_restarted", "back")
    assert (out["during"], out["away"], out["says"]) == (True, True, "Playing on Living room")


def test_a_tv_that_never_picks_up_after_a_restart_leaves_where_it_had_got_to(markup):
    out = elsewhere(markup, "away_tv_restarted", "gone")
    assert (out["during"], out["says"], out["hint"]) == (
        True,
        "Was playing on Living room",
        "Your place is saved at 6:40.",
    )
    assert out["from"] == 400


@pytest.mark.parametrize("how", ["again", "limit", "closed"])
def test_a_tv_that_does_not_start_says_so_and_it_plays_on_here(markup, how):
    out = elsewhere(markup, "away_tv_refused", how)
    assert (out["state"]["away"], out["from"]) == (False, 30)
    says = out["toasts"][0] if how == "closed" else out["says"]
    assert ("three screens" if how == "limit" else "Living room didn’t start") in says


def test_try_again_asks_the_tv_again(markup):
    out = elsewhere(markup, "away_tv_refused", "again")
    assert (out["plays"], out["second"]) == (2, "Starting on Living room")


def test_a_tv_that_is_not_open_says_how_to_open_it_and_touches_nothing(markup):
    out = elsewhere(markup, "away_tv_asks")
    assert "mm/tv" in out["off"]
    assert out["untouched"] is True


def test_a_titles_own_button_plays_it_on_a_tv_at_its_saved_place(markup):
    saved = {"mediaman.watch.quality": "720p-4000", "mediaman.watch.autoplay": "false"}
    out = run(markup, "away_title", saved=saved, plays="tvs")
    assert out["rows"] == ["close", "here", "tv-5", "tv-7", "airplay", "tv-6", "pair"]
    # This device's own quality stays here: the TV plays what was last chosen on it.
    assert out["play"] == [{"rating_key": "501", "autoplay": False, "asked_s": 0}]
    assert out["opened"] == 5
    assert (out["on"], out["went"]) == ("true", "/watch/play/501?resume=1")


def test_a_titles_own_button_is_not_there_with_nothing_to_play_on(markup):
    assert elsewhere(markup, "away_title", "absent") == {"hidden": True}


def test_a_tv_is_paired_in_the_sheet_named_and_played_on(markup):
    out = elsewhere(markup, "away_pair")
    assert out["focus"] is True
    assert "mm/tv" in out["steps"]
    # Sent by the sixth number, not before.
    assert out["early"] == 0
    assert "isn’t right" in out["wrong"][0]
    assert out["wrong"][1] == ""
    assert "stops what they’re watching" in out["others"][0]
    assert out["sent"] == [["123456", False], ["482916", False], ["482916", True]]
    # The person has a Living room already.
    assert out["name"] == "Living room 2"
    assert out["named"] == [["/api/tvs/9", "Den"]]
    assert out["plays"] == ["/api/tvs/9/play"]


def test_a_tv_somebody_watches_on_is_left_to_them_when_the_question_is_put_away(markup):
    out = elsewhere(markup, "away_tv_asks")
    assert "Someone is watching" in out["busy"]
    assert (out["cancelled"], out["sent"], out["playing"]) == (None, [False], True)


def test_a_tv_found_in_use_asks_first_and_is_then_taken(markup):
    out = elsewhere(markup, "away_tv_in_use")
    assert "Someone is watching" in out["asks"]
    assert (out["from"], out["plays"]) == (30, [False, True])


def test_called_back_before_the_tv_began_it_plays_here_and_the_tv_is_stopped(markup):
    out = elsewhere(markup, "away_tv_called_back")
    assert out == {"here": 1, "state": False, "stopped": True, "after": False}


def test_on_an_iphone_the_video_itself_carries_an_address_a_tv_can_read(markup):
    out = elsewhere(markup, "away_airplay_own", "mms")
    assert out["asked"] == [True]
    assert out["sources"] == [
        ["video/mp4", "blob:mms"],
        ["application/x-mpegURL", "/api/cast/A1/index.m3u8"],
    ]
    assert out["remote"] is True


def test_airplay_in_the_sheet_sends_the_players_own_video_to_the_tv(markup):
    out = elsewhere(markup, "away_airplay_own", "mms")
    assert out["picked"] == {"own": 1, "all": 1, "open": False}
    assert out["onTv"] == {"stopped": True, "destroyed": False, "away": False}


def test_while_the_tv_plays_nothing_here_restarts_and_the_place_is_saved(markup):
    out = elsewhere(markup, "away_airplay_own", "mms")
    saved = out["whileOnTv"].pop("saved")
    assert out["whileOnTv"] == {"starts": 1, "stops": 0, "casts": 0, "hls": 1, "stopped": True}
    assert saved["stream_id"] == "s1"
    assert saved["position_s"] > 40


def test_when_the_tv_gives_the_picture_back_it_plays_on_here_from_there(markup):
    out = elsewhere(markup, "away_airplay_own", "mms")
    assert out["back"] == {"starts": 2, "from": True}


@pytest.mark.parametrize("mode", ["mms", "tvs", "cast"])
def test_skip_intro_and_the_credits_count_work_while_a_tv_plays(markup, season, mode):
    out = elsewhere(markup, "away_credits", mode, pages=season)
    # Seen without a touch: this page is what steers the TV.
    assert (out["intro"], out["introTo"]) == ("Skip intro", 150)
    assert (out["card"], out["saved"]) == (True, [3000])


def test_the_next_episode_from_the_credits_goes_to_the_airplay_tv(markup, season):
    out = elsewhere(markup, "away_credits", "mms", pages=season)
    assert out["next"] == {
        "key": "502",
        "airplay": True,
        "offered": ["blob:mms", "/api/cast/A2/index.m3u8"],
    }


@pytest.mark.parametrize("mode", ["tvs", "cast"])
def test_the_next_episode_from_the_credits_goes_to_the_tv_of_the_sheet(markup, season, mode):
    assert elsewhere(markup, "away_credits", mode, pages=season)["next"][-1] == "502"


def test_on_an_iphone_airplay_is_offered_before_safari_says_a_tv_is_near(markup):
    out = elsewhere(markup, "away_airplay_alone", "mmsAlone")
    assert out == {"shown": True, "rows": ["close", "here", "airplay"]}


def test_another_quality_while_the_tv_plays_goes_on_there_at_the_same_place(markup):
    out = elsewhere(markup, "away_airplay_own_quality", "mms")
    assert out["offered"] == ["blob:mms", "/api/cast/A2/index.m3u8"]
    assert (out["at"], out["stopped"], out["streams"]) == (300, True, 2)


def test_a_target_that_leaves_the_video_here_has_hls_load_again_from_the_place(markup):
    out = elsewhere(markup, "away_airplay_stays", "mms")
    assert out["held"] is True
    # Back at once, from what hls.js feeds: it loads again, with no new stream.
    assert out["back"] == {"stopped": False, "from": 35, "starts": 1}
    # Kept, while Safari stays on what hls.js feeds: it loads again a moment later.
    assert out["stayed"] == {"stopped": False, "from": 40, "starts": 1}
    assert out["lostSeen"] is True


def test_a_tv_that_takes_the_video_late_stops_the_loading_here_again(markup):
    out = elsewhere(markup, "away_airplay_late", "mms")
    assert out == {"loading": True, "stopped": True, "still": True, "starts": 2}


def test_a_wait_the_busy_server_asked_for_loads_nothing_once_the_tv_plays(markup):
    out = elsewhere(markup, "away_airplay_busy", "mms")
    assert out == {"stopped": True, "loads": 0}


@pytest.mark.parametrize("scenario", ["away_airplay_lost", "away_airplay_lost_playlist"])
def test_a_try_after_a_lost_connection_loads_nothing_once_the_tv_plays(markup, scenario):
    out = elsewhere(markup, scenario, "mms")
    assert out == {
        "stopped": True,
        "loads": 0,
        "hls": 1,
        "offered": ["blob:mms", "/api/cast/A1/index.m3u8"],
    }


def test_a_tv_that_loads_the_videos_address_from_its_start_goes_on_from_the_place(markup):
    out = elsewhere(markup, "away_airplay_takes_at_place", "mms")
    assert out["at"] == 600


def test_a_new_stream_safari_hands_the_tv_after_a_pause_plays_from_the_place(markup):
    out = elsewhere(markup, "away_airplay_new_stream", "mms")
    assert out["at"] == 1500


def test_safari_naming_a_replaced_streams_address_starts_no_further_stream(markup):
    out = elsewhere(markup, "away_airplay_new_stream", "mms")
    assert out["starts"] == 2


def test_a_tv_let_go_with_the_time_back_at_zero_starts_the_next_stream_from_the_place(markup):
    out = elsewhere(markup, "away_airplay_back_at_zero", "mms")
    assert out == {"from": 1500, "at": 1500}


def test_a_tv_that_lands_past_its_place_is_not_pulled_back_there_by_a_later_stream(markup):
    out = elsewhere(markup, "away_airplay_lands_past", "mms")
    assert out["from"] == 363


@pytest.mark.parametrize("scenario", ["away_airplay_tv_fails_gone", "away_airplay_tv_fails_plex"])
def test_a_tv_that_fails_after_a_long_pause_starts_again_from_the_place(markup, scenario):
    out = elsewhere(markup, scenario, "mms")
    assert out == {"starts": 2, "from": 1500}


def test_a_title_taken_by_another_page_while_the_tv_plays_says_so_here(markup):
    out = elsewhere(markup, "away_airplay_replaced", "mms")
    assert out == {"message": REPLACED, "starts": 1, "destroyed": True, "asked": 1}


def test_a_stream_gone_while_the_tv_plays_is_started_again(markup):
    out = elsewhere(markup, "away_airplay_gone", "mms")
    assert (out["message"], out["starts"], out["asked"]) == (None, 2, 1)


@pytest.mark.parametrize("mode", ["tvs", "plain"])
def test_without_managed_media_source_the_video_gets_no_second_source(markup, mode):
    out = elsewhere(markup, "away_airplay_plain", mode)
    asked = [True] if mode == "tvs" else [None]
    assert out == {"asked": asked, "sources": 0}


def test_airplay_changes_nothing_until_a_tv_is_picked(markup):
    out = elsewhere(markup, "away_airplay")
    assert out["picked"] == 1
    assert out["waits"] == {
        "casts": 0,
        "destroyed": False,
        "away": False,
        "clip": "/static/video/airplay.mp4",
    }


def test_airplay_stops_the_stream_here_before_it_starts_the_tvs_at_the_same_place(markup):
    out = elsewhere(markup, "away_airplay")
    assert out["order"] == [34, "501"]
    assert (out["src"], out["at"]) == ("http://mm/api/cast/T1/index.m3u8", 34)
    assert (out["playing"]["says"], out["local"]) == ("Playing on AirPlay", 1)
    assert out["saved"]["stream_id"] == "c1"
    assert out["saved"]["position_s"] > 40


def test_as_airplay_ends_it_plays_on_here_from_the_same_place(markup):
    out = elsewhere(markup, "away_airplay")
    assert out["back"] == {
        "away": False,
        "from": 46,
        "starts": 2,
        "clip": "/static/video/airplay.mp4",
    }
    assert out["stopped"] == "/api/watch/stream/c1/stop 46"
    # Safari pauses what it takes back; that is not the person's pause.
    assert out["playsOn"] == 2


@pytest.mark.parametrize(("how", "says"), [("late", None), ("tv", "Starting on Living room")])
def test_airplay_that_is_no_longer_asked_for_does_not_start(markup, how, says):
    out = elsewhere(markup, "away_airplay_dropped", how)
    assert out == {"casts": 0, "says": says, "started": 1}


def test_a_stream_refused_to_airplay_is_said_and_it_plays_on_here(markup):
    out = elsewhere(markup, "away_airplay_refused")
    assert "three screens" in out["says"]
    assert (out["state"], out["from"], out["clip"]) == (False, 30, "/static/video/airplay.mp4")


def test_a_choice_for_the_tv_restarts_it_there_and_is_not_kept_for_here(markup):
    out = elsewhere(markup, "away_choices")
    assert out["qualities"] == ["auto", "best", "medium", "low"]
    assert out["quality"] == [[200, False]]
    assert out["asked"] == [[None, None], ["low", None], ["low", "off"]]
    assert (out["saved"], out["local"]) == ("auto", 1)
    assert out["here"]["start"] == "auto"
    assert "original" in out["here"]["qualities"]
    assert (out["here"]["tracks"], out["here"]["stops"]) == (True, 1)


def test_subtitles_a_tv_cannot_have_give_way_to_those_it_had(markup):
    assert elsewhere(markup, "away_choices")["refused"] == ["32", "off"]


def test_another_audio_for_a_tv_names_no_subtitles_when_none_show(markup):
    assert elsewhere(markup, "away_audio") == {"audio": "62", "subtitle": "none named"}


def test_subtitles_a_tv_plays_otherwise_start_again_with_what_is_kept_not_off(markup):
    assert elsewhere(markup, "away_subtitle") == ["71", "none named"]


def test_a_subtitle_pick_a_tv_is_given_no_subtitle_for_starts_again_naming_none(markup):
    assert elsewhere(markup, "away_no_subtitle") == [["62", "none named"]]


def test_the_next_episode_goes_on_where_this_one_played(markup, tmp_path_factory):
    next_item = {**EPISODE["item"], "rating_key": "502", "subtitle": "S2 · E5"}
    next_page = _markup(tmp_path_factory, {**EPISODE, "item": next_item})
    out = elsewhere(markup, "away_next", pages={"/watch/play/502": next_page})
    assert out["casts"] == ["501", "502"]
    assert (out["loads"], out["local"], out["away"]) == (["502"], 1, True)
    assert out["qualities"] == ["auto", "best", "medium", "low"]


def test_with_no_room_for_both_the_question_comes_before_the_count(markup):
    out = elsewhere(markup, "away_rate_first")
    assert out["credits"] == {"rate": True, "card": False}
    assert (out["after"], out["went"]) == ({"rate": False, "card": True}, False)


@pytest.mark.parametrize("last", [False, True])
def test_the_credits_and_the_end_are_the_players_own_on_a_tv_too(markup, last_episode, last):
    out = elsewhere(last_episode if last else markup, "away_end")
    assert out["rate"] is True
    assert (out["saved"], out["upnext"]) == (["c1", 2997], not last)
    # The TV may be given something else from here.
    assert (out["says"], out["leaves"]) == ("Finished on AirPlay", "/watch/play/1")


def test_leaving_the_page_asks_first_where_that_ends_it(markup):
    out = elsewhere(markup, "away_leave", "air")
    assert (out["asked"], out["kept"]) == (True, True)
    assert out["beacons"] == [["/watch/stream/c1/stop", 62]]
    out = elsewhere(markup, "away_leave_and_stop", "air")
    assert out["beacons"] == [["/api/watch/stream/c1/stop", 60]]
    assert (out["went"], out["clip"]) == ("/watch/show/77", "/static/video/airplay.mp4")


def test_leaving_the_page_leaves_a_tv_that_carries_on_alone(markup):
    out = elsewhere(markup, "away_leave", "cast")
    assert out["asked"] is False
    assert (out["beacons"], out["stops"]) == ([["/watch/progress", 62]], 0)
    # Back from the page cache it is still what the page follows.
    assert (out["started"], out["casts"]) == (0, 1)


def test_a_stream_that_ends_under_the_tv_is_opened_anew_twice_at_most(markup):
    out = elsewhere(markup, "away_error")
    assert (out["loads"], out["casts"], out["local"]) == ([90, 90], 3, 1)
    assert out["message"]["button"] == "Try again"


@pytest.mark.parametrize("why", ["lost", "taken", "stopped"])
def test_what_ended_elsewhere_by_itself_waits_here_for_a_press(markup, why):
    out = elsewhere(markup, "away_gone", why)
    assert (out["says"], out["starts"], out["stopped"]) == ("Was playing on Den", 1, 120)
    assert (out["message"]["acts"], out["from"]) == (["Bring it here", "Close"], 120)


def test_a_title_started_on_another_page_ends_here_and_on_the_tv(markup):
    out = elsewhere(markup, "away_replaced")
    assert (out["away"], out["stops"], out["starts"]) == (False, 1, 2)
    assert out["message"]["button"] == "Play here"


def test_moved_from_one_tv_to_another_it_keeps_its_place(markup):
    out = elsewhere(markup, "away_moves")
    assert out == {"stops": 1, "at": 150, "says": "Starting on Living room", "starts": 1}


def test_a_play_that_outlived_its_page_is_followed_and_not_started_anew(markup):
    out = elsewhere(markup, "away_again", "same")
    assert (out["starts"], out["left"], out["says"]) == (0, 0, "Playing on Den")
    assert out["saved"] == {"stream_id": "k1", "position_s": 302, "played_s": 121}


def test_a_play_of_another_title_is_left_to_its_tv(markup):
    assert elsewhere(markup, "away_again", "other") == {"starts": 1, "left": 1, "says": None}


def test_a_paused_tv_is_kept_alive_by_its_last_save_and_nothing_after_it_is_back(markup):
    out = elsewhere(markup, "away_paused")
    assert out["first"] == [["c1", 50, 0]]
    assert (out["more"], out["same"], out["here"]) == (30, True, 0)


@pytest.mark.parametrize("how", ["back", "lost", "taken", "here", "stop"])
def test_what_comes_back_during_the_countdown_does_not_go_on_by_itself(markup, how):
    out = elsewhere(markup, "away_countdown", how)
    assert out == {"counts": True, "next": False, "card": False}


@pytest.mark.parametrize(("how", "told"), [("leave", [10]), ("cancel", [10, None])])
def test_a_page_left_at_the_end_has_its_way_count_on_as_it_did(markup, how, told):
    out = elsewhere(markup, "away_count_left", how)
    assert out == {"counts": told, "beacons": ["/watch/stream/c1/stop"]}


@pytest.mark.parametrize(
    ("how", "told"),
    [
        ("ended", ["501"]),
        ("skipped", ["501"]),
        # Left in the final credits, as the server counts it watched.
        ("creditsLeft", ["501"]),
        ("earlyLeft", []),
        ("left", []),
        ("there", []),
    ],
)
def test_the_ways_are_told_what_was_watched_here_to_its_end(markup, how, told):
    assert elsewhere(markup, "away_watched", how) == told


def test_the_keyboard_is_on_a_control_that_shows_as_what_follows_an_end_is_tried_again(markup):
    out = elsewhere(markup, "away_next_tried")
    assert (out["message"]["button"], out["ended"]) == ("Try again", True)
    assert out["hidden"] is False


def test_a_tvs_cards_the_skip_button_and_the_words_keep_off_each_other(markup):
    out = elsewhere(markup, "away_cards")
    # The skip button stands on the bar wherever its row goes as the buttons under it wrap.
    assert out["row"] == [800 - 700 + 14, 800 - 650 + 14]
    # 222 px between the bar and the words: a taller card goes down to the controls, over them.
    assert out["rateFits"] == [False, 800 - 300 + 14]
    assert out["rateDoesNot"] == [True, 800 - 400]
    assert out["rateGone"] is False
    assert (out["messageMeets"], out["messageClear"]) == (True, False)


def test_the_next_episodes_card_stands_under_the_words_where_there_is_room(markup):
    out = elsewhere(markup, "away_cards")
    assert out["under"] == [True, 370, False]
    assert out["noRoom"] == [False, False]


def test_the_sheet_sinks_away_out_of_reach_and_can_be_opened_meanwhile(markup):
    out = elsewhere(markup, "away_sheet_sinks")
    assert out["sinks"] == {"open": False, "inert": True, "kind": "manual"}
    assert (out["focus"], out["again"], out["left"]) == (True, True, 1)
    # Where it was scrolled to.
    assert out["top"] == 120


@pytest.mark.parametrize("how", ["counts", "cancelled", "space", "twice", "film"])
def test_play_again_starts_it_anew_on_the_same_chromecast(markup, last_episode, how):
    out = elsewhere(last_episode if how == "film" else markup, "away_play_again", how)
    assert (out["counts"], out["rate"], out["button"]) == (
        how != "film",
        how == "film",
        "Play again",
    )
    assert (out["card"], out["starting"]) == (False, "Starting on Den")
    assert out["bar"] == ["0:00", "0%"]
    assert out["loads"] == [["c2", 0, False]]
    # The stream that ended is let go, and nothing comes here.
    assert out["stopped"] == ["/api/watch/stream/c1/stop"]
    assert (out["casts"], out["local"]) == (2, 1)
    assert out["saved"] == [2997]
    assert (out["says"], out["next"]) == ("Playing on Den", False)


def test_stop_as_it_begins_again_stays_and_leaves_no_stream(markup):
    out = elsewhere(markup, "away_play_again", "stop")
    assert (out["after"], out["href"]) == (False, "/watch/play/1")
    assert [url for url, _ in out["stops"]][1:] == ["/api/watch/stream/c2/stop"]
    assert (out["loads"], out["saved"]) == ([], [2997])


@pytest.mark.parametrize(
    "how",
    [
        *("refused", "unanswered", "stop", "here", "left", "paused", "gone"),
        *("goneAtEnd", "deviceAtEnd", "tvAtEnd"),
    ],
)
def test_what_plays_again_stays_watched_until_it_plays(markup, how):
    out = elsewhere(markup, "away_anew", how)
    # Nothing but the end it came to, however often that is told again.
    assert out["saved"] and set(out["saved"]) == {2997}
    assert not any("saved at" in text for text in out["toasts"])


def test_a_page_opened_before_it_plays_again_leaves_it_watched_too(markup):
    out = elsewhere(markup, "away_anew_opened")
    assert out == {"says": "Starting on Den", "saved": []}


def test_what_plays_again_has_its_place_saved_once_it_plays(markup):
    out = elsewhere(markup, "away_anew", "plays")
    assert out["saved_s"] == [2997]
    assert out["saved"] == [2997, 12]


@pytest.mark.parametrize(
    ("how", "says"), [("refused", "Couldn’t play on Den"), ("unanswered", "Finished on Den")]
)
def test_a_start_that_failed_is_not_said_to_be_under_way(markup, how, says):
    out = elsewhere(markup, "away_anew", how)
    assert (out["says"], "Starting" in out["hint"]) == (says, False)
    assert (out["message"], out["begun"]) == (True, True)


def test_a_page_opened_while_a_tv_plays_its_title_leaves_it_there(markup):
    out = elsewhere(markup, "away_opened_on_tv", "same")
    assert (out["atOnce"], out["starts"], out["says"]) == (0, 0, "Paused on Living room")
    assert (out["from"], out["known"]) == (77, "1")


def test_a_page_back_from_the_cache_leaves_its_title_on_the_tv(markup):
    out = elsewhere(markup, "away_opened_on_tv", "cache")
    assert out == {"starts": 0, "says": "Paused on Living room"}


@pytest.mark.parametrize("how", ["other", "ended"])
def test_a_page_opened_while_a_tv_plays_something_else_plays_here(markup, how):
    out = elsewhere(markup, "away_opened_on_tv", how)
    assert (out["starts"], out["says"]) == (1, None)


def test_where_no_tv_was_known_to_play_the_title_starts_at_once(markup):
    out = elsewhere(markup, "away_opened_on_tv", "unknown")
    assert (out["atOnce"], out["after"]["starts"], out["message"]) == (1, 1, None)


@pytest.mark.parametrize(
    ("how", "after"),
    [
        ("silent", {"starts": 0, "says": None, "button": "Play here"}),
        ("lateNone", {"starts": 1, "says": None, "button": None}),
        ("lateTv", {"starts": 0, "says": "Paused on Living room", "button": None}),
        ("lateFails", {"starts": 0, "says": None, "button": "Play here"}),
    ],
)
def test_where_a_tv_was_known_to_play_the_wait_for_its_word_is_short(markup, how, after):
    out = elsewhere(markup, "away_opened_on_tv", how)
    assert (out["atOnce"], out["message"]) == (0, None)
    assert out["slow"] == {"starts": 0, "button": "Play here"}
    assert out["after"] == after
    # What was heard is known to the pages to come.
    assert out["known"] == (None if how == "lateNone" else "1")


def test_paused_while_it_is_not_known_where_it_plays_it_begins_paused(markup):
    out = elsewhere(markup, "away_opened_on_tv", "pausedLook")
    assert out == {"starts": 1, "plays": 0}


def test_a_press_while_it_is_not_known_where_it_plays_starts_nothing(markup):
    out = elsewhere(markup, "away_opened_on_tv", "pressed")
    assert (out["pressed"], out["starts"]) == (0, 0)
    assert out["says"] == "Paused on Living room"


def test_a_tv_that_begins_as_the_page_is_left_is_left_to_begin(markup):
    out = elsewhere(markup, "away_left_starting", "said")
    assert (out["aborted"], out["stops"], out["starts"]) == (False, 0, 0)
    assert out["says"] == "Starting on Living room"


def test_what_began_here_before_the_tv_said_that_it_begins_gives_way_to_it(markup):
    out = elsewhere(markup, "away_left_starting", "unsaid")
    # The stream the page was left with, and the one it came back with.
    assert (out["starts"], out["ended"], out["says"]) == (1, 2, "Starting on Living room")


def test_back_from_the_cache_a_way_is_asked_again(markup):
    assert elsewhere(markup, "away_again_cache") == {"starts": 0, "says": "Playing on Den"}


def test_a_tv_refused_to_a_title_that_may_be_on_another_starts_nothing_here(markup):
    out = elsewhere(markup, "away_again_refused", "lost")
    assert (out["asked"], out["starts"], out["pressed"]) == (True, 0, 1)
    assert out["message"]["button"] == "Play here"


@pytest.mark.parametrize("on", ["tv-5", "cast"])
def test_a_title_of_another_tab_is_said_to_be_there_still_after_a_tv_refused_it(markup, on):
    out = elsewhere(markup, "away_again_refused", f"elsewhere {on}")
    assert "another tab" in out["message"]["text"]


def test_a_page_told_that_a_tv_plays_its_title_leaves_it_there(tmp_path_factory):
    told = _markup(tmp_path_factory, {**EPISODE, "on_tv": True})
    out = elsewhere(told, "away_opened_on_tv", "told")
    assert (out["atOnce"], out["starts"], out["says"]) == (0, 0, "Paused on Living room")


def test_a_play_found_after_the_next_episode_was_asked_for_is_left(markup, tmp_path_factory):
    next_item = {**EPISODE["item"], "rating_key": "502", "subtitle": "S2 · E5"}
    next_page = _markup(tmp_path_factory, {**EPISODE, "item": next_item})
    out = elsewhere(markup, "away_again_passed", pages={"/watch/play/502": next_page})
    assert out == {"left": 1, "starts": ["502"], "says": None}


@pytest.mark.parametrize("how", ["found", "pressed", "overLate", "lost", "left"])
def test_a_title_that_may_be_on_a_tv_is_never_started_here_by_itself(markup, how):
    out = elsewhere(markup, "away_again_slow", how)
    assert (out["asked"], out["early"], out["starts"]) == ("501", 0, 0)
    assert out["message"]["button"] == "Play here"
    after = out["after"]
    if how == "found":
        assert (after["starts"], after["says"], after["message"]) == (0, "Playing on Den", None)
    elif how == "pressed":
        assert (after["starts"], after["left"], after["says"]) == (1, 1, None)
        # The way forgets the title before the start, so that it starts by itself next time.
        assert after["released"] == ["501", 0]
    else:
        assert (after["starts"], after["message"]["button"]) == (0, "Play here")


def test_back_to_a_title_that_may_be_on_a_tv_the_way_is_asked_again_and_nothing_started(markup):
    out = elsewhere(markup, "away_again_slow", "left")
    # It had not answered yet.
    assert out["times"] == 1
    out = elsewhere(markup, "away_again_slow", "leftLost")
    assert (out["again"]["times"], out["again"]["starts"]) == (2, 0)
    assert out["again"]["message"]["button"] == "Play here"
    assert (out["over"]["starts"], out["over"]["message"]["button"]) == (0, "Play here")
    assert (out["after"]["starts"], out["after"]["says"]) == (0, "Playing on Den")


@pytest.mark.parametrize(
    ("how", "place"),
    [
        # What plays it here said its place a moment ago.
        ("way", 900),
        # It said it long ago, or never: what the server has now.
        ("old", 640),
        ("none", 640),
        # The person chose another one meanwhile.
        ("sought", 10),
    ],
)
def test_played_here_after_all_it_goes_on_from_its_newest_place(markup, how, place):
    out = elsewhere(markup, "away_again_place", how)
    assert (out["starts"], out["from"], out["message"]) == (1, place, None)


def test_played_here_after_all_it_does_not_start_from_a_place_it_cannot_know(markup):
    out = elsewhere(markup, "away_again_place", "offline")
    assert (out["starts"], out["message"]["button"], out["again"]) == (0, "Play here", 640)


def test_what_ended_on_a_tv_goes_on_from_where_it_was_taken_since(markup):
    assert elsewhere(markup, "away_gone_place") == 800


@pytest.mark.parametrize("how", ["fails", "failsFirst"])
def test_a_play_a_way_finds_is_followed_where_the_tvs_cannot_be_looked_at(markup, how):
    out = elsewhere(markup, "away_again_and_tv", how)
    assert (out["left"], out["starts"], out["says"]) == (0, 0, "Playing on Den")
    assert out["after"] is None


def test_where_neither_is_known_nothing_starts_by_itself(markup):
    out = elsewhere(markup, "away_again_and_tv", "failsNull")
    assert (out["starts"], out["after"]["button"]) == (0, "Play here")


@pytest.mark.parametrize("how", ["tv", "tvFirst"])
def test_a_play_a_way_finds_is_left_where_a_tv_has_the_title(markup, how):
    out = elsewhere(markup, "away_again_and_tv", how)
    assert (out["left"], out["starts"], out["says"]) == (1, 0, "Playing on Living room")


def test_a_play_found_before_the_next_episode_was_asked_for_is_left(markup):
    out = elsewhere(markup, "away_again_and_tv", "nextFirst")
    assert (out["left"], out["starts"]) == (1, 0)


@pytest.mark.parametrize("how", ["pressed", "pressedFirst"])
def test_paused_while_it_is_looked_for_it_is_paused_where_it_plays(markup, how):
    out = elsewhere(markup, "away_again_and_tv", how)
    assert (out["says"], out["paused"]) == ("Paused on Den", True)


def test_a_title_that_another_tab_plays_on_a_tv_says_so_at_once(markup):
    out = elsewhere(markup, "away_again_slow", "elsewhere")
    assert (out["told"]["button"], out["early"], out["starts"]) == ("Play here", 0, 0)
    assert "another tab" in out["told"]["text"]
    assert (out["after"]["starts"], out["after"]["released"]) == (1, ["501", 0])


def test_a_title_known_not_to_be_on_a_tv_plays_here_at_once(markup):
    out = elsewhere(markup, "away_again_slow", "over")
    assert (out["early"], out["message"]) == (1, None)


def test_a_rejoined_play_has_its_subtitles_chapters_and_marks_and_is_kept_alive(markup):
    out = elsewhere(markup, "away_kept")
    assert out["tracks"] == ["off", "31*", "32"]
    assert (out["chapters"], out["skip"]) == (5, "Next episode")
    # And a second reload has them too.
    assert out["keptAgain"] == [3, 5]
    # What follows is there for the pages without a player.
    assert out["next"] == {"rating_key": "502", "label": "S2 · E5 · High Tide"}
    # No time played is told of it, so that it is no save.
    assert out["saves"] == [["k1", 2710, 0]] * 30


@pytest.mark.parametrize("how", ["tv", "tvStop", "way", "wayStop"])
def test_called_back_while_it_begins_elsewhere_the_sheet_is_free_again(markup, how):
    out = elsewhere(markup, "away_cancelled", how)
    assert out["says"].startswith("Starting on")
    starts = 0 if "Stop" in how else 1
    assert out["here"] == {"starts": starts, "away": False, "row": "true"}
    # What a TV was asked for cannot be called off: it is stopped once it has begun, and only it.
    assert out["aborted"] is how.startswith("way")
    assert out["early"] == []
    assert out["stopped"] == (["p7"] if how.startswith("tv") else [])
    assert (out["after"], out["busy"], out["again"]) == (False, None, "Starting on Living room")


def test_a_stream_for_a_way_that_is_never_answered_plays_on_here(markup):
    out = elsewhere(markup, "away_cancelled", "wayLate")
    assert "Chromecast didn’t start" in out["told"]
    assert (out["aborted"], out["here"]["starts"]) == (True, 1)


def test_a_play_that_ended_for_one_that_did_not_start_is_not_called_unchanged(markup):
    out = elsewhere(markup, "away_moved_refused")
    assert (out["stops"], out["from"]) == (1, 150)
    assert "Nothing changed" not in out["says"]
    assert "Den" in out["says"]


def test_an_open_sheet_looks_on_after_a_look_that_failed(markup):
    out = elsewhere(markup, "away_looks_on", "plain")
    assert out == {"failed": "On and ready", "later": "Not open"}


CARD = "It may be off or away from the network. If it comes back within 2 minutes, it carries on by itself."


@pytest.mark.parametrize("how", ["found", "here", "stop"])
def test_a_way_whose_tv_does_not_answer_says_so_until_it_does(markup, how):
    out = elsewhere(markup, "away_lost_way", how)
    lost = out["lost"]
    assert lost["says"] == "Den isn’t answering"
    # Its buttons are on the card alone while it is up.
    assert (out["twice"], out["twiceAfter"]) == (False, True)
    assert lost["message"]["text"] == "Den stopped answering"
    assert (lost["message"]["line"], lost["message"]["acts"]) == (CARD, ["Bring it here", "Stop"])
    assert (out["inert"], out["inertAfter"], out["starts"]) == (True, False, 1)
    # The art, words and controls are dimmed while it does not answer.
    assert (out["dimmed"], out["dimmedAfter"]) == (True, False)
    assert out["after"]["message"] is None
    if how == "found":
        assert (out["after"]["says"], out["stops"], out["startsAfter"]) == ("Playing on Den", 0, 1)
    elif how == "here":
        assert (out["after"]["away"], out["stops"], out["from"]) == (False, 1, 120)
    else:
        assert (out["after"]["away"], out["stops"], out["startsAfter"]) == (False, 1, 1)


def test_a_way_whose_tv_is_back_and_silent_says_how_long_it_is_waited_for(markup):
    out = elsewhere(markup, "away_lost_way", "quiet")
    message, focused = out["quiet"]
    assert message["text"] == "Den stopped answering"
    assert message["line"] == (
        "It’s back, but hasn’t said what it plays. If it does within 10 minutes, it carries on"
        " by itself."
    )
    # The same card, with only its words changed.
    assert (message["acts"], focused) == (["Bring it here", "Stop"], True)
    assert out["lostAgain"]["line"] == CARD


def test_a_lost_card_redrawn_with_the_same_words_is_not_written_again(markup):
    assert elsewhere(markup, "away_lost_way", "quiet")["rewrites"] == 0


def test_a_way_that_lets_go_of_a_silent_tv_says_it_may_still_play(markup):
    out = elsewhere(markup, "away_gone", "silent")
    assert out["message"]["text"] == "Den stopped answering"
    assert out["message"]["line"] == (
        "It came back, but said nothing of what it plays for 10 minutes. It may still be playing"
        " there."
    )
    assert (out["says"], out["message"]["acts"]) == (
        "Was playing on Den",
        ["Bring it here", "Close"],
    )


def test_a_cast_from_the_player_lasts_as_long_as_the_server_keeps_it(markup):
    assert elsewhere(markup, "away_cast_lasts", "cast") == 1800


@pytest.mark.parametrize("how", ["again", "back"])
def test_a_tv_that_does_not_answer_has_the_remotes_card(markup, how):
    out = elsewhere(markup, "away_lost_tv", how)
    lost = out["lost"]
    # Where the TV last said it was, not where it was started from.
    assert (lost["says"], lost["hint"]) == (
        "Living room isn’t answering",
        "Your place is saved at 0:40.",
    )
    assert lost["message"]["text"] == "Living room stopped answering"
    assert "away from its browser" in lost["message"]["line"]
    assert lost["message"]["acts"] == ["Try again", "Bring it here", "Stop"]
    if how == "again":
        assert out["asked"] == 1
    else:
        assert (out["after"]["says"], out["after"]["message"]) == ("Playing on Living room", None)


def test_a_tv_lost_for_good_can_be_asked_again_from_the_same_place(markup):
    out = elsewhere(markup, "away_lost_tv", "over")
    assert out["over"]["message"]["acts"] == ["Try again", "Bring it here", "Close"]
    assert "at 1:28" in out["over"]["message"]["line"]
    assert (out["plays"], out["starts"], out["startsAfter"]) == ([30, 88], 1, 1)
    assert (out["after"]["says"], out["after"]["message"]) == ("Starting on Living room", None)


def test_a_press_meant_for_the_picture_does_nothing_to_a_tv_that_does_not_answer(markup):
    out = elsewhere(markup, "away_lost_way", "keys")
    # No button of the card that came by itself has the keyboard, nor any under it.
    assert (out["focus"], out["endInert"]) == (True, [True, True])
    assert out["keys"] == {"stops": 0, "moved": 0, "pages": 0}


def test_the_keyboard_is_on_the_controls_again_as_a_tv_answers(markup):
    assert elsewhere(markup, "away_lost_way", "found")["back"] == [True, False]
    assert elsewhere(markup, "away_lost_tv", "back")["focus"] is True


@pytest.mark.parametrize(
    ("how", "hint"),
    [
        ("cancel", "The next episode starts by itself, even if you leave this page."),
        ("cancelStays", "Keep this page open for the next episode."),
    ],
)
def test_the_page_says_what_the_next_episode_waits_for(markup, how, hint):
    out = elsewhere(markup, "away_countdown", how)
    assert out["hint"] == hint
    assert out["after"] == "Den is ready for something else."
    assert out["focus"] is True


def test_a_tv_that_is_still_off_keeps_the_card(markup):
    out = elsewhere(markup, "away_lost_tv", "overRefused")
    assert out["after"]["message"]["acts"] == ["Try again", "Bring it here", "Close"]
    assert "answering" in out["toasts"][-1]
    assert out["startsAfter"] == 1


def test_a_tv_taken_by_somebody_is_said_and_can_be_closed(markup):
    out = elsewhere(markup, "away_lost_tv", "overTaken")
    assert out["over"]["message"]["text"] == "Someone else is using Living room"
    assert out["over"]["message"]["acts"] == ["Bring it here", "Close"]
    assert (out["after"]["away"], out["after"]["message"], out["startsAfter"]) == (False, None, 1)


def test_the_page_says_that_a_tv_could_not_play_it(markup):
    failed = elsewhere(markup, "away_failed_tv", "page")
    assert (failed["says"], failed["hint"]) == (
        "Couldn’t play on Living room",
        "Your place is kept.",
    )


def test_a_tv_just_paired_is_asked_until_it_is_heard_of(markup):
    out = elsewhere(markup, "away_fresh", "soon")
    assert (out["waits"], out["plays"]) == (None, 3)
    assert out["state"].endswith("on Living room")
    out = elsewhere(markup, "away_fresh", "never")
    # Not for ever.
    assert 3 < out["plays"] < 10
    assert "didn’t start" in out["says"]


def test_a_tv_paired_from_the_sheet_is_offered_a_name_not_taken_and_told_of_a_repeat(markup):
    out = elsewhere(markup, "away_pair_naming")
    assert (out["offered"], out["first"]) == ("Living room 2", "")
    assert "already have a TV with this name" in out["repeated"]


def test_full_screen_is_left_as_it_begins_elsewhere(markup):
    assert elsewhere(markup, "away_fullscreen") == 1


def test_only_what_the_tv_was_known_to_play_is_stopped(markup):
    out = elsewhere(markup, "away_stop_id")
    assert (out["ids"], out["starts"]) == (["p1"], 2)
    out = elsewhere(markup, "away_stop_id", "stale")
    assert (out["ids"], out["starts"]) == (["p1"], 1)
    assert "Something else" in out["toasts"][-1]
    assert out["hint"] == "It plays Another now."


def test_a_paused_play_that_is_found_says_where_it_stands(markup):
    out = elsewhere(markup, "away_paused_found")
    assert (out["time"], out["dim"]) == ("30:00", True)
    assert out["names"] == ["Unmute the TV", "TV volume"]
    assert (out["here"], out["dimHere"]) == (["Mute", "Volume"], False)


def test_the_page_under_a_remote_is_dimmed_only_while_the_tv_is_paused(markup):
    out = elsewhere(markup, "away_tv_look")
    assert out == {"playing": [], "paused": ["is-away-paused"]}


def test_what_ended_on_a_tv_is_marked_as_ended(markup, last_episode):
    out = elsewhere(last_episode, "away_end")
    # And not as paused.
    assert (out["ended"], out["dim"]) == (True, False)


def test_rows_stay_where_they_are_while_the_sheet_is_open(markup):
    out = elsewhere(markup, "away_rows", "plain")
    keys = [key for key, _ in out["first"]]
    assert keys == ["here", "tv-5", "tv-7", "cast", "tv-6", "pair"]
    # It is there before it is known, and so is a way that fails not.
    assert dict(out["first"])["cast"] == "Looking for TVs…"
    assert out["found"] == [["cast", ""]]
    assert out["held"].endswith("px")
    later = [key for key, _ in out["later"]]
    assert later == ["here", "tv-5", "tv-7", "cast", "tv-6", "tv-11", "pair"]
    assert dict(out["later"])["tv-5"] == "Not open"
    assert dict(out["later"])["cast"] == "No Chromecast found on this network"


def test_a_chromecast_looked_for_and_not_found_is_said_so_when_the_sheet_opens_again(markup):
    out = elsewhere(markup, "away_none_found", "plain")
    assert out == {"line": "No Chromecast found on this network", "looks": 1}


LOOKS = ["here", "pair"]
ROWS = ["here", "tv-5", "tv-7", "cast", "tv-6", "pair"]


def test_the_first_rows_come_in_order_and_the_sheet_grows_for_them(markup):
    out = elsewhere(markup, "away_first", "plain")
    assert (out["first"], out["heard"]) == (LOOKS, ROWS)
    floor, height = out["style"]
    assert floor.endswith("px")
    assert not height


@pytest.mark.parametrize(("how", "left"), [("mouse", ROWS), ("finger", LOOKS)])
def test_no_row_comes_while_the_pointer_is_on_one(markup, how, left):
    out = elsewhere(markup, "away_first", how)
    assert out["heard"] == LOOKS
    # A finger that lifts has yet to press.
    assert (out["left"], out["later"]) == (left, ROWS)


def test_the_browsers_own_ways_do_not_wait_for_tvs_that_are_slow_to_be_heard_of(markup):
    out = elsewhere(markup, "away_first", "slow")
    assert (out["first"], out["slow"]) == (LOOKS, ["here", "cast", "pair"])
    assert out["heard"] == ["here", "cast", "tv-5", "tv-7", "tv-6", "pair"]


def test_a_finger_that_left_one_sheet_says_nothing_of_the_next(markup):
    assert elsewhere(markup, "away_first", "reopened") is False


def test_a_way_that_cannot_work_says_why_and_is_looked_for_again(markup):
    out = elsewhere(markup, "away_rows", "plain")
    assert out["trouble"] == "Chromecast isn’t answeringGoogle’s script didn’t load."
    # By a press the sheet may grow.
    assert (out["freed"], out["looks"]) == ("", 2)


@pytest.mark.parametrize(("how", "says"), [("asks", True), ("not", False)])
def test_the_browsers_list_is_announced_only_where_it_opens(markup, how, says):
    assert (elsewhere(markup, "away_asks", how) is not None) is says


def test_the_sheet_stays_in_its_place_where_its_button_goes(markup):
    out = elsewhere(markup, "away_place", "plain")
    assert out["before"][0] not in ("", "12px")
    assert out["after"] == out["before"]


def test_a_title_starts_a_cast_itself_at_its_saved_place(markup):
    out = elsewhere(markup, "away_title_ways", "plain")
    assert out["rows"] == ["close", "here*", "tv-5", "tv-7", "cast", "tv-6", "pair"]
    # The browser's list is asked for in the press; the play is left to its way.
    assert out["steps"] == ["start", "keep", "leave", "remote cast"]
    assert out["asked"] == {"key": "501", "quality": "auto", "asked_s": 0}
    assert out["stream"] == {
        "at": 640,
        "url": "http://mm/api/cast/T1/index.m3u8",
        "title": "The Long Coast",
    }
    # The audio that plays is listed beside it, and asked for again where the stream is.
    assert out["kept"] == {
        "next": {"rating_key": "502", "label": "S2 · E5"},
        "tracks": 2,
        "audio": "61",
        "given": "61",
        "audios": 3,
    }


def test_a_cast_refused_to_a_title_is_said_and_leaves_no_stream(markup):
    out = elsewhere(markup, "away_title_ways", "refused")
    assert "three screens" in out["says"]
    out = elsewhere(markup, "away_title_ways", "noTake")
    assert (out["says"], out["ended"]) == ("The TV didn’t startChoose it again.Try again", 1)


def test_a_cast_called_back_before_the_tv_took_it_leaves_no_stream(markup):
    out = elsewhere(markup, "away_title_ways", "calledBack")
    assert (out["stopped"], out["ended"]) == (1, 1)
    assert "keep" not in out["steps"]


def test_a_title_that_no_tv_plays_any_more_starts_again_from_its_row(markup):
    out = elsewhere(markup, "away_title_ways", "waits")
    assert "cast" in out["rows"]
    assert "start" in out["steps"]


def test_airplay_of_a_title_leads_to_the_player_and_its_sheet(markup):
    out = elsewhere(markup, "away_title_ways", "airplay")
    assert "airplay" in out["rows"]
    assert out["went"] == "/watch/play/501?resume=1#play-on"
    out = elsewhere(markup, "away_led")
    assert out == {"open": True, "url": "/watch/play/501?resume=1"}


def test_a_title_that_is_cast_says_so_and_this_device_brings_it_back(markup):
    out = elsewhere(markup, "away_title_ways", "here")
    assert "cast*" in out["rows"]
    assert "here*" not in out["rows"]
    assert "Bring it back here" in out["hereSays"]
    assert (out["steps"], out["went"]) == (["castStop"], "/watch/play/501?resume=1")
    # Of another tab: the player asks.
    out = elsewhere(markup, "away_title_ways", "otherTab")
    assert (out["steps"], out["went"]) == ([], "/watch/play/501?resume=1")


def test_a_titles_button_says_what_it_is_and_whether_a_tv_plays_it(markup):
    out = elsewhere(markup, "away_title_ways", "plain")
    assert (out["key"], out["label"], out["isOn"]) == ("501", "Play on a TV", False)
    out = elsewhere(markup, "away_title_ways", "playing")
    assert (out["label"], out["isOn"]) == ("Playing on a TV", True)


def test_a_full_row_of_controls_gives_up_the_mute_then_shortens_its_pills_then_drops_the_skips(
    markup,
):
    out = run(markup, "row_fit")
    # Not inside the observer's own call: a change there logs a ResizeObserver loop in WebKit.
    assert out["early"] == []
    # Out to the screen's edges only where the shorter pills are not enough on their own.
    assert out["widths"] == [
        [],
        ["is-snug"],
        ["is-snug", "is-tight"],
        ["is-snug", "is-tight", "is-to-edge"],
        ["is-snug", "is-tight", "is-to-edge", "is-crowded"],
        ["is-snug", "is-tight", "is-to-edge", "is-crowded"],
        [],
    ]
    # A control shown, hidden or relabelled is seen even where the row keeps its own size.
    assert out["watched"] == [True, True, True, True]


def test_a_new_audio_track_is_kept_and_the_stream_starts_again_where_it_was(markup):
    out = run(markup, "tracks_switch", plays="ok")
    assert out["before"]["label"] == "English"
    assert out["kept"] == ['PUT /api/watch/tracks/501 {"audio":"62"}']
    assert (out["held"], out["restarts"], out["from"]) == (True, 1, 1268)
    assert out["after"]["label"] == "Deutsch"
    assert out["toasts"] == [["info", "Deutsch audio. Kept for The Long Coast.", "Undo"]]
    # Nothing was kept for the title before: the way back is the person's defaults.
    assert out["undo"] == "DELETE /api/watch/tracks/501"


def test_while_new_tracks_start_the_control_says_what_played_and_only_the_picture_waits(markup):
    held = run(markup, "tracks_queued")["held"]
    assert (held["held"], held["label"], held["faded"]) == (True, "English", False)
    assert (held["play"]["ring"], held["play"]["icon"]) == (False, "#i-pause")


def test_a_start_that_fails_for_other_than_the_tracks_keeps_the_choice(markup):
    out = run(markup, "tracks_switch", plays="too_many")
    assert out["kept"] == ['PUT /api/watch/tracks/501 {"audio":"62"}']
    assert out["message"].startswith("You have too many videos playing.")
    assert not [t for t in out["toasts"] if "Couldn’t change" in t[1]]


def test_a_track_picked_while_the_stream_starts_again_follows_it(markup):
    out = run(markup, "tracks_queued")
    assert out["whileStarting"] == 1
    assert out["kept"] == ['{"audio":"62"}', '{"subtitle":"71"}']
    assert out["after"].startswith("Deutsch")


def test_a_track_that_cannot_be_kept_leaves_the_stream_alone(markup):
    out = run(markup, "tracks_switch", plays="put_fails")
    assert (out["restartsInAll"], out["after"]["label"]) == (0, "English")
    assert out["toasts"] == [["error", "Couldn’t change the audio. Staying on English.", None]]


@pytest.mark.parametrize("how", ["refused", "start_fails"])
def test_a_track_plex_will_not_play_gives_way_to_the_old_one(markup, how):
    out = run(markup, "tracks_switch", plays=how)
    # The choice is taken back, so that the next start plays what played.
    assert out["kept"][-1] == "DELETE /api/watch/tracks/501"
    assert out["after"]["label"] == "English"
    assert ["error", "Couldn’t change the audio. Staying on English.", None] in out["toasts"]


KEPT = {
    "rating_key": "400",
    "subtitle": None,
    "subtitle_id": None,
    "subtitle_lang": None,
    "subtitle_forced": False,
    "subtitle_hearing_impaired": False,
}
KEPT_ON = {**KEPT, "subtitle": "on", "subtitle_id": "9", "subtitle_lang": "en"}
KEPT_ON["subtitle_hearing_impaired"] = True


@pytest.mark.parametrize(
    ("how", "back"),
    [
        ("audioKept", {"subtitle_choice": KEPT}),
        ("offKept", {"subtitle_choice": {**KEPT, "subtitle": "off"}}),
        # Kept on, though nothing of it shows here: it is not lost.
        ("onKept", {"subtitle_choice": KEPT_ON}),
        ("undo", {"subtitle_choice": KEPT}),
        # Not yet known: nothing kept is wiped, and nothing is made Off.
        ("unknown", {"subtitle": None}),
    ],
)
def test_subtitles_given_up_go_back_to_what_was_kept_and_never_to_a_new_off(markup, how, back):
    out = run(markup, "tracks_refused", plays=how)
    assert out["kept"] == [{"subtitle": "71"}, back]


def test_defaults_plex_will_not_play_put_back_the_choice_kept_before(markup):
    assert run(markup, "tracks_reset_refused") == [
        ["DELETE", None],
        ["PUT", {"audio": "62", "subtitle_choice": KEPT_ON}],
    ]


def test_the_chooser_moves_as_radios_and_gives_the_focus_back(markup):
    out = run(markup, "tracks_keys")
    assert out["open"]["checked"] == ["61", "off"]
    assert out["open"]["foot"].startswith("Kept for every episode of The Long Coast.")
    assert (out["focus"], out["down"], out["end"]) == ("61", "62", "63")
    assert out["arrowsSeek"] is False
    # Out of the audio radios to the next stop, Reduce loud sounds under them.
    assert out["tab"] == "loud"
    assert (out["closed"], out["back"]) == ("false", True)


def test_a_title_with_one_track_says_so(markup):
    out = run(markup, "tracks_one")
    assert out["shown"] is True
    assert out["note"] == ["This title has one audio track.", "This title has no subtitles."]


@pytest.mark.parametrize(
    ("defaults", "foot"),
    [
        ("needed", "From your defaults: English audio, no subtitles needed."),
        ("off", "From your defaults: English audio, subtitles off."),
        ("missing", "From your defaults: English audio, no French subtitles here."),
        ("forced", "From your defaults: English audio, signs & songs only."),
        ("noAudio", "From your defaults: English audio (no Japanese here), no subtitles needed."),
        ("audioUnknown", "From your defaults: no subtitles needed."),
    ],
)
def test_the_foot_says_what_the_defaults_gave_this_title(markup, defaults, foot):
    assert run(markup, "tracks_foot", plays=defaults) == foot + "Change"


def test_audio_plex_does_not_confirm_is_not_named_after_the_first_track(markup):
    out = run(markup, "tracks_audio_unconfirmed")
    assert out["label"] == "Audio and subtitles: audio, subtitles off"
    assert "English" not in out["text"]
    # No audio row is ticked either: only the subtitles' Off is known.
    assert out["checked"] == ["off"]


def test_no_language_to_get_is_ticked_before_one_is_picked(markup):
    out = run(markup, "languages_untouched")
    for mode in ("audio", "subtitles"):
        assert out[mode]["ticked"] == 0, mode
        # The list is still one stop for the keyboard, at its first row.
        assert out[mode]["stop"] == [out[mode]["first"]], mode


def test_the_defaults_open_beside_the_player_so_that_it_goes_on_playing(markup):
    assert run(markup, "tracks_one")["link"] == ["Change", "_blank"]


def test_plex_out_of_reach_is_still_said_with_try_again(markup):
    out = run(markup, "refused_unreachable", saved={"mediaman.watch.quality": "1080p-8000"})
    assert out["message"] == {"text": "Can’t reach Plex right now.", "button": "Try again"}


def test_subtitles_in_another_language_are_found_searched_for_and_added_to_play(markup):
    out = run(markup, "languages_subtitles")
    assert out["rows"] == ["Get another language…", "Add subtitles…"]
    assert out["view"] == "Add subtitles"
    # English first, then the household's.
    assert out["first"] == ["en", "fr"]
    assert out["search"] == ["pt"]
    assert out["afterEscape"] == "Audio and subtitles"
    assert out["found"] == 2
    assert out["fresh"] == ["99"]
    assert out["picked"] == [{"subtitle": "99"}]
    assert out["asked"][-1].endswith('/subtitles {"language":"pt","index":0}')


def test_a_copy_with_under_a_minute_left_says_less_than_a_minute(markup):
    assert run(markup, "languages_audio_soon") == {"left": " · <1m left"}


def test_a_copy_that_loses_audio_says_so_and_is_asked_for_once(markup):
    out = run(markup, "languages_audio")
    assert out["copies"] == 2
    assert "English and German audio goes with the old copy" in out["warning"]
    # Where the glass is short, what it says scrolls and the answer stays in reach below it.
    assert out["scrolls"] == ["lp-ver", "lp-facts", "lp-confirm-note"]
    assert out["answerScrolls"] is False
    assert out["sending"] is True
    assert out["onway"] == "Portuguese audio, on its way"
    assert out["left"] == " · about 12 min left"
    assert len(out["asked"]) == 1
    assert "On its way" in out["pending"][0]


def test_a_copy_on_its_way_moves_on_in_the_open_menu_without_taking_the_focus_or_the_scroll(
    markup,
):
    out = run(markup, "languages_follow")
    steps = out["steps"]
    assert all(s["same"] and s["focus"] and s["scroll"] == 173 for s in steps), steps
    assert [s["line"] for s in steps] == [
        "Asked for · waiting to start",
        "On its way · 34% · about 12 min left",
        "On its way · 61% · about 12 min left",
        "Almost in · being put in place",
    ]
    assert [s["waiting"] for s in steps] == [True, False, False, False]
    assert steps[2]["label"] == "Portuguese audio, On its way, 61 percent. Show progress."
    assert out["rowKeeps"] is True
    assert out["swapped"] == {"rows": ["2"], "focus": True, "scroll": 173}
    assert out["failed"] == {
        "line": "Didn’t download · look for another",
        "again": True,
        "bar": True,
    }
    assert out["failedOpens"] == "Portuguese audio"


def test_a_copy_on_its_way_stays_in_one_place_among_the_audio_extras_as_answers_come(markup):
    out = run(markup, "languages_order")
    assert out["before"] == ["lp-pending", "player-av-loud", "lp-more"]
    assert out["after"] == out["before"]
    assert out["focus"] is True


def test_a_copy_that_starts_once_its_card_is_up_shows_its_percentage(markup):
    out = run(markup, "languages_onway_starts")
    assert out == {
        "before": "Asked for · waiting to start",
        "after": "On its way · 34% · about 12 min left",
    }


def test_subtitles_added_at_the_end_of_a_long_list_are_scrolled_into_sight(markup):
    out = run(markup, "languages_added_seen")
    # The row at 700 to 752 in a list 400 high, clear of its 28 px fade, after the player was told
    # of them and drew the menu anew.
    assert out == {"added": 380, "redrawn": 1, "later": 380}


LOUD_BROKEN = "Reduce loud sounds isn’t working on this video. The sound plays as normal."


def test_reduce_loud_sounds_is_kept_then_starts_the_stream_again_where_it_is(markup):
    out = run(markup, "loud_restarts")
    assert out["kept"] == [{"reduce_loud": True}]
    assert (out["restarts"], out["keptFirst"], out["from"]) == (1, True, 130)
    assert out["offered"] is True


def test_reduce_loud_sounds_refused_says_so_and_starts_nothing(markup):
    out = run(markup, "loud_restarts")["refused"]
    assert out["restarts"] == 0
    assert out["checked"] == "true"
    assert out["said"] == ["Couldn’t change Reduce loud sounds. Try again."]


def test_the_page_never_levels_the_sound_itself(markup):
    out = run(markup, "loud_restarts")
    assert (out["loudness"], out["audioContexts"]) == ("undefined", 0)


@pytest.mark.parametrize("mode", ["tvs", "cast"])
def test_reduce_loud_sounds_is_offered_and_starts_the_stream_again_while_casting(markup, mode):
    out = elsewhere(markup, "away_loud", mode)
    assert out["kept"] == [{"reduce_loud": True}]
    assert (out["restarts"], out["keptFirst"], out["offered"]) == (1, True, True)


def test_reduce_loud_sounds_on_a_mediaman_tv_is_kept_and_leaves_the_restart_to_the_server(markup):
    out = elsewhere(markup, "away_loud_tv", "tvs")
    assert out["kept"] == [{"reduce_loud": True}]
    assert out["restarts"] == 0


@pytest.mark.parametrize("state", ["unavailable", "failed"])
def test_a_stream_that_cannot_level_its_sound_says_so_once(markup, state):
    out = run(markup, "loud_said", plays=state)
    assert (out["atStart"], out["saves"] >= 3) == (1, True)
    assert out["said"] == [LOUD_BROKEN]
    assert out["kinds"] == ["info"]


def test_a_levelled_stream_says_nothing_of_its_sound(markup):
    assert run(markup, "loud_said", plays="on")["said"] == []


START_SLOW = "This is taking too long to start."


def test_a_start_with_nothing_loaded_for_30_s_says_so_with_try_again_and_back(markup):
    out = run(markup, "start_slow")
    assert out["early"] == {"notice": "Still starting…", "message": None}
    assert out["slow"] == {"text": START_SLOW, "button": "Try again"}
    assert out["back"] == "/watch/show/77"
    # Said once: it stays, not shown again and again.
    assert out["later"] == out["slow"]


def test_try_again_after_a_slow_start_starts_the_stream_again_at_its_place(markup):
    out = run(markup, "start_slow")["again"]
    assert (out["message"], out["streams"], out["from"]) == (None, 1, 105)


def test_a_slow_start_that_loads_takes_its_words_away(markup):
    out = run(markup, "start_slow", plays="late")
    assert out["slow"]["text"] == START_SLOW
    assert out["loaded"] is None


@pytest.mark.parametrize("mode", ["mms", "tvs", "cast"])
def test_where_the_person_skips_by_themselves_a_tv_of_airplay_or_cast_counts_down_then_skips(
    markup, mode
):
    out = elsewhere(markup, "away_auto_skip", mode)
    assert out["counting"] == ["Skipping intro in 5 · Cancel", True]
    assert out["skippedTo"] == 150
    assert out["credits"] == "Skipping credits in 5 · Cancel"
    assert out["keptCredits"] == ["Skip credits", 2410]


def test_a_chromecast_is_left_knowing_the_person_skips_intros_and_credits_by_themselves(markup):
    assert elsewhere(markup, "away_auto_skip", "cast")["kept"] is True


def test_escape_on_a_question_answers_the_question_and_never_leaves_the_player(markup):
    out = run(markup, "escape_on_question")
    assert out == {"leftWithQuestion": False, "leftAfter": True}


def test_the_seek_bar_s_own_keys_bring_the_controls_back(markup):
    out = run(markup, "seek_keys_show")
    assert out == {"idleBefore": True, "idleAfter": False}


def test_a_refused_start_played_on_a_tv_asks_for_no_press_there_and_the_place_once_back(markup):
    out = elsewhere(markup, "away_tv_after_refused")
    assert out["before"] == {"said": ["Press Play to start."], "big": True}
    assert out["onTv"] == {"said": [], "big": False}
    assert out["moved"] == {"said": [], "big": False}
    assert out["back"] == {"said": ["Press Play to carry on from 1:28."], "big": True}


def test_a_start_whose_segments_the_server_keeps_failing_says_it_cannot_play_within_seconds(markup):
    out = run(markup, "segments_fail")
    assert out["message"] == {"text": "Can’t play this right now.", "button": "Try again"}
    assert out["cardAt"] <= 15000


def test_the_words_under_the_spinner_stay_while_a_failing_start_is_tried_again(markup):
    out = run(markup, "start_restarts")
    assert out["before"] == "Still starting…"
    assert out["restarted"] == {"streams": 2, "notice": "Still starting…"}
    assert out["waits"] == "Still starting…"


@pytest.mark.parametrize("mode", ["refused", "tvs"])
def test_a_stop_from_the_remote_is_heard_at_once_and_said_here_only_while_a_press_is_asked(
    markup, mode
):
    out = elsewhere(markup, "away_tv_remote_stop", mode)
    assert out["other"] is False, "another TV's stop is not this page's"
    if mode == "refused":
        assert out["said"] is True
        assert out["notes"] == ["Press Play to carry on from 1:28."]
        # The one note keeps the remote's Undo, which plays it on the TV again and follows it there.
        assert out["undo"] == ["Undo"]
        assert out["undone"] == {"sentBack": 1, "away": True, "notes": [], "undo": []}
    else:
        assert out["said"] is False
        assert out["notes"] == [], "the remote says it"


def test_a_language_search_refused_for_too_many_says_the_server_s_words(markup):
    out = run(markup, "languages_busy")
    for view in ("subtitles", "audio"):
        assert "You’ve reached today’s limit. Try again tomorrow." in out[view], view


def test_the_undo_on_the_note_after_a_stop_goes_when_the_remote_s_own_would(markup):
    out = elsewhere(markup, "away_tv_remote_stop", "refused_late")
    assert out["before"] == ["Undo"]
    # The same note stays where it is, only its button gone: none is made in its place.
    assert out["later"] == {
        "notes": ["Press Play to carry on from 1:28."],
        "undo": [None],
        "same": True,
        "made": 0,
    }


def test_an_undo_the_tv_does_not_take_puts_the_note_back(markup):
    out = elsewhere(markup, "away_tv_remote_stop", "refused_fails")
    assert out["undone"] == {
        "sentBack": 1,
        "away": False,
        "notes": ["Press Play to carry on from 1:28."],
        "undo": [None],
    }


@pytest.fixture(scope="module")
def pending_next(tmp_path_factory) -> Path:
    return _markup(tmp_path_factory, {**EPISODE, "next": None, "next_state": "pending"})


@pytest.fixture(scope="module")
def next_alone(tmp_path_factory) -> Path:
    html = _ENV.get_template("_watch_player_next.html").render(
        next=EPISODE["next"], next_state="next", show_href=EPISODE["show_href"]
    )
    path = tmp_path_factory.mktemp("player") / "next.html"
    path.write_text(html)
    return path


def test_a_page_that_left_what_follows_pending_asks_for_it_alone_and_offers_it(
    pending_next, next_alone
):
    out = run(pending_next, "next_pending", pages={"/watch/play/1?next=only": next_alone})
    assert out["asked"][0] == "/watch/play/1?next=only"
    assert (out["next"], out["waits"], out["card"]) == ("/watch/play/502", False, True)


def test_what_follows_dropped_is_asked_again_after_2_s_then_after_8_s(pending_next, next_alone):
    pages = {"/watch/play/1?next=only": next_alone}
    out = run(pending_next, "next_pending_drop2", pages=pages)
    assert out["first"] is False and out["next"] == "/watch/play/502"
    assert out["asks"] == [2, 3]
    out = run(pending_next, "next_pending_drop3", pages=pages)
    assert out["next"] == "/watch/play/502"
    # Not asked again before the longer wait is out.
    assert out["asks"] == [3, 3, 4]


def test_what_follows_dropped_for_good_is_not_asked_for_ever(pending_next, next_alone):
    out = run(pending_next, "next_pending_drop4", pages={"/watch/play/1?next=only": next_alone})
    assert out["next"] is None and out["asks"][1] == out["asks"][2]


def test_what_follows_dropped_is_asked_again_when_the_credits_marker_arrives(
    pending_next, next_alone
):
    pages = {"/watch/play/1?next=only": next_alone}
    out = run(pending_next, "next_pending_drop1", pages=pages)
    assert out["next"] == "/watch/play/502"


def test_what_follows_left_unanswered_is_asked_again_at_the_end(pending_next, next_alone):
    out = run(pending_next, "next_pending_dropped", pages={"/found": next_alone})
    assert out == {"before": {"next": False, "card": False}, "card": True}


_SAVED = {"mediaman.watch.quality": "1080p-8000"}


def test_a_file_nothing_can_play_still_shows_the_original_row_with_why_it_cannot_show_it(markup):
    out = run(markup, "cannot_menu", saved=_SAVED)
    assert out["rows"] == ["OriginalDolby Vision 5 · this browser can’t show it"]
    # Nothing here can be chosen; the note says why.
    assert out["pickable"] == 0
    assert "Plex can’t convert it" in out["notes"][0]
    # Where Plex gives no reason, no row stands for it.
    out = run(markup, "cannot_menu", saved=_SAVED, plays="unplayable")
    assert out["rows"] == []


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("unplayable_dolby_vision_5", "Its Dolby Vision picture can’t play in this browser"),
        ("unplayable", "Plex can’t play this file."),
    ],
)
def test_a_file_that_cannot_play_shows_the_swap_card_with_one_button_and_no_question(
    markup, code, reason
):
    out = run(markup, "another_copy", saved=_SAVED, plays=code)
    offered = out["offered"]
    assert offered["title"] == "This file can’t play here"
    assert reason in offered["lines"][0]
    assert offered["buttons"] == ["Get another copy", "Back"]
    # The card has the words; the message's own title is out of the way.
    assert offered["ownTitle"] is True
    assert out["asked"]["posts"] == 1 and out["asked"]["confirms"] == 0
    assert out["asked"]["shown"]["steps"] == ["now", "next", "next"]


def test_a_converted_stream_that_replaced_the_original_and_fails_too_offers_another_copy(markup):
    out = run(
        markup, "original_left_and_converted_fails", saved={"mediaman.watch.quality": "original"}
    )
    card = out["card"]
    assert card is not None
    assert card["title"] == "This file can’t play here"
    assert card["lines"] == ["The original didn’t play here, and neither did a converted copy."]
    assert out["retry"] is False


def test_a_converted_stream_that_replaced_a_restarted_original_gets_a_restart_before_the_card(
    markup,
):
    out = run(markup, "converted_after_restart_fails", saved={"mediaman.watch.quality": "original"})
    assert out["first"]["card"] is None
    assert out["second"]["starts"] > out["first"]["starts"]
    assert out["second"]["card"] is None
    assert out["third"] is not None


def test_the_swap_card_follows_the_server_to_the_new_copy_and_play_starts_the_title_again(markup):
    out = run(markup, "another_copy", saved=_SAVED)
    assert out["downloading"]["steps"] == ["done", "now", "next"]
    assert out["done"]["title"] == "Another copy is ready"
    assert out["done"]["buttons"] == ["Play", "Back"]
    assert out["restarted"] == 1


def test_a_swap_already_under_way_shows_its_steps_when_the_card_opens_and_asks_for_nothing(markup):
    out = run(markup, "another_copy_is", saved=_SAVED)
    assert out["shown"]["steps"] == ["done", "now", "next"] and out["posts"] == 0


def test_a_swap_done_already_is_offered_again_when_the_file_cannot_play_still(markup):
    out = run(markup, "another_copy_again", saved=_SAVED)
    assert out["buttons"] == ["Get another copy", "Back"]
    assert "didn’t play here either" in out["lines"][0]


def test_a_title_the_engine_does_not_have_shows_that_in_place_of_the_swap(markup):
    out = run(markup, "another_copy_is", saved=_SAVED, plays="not_in_arr")
    assert out["shown"]["title"] == "This can’t be swapped"
    assert "engine doesn’t have this film" in out["shown"]["lines"][0]
    assert out["shown"]["buttons"] == ["Back"]


def test_back_on_the_swap_card_leaves_the_player(markup):
    assert run(markup, "another_copy_back", saved=_SAVED)["href"] == "/watch/show/77"


@pytest.mark.parametrize("way", ["cast", "air"])
def test_a_tv_of_the_browsers_own_keeps_the_signs_and_songs_original_turned_off_here(markup, way):
    out = run(markup, "away_signs_ask", saved={"mediaman.watch.quality": None}, plays=way)
    assert out == {"here": "off", "tv": [None]}


@pytest.mark.parametrize(("has", "casts"), [("not", [None, "71"]), ("had", [None])])
def test_a_subtitle_waiting_on_a_start_reaches_the_chromecast_chosen_before_it_answered(
    markup, has, casts
):
    out = run(markup, "away_pick_while_starting", plays=has)
    assert out == {"kept": [{"audio": "62"}, {"subtitle": "71"}], "casts": casts}


def test_original_picked_turns_off_burned_signs_and_songs_for_this_play_and_says_how_to_have_them(
    markup,
):
    out = run(markup, "original_forced_off", saved={"mediaman.watch.quality": None})
    assert out["before"] == ["Original turns off the Signs & songs subtitles."]
    # Off for this play alone: nothing is kept for the show.
    assert out["puts"] == []
    assert out["starts"] == [["original", None], ["original", "off"]]
    assert out["back"] == [["1080p-8000", None]]
    assert out["notes"] == [
        "Signs & songs subtitles are off with Original; turn them on for 1080p."
    ]
    # The default quality is not changed by it.
    assert out["saved"] == "original"


def test_an_audio_change_with_original_keeps_its_signs_and_songs_off_and_plays(markup):
    out = run(markup, "original_forced_off_audio", saved={"mediaman.watch.quality": None})
    assert out["errors"] == []
    assert out["starts"] == [["original", "off"]]


def test_a_subtitle_picked_after_an_audio_change_with_original_ends_the_off_for_this_play(markup):
    out = run(markup, "original_forced_off_audio", saved={"mediaman.watch.quality": None})
    assert out["subtitlePicked"] and all(sub is None for _, sub in out["subtitlePicked"])


@pytest.mark.parametrize(
    ("presses", "plays", "label"), [("once", 0, "Play"), ("twice", 1, "Pause")]
)
def test_a_press_while_the_first_start_spins_is_how_the_video_starts(markup, presses, plays, label):
    out = run(markup, "first_pause", plays=presses)
    assert (out["plays"], out["label"]) == (plays, label)


def test_chapter_pictures_asked_while_the_stream_restarts_come_from_the_new_stream(markup):
    urls = run(markup, "chapter_pictures_restart")
    assert urls and all("/stream/a" in u and "/stream/a1/" not in u for u in urls)


def test_chapter_pictures_asked_while_the_video_goes_to_a_cast_come_from_the_cast_s_stream(markup):
    out = elsewhere(markup, "away_chapter_pictures", "cast")
    assert out["pics"]
    assert all(f"/stream/{out['stream']}/" in url for url in out["pics"])


def test_an_episode_played_in_place_reuses_the_drawn_subtitles_track(markup, season):
    tracks = run(markup, "drawn_next_in_place", pages=season)
    assert tracks == [["English", "showing"]]


def test_the_last_episode_s_original_refusal_is_not_kept_for_the_next(markup, season):
    out = run(markup, "refusal_next_in_place", pages=season)
    assert not any("subtitles" in note for note in out["notes"])
    # The sort this browser failed to play stays kept as failing.
    assert out["failed"] == "hevc-ts@0"


def test_a_failed_change_of_tracks_starts_nothing_once_a_quality_was_picked_meanwhile(markup):
    out = run(markup, "track_failure_then_quality")
    assert out["after"] == out["before"]


def test_what_follows_is_asked_for_once_while_its_request_is_under_way(pending_next):
    assert run(pending_next, "next_pending_once") == 1


def test_segments_that_keep_failing_say_the_video_stopped_loading_and_keep_trying(markup):
    out = run(markup, "segments_stopped")
    assert 13000 <= out["cardAt"] <= 17000
    assert out["message"] == STOPPED
    assert out["notice"] is None
    assert out["later"]["message"] == out["message"]
    assert out["later"]["loads"] > out["loads"]
    assert out["back"] is None


def test_the_stopped_loading_card_stays_while_segments_go_on_failing_and_the_server_answers(
    markup,
):
    out = run(markup, "segments_stopped_long")
    assert out["cardAt"] is not None
    assert (out["hidden"], out["noticed"]) == ([], [])
    assert out["later"]["message"] == STOPPED
    assert out["later"]["loads"] > out["loads"]
    assert out["back"] is None


@pytest.mark.parametrize("what", ["pause", "nudge"])
def test_the_stopped_loading_card_stays_through_a_system_pause_or_a_stall_nudge(markup, what):
    out = run(markup, "session_stopped_card", plays=what)
    assert (out["before"], out["after"]) == (STOPPED, STOPPED)
    assert out["back"] is None


def test_chapter_pictures_gone_with_the_stream_they_were_asked_of_are_asked_again(markup):
    out = run(markup, "chapter_picture_gone_in_restart")
    assert out["old"] and out["stale"] == 0
    assert set(out["old"]) <= set(out["fresh"])


def test_audio_and_subtitles_open_where_the_phone_turns_away_from_close_with_focus_on_the_shown_button(
    markup,
):
    out = run(markup, "chooser_turned_away", saved=_SAVED)
    assert out == {"open": False, "expanded": ["false", "false"], "html": False, "focus": True}


def test_a_film_cast_from_the_player_changes_a_text_subtitle_on_the_tv_as_it_plays(markup):
    out = run(markup, "away_cast_text")
    assert out["given"] == [["71", "72"], [], 2]
    assert out["shown"] == ["71"]
    assert (out["starts"], out["loads"]) == (1, 0)
    assert out["kept"] == ["71", "71"]
    assert any("English subtitles" in text for text in out["said"])
    # The stream stopped by the next change is the one that played.
    assert out["stopped"].endswith("/burned/stop")


def test_a_track_saved_while_a_chromecast_starts_does_not_start_the_video_here_again(markup):
    assert run(markup, "away_track_saved_while_starting") == {"again": 0, "away": True}


def test_the_players_own_sheet_says_what_a_change_restarts_while_casting(markup):
    assert "Another audio track restarts the picture" in run(markup, "away_cast_sheet")
