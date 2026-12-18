"""nav.js run under node against a fake DOM: the profile menu and its phone sheet."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

HARNESS = Path(__file__).parent / "js" / "nav_harness.js"
NAV_CSS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css/_nav.css"


def _run(scenario: str, **opts) -> dict:
    result = subprocess.run(
        ["node", str(HARNESS), scenario, json.dumps(opts)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_avatar_opens_the_menu_on_its_first_item_and_closes_it_again() -> None:
    out = _run("toggle")
    assert out["opened"] == {
        "open": True,
        "expanded": "true",
        "focused": "account",
        "inert": ["dl-pop", "already-inert"],
    }
    assert out["closed"] == {"open": False, "expanded": "false", "focused": "button"}


def test_arrows_home_and_end_move_round_the_menu_and_escape_returns_focus() -> None:
    out = _run("keys")
    assert out["trail"] == [
        "account",
        "settings",
        "logout",
        "account",
        "logout",
        "account",
        "logout",
    ]
    assert out["open"] is False
    assert out["focused"] == "button"
    # the page's own Escape, such as closing a title, must not act as well
    assert out["escStopped"] is True


def test_an_escape_a_layer_over_the_menu_took_leaves_the_menu_open() -> None:
    # one press closes one layer; the next is the menu's, and marked so none under it acts
    assert _run("escapeTaken") == {"taken": True, "own": False, "marked": True}


def test_arrow_up_on_the_avatar_opens_the_menu_at_its_last_item() -> None:
    assert _run("upOpensAtTheEnd") == {"focused": "logout"}


def test_the_space_bar_follows_a_menu_link_instead_of_scrolling_the_page() -> None:
    assert _run("space") == {"clicks": 1, "prevented": True}


def test_tab_closes_the_menu_and_goes_on_from_the_avatar() -> None:
    assert _run("tab") == {"open": False, "focused": "button", "prevented": False}


def test_the_skip_link_pressed_again_on_the_same_address_scrolls_to_the_content() -> None:
    out = _run("skip")
    # the first press is the browser's own: it sets the address, moves focus and scrolls
    assert out["first"] == {"prevented": False, "scrolled": 0, "focused": "elsewhere"}
    assert out["again"] == {"prevented": True, "scrolled": 1, "focused": "main-content"}
    # a new tab, a middle click and an address that differs are left to the browser
    assert out["ctrl"] == out["middle"] == out["otherAddress"] == out["first"]


def test_a_press_outside_focus_leaving_back_and_a_followed_link_close_the_menu() -> None:
    assert _run("leaving") == {
        "press": False,
        "focus": False,
        "inside": True,
        "back": False,
        "link": False,
    }


def test_the_phone_sheet_holds_the_page_still_and_out_of_reach_until_it_closes() -> None:
    out = _run("sheet")
    assert out["held"] == {
        "inert": ["top", "dl-pop", "main", "already-inert"],
        "scrolls": False,
        "focused": "account",
    }
    assert out["freed"] == {
        "open": False,
        "inert": ["profile-menu", "dl-pop", "already-inert"],
        "scrolls": True,
        "focused": "button",
    }


def test_a_dialog_over_the_phone_sheet_keeps_the_page_out_of_reach_as_the_sheet_closes() -> None:
    assert _run("dialogOverSheet") == {
        "over": {
            "open": False,
            "inert": ["top", "profile-menu", "dl-pop", "main", "already-inert"],
        },
        "freed": ["dl-pop", "already-inert"],
    }


def test_the_phone_sheet_has_a_button_that_closes_it() -> None:
    assert _run("closeButton") == {
        "open": False,
        "inert": ["profile-menu", "dl-pop", "already-inert"],
        "scrolls": True,
        "focused": "button",
    }


def test_giving_the_focus_back_to_a_button_in_the_bar_never_scrolls_the_page() -> None:
    assert _run("focusBack") == {
        key: [True] for key in ("escape", "tab", "close", "button", "resize")
    }


def test_outgrowing_the_phone_layout_closes_the_sheet_and_gives_the_avatar_the_focus() -> None:
    assert _run("resize") == {
        "open": False,
        "inert": ["profile-menu", "dl-pop", "already-inert"],
        "scrolls": True,
        "focused": "button",
    }


def test_a_closed_menu_is_inert_while_it_fades_and_reopening_undoes_it_at_once() -> None:
    assert _run("fade") == {
        "fresh": False,
        "opened": False,
        "closed": {"inert": True, "focused": "button"},
        "reopened": {"inert": False, "focused": "account"},
        "sheet": {"inert": True, "focused": "button"},
    }


def test_a_changed_avatar_takes_the_old_one_s_place_once_loaded_and_the_last_change_wins() -> None:
    assert _run("avatar") == {
        "loading": [None, None],
        "stale": [None, None],
        "shown": ["/new", "/new"],
        "initials": "",
    }


def test_a_changed_avatar_is_asked_for_at_the_size_each_place_draws_it() -> None:
    assert _run("avatarSizes") == {
        "ours": ["/api/avatars/1?v=x&s=96", "/api/avatars/1?v=x&s=224"],
        "bare": ["/api/avatars/1?s=96", "/api/avatars/1?s=224"],
        "stock": ["/static/avatars/avatar-01.svg"] * 2,
    }


def test_with_reduced_motion_nothing_in_the_menu_is_still_hidden_when_it_takes_the_focus() -> None:
    reduce = NAV_CSS.read_text().split("(prefers-reduced-motion: reduce) {")[1].split("\n}")[0]
    still = [
        head
        for head, body in re.findall(r"([^{}]+)\{([^}]*)\}", reduce)
        if "transition: none" in body
    ]
    assert any(".profile-menu *" in head for head in still)


def test_on_watch_the_profile_button_opens_the_pane_and_never_the_menu() -> None:
    assert _run("onWatch") == {
        "went": ["profile"],
        "open": False,
        "arrowed": False,
        "popup": "dialog",
        "controls": "you",
    }


def test_where_nothing_tells_of_downloads_the_menu_works_without_them() -> None:
    assert _run("noDownloads") == {"open": True, "name": "Profile menu, robin"}


def test_the_brand_takes_its_island_once_the_page_has_moved_under_the_bar() -> None:
    assert _run("scrolled") == {"rest": False, "down": True, "nudged": False, "back": False}


def test_the_second_tap_of_a_double_tap_on_the_picture_presses_nothing_in_the_sheet() -> None:
    assert _run("doubleTap") == {
        "quick": True,
        "slow": False,
        "key": False,
        "desktop": False,
        "open": True,
    }


def test_the_phone_sheet_stands_clear_of_the_home_bar_and_the_top_of_the_screen() -> None:
    sheet = (
        NAV_CSS.read_text()
        .split("/* Phones: a bottom sheet", 1)[1]
        .split("@media (prefers-reduced-motion", 1)[0]
    )
    menu = re.search(r"\.profile-menu \{[^}]*\}", sheet).group(0)  # type: ignore[union-attr]
    assert "padding: 0;" in menu
    panel = re.search(r"\.profile-panel \{[^}]*\}", sheet).group(0)  # type: ignore[union-attr]
    assert "padding: 8px 12px max(8px, env(safe-area-inset-bottom, 0px))" in panel
    assert "max-height: calc(100dvh - 24px)" in panel


def test_the_handle_drags_the_sheet_shut_or_lets_it_spring_back() -> None:
    out = _run("drag")
    assert out["far"]["follow"] == ["translateY(30px)", "translateY(120px)"]
    assert (out["far"]["open"], out["far"]["transform"]) == (False, "translateY(100%)")
    assert (out["short"]["open"], out["short"]["transform"]) == (True, "")
    # slow and under the distance
    assert (out["slow"]["open"], out["slow"]["transform"]) == (True, "")
    assert (out["upward"]["open"], out["upward"]["follow"]) == (True, ["translateY(0px)"])
    # reduced motion shuts it without the slide, from where it was let go
    assert (out["still"]["open"], out["still"]["transform"]) == (False, "translateY(120px)")


def test_a_short_quick_flick_shuts_the_sheet_even_after_a_pause() -> None:
    assert _run("drag")["flick"]["open"] is False


def test_each_opening_after_a_drag_starts_from_rest_unseen() -> None:
    out = _run("drag")["far"]["reopened"]
    assert out["open"] is True
    # put back with no transition, then the transition returns, and only then does it open
    assert out["log"] == [
        "transition=none",
        "transform=",
        "layout",
        "transition=",
        "open",
    ]


def test_the_handle_strip_is_as_tall_as_a_thumb() -> None:
    sheet = NAV_CSS.read_text().split("/* Phones: a bottom sheet", 1)[1]
    strip = re.search(r"\.profile-handle \{[^}]*\}", sheet).group(0)  # type: ignore[union-attr]
    assert "height: 44px" in strip


def test_a_flick_back_up_keeps_the_sheet_open_however_far_it_was_pulled() -> None:
    out = _run("drag")
    assert (out["back"]["open"], out["back"]["transform"]) == (True, "")
    # a slow release past the distance still shuts it
    assert out["slowFar"]["open"] is False


def test_a_drag_that_loses_its_pointer_springs_back() -> None:
    out = _run("drag")["lost"]
    assert (out["open"], out["transform"], out["after"]) == (True, "", True)


def test_the_page_is_marked_while_the_focus_is_in_the_bar_and_only_then() -> None:
    # in, moved within, left for the page, settled there, left for nothing, in Downloading's head
    assert _run("barFocus") == [True, True, False, False, False, True]


def test_the_chip_shows_only_while_one_of_the_person_s_own_is_on_its_way() -> None:
    out = _run("chip")
    # somebody else's download, or an answer that marks nothing as anybody's, shows no chip
    for off in ("theirsOnly", "readyOnly", "oldAnswer"):
        assert (out[off]["on"], out[off]["tab"]) == (False, -1)
    one = out["one"]
    assert (one["on"], one["kind"], one["tab"], one["fill"]) == (True, "dl", 0, "40")
    # it opens to the chip's own width, so the bar eases aside
    assert one["width"] == "20px"
    assert out["two"]["fill"] == "50"
    assert out["looking"]["kind"] == "look"
    # downloading wins over searching when both are on their way
    assert out["both"]["kind"] == "dl"
    # a queued one is not drawn as begun
    assert (out["queued"]["kind"], out["queued"]["fill"]) == ("dl", "0")


def test_the_chip_s_icon_has_its_words_in_its_label_and_tooltip() -> None:
    out = _run("chip")
    assert out["one"]["title"] == "Downloading Ta, 40%"
    assert out["one"]["label"] == "Downloading Ta, 40%. Your downloads"
    assert out["two"]["title"] == "Downloading 2 of yours, 50%"
    assert out["importing"]["label"] == "Importing Ta. Your downloads"
    assert out["importingTwo"]["title"] == "Importing 2 of yours"
    # Each part is said apart, a share only of what downloads.
    assert out["halfIn"]["title"] == "Downloading Tb, 40%; Ta is importing"
    assert out["inAndQueued"]["title"] == "Importing Ta; Tb is waiting to download"
    assert out["inAndQueuedTwo"]["title"] == "Importing Ta; 2 of yours are waiting to download"
    # One finding another copy is said as its row in the list and every card says it.
    assert out["finding"]["title"] == "Finding another copy of Ta"
    assert out["inAndFinding"]["title"] == "Importing Ta; finding other copies of 2 of yours"
    assert out["queued"]["title"] == "Waiting to download Ta"
    # One that will not import is said apart, and counts toward neither importing nor the share.
    assert out["inAndStuck"]["title"] == "Importing Ta; Tb needs attention"
    assert out["downAndStuck"]["title"] == "Downloading Ta, 40%; Tb needs attention"
    assert out["downAndStuck"]["fill"] == "40"
    assert out["stuck"]["title"] == "Tb needs attention"
    assert out["stuckTwo"]["title"] == "2 of yours need attention"
    assert out["looking"]["title"] == "Searching for Tc, no copy found yet"
    # What still searches is named like every other part: its title, or how many.
    assert out["both"]["title"] == "Downloading Ta, 40%; still searching for Tc"
    assert out["bothMany"]["title"].endswith("; still searching for 2 of yours")
    assert out["theirsOnly"]["label"] is None


def test_the_pill_opens_the_panel_on_its_list_with_the_focus_in_it() -> None:
    out = _run("pop")
    assert out["opened"] == {
        "open": True,
        "inert": False,
        "expanded": "true",
        "focused": "pop-panel",
    }
    # a viewer's panel: only their own
    assert out["panel"] == [["pop-list", False]]


def test_the_panel_closes_on_escape_a_press_outside_and_once_nothing_of_theirs_is_left() -> None:
    out = _run("pop")
    closed = {"open": False, "inert": True, "expanded": "false"}
    assert out["escaped"] == {**closed, "focused": "chip", "panelClosed": 1}
    assert {k: out["outside"][k] for k in closed} == closed
    assert {k: out["nothingMine"][k] for k in closed} == closed


def test_the_pill_says_how_far_along_and_how_long_until_the_last_is_done() -> None:
    out = _run("pillSay")
    # as the summary says it of every download, by its size, not as the listed few average
    assert out["overall"]["text"] == "82% · 40 min"
    assert out["overall"]["label"].startswith("Downloading 2 of yours, 82%")
    # the share bold, the time after it lighter
    assert out["overall"]["parts"] == [["b", "82%"], ["span", " · 40 min"]]
    assert out["one"] == "64% · 12 min"
    assert out["two"] == "50% · 1 h 5 min"
    assert out["soon"] == "98% · <1m"
    # a time not known for one of them is no time at all
    assert out["unknown"] == "50%"
    # nothing downloading: the icon alone
    assert out["importing"] == out["looking"] == ""


def test_in_forced_colours_the_importing_bar_is_drawn_as_the_others_are() -> None:
    forced = NAV_CSS.read_text().split("@media (forced-colors: active) {")[1].split("\n}")[0]
    drawn = [
        [h.strip() for h in head.split(",")]
        for head, body in re.findall(r"([^{}]+)\{([^}]*)\}", forced)
        if "background: Highlight" in body
    ]
    # as specific as the rule that draws its running light, so it wins
    assert any(".dl-pop__bar.is-importing > i" in heads for heads in drawn)


def test_an_admin_s_pill_is_always_there_for_everybody_s_downloads() -> None:
    out = _run("admin")
    assert out["nothing"] == {
        "on": True,
        "tab": 0,
        "kind": None,
        "label": "Nothing downloading. Downloads",
        "say": "",
    }
    assert (out["theirs"]["kind"], out["theirs"]["say"]) == ("dl", "70% · 5 min")
    assert out["theirs"]["label"] == "Downloading Theirs, 70%. Downloads"
    assert out["two"]["label"].startswith("Downloading 2 titles, 70%")
    assert out["panel"] == [["pop-list", True]]


def test_the_red_dot_shows_one_needs_attention_and_a_viewer_s_only_of_their_own() -> None:
    assert _run("dot") == {
        "viewerOwn": True,
        "viewerTheirs": False,
        "adminTheirs": True,
        "none": False,
    }


def test_every_link_to_downloads_opens_the_panel_and_escape_gives_the_link_its_focus_back() -> None:
    out = _run("dlOpen")
    assert (out["prevented"], out["open"], out["panel"]) == (True, True, 1)
    assert out["back"] == "dl-link"
    # a link opened in a new tab is the browser's own
    assert out["newTab"] is False


def test_the_old_address_of_downloads_opens_the_panel_and_leaves_the_address_clean() -> None:
    out = _run("dlAddress")
    assert out["open"] is True
    assert out["address"] == ["/?view=list"]
    assert out["other"] is False


def test_the_pane_s_downloads_row_shuts_the_pane_and_opens_the_panel_once_it_is_gone() -> None:
    out = _run("dlFromPane")
    assert out["closed"] == 1
    assert out["openAtOnce"] is False
    assert out["openAfter"] is True
    assert out["panels"] == 1


def test_a_link_out_to_a_new_tab_leaves_the_downloads_panel_open() -> None:
    out = _run("dlLinks")
    assert out["afterOut"] is True
    assert out["afterHere"] is False


def test_the_address_downloads_opens_the_panel_and_leaves_the_address_as_the_page_s_own() -> None:
    out = _run("dlPath")
    assert out["open"] is True
    assert out["address"] == ["/?view=list"]
    assert out["other"] is False


def test_one_of_theirs_that_becomes_ready_is_told_by_the_chip_and_a_toast_offering_play() -> None:
    out = _run("readyMoment")
    # nothing is told of what was ready already, or of somebody else's
    assert out["firstReady"] == {"kind": None, "toasts": 0}
    assert out["theirs"] == 0
    assert out["moment"] == {
        "kind": "ready",
        "name": "Dune",
        "label": "Dune is ready to watch. Your downloads",
        "toast": [["Dune is ready", "Play"]],
    }
    # the chip's Play and the toast's open the title, not the list
    assert out["played"] == ["/#title=tmdb-movie-1"]
    assert out["popAfterPlay"] is False
    assert out["toastPlayed"] == ["/#title=tmdb-movie-1"] * 2
    # after a while the chip goes, with nothing else of theirs on its way
    assert out["after"] == {"kind": None, "on": False}


def test_a_ready_link_or_poster_with_control_characters_is_refused() -> None:
    assert _run("unsafeReady") == {"poster": None, "went": ["/?dl=1", "/?dl=1"]}


def test_the_chip_stays_while_the_panel_is_open_when_the_ready_moment_runs_out() -> None:
    out = _run("readyPanelOpen")
    assert out["opened"] == {"open": True, "on": True}
    assert out["timeUp"] == {"open": True, "on": True}
    assert out["closed"] == {"open": False, "on": False}


def test_an_admin_s_pill_says_ready_only_of_the_admin_s_own_downloads() -> None:
    out = _run("adminReady")
    assert out["theirs"] == {"kind": None, "toasts": 0}
    assert out["own"] == {"kind": "ready", "toasts": ["Ta is ready"]}


def test_a_dialog_over_the_panel_keeps_it_open_and_has_its_escape_to_itself() -> None:
    assert _run("popCovered") == {"covered": True, "escapeLeftToTheDialog": True, "after": False}


def test_the_ready_toast_shows_the_poster_when_they_asked_and_closes() -> None:
    out = _run("readyMoment")
    assert out["toastDrawn"] == {
        "poster": "/api/watch/img/tmdb/w342/p.jpg",
        "asked": "You asked for it on Wednesday",
        "close": "Close",
        # Play as the chip's, its icon before the word
        "play": ["svg", "Play"],
    }
    assert out["closed"] is True


def test_the_ready_toast_has_no_coloured_edge_of_its_own() -> None:
    rule = re.search(r"\n\.ui-toast\.ui-toast--ready\s*\{([^}]*)\}", NAV_CSS.read_text()).group(1)  # type: ignore[union-attr]
    # over the success toast's green edge and tint
    assert "border-left: 1px solid var(--g-edge)" in rule and "background-image: none" in rule


def test_on_a_phone_the_ready_chip_is_its_tick_and_the_meter_keeps_its_figure() -> None:
    css = NAV_CSS.read_text()
    phone = css[css.index("/* Ready, on a phone:") :]
    phone = phone[: phone.index("\n}\n")]
    assert ".dl-chip__said," in phone
    shown = re.search(r"\.space-meter > \.space-meter__free \{([^}]*)\}", phone).group(1)  # type: ignore[union-attr]
    assert "display: inline" in shown
    hidden = re.search(r"([^{}]*)\{ display: none; \}\s*$", phone).group(1)  # type: ignore[union-attr]
    assert ".space-meter__bar" in hidden and ".space-meter__free" not in hidden


def test_the_ready_toast_says_by_the_day_when_they_asked() -> None:
    # just after midnight: ten minutes before was yesterday; within the week its day's name
    assert _run("askedDays") == [
        "You asked for it today",
        "You asked for it yesterday",
        "You asked for it on Monday",
        "You asked for it on 13 November",
        None,
    ]


def test_a_chip_that_goes_with_its_phone_sheet_open_hands_the_focus_to_the_profile_button() -> None:
    assert _run("chipGoesFromTheSheet") == {
        "opened": {"open": True, "inert": True},
        "open": False,
        "pageInert": False,
        "focused": "button",
    }


def test_a_chip_that_goes_while_focused_hands_the_focus_to_the_profile_button() -> None:
    assert _run("chipGoesWithFocus") == {
        "fromChip": "button",
        "listOpen": True,
        "fromList": "button",
        # focus elsewhere on the page stays where it is
        "elsewhere": "elsewhere",
    }


def test_the_menu_counts_only_the_person_s_own_ready_titles_not_yet_seen() -> None:
    out = _run("unseen")
    # two of three are new; one only added to the library, one downloading and one of
    # somebody else's are not counted
    assert out["first"] == {
        "name": "Profile menu, robin, 2 ready to watch",
        "menu": "2 ready to watch",
    }
    # what is no longer ready is forgotten
    assert out["pruned"] == ["radarr::1"]


def test_opening_a_title_or_seeing_it_in_downloading_takes_it_off_the_count() -> None:
    out = _run("unseen")
    assert out["opened"]["menu"] == "1 ready to watch"
    assert out["shown"] == {"name": "Profile menu, robin", "menu": None}
    assert out["kept"] == ["radarr::1", "radarr::2", "radarr::3"]


def test_what_one_person_has_seen_leaves_the_count_of_another_on_the_same_browser() -> None:
    assert _run("unseen")["otherPerson"] == "3 ready to watch"


def test_a_browser_that_refuses_its_storage_still_counts_and_forgets_what_was_seen() -> None:
    assert _run("noStorage") == {"first": "2 ready to watch", "seen": "1 ready to watch"}


def test_the_menu_line_of_what_is_ready_is_reached_only_while_it_shows() -> None:
    assert _run("readyKeys") == {"hidden": "account", "shown": "profile-ready", "href": "/?dl=1"}


def test_the_chip_eases_in_on_its_width_and_with_reduced_motion_only_fades() -> None:
    css = NAV_CSS.read_text()
    rest = re.search(r"\n\.dl-chip-slot\s*\{([^}]*)\}", css).group(1)  # type: ignore[union-attr]
    assert "width: 0" in rest and "opacity: 0" in rest
    assert "width var(--dur) var(--ease-out)" in rest
    calm = css[css.index("@media (prefers-reduced-motion: reduce)") :]
    calm = calm[: calm.index("\n}\n")]
    rule = re.search(r"\n  \.dl-chip-slot\s*\{([^}]*)\}", calm).group(1)  # type: ignore[union-attr]
    assert "width" not in rule and "opacity var(--dur)" in rule
    # the searching arc stands still
    assert re.search(r"\.dl-chip\.is-look \.dl-chip__fill,[^{]*\{\s*animation: none", calm)


def test_a_long_name_on_the_profile_button_is_cut_short() -> None:
    rule = re.search(r"\n\.profile-btn-name\s*\{([^}]*)\}", NAV_CSS.read_text()).group(1)  # type: ignore[union-attr]
    assert "max-width: 14ch" in rule and "text-overflow: ellipsis" in rule


SIGNED_OUT = "/login?out=1"


def test_log_out_posts_at_once_and_opens_sign_in_once_answered_and_played() -> None:
    out = _run("logOut")
    assert out["prevented"] is True
    assert out["sent"] == [
        [
            "http://app.test/api/auth/logout",
            {
                "method": "POST",
                "credentials": "same-origin",
                "redirect": "manual",
                "keepalive": True,
            },
        ]
    ]
    assert out["leaving"] == ["is-leaving"]
    # a second press while leaving sends nothing more
    assert out["sentTwice"] == 1
    assert out["leaveMs"] == 980
    # answered first, it waits for the leaving to play out
    assert out["steps"] == [["answer", [], 0], ["played", [SIGNED_OUT], 0]]
    assert out["atLatest"] == [[SIGNED_OUT], 0]


def test_log_out_played_out_first_waits_for_the_answer() -> None:
    out = _run("logOut", playedFirst=True)
    assert out["steps"] == [["played", [], 0], ["answer", [SIGNED_OUT], 0]]


def test_the_menu_folds_into_the_avatar_or_only_fades_where_the_avatar_is_out_of_sight() -> None:
    # 256 px wide to 32: an eighth, its middle on the avatar's
    assert _run("logOut")["fold"] == ["224px", "-59px", "0.125"]
    off = _run("logOut", avatarAt=-80)
    assert off["leaving"] == ["is-leaving-flat", "is-leaving"]
    assert off["fold"] == [None, None, None]


def test_a_session_already_ended_goes_to_sign_in_too() -> None:
    out = _run("logOut", answer={"type": "basic", "status": 401})
    assert out["steps"][-1] == ["played", [SIGNED_OUT], 0]


def test_log_out_that_cannot_reach_the_server_or_is_refused_posts_the_form_as_before() -> None:
    for answer in ("offline", {"type": "basic", "status": 500}):
        out = _run("logOut", answer=answer)
        assert out["steps"] == [["answer", [], 1], ["played", [], 1]]
        # the latest-by timer does not open sign-in over the form's own post
        assert out["atLatest"] == [[], 1]


def test_log_out_never_answered_goes_home_after_two_seconds_and_does_not_say_signed_out() -> None:
    out = _run("logOut", answer="never")
    assert out["steps"] == [["answer", [], 0], ["played", [], 0]]
    assert out["atLatest"] == [["/"], 0]


def test_log_out_under_reduced_motion_waits_only_for_its_fade() -> None:
    out = _run("logOut", reduced=True)
    assert out["leaveMs"] == 150
    assert out["steps"][-1] == ["played", [SIGNED_OUT], 0]


def test_a_page_back_from_the_history_after_log_out_is_whole_again() -> None:
    out = _run("pageshow")
    assert out["fresh"] == ["is-leaving", "is-leaving-flat"]
    assert out["restored"] == []


def test_a_page_with_no_menu_back_from_the_history_after_log_out_is_whole_again() -> None:
    out = _run("pageshow", menuless=True)
    assert out["fresh"] == ["is-leaving", "is-leaving-flat"]
    assert out["restored"] == []


def test_the_chip_s_ring_is_the_share_of_what_still_downloads_and_empty_without_it() -> None:
    out = _run("chip")
    assert out["halfIn"]["fill"] == "40"
    assert out["downAndStuck"]["fill"] == "40"
    for nothing_downloads in ("importing", "importingTwo", "inAndQueued", "inAndStuck", "stuck"):
        assert out[nothing_downloads]["fill"] == "0", nothing_downloads


def test_a_page_put_back_scrolled_has_its_glass_at_once_and_fades_it_only_once_moved() -> None:
    out = _run("restoredScroll")
    # Where the browser put the page back, the glass is there with no fade, either way.
    assert out["loaded"] == ["is-scrolled", "is-still"]
    assert out["putBack"] == ["is-still"]
    # From the person's own first move on, it fades in and out.
    assert out["moved"] == ["is-scrolled"]
    assert out["toTop"] == []
    assert out["down"] == ["is-scrolled"]


def test_a_scroll_no_input_began_once_the_page_is_put_back_still_fades_the_glass() -> None:
    out = _run("settledScroll")
    # Before the page has loaded, a scroll is the browser putting it back: no fade.
    assert out["early"] == ["is-scrolled", "is-still"]
    # After, the scrollbar dragged or a jump the page makes: the glass fades as a wheel's would.
    assert out["dragged"] == []
    assert out["down"] == ["is-scrolled"]
    # Once moved, nothing is listened for any longer.
    assert out["heard"] == [0, 0, 0, 0]
    assert out["keysLeft"] == 1
    assert out["pressed"] == [0, 0, 0, 0]


def test_a_phone_s_downloads_and_profile_sheets_mark_the_page_while_open() -> None:
    out = _run("sheetMarks")
    assert out == {"before": False, "pop": True, "popShut": False, "menu": True, "menuShut": False}


def test_the_bar_s_menus_on_a_wider_screen_leave_the_page_unmarked() -> None:
    out = _run("sheetMarks", phone=False)
    assert not any(out.values())


def test_a_mouse_swells_the_island_round_its_item_and_the_frames_stop_once_it_rests() -> None:
    out = _run("swell")
    # A finger lights its item as it presses, and swells nothing.
    assert out["touch"] == {"swelled": False, "tall": 0, "frames": 0}
    # Taller than the island (20 px here), and no frame asked for while it holds still.
    assert out["mouse"]["swelled"] and out["mouse"]["tall"] > 20
    assert out["still"]["frames"] == 0
    # Off the island, it sinks back inside and gives the island its own outline back.
    assert not out["left"]["swelled"] and out["left"]["tall"] < 20


def test_an_open_panel_holds_the_swell_only_below_the_bar() -> None:
    desk = _run("swell")
    assert desk["open"]["swelled"]
    # The pane Watch opens over the bar takes it away.
    assert not desk["underPane"]["swelled"]
    # A phone's sheet covers the bar: nothing swells behind it.
    assert not _run("swell", phone=True)["open"]["swelled"]


def test_with_reduced_motion_the_island_never_swells() -> None:
    out = _run("swell", reduced=True)
    assert not any(step["swelled"] for step in out.values())


def test_in_forced_colours_the_island_never_swells() -> None:
    out = _run("swell", forced=True)
    assert not any(step["swelled"] for step in out.values())


def test_the_keyboard_s_focus_swells_the_island_and_a_press_s_focus_does_not() -> None:
    out = _run("swellKeys")
    assert not out["pressed"]["swelled"]
    assert out["keyed"]["swelled"] and out["keyed"]["tall"] > 20


def test_a_hovered_chip_whose_slot_closes_or_that_leaves_the_page_gives_the_swell_up() -> None:
    for how in ("closed", "gone"):
        out = _run("swellGone", how=how)
        assert abs(out["onChip"]["mid"] - 10) < 0.5
        # The panel open from the profile button (40-60 px) takes the swell, round its middle.
        assert out["after"]["swelled"]
        assert abs(out["after"]["mid"] - 50) < 0.5, how


def test_the_first_frame_after_the_swell_has_rested_a_while_steps_as_one_frame_does() -> None:
    at_once = _run("swellPause")["moved"]
    after_a_while = _run("swellPause", gap=3000)["moved"]
    assert abs(after_a_while - at_once) < 0.01


def test_the_swell_rests_a_few_per_cent_past_its_height_at_any_frame_rate() -> None:
    # 120, 60 and 20 frames a second, the slowest at the longest step a frame takes.
    for ms in (1000 / 120, 1000 / 60, 50):
        out = _run("swellSteady", ms=ms)
        assert abs(out["rest"] - 30) < 0.1
        assert 30 < out["tallest"] < 30 + 22 * 0.1, ms
        assert out["frames"] * ms < 800, ms


def test_a_downloads_row_whose_pane_was_kept_open_opens_no_panel_on_a_later_close() -> None:
    assert _run("dlFromPaneAsked", kept=True)["open"] is False
    assert _run("dlFromPaneAsked", kept=False)["open"] is True
