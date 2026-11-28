"""Who is watching on the TV app (static/js/tv/people.js, settings.js), run beside the real tv.js
under node against a fake server: the picker on a cold open, the avatar menu, a person who left,
leaving the app and coming back, and Settings."""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.helpers.node_batch import run_node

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
    assert _run("one", "chosen") == {"top": "home", "log": ["home"], "chose": None, "focused": "h1"}


def test_with_one_person_and_nobody_chosen_the_tv_picks_them_and_opens_home_again() -> None:
    out = _run("one", "none")
    assert (out["top"], out["chose"], out["focused"]) == ("home", {"user_id": 1}, "h1")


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


def test_settings_from_the_avatar_menu_takes_the_focus_and_back_returns_it_to_the_avatar() -> None:
    out = _run("settingsFocus")
    assert out["pushed"] == {"top": "settings", "inSettings": True}
    assert out["back"] == {"top": "home", "focused": "tva-me"}


def test_settings_reads_the_persons_switches_and_turns_back_one_that_was_not_saved() -> None:
    out = _run("settings")
    read = out["read"]
    assert (read["top"], read["body"], read["switches"]) == ("settings", {}, ["true", "false"])
    assert "Signed in asamy" in read["said"] and "Unpair this TV" in read["said"]
    assert out["skipped"] == {"body": {"auto_skip": False}, "switches": ["false", "false"]}
    loud = out["loud"]
    assert loud["body"] == {"reduce_loud": True} and loud["switches"] == ["false", "false"]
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
