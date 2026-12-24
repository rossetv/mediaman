"""The TV app's shell (static/js/tv/) run beside the real tv.js, under node, against a fake TV browser."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.helpers.assets import loaded_files
from tests.helpers.node_batch import run_node
from tests.unit.web._css import rules, style

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"
STATIC = Path(__file__).resolve().parents[3] / "src/mediaman/web/static"
TEMPLATE = STATIC.parent / "templates" / "tv.html"
APP_JS = sorted((STATIC / "js/tv").glob("*.js"))


def _run(scenario: str, *args: str):
    result = run_node(
        HARNESS, "app", scenario, *args, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


#: The pages' own files the TV loads too: they are held to the same floor.
SHARED_JS = ["js/core/reach.js", "js/downloads/say.js", "js/title/words.js"]


def test_every_file_of_the_app_is_es5() -> None:
    out = _run("es5")
    assert out == dict.fromkeys(_run("files"), "ES5")
    assert set(SHARED_JS) <= set(out)


def test_the_app_uses_nothing_an_old_tv_browser_lacks() -> None:
    for f in [*APP_JS, *(STATIC / name for name in SHARED_JS)]:
        js = f.read_text()
        for new in (
            r"\bfetch\(",
            r"\bPromise\b",
            r"\.(closest|dataset|forEach|includes|matches|startsWith|endsWith|append|prepend)\b",
            r"\b(Object\.(assign|entries|values)|Array\.from|URLSearchParams|AbortController)\b",
        ):
            assert not re.search(new, js), (f.name, new)


def test_tv_html_loads_every_app_file_after_tv_js_with_no_inline_script_or_style() -> None:
    html = TEMPLATE.read_text()
    loaded = _run("files")
    assert sorted(loaded) == sorted([*SHARED_JS, *(f"js/tv/{f.name}" for f in APP_JS)])
    assert loaded[:4] == [
        "js/core/reach.js",
        "js/tv/api.js",
        "js/tv/focus.js",
        "js/tv/shell.js",
    ]
    # The words are there before the screen that says them.
    assert [loaded.index(js) for js in [*SHARED_JS, "js/tv/title.js"]] == sorted(
        loaded.index(js) for js in [*SHARED_JS, "js/tv/title.js"]
    )
    files = loaded_files(html)
    assert [f for f in files if f.endswith(".js")] == [loaded[0], "js/tv.js", *loaded[1:]]
    sheets = ("tv", "tv-app", "tv-rows", "tv-title", "tv-search", "tv-people")
    assert [f for f in files if f.endswith(".css")] == [f"css/{css}.css" for css in sheets]
    assert "style=" not in html and not re.search(r"<script(?![^>]*\ssrc=)[^>]*>", html)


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


def test_the_app_css_keeps_the_tv_floor() -> None:
    css = re.sub(r"/\*.*?\*/", "", (STATIC / "css/tv-app.css").read_text(), flags=re.S)
    assert not re.search(r"grid|(?<![\w-])(gap|inset)\s*:|rgba?\([^)]*/", css)
    # Custom properties only where the browser knows them, after literals that stand without.
    tokens, plain = _apart(css, "@supports (--a: 0)")
    assert "var(" in tokens and "var(" not in plain
    assert "backdrop-filter" not in css  # weak TVs cannot afford blur over rows
    still, _ = _apart(css, "@media (prefers-reduced-motion: reduce)")
    assert re.search(r"\.is-f[^{]*\{[^}]*transform: none", still)


def test_the_app_opens_over_the_idle_screen_only_after_tv_js_has_polled() -> None:
    out = _run("opens")
    assert out["before"] == {"up": False, "sent": ["poll"]}
    assert (out["up"], out["top"], out["focused"]) == (True, "home", "h1")
    # tv.js's own idle screen beneath can take no focus.
    assert "is-app" in out["hidesTv"]
    assert out["sent"] == ["poll", "app/home"]


def test_a_poll_in_before_the_page_has_loaded_never_shows_the_idle_screen_under_the_app() -> None:
    out = _run("pollBeforeParsed")
    assert out["before"]["up"] is False and "is ready" not in out["before"]["said"]
    assert out["up"] is True


def test_a_poll_in_before_the_page_has_loaded_shows_the_idle_screen_where_no_app_opens() -> None:
    out = _run("pollBeforeParsed", "none")
    assert "is ready" not in out["before"]["said"]
    assert out["up"] is False and "Living room is ready" in out["said"]


def test_with_no_home_screen_the_tv_keeps_its_idle_screen() -> None:
    out = _run("noHome")
    assert out["up"] == "tva" and "Living room is ready" in out["said"]


def test_a_film_to_pick_up_comes_before_who_is_watching_and_home() -> None:
    out = _run("coldOrder")
    assert out["during"] == {"up": False, "log": []}
    assert (out["up"], out["log"]) == (True, ["cold", "home"])
    assert out["firstSent"] == "poll" and out["askBeforeHome"]


def test_an_app_that_keeps_throwing_hands_the_tv_back_to_tv_js_which_polls_on() -> None:
    out = _run("broken")
    # Under the limit the app holds the keys: tv.js's buttons beneath are not pressed.
    assert out["twice"] == {"up": True, "codes": 0}
    assert out["up"] is False
    assert out["codes"] == 1
    assert out["pollsGoOn"] and out["loads"]


def test_a_browser_below_the_floor_keeps_todays_screens() -> None:
    assert _run("floor") == {"up": False, "codes": 1, "errors": []}


def test_focus_moves_in_a_row_between_rows_remembers_its_place_and_takes_a_held_key_once_a_frame() -> (
    None
):
    # Right; down lands under it; right; up lands where the row was left; up reaches the top bar's lit tab;
    # then three presses inside one frame move once.
    assert _run("focus") == ["h1", "h2", "k2", "k3", "h2", "tva-home", "h3"]


def test_a_sideways_wheel_turn_moves_the_focus_left_or_right_by_its_larger_axis() -> None:
    # Right, Left, an old browser's Right, a Right with a slight vertical drift, then a Down.
    assert _run("wheelSideways") == ["h1", "h2", "h1", "h2", "h3", "k3"]


def test_the_pointer_focuses_what_it_moves_over_and_the_wheel_steps_once_a_notch() -> None:
    out = _run("pointer")
    assert out == {
        "hovered": "h3",
        "still": "h2",
        "moved": "h3",
        "wheeled": "k3",
        "flung": "k3",
        "after": "h3",
    }


def test_back_goes_up_one_level_through_history_and_home_asks_before_leaving() -> None:
    out = _run("back")
    assert out["pushed"] == {"top": "detail", "entries": 2, "log": ["home", "detail r9"]}
    # The key only asks history to go back: the screen moves as popstate comes, once.
    assert out["pressed"] == {"top": "detail", "backs": 1}
    assert out["popped"] == {"top": "home", "entries": 1, "focused": "h2"}
    assert out["asked"]["top"] == "home" and out["asked"]["dialog"].startswith("Leave mediaman?")
    assert (out["asked"]["entries"], out["asked"]["focused"]) == (2, "Stay")
    assert out["stayed"] == {"dialog": False, "entries": 1, "focused": "h2", "up": True}
    assert out["left"]["up"] is False and "is-app" not in out["left"]["html"]
    assert "Living room is ready" in out["left"]["said"]
    assert out["errors"] == []


@pytest.mark.parametrize(
    ("age", "top", "focused", "entries", "log"),
    [
        ("30000", "detail", "d2", 2, ["home", "detail r9"]),
        ("61000", "home", "h1", 1, ["cold", "home"]),
    ],
)
def test_a_reload_opens_again_on_the_same_screen_within_a_minute(
    age, top, focused, entries, log
) -> None:
    out = _run("restore", age)
    assert out["marker"]["route"] == [
        {"name": "home", "args": {}},
        {"name": "detail", "args": {"ref": "r9"}},
    ]
    # One history entry per level, pushed again; and no question of who watches on a reload.
    assert (out["top"], out["focused"], out["entries"], out["log"]) == (top, focused, entries, log)
    assert out["kept"] is None


def test_a_reload_on_who_is_watching_keeps_no_route_and_opens_cold() -> None:
    assert _run("keepWho") == {"top": "who", "kept": None}


@pytest.mark.parametrize(
    ("people", "top", "picks"), [("two", "who", ["amy", "bob"]), ("one", "home", [])]
)
def test_a_kept_route_on_who_is_watching_opens_on_its_faces_never_an_empty_screen(
    people, top, picks
) -> None:
    out = _run("restoreWho", people)
    assert (out["top"], out["picks"], out["focused"], out["errors"]) == (top, picks, True, [])


def test_a_reload_onto_home_with_nobody_watching_any_more_asks_who_is_watching() -> None:
    out = _run("restoreGone")
    assert (out["top"], out["picks"], out["focused"], out["errors"]) == (
        "who",
        ["bob", "cy"],
        True,
        [],
    )


def test_a_film_takes_the_tv_over_the_app_which_is_where_it_was_as_the_film_ends() -> None:
    out = _run("takeover")
    assert out["playing"] == {"up": False, "shown": "load"}
    assert (out["up"], out["top"], out["focused"], out["errors"]) == (True, "detail", "d2", [])


def test_keys_are_known_by_code_first_then_by_name() -> None:
    assert _run("keys") == ["back", "back", "back", "playpause", "playpause", "red", None]


def test_a_field_keeps_delete_escape_and_enter_but_the_remotes_back_still_goes_back() -> None:
    out = _run("typing")
    assert (out["del"], out["esc"], out["enter"], out["backs"]) == (False, False, False, 0)
    assert (out["back"], out["backsAfter"]) == (True, 1)


def test_app_requests_carry_the_token_and_only_a_missing_viewer_goes_to_people() -> None:
    out = _run("api")
    assert out["home"] == {"method": "GET", "token": "tok"}
    assert out["got"] == [404, [409, "viewer_gone"]] and out["sent"] == {"ref": "r1"}
    assert out["log"] == ["home", "gone viewer_gone"]
    # An app route's 404 never unpairs the TV.
    assert out["token"] == "tok" and out["polled"] == "tok"


def test_a_second_ok_while_a_pushed_screen_loads_presses_nothing_until_it_is_ready() -> None:
    out = _run("loading")
    assert out["during"] == {"top": "slow", "backs": 0, "dialog": 0, "focused": None}
    assert out["ready"] == "s1" and out["errors"] == []


def test_ok_pressed_twice_on_a_card_opens_its_screen_and_presses_nothing_on_it() -> None:
    out = _run("doubleOk")
    assert out["soon"] == {"top": "detail", "log": ["home", "detail r9"]}
    # A moment on, OK is a press of its own.
    assert out["later"][-1] == "ok d1"
    # The same where the screen's content came as it was ready.
    assert out["ready"] == {"focused": "s1", "log": ["home", "detail r9", "ok d1"]}
    assert out["last"][-1] == "ok s1" and out["errors"] == []


@pytest.mark.parametrize(("old", "given"), [(False, {"passive": False}), (True, False)])
def test_the_wheel_is_listened_for_as_not_passive_where_the_browser_knows_the_word(
    old: bool, given: object
) -> None:
    out = _run("wheelActive", *(("old",) if old else ()))
    assert out == {"wheel": given, "mousewheel": given}


def test_a_pushed_screen_comes_in_as_the_one_under_fades_fast() -> None:
    out = _run("fade")
    assert out["pushing"] == ["tv-scr is-going", "tv-scr"]
    assert out["after"] == ["tv-scr is-under", "tv-scr"]


def test_a_screen_change_never_waits_on_a_black_screen_with_motion_or_without() -> None:
    assert "opacity .1s" in style(".tv-scr.is-going", "tv-app.css")["transition"]
    for media in (None, "(prefers-reduced-motion: reduce)"):
        assert "opacity .1s" in style(".tv-scr.is-out", "tv-app.css", media)["transition"]
    # The screen coming starts at once: no delay leaves nothing on the screen between the two.
    for _, selectors, decls in rules("tv-app.css"):
        if any(".tv-scr" in s for s in selectors):
            assert "transition-delay" not in decls, selectors


def test_one_webos_back_that_the_browser_also_sends_as_history_back_goes_up_one_level() -> None:
    out = _run("backOnce")
    # One level up, its entry kept, and no question of leaving.
    assert out["once"] == {"top": "home", "entries": 1, "dialog": 0, "focused": "h2"}
    # A press a second later is a press again.
    assert out["again"] == {"top": "home", "dialog": 1} and out["errors"] == []


def test_a_popped_screen_fades_as_the_one_under_comes_and_its_tab_lights_once_it_has_gone() -> None:
    out = _run("popFade")
    assert out["popping"] == {"shelf": ["tv-scr is-back", "tv-scr is-out"], "home": "tva-tab"}
    assert out["home"] == "tva-tab is-on"
    assert style(".tv-scr.is-hid", "tv-app.css") == {
        "opacity": "0",
        "-webkit-transition": "none",
        "transition": "none",
    }


def test_a_press_with_nowhere_to_go_nudges_the_focus_that_way_and_back_over_its_own_look() -> None:
    out = _run("nudge")
    assert out["left"] == {
        "focused": "h1",
        "look": "translate(-12px,0px) matrix(1.06, 0, 0, 1.06, 0, 0)",
    }
    assert out["after"] == ""
    assert out["down"] == {
        "focused": "k1",
        "look": "translate(0px,12px) matrix(1.06, 0, 0, 1.06, 0, 0)",
    }
    assert out["errors"] == []


def test_presses_at_a_rows_end_faster_than_the_glide_back_never_walk_the_item_away() -> None:
    out = _run("nudgeGliding")

    assert set(out["looks"]) == {"translate(-12px,0px) matrix(1.06, 0, 0, 1.06, 0, 0)"}
    assert out["later"] == "translate(-12px,0px) matrix(1.1, 0, 0, 1.1, 0, 0)"


def test_a_direction_held_at_a_rows_end_nudges_once_and_settles_back() -> None:
    out = _run("nudgeHeld")
    assert out["held"] == "translate(-12px,0px) matrix(1.06, 0, 0, 1.06, 0, 0)"
    assert out["after"] == ""


@pytest.mark.parametrize("calm", ["calm", "colour"])
def test_under_reduced_motion_a_press_with_nowhere_to_go_moves_nothing(calm) -> None:
    out = _run("nudge", calm)
    assert (out["left"]["look"], out["down"]["look"]) == ("", "")


def test_the_tv_escapes_markup_and_draws_a_faces_letter_in_one_place() -> None:
    every = [STATIC / "js/tv.js", *APP_JS]
    escapes = [f.name for f in every if "charCodeAt(0) + ';'" in f.read_text()]
    letters = [
        f.name
        for f in every
        for _ in re.finditer(
            r"charAt\(0\)\.toUpperCase\(\)(?!\s*\+\s*\w+\.slice\(1\))", f.read_text()
        )
    ]
    assert (escapes, letters) == (["tv.js"], ["tv.js"])
