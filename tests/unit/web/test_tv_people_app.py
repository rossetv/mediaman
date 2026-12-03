"""Who is watching on the TV app (static/js/tv/people.js, settings.js), run beside the real tv.js
under node against a fake server: the picker on a cold open, the avatar menu, a person who left,
leaving the app and coming back, and Settings."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node
from tests.unit.web._css import style

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"
CSS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css/tv-people.css"


def _run(scenario: str, *args: str):
    result = run_node(
        HARNESS, "people", scenario, *args, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_with_two_people_a_cold_open_asks_who_is_watching_on_the_face_picked_last() -> None:
    out = _run("cold")
    asked = out["asked"]
    assert (asked["top"], asked["picks"], asked["focused"]) == ("who", ["amy", "bob"], "bob")
    # Home waits for the answer: nothing is fetched for a person not yet picked.
    assert "app/home" not in asked["sent"]
    assert (out["top"], out["chose"], out["kept"], out["me"]) == ("home", {"user_id": 2}, "2", "B")


def test_with_one_person_paired_a_cold_open_goes_straight_to_home() -> None:
    out = _run("one", "chosen")
    assert out == {
        "top": "home",
        "log": ["home"],
        "chose": None,
        "focused": "h1",
        "asks": ["app/home"],
    }


def test_with_one_person_and_nobody_chosen_the_tv_picks_them_before_it_asks_for_home() -> None:
    out = _run("one", "none")
    assert (out["top"], out["chose"], out["focused"]) == ("home", {"user_id": 1}, "h1")
    # Home asked for with nobody chosen would be refused.
    assert out["asks"] == ["viewer", "app/home"]


def test_one_person_is_picked_before_home_where_the_first_poll_came_before_the_page_loaded() -> (
    None
):
    out = _run("oneLate")
    assert out["asks"] == ["viewer", "app/home"]
    assert (out["top"], out["chose"], out["errors"]) == ("home", {"user_id": 1}, [])


@pytest.mark.parametrize("late", ["", "late"])
def test_one_person_being_picked_shows_the_splash_and_no_bare_top_bar_until_home(
    late: str,
) -> None:
    out = _run("oneSlow", late)
    assert out["during"] == {"up": True, "top": "wait", "splash": True, "bar": False}
    assert out["after"] == {"up": True, "top": "home", "splash": False, "bar": True}


def test_one_person_who_cannot_be_picked_is_told_and_try_again_picks_them() -> None:
    out = _run("oneFails")
    shown = out["shown"]
    assert shown["top"] != "home" and "amy" in shown["said"] and "profile" in shown["said"]
    assert "Home didn’t load" not in shown["said"] and shown["asks"] == 0
    assert (shown["focused"], shown["toast"]) == ("Try again", "")
    assert out["top"] == "home"
    assert out["chose"] == [{"user_id": 1}, {"user_id": 1}]
    assert out["errors"] == []


def test_back_on_the_profile_error_asks_to_leave() -> None:
    out = _run("unpickedBack")
    assert out["top"] == "unpicked" and out["dialog"].startswith("Leave mediaman?")


def test_try_again_while_another_choice_fails_ends_on_the_profile_error_not_the_splash() -> None:
    out = _run("unpickedOverlap")
    assert out["during"] == "wait"
    assert (out["top"], out["focused"], out["errors"]) == ("unpicked", "Try again", [])


@pytest.mark.parametrize(("who", "top"), [("one", "home"), ("two", "who")])
def test_a_reload_while_the_splash_waits_opens_cold_not_on_the_splash(who: str, top: str) -> None:
    out = _run("waitReload", who)
    assert (out["top"], out["errors"]) == (top, [])


def test_a_reload_on_the_profile_error_chooses_the_one_person_again() -> None:
    out = _run("unpickedReload")
    assert (out["top"], out["chose"], out["errors"]) == ("home", [{"user_id": 1}], [])


def test_a_tv_that_went_straight_to_home_asks_for_home_alongside_its_first_poll() -> None:
    out = _run("early", "hinted")
    assert out["before"] == ["poll", "app/home"]
    # The answer that came early is the one Home is drawn from.
    assert (out["top"], out["homes"], out["hint"]) == ("home", 1, "1")


def test_a_tv_with_no_word_of_going_straight_to_home_waits_for_the_poll_and_learns_it() -> None:
    out = _run("early")
    assert out["before"] == ["poll"]
    assert (out["top"], out["homes"], out["hint"]) == ("home", 1, "1")


def test_a_reload_within_a_minute_opens_where_it_was_without_asking_who_is_watching() -> None:
    assert _run("reload") == {"top": "home", "picks": []}


def test_when_the_chosen_person_leaves_the_tv_the_picker_shows_who_is_left() -> None:
    out = _run("gone", "two")
    assert (out["top"], out["picks"]) == ("who", ["bob", "cy"])


def test_when_one_person_is_left_after_the_chosen_one_goes_the_tv_picks_them_once() -> None:
    out = _run("gone", "one")
    assert out["top"] == "home"
    # The cold pick of amy, then bob, once for the two refusals that came together.
    assert out["chose"] == [1, 2] and out["mes"] == 2


def test_a_person_pairing_from_a_phone_joins_the_picker_while_it_is_up() -> None:
    assert _run("joins") == {"before": ["amy", "bob"], "after": ["amy", "bob", "cy"]}


def test_the_avatar_menu_lists_the_others_then_settings_leave_and_unpair_and_switches_person() -> (
    None
):
    out = _run("menu")
    assert out["items"] == ["bob", "cy", "Settings", "Leave the app", "Unpair this TV"]
    assert out["focused"] == "bob"
    assert (out["chose"], out["top"], out["menu"]) == ({"user_id": 3}, "home", [])
    # The name is escaped into the toast.
    assert out["toast"] == "Watching as <b>cy</b>"


def test_leaving_the_app_is_kept_across_a_reload_and_up_brings_it_back() -> None:
    out = _run("leave")
    assert out["left"] == {"up": False, "kept": "1", "hint": "tvp-in on"}
    reloaded = out["reloaded"]
    assert reloaded["up"] is False and reloaded["hint"] == "tvp-in on"
    assert "Living room is ready" in reloaded["said"]
    # The way back fades as the screen rests, and a key shows it again.
    assert (out["faded"], out["woken"]) == ("tvp-in", "tvp-in on")
    assert (out["up"], out["top"], out["kept"]) == (True, "home", None)


def test_switch_person_from_settings_starts_on_who_is_watching_and_shows_the_face_picked() -> None:
    out = _run("switchFromSettings")
    # bob was picked last on this TV, but a phone has since chosen amy.
    assert out["started"] == "amy"
    assert (out["top"], out["me"]) == ("home", "B")
    assert out["label"].startswith("Watching as bob")


def test_the_face_picked_after_the_watcher_is_removed_shows_in_the_top_bar() -> None:
    assert _run("pickedAfterRemoval") == {"top": "who", "after": "home", "me": "B"}


def test_the_avatar_draws_nobody_from_one_set_of_rules() -> None:
    drawn = {
        sheet.name
        for sheet in CSS.parent.glob("tv*.css")
        if re.search(
            r"\.tva-me[^{,]*:before", re.sub(r"/\*.*?\*/", "", sheet.read_text(), flags=re.S)
        )
    }
    assert drawn == {"tv-app.css"}


def test_settings_from_the_avatar_menu_takes_the_focus_and_back_returns_it_to_the_avatar() -> None:
    out = _run("settingsFocus")
    assert out["pushed"] == {"top": "settings", "inSettings": True}
    assert out["back"] == {"top": "home", "focused": "tva-me"}


def test_settings_reads_the_persons_switches_and_turns_back_one_that_was_not_saved() -> None:
    out = _run("settings")
    read = out["read"]
    assert (read["top"], read["body"], read["switches"]) == (
        "settings",
        {},
        ["true", "false", "true"],
    )
    assert "Signed in asamy" in read["said"] and "Unpair this TV" in read["said"]
    assert out["skipped"] == {"body": {"auto_skip": False}, "switches": ["false", "false", "true"]}
    loud = out["loud"]
    assert loud["body"] == {"reduce_loud": True} and loud["switches"] == ["false", "false", "true"]
    assert loud["toast"]


def _apart(css: str, head: str) -> tuple[str, str]:
    """What lies inside every at-rule starting with `head`, braces balanced, and what lies outside."""
    inside, outside, at = "", "", 0
    for m in re.finditer(re.escape(head), css):
        depth, i = 0, css.index("{", m.start())
        for j in range(i, len(css)):
            depth += {"{": 1, "}": -1}.get(css[j], 0)
            if depth == 0:
                inside += css[i : j + 1]
                outside += css[at : m.start()]
                at = j + 1
                break
    return inside, outside + css[at:]


def test_the_people_css_keeps_the_tv_floor() -> None:
    css = re.sub(r"/\*.*?\*/", "", CSS.read_text(), flags=re.S)
    assert not re.search(r"grid|(?<![\w-])(gap|inset)\s*:|rgba?\([^)]*/", css)
    tokens, plain = _apart(css, "@supports (--a: 0)")
    assert "var(" in tokens and "var(" not in plain
    blur, plain = _apart(css, "@supports ((-webkit-backdrop-filter")
    assert "backdrop-filter:" in blur and "backdrop-filter" not in plain
    assert not re.search(r"transition[^;]*box-shadow", css)


def test_settings_opened_by_a_reload_says_who_is_signed_in_once_the_tv_knows() -> None:
    out = _run("settingsReload", "two")
    assert (out["top"], out["name"], out["faces"]) == ("settings", "amy", 1)
    assert out["playback"] == "Playback for amy" and out["swap"] is True
    # The heading's capitals are not forced on the name: it is written as the person wrote it.
    assert out["own"] == ["amy"] and style(".tvs-h-n", "tv-people.css")["text-transform"] == "none"


def test_settings_opens_on_switch_person_and_a_flipped_switch_keeps_the_focus_ring() -> None:
    assert _run("settingsKeys") == {"first": "Switch person", "ringed": True}


def test_the_top_bar_follows_who_me_says_is_watching_without_waiting_for_a_poll() -> None:
    assert _run("chosenElsewhere") == {"before": "A", "after": "B"}


def test_with_one_person_paired_settings_offers_no_switch_person() -> None:
    assert _run("settingsReload", "one")["swap"] is False


def test_the_top_bar_shows_nobodys_face_while_the_picker_asks_who_is_watching() -> None:
    out = _run("anon")
    assert out["asked"] == {"anon": True, "text": ""}
    assert out["chosen"] == {"anon": False, "text": "A"}
    assert out["again"] == {"anon": True, "text": ""}


def test_when_the_person_watching_is_removed_a_toast_says_so_and_who_watches_now() -> None:
    one = _run("removed", "one")
    assert one["top"] == "home"
    assert one["toast"] == "<b>amy</b> is no longer on this TV. <b>bob</b> is watching now."
    two = _run("removed", "two")
    assert (two["top"], two["toast"]) == ("who", "<b>amy</b> is no longer on this TV.")


def test_who_is_watching_keeps_the_focus_off_the_top_bar_so_up_then_ok_still_picks() -> None:
    out = _run("whoAlone")
    assert out["up"] == {"focused": "bob", "bar": "tva-bar is-root is-alone"}
    assert (out["top"], out["chose"], out["bar"]) == ("home", {"user_id": 2}, "tva-bar is-root")
    hidden = style(".tva-bar.is-alone .tva-tabs", "tv-app.css")
    assert hidden["visibility"] == "hidden"


def test_settings_moves_within_a_column_and_crosses_to_the_row_level_with_the_focus() -> None:
    out = _run("settingsColumns")
    # Down at the foot of the left column stays there, not on the right column's top.
    assert out["down"].startswith("Reduce loud sounds")
    assert (out["right"], out["next"], out["end"], out["left"]) == (
        "Leave the app",
        "Unpair this TV",
        "Unpair this TV",
        "Leave the app",
    )
    assert out["cross"].startswith("Skip intros")
    # Up from the right column's top goes to the top bar, not across to the left column.
    assert out["up"] == "Home"
    # Down from the right column's foot goes to the left column's row below it.
    assert out["below"].startswith("Reduce loud") and out["belowUnpair"].startswith("Reduce loud")


def test_settings_never_lands_on_unpair_by_where_the_focus_came_from_and_crossing_back_returns() -> (
    None
):
    out = _run("settingsSafe")
    assert (out["down"], out["right"]) == ("Leave the app", "Leave the app")
    assert out["back"].startswith("Reduce loud")
    assert out["left"].startswith("Reduce loud") and out["again"].startswith("HDR and surround")


def test_the_faded_hint_comes_back_for_a_pointer_that_travels_not_one_that_drifts() -> None:
    assert _run("hintDrift") == {"faded": "tvp-in", "drifted": ["tvp-in"], "moved": "tvp-in on"}
