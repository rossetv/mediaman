"""The pane over Watch that holds Profile, History and Settings (watch/you.js), run under node
with the real address.js, modal-a11y.js and ui-feedback.js against a fake history."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "watch_you_harness.js"


_run = partial(run_harness, HARNESS, timeout=60)


def test_the_notification_settings_link_opens_its_own_view() -> None:
    out = _run("notificationsLink")
    assert (out["at"], out["title"], out["upHidden"]) == (
        "/profile/notifications",
        "Notification settings",
        False,
    )


def test_back_closes_a_deep_linked_pane_and_stays_on_watch() -> None:
    out = _run("deepLinkBack")
    assert out["opened"] == {
        "entries": ["/", "/profile"],
        "shown": True,
        "title": "Profile",
        "focus": "panel",
    }
    assert (out["at"], out["shown"], out["hidden"]) == ("/", False, True)
    assert out["focus"] == "btn"
    assert out["told"] == ["shown profile profile", "hidden profile profile"]


def test_back_while_dirty_asks_with_keep_editing_focused_and_stays_until_discard_repeats_it() -> (
    None
):
    out = _run("backWhileDirty")
    assert out["asked"] == {
        "at": "/profile/password",
        "title": "Password",
        "q": "Discard what you typed?",
        "focus": "Keep editing",
    }
    assert out["kept"]["at"] == "/profile/password"
    assert out["kept"]["discarded"] == 0
    assert out["discarded"] == {"at": "/profile", "title": "Profile", "discarded": 1}


def test_every_way_out_of_a_dirty_view_asks_first_and_moves_nothing() -> None:
    out = _run("everyWayOut")
    for way in ("close", "veil", "escape", "up", "step", "link", "pull", "back"):
        assert out[way] == [True, "/profile/password"], way
    assert out["unload"] == [True, ""]
    assert out["clean"] is False
    assert out["assigned"] == []


def test_opening_focuses_the_panel_holds_the_page_and_tab_wraps_inside_it() -> None:
    out = _run("tabWraps")
    assert out["opened"] == "panel"
    assert (out["after"], out["back"]) == ("x", "last")
    assert out["page"] == [True, "true"]


def test_an_old_settings_link_opens_its_section_and_closing_gives_the_focus_back() -> None:
    out = _run("focusReturns")
    assert out["opened"] == ["/settings/connections", "Settings", ["/settings?pane=1"]]
    # Escape on a section of a narrow pane goes back to the list first
    assert out["list"] == ["/settings", "Settings"]
    assert out["fromLink"] == ["/", "open-settings"]
    # opened by its address, the pane gives the focus to the profile button
    assert out["deep"] == ["/", "btn"]


def test_old_hashes_become_the_panes_places_and_unknown_places_are_profile() -> None:
    assert _run("oldHashes") == {
        "section": "/settings/libraries",
        "card": "/settings/ai",
        "plex": "/profile/plex",
        "unknown": "/profile",
        "history": "/history?action=plays",
        "viewer": "/search?q=dune",
    }


def test_an_old_page_loaded_directly_opens_the_pane_and_the_address_becomes_the_pane_s() -> None:
    out = _run("oldPagesLoadedDirectly")
    assert out == {
        "card": ["/settings/ai", "/settings/ai"],
        "docker": ["/settings/connections", "/settings/connections"],
        "account": ["/profile", "/profile"],
        "history": ["/history?action=plays", "/history?action=plays"],
        "viewer": ["/", "/"],
    }


def test_libraries_takes_the_old_pages_links_and_its_views_go_back_one_at_a_time() -> None:
    out = _run("filesPlaces")

    assert out["old"] == ["/settings/libraries"] * 9
    assert out["kept"] == [
        "/?you=settings%2Flibraries%2Flibrary-2",
        "/settings/libraries/paths",
        "/?you=settings%2Flibraries%2Fnot-taken%2Flibrary-2",
    ]
    assert out["unknown"] == "/profile"
    # A narrow pane names the view on show, and each way back leads one view up.
    assert [step[1:] for step in out["narrow"]] == [
        ["Libraries", "Settings"],
        ["View library-2", "Libraries"],
        ["Libraries", "Settings"],
    ]
    # Beside the list the pane stays Settings, and the view still goes back up.
    assert [step[1:] for step in out["wide"]] == [["Settings", "Profile"]] * 3
    for width in ("narrow", "wide"):
        assert out[width][2][0] == "/settings/libraries"


_MOVED_TO = {
    "general": "connections",
    "integrations": "connections",
    "integrations/docker": "connections",
    "integrations/plex": "connections/plex",
    "integrations/tmdb": "connections/tmdb",
    "integrations/omdb": "connections/omdb",
    "integrations/email": "email",
    "newsletter": "email",
    "integrations/ai": "ai",
    "integrations/openai": "ai",
    "integrations/anthropic": "ai",
    "files": "libraries",
    "profiles": "libraries",
    "media": "libraries",
    "files/paths": "libraries/paths",
    "files/choose": "libraries/choose",
    "files/not-taken": "libraries/not-taken",
    "files/library-2": "libraries/library-2",
    "files/doubts": "libraries",
    "files/turned": "libraries",
    "files/new": "libraries",
    "files/rules-3": "libraries",
}
_MOVED_HASHES = {
    "setg-general": "connections",
    "setg-integrations": "connections",
    "setg-files": "libraries",
    "setg-newsletter": "email",
    "intg-plex": "connections/plex",
    "intg-email": "email",
    "intg-ai": "ai",
    "intg-openai": "ai",
    "intg-docker": "connections",
}


def test_every_old_address_of_settings_leads_to_where_its_settings_are_now() -> None:
    out = _run("movedAddresses")

    wanted = {f"/settings#{old}": f"/settings/{new}" for old, new in _MOVED_HASHES.items()}
    for old, new in _MOVED_TO.items():
        wanted[f"/?you=settings/{old}"] = f"/settings/{new}"
        if not any(c.isdigit() for c in old):
            wanted[f"/settings/{old}"] = f"/settings/{new}"
    assert out == wanted


def test_the_weekly_email_s_old_address_shows_email_in_the_bar_in_place_of_it() -> None:
    assert _run("oldWeekly") == {
        "/settings/newsletter": ["/settings/email", 2],
        "/?you=settings/newsletter": ["/settings/email", 2],
    }


def test_the_addresses_of_the_sections_downloading_replaced_lead_to_it_as_do_its_views() -> None:
    assert _run("downloadingAddresses") == {
        "/settings/indexers": "/settings/downloading",
        "/settings/clients": "/settings/downloading",
        "/?you=settings/engine": "/settings/downloading",
        "/settings#setg-clients": "/settings/downloading",
        "/settings/downloading/indexer-new": "/settings/downloading/indexer-new",
        "/?you=settings/downloading/indexer-3": "/?you=settings/downloading/indexer-3",
        "/?you=settings/downloading/nothing": "/profile",
        "/settings/overview/plex": "/settings/overview/plex",
        "/?you=settings/overview/email": "/settings/overview/email",
    }


def test_a_guard_is_told_where_the_step_it_asks_about_goes() -> None:
    assert _run("guardToldWhere") == {
        "asked": "Leave for profile/password?",
        "thrown": ["profile/password"],
    }


def test_the_old_email_address_is_rewritten_to_notification_settings_in_place() -> None:
    assert _run("oldEmail") == {
        "/profile/email": ["/profile/notifications", "Notification settings", 2],
        "/?you=profile/email": ["/profile/notifications", "Notification settings", 2],
    }


def test_a_redirect_to_login_is_followed_with_the_pane_as_next_and_its_hash_kept() -> None:
    assert _run("loginRedirect") == {
        "plain": ["/login?out=expired&next=%2Fsettings%2Flibraries"],
        "hash": [
            "/login?out=expired&next=%2Fmovie%2F1%3Fyou%3Dsettings%252Flibraries%26h%3Dq%253Dx"
        ],
    }


def test_a_group_that_did_not_load_says_so_where_it_was_opened_and_is_tried_again() -> None:
    out = _run("didNotLoad")

    assert out["first"] == ["/history", "Activity", "That did not load.Try again"]
    # Asked for twice by itself, then twice more at Try again.
    assert (out["asked"], out["again"]) == (2, 4)
    assert out["lost"] is not None


def test_one_file_that_does_not_come_once_is_asked_for_again_and_nothing_is_said() -> None:
    out = _run("comesAtTheSecondAsking")

    for case in ("script", "fragment"):
        got = out[case]
        assert got["at"] == "/settings/connections", case
        assert (got["shown"], got["lost"], got["toasts"]) == (True, None, []), case


def test_a_viewer_at_settings_gets_no_pane_and_nothing_is_fetched() -> None:
    assert _run("viewerSettings") == {"at": "/", "fetched": [], "shown": False, "entries": 1}


def test_each_group_and_each_asset_loads_once_styles_then_scripts_in_order() -> None:
    out = _run("assetsOnce")
    assert out["fetched"] == ["/account?pane=1", "/history?pane=1&action=plays"]
    assert out["assets"] == [
        "/static/css/password.css?v=1",
        "/static/js/reauth.js?v=1",
        "/static/js/account.js?v=1",
        "/static/js/history.js?v=1",
    ]
    assert out["loaded"] == [
        "/static/js/reauth.js?v=1",
        "/static/js/account.js?v=1",
        "/static/js/history.js?v=1",
    ]


def test_a_group_s_scripts_are_all_fetched_at_once_and_run_in_their_order() -> None:
    out = _run("scriptsAtOnce")
    scripts = ["/static/js/a.js", "/static/js/b.js", "/static/js/c.js"]
    # Each is fetched before any has loaded, not once the one before it has.
    assert out["preloads"] == [[src, "script", 0] for src in scripts]
    assert out["assets"] == scripts
    assert out["loaded"] == scripts
    assert out["shown"] is True


def test_a_script_that_does_not_come_keeps_the_address_and_try_again_runs_the_rest_in_order() -> (
    None
):
    out = _run("neverCameUntilTriedAgain")

    assert out["failed"] == {
        "at": "/settings/connections",
        "lost": "That did not load.Try again",
        "loaded": ["/static/js/a.js"],
        "shown": True,
        "toasts": [],
    }
    assert out["at"] == "/settings/connections"
    assert out["loaded"] == ["/static/js/a.js", "/static/js/b.js", "/static/js/c.js"]
    # The markup the first script took hold of is the one shown.
    assert (out["shown"], out["lost"], out["copies"]) == (True, None, 1)


def test_with_reduced_motion_the_pane_is_put_away_at_once() -> None:
    out = _run("hideTimer")
    assert 260 in out["full"]
    # a zero wait is not a timer worth listing; neither fade length is left
    assert 260 not in out["calm"] and 160 not in out["calm"]


def test_a_form_no_script_took_is_kept_from_posting_to_watch() -> None:
    assert _run("submits") == {"loose": True, "logout": False}


def test_a_place_without_a_view_of_its_own_shows_the_nearest_and_says_where_it_is() -> None:
    out = _run("shownAndScroller")
    assert out["shown"] == [True, False]
    assert out["scroller"] == "settings"
    assert out["told"] == ["shown settings settings/ai"]
    assert out["wide"] is True
    assert out["up"] == [False, "Settings"]


def test_the_pane_opened_over_a_title_closes_it() -> None:
    assert _run("overATitle") == "/profile"


def test_every_way_back_from_a_view_opened_from_a_title_leads_to_the_title() -> None:
    out = _run("fromATitle")
    # Beside the list it is named after the title; a narrow pane is called that itself.
    for width, name in (("", "Back"), (" wide", "Quarry")):
        for way in ("up", "escape", "view", "x"):
            # There again, the pane shut, and no entry left behind to step through.
            assert out[way + width] == [name, True, False, 3], way + width
        assert out["within" + width] == ["/settings/libraries", name, True]


def test_unsaved_changes_are_asked_about_on_the_way_back_to_a_title() -> None:
    assert _run("fromATitleUnsaved") == {"asked": [True, False], "back": True}


def test_a_view_opened_from_a_title_s_sheet_leaves_no_entry_of_the_sheet() -> None:
    out = _run("fromATitlesSheet")
    assert (out["entries"], out["back"], out["sheet"]) == (3, True, None)
    # One press leads to where the page stood before that sheet, however it is counted.
    assert out["reloaded"] == [True, 1]


def test_a_narrow_pane_titles_an_open_settings_section_by_its_own_name_and_follows_the_width() -> (
    None
):
    out = _run("sectionTitle")
    assert out["narrow"] == ["AI", False, "Settings"]
    # beside the list on a wide pane, the pane is Settings and Up goes to Profile
    assert out["widened"] == ["Settings", False, "Profile"]
    assert out["narrowed"] == ["AI", False, "Settings"]
    assert out["missing"] == ["Settings", False, "Settings"]


def test_a_drag_from_the_panel_that_ends_on_the_veil_keeps_the_pane_and_a_press_on_it_closes() -> (
    None
):
    out = _run("veilDrag")
    assert out["dragged"] == [True, "/profile"]
    assert out["pressed"] == [False, "/"]


def test_with_nothing_unsaved_up_and_the_close_button_still_work() -> None:
    out = _run("stillCloses")
    assert out["ups"] == [False, False]
    assert out["upped"] == ["/profile", "Profile", False]
    assert out["closed"] == ["/", False, False, False]


def test_forward_to_a_group_still_loading_shows_it_once_when_it_comes() -> None:
    out = _run("forwardWhileLoading")
    assert out["waiting"] == ["/history", True, True]
    assert out["came"] == ["Activity", False]
    assert out["told"] == ["hidden history history", "shown history history"]
    assert out["fetched"] == ["/history?pane=1"]


def test_a_sheet_pulled_shut_while_its_group_loads_stays_shut_when_it_comes() -> None:
    out = _run("pullWhileLoading")
    assert out["pulled"] == ["/", False]
    assert out["after"] == ["/", False, True, False]
    assert out["told"] == ["hidden history history"]


def test_a_fragment_s_styles_and_scripts_load_only_from_the_app_s_own_static_files() -> None:
    out = _run("foreignAssets")
    assert out["assets"] == ["/static/css/ok.css", "/static/js/ok.js"]
    # a script it may not load leaves the group not loaded
    assert out["lost"] is not None


def test_history_is_fetched_with_only_its_own_keys_from_the_address() -> None:
    assert _run("historyKeys") == ["/history?pane=1&action=plays"]


def test_profile_is_fetched_ahead_only_on_intent_and_history_and_settings_once_the_hub_shows() -> (
    None
):
    out = _run("prefetch")
    admin, viewer = out["admin"], out["viewer"]
    assert admin["before"] == []
    # an idle page asks for nothing: only the pointer, a press or the focus on the button does
    assert admin["idle"] == []
    assert admin["opened"] == ["Profile", 1]
    assert admin["hub"] == ["/account?pane=1", "/history?pane=1", "/settings?pane=1"]
    # History asked for with other filters than it was fetched ahead with is fetched afresh
    assert (admin["filtered"], admin["title"]) == (["/history?pane=1&action=plays"], "Activity")
    assert viewer["hub"] == ["/account?pane=1", "/history?pane=1"]
    assert admin["toasts"] == viewer["toasts"] == []


def test_a_fetch_ahead_that_fails_says_nothing_and_is_asked_for_again_on_opening() -> None:
    out = _run("prefetchFails")
    assert out["quiet"] == [[], False, "/"]
    assert out["opened"] == ["Profile", ["/account?pane=1", "/account?pane=1"], []]


def test_the_pointer_on_the_profile_button_fetches_profile_ahead_once() -> None:
    out = _run("prefetchOnButton")
    assert out["hovered"] == ["/account?pane=1"]
    assert out["pressed"] == ["/account?pane=1"]


def test_a_step_to_a_group_on_its_way_slides_the_old_view_out_and_puts_the_focus_on_the_title() -> (
    None
):
    out = _run("stepWhileLoading")
    assert out["waiting"] == {
        "on": [],
        "loading": True,
        "focus": "title",
        "hubDir": -1,
        "hubInert": True,
    }
    assert (out["came"], out["title"]) == (["history"], "Activity")


def test_stepping_back_to_a_view_that_is_in_ends_the_wait_for_the_group_left_behind() -> None:
    out = _run("steppedAway")
    assert out["waiting"] == [True, "history"]
    assert out["after"] == [False, None]
    assert out["on"] == ["profile"]


def test_the_first_open_fades_the_view_in_over_the_skeleton_and_drops_it_when_done() -> None:
    out = _run("firstOpenFades")
    full, calm = out["full"], out["calm"]
    assert full["before"] is True
    assert full["fade"] == [[[0, 1], 150]]
    assert full["goes"] == [[[1, 0], 150]]
    assert full["during"] == [True, "profile", True]
    assert full["after"] == [False, None]
    # with reduced motion nothing fades: the wait ends at once
    assert calm["before"] is True
    assert calm["fade"] == [] and calm["goes"] == []
    assert calm["after"] == [False, None]


def test_a_pull_down_on_the_content_at_its_top_closes_the_sheet_and_a_scroll_does_not() -> None:
    out = _run("pullFromContent")
    assert out["top"]["kept"] == [True, True, True]
    assert out["top"]["moved"].startswith("translateY(")
    assert out["top"]["at"] == "/"
    for way in ("scrolled", "up", "side", "inner", "innerStart"):
        assert out[way]["kept"] == [False] * len(out[way]["kept"]), way
        assert out[way]["at"] == "/profile", way


def test_a_sheet_pulled_up_gives_less_the_further_it_is_pulled_never_past_36px_and_comes_back() -> (
    None
):
    out = _run("rubberBand")
    gave = [-float(t.removeprefix("translateY(").removesuffix("px)")) for t in out["up"]]
    assert 3 <= gave[0] <= 10
    assert gave == sorted(gave) and len(set(gave)) == 4
    # pulled 10, 100, 300 then 3000 px: each further pixel gives less than the last
    assert (gave[1] - gave[0]) / 90 > (gave[2] - gave[1]) / 200 > (gave[3] - gave[2]) / 2700
    assert gave[3] <= 36 and gave[3] > 30
    assert out["after"] == ["", "/profile"]


def test_a_step_moves_the_old_title_out_and_the_new_in_and_with_reduced_motion_only_fades() -> None:
    out = _run("titleMoves")
    full = out["full"]["step"]
    assert full["title"] == "Password"
    assert full["ghost"] == ["Profile", "true"]
    assert full["out"] == [[[1, "none"], [0, "translateX(-12px)"]]]
    assert full["in"] == [[[0, "translateX(12px)"], [1, "none"]]]
    assert full["label"] == [[[0, "translateX(12px)"], [1, "none"]]]
    assert out["full"]["left"] == 0
    # back up, both move the other way
    title, gone, came = out["full"]["back"]
    assert title == "Profile"
    assert gone == [[[1, "none"], [0, "translateX(12px)"]]]
    assert came == [[[0, "translateX(-12px)"], [1, "none"]]]
    calm = out["calm"]["step"]
    assert calm["title"] == "Password"
    assert calm["out"] is None and calm["in"] == []


def test_the_old_title_is_gone_before_the_new_one_is_legible_and_the_new_moves_with_the_view() -> (
    None
):
    out = _run("titleMoves")
    timing = out["full"]["step"]["timing"]
    (gone_delay, gone_ms, _), (came_delay, came_ms, came_ease) = timing["out"][0], timing["in"][0]
    assert gone_delay == 0 and gone_ms <= 100
    # the new title starts once the old is mostly faded, and ends with the step
    assert 50 <= came_delay <= gone_ms
    assert came_delay + came_ms == 250
    tokens = _run("widthSteps")["full"]["tokens"]
    assert came_ease == tokens["--ease-push"]


def test_stepping_between_a_narrow_and_a_wide_view_moves_the_panel_s_edge_and_never_its_width() -> (
    None
):
    full = _run("widthSteps")["full"]
    push = full["tokens"]["--ease-push"]
    back, into = full["back"], full["into"]
    # back to the narrow hub: the box is held at the widest width, 1100 px, while the frame's left
    # edge moves 440 px to the right, from History's 880 px to the hub's 440
    assert back["held"] and back["frames"] == 1
    assert back["edge"] == [["translateX(220px)", "translateX(660px)"]]
    # the fill slides with the edge by transform, on the compositor, never by its left or its scale;
    # its shadow keeps to the same span
    assert back["fill"] == [["translateX(220px)", "translateX(660px)"]]
    assert back["shade"] == [["scaleX(0.8)", "scaleX(0.4)"]]
    # the hub comes in with the edge, its own left on it from first frame to last; how strongly it
    # shows is left to the stylesheet's fade, never held by the step
    assert back["hub"] == [["translateX(-440px)", "translateX(0px)"]]
    assert back["hubShown"] == []
    assert back["ease"] == [push]
    # Back and the title keep to the frame: Back on its edge, the title in its middle
    assert back["up"] == [["220px", "660px"]]
    assert back["title"] == [["110px", "330px"]] and back["old"] == [["110px", "330px"]]
    # once the step ends, the panel is its own width again and nothing is held
    assert back["after"] == [False, 0]
    # into the wide view, the other way
    assert into["edge"] == [["translateX(660px)", "translateX(220px)"]]
    assert into["fill"] == [["translateX(660px)", "translateX(220px)"]]
    assert into["hubShown"] == []
    assert into["hub"] == [["translateX(0px)", "translateX(-440px)"]]
    assert into["title"] == [["330px", "110px"]] and into["old"] == [["330px", "110px"]]
    assert into["after"] == [False, 0]
    assert full["at"] == "/history?action=plays"


def test_settings_opens_wider_than_history_and_the_edge_moves_all_the_way_from_the_hub() -> None:
    out = _run("settingsSteps")
    into, back = out["full"]["into"], out["full"]["back"]
    push = out["full"]["tokens"]["--ease-push"]
    # 440 px to 1100 px: the frame's edge runs the whole 660 px between them, on the push curve
    assert into["held"] and into["edge"] == [["translateX(660px)", "translateX(0px)"]]
    assert into["fill"] == [["translateX(660px)", "translateX(0px)"]]
    assert into["hub"] == [["translateX(0px)", "translateX(-660px)"]] and into["ease"] == [push]
    assert into["up"] == [["660px", "0px"]] and into["title"] == [["330px", "0px"]]
    assert back["edge"] == [["translateX(0px)", "translateX(660px)"]]
    assert back["hub"] == [["translateX(-660px)", "translateX(0px)"]]
    assert into["after"] == back["after"] == [False, 0]
    # with reduced motion nothing moves or fades: no frame is drawn
    calm = out["calm"]["into"]
    assert not calm["held"] and calm["edge"] == [] and calm["hub"] == []


def test_a_group_that_comes_in_a_moment_is_pushed_over_the_view_on_show_not_after_a_wait() -> None:
    first = _run("widthSteps")["full"]["first"]
    # History was not yet in: it came within the moment, so the hub stayed to travel with the edge
    assert first["hub"] == [["translateX(0px)", "translateX(-440px)"]]
    assert first["edge"] == [["translateX(660px)", "translateX(220px)"]]


def test_with_reduced_motion_the_panel_takes_its_new_width_with_no_frame_and_no_fade() -> None:
    calm = _run("widthSteps")["calm"]
    for way in ("back", "into"):
        step = calm[way]
        assert (step["held"], step["frames"], step["fade"], step["edge"], step["hub"]) == (
            False,
            0,
            [],
            [],
            [],
        ), way


def test_on_a_phone_the_sheet_keeps_its_width_and_no_frame_is_drawn() -> None:
    phone = _run("widthSteps")["phone"]
    for way in ("back", "into"):
        assert (phone[way]["held"], phone[way]["frames"], phone[way]["hub"]) == (False, 0, []), way


def test_a_profile_view_a_step_below_another_goes_back_to_that_one() -> None:
    out = _run("nestedProfile")
    assert out["deep"] == ["/profile/subtitles/language", "Subtitle language", False]
    assert out["escaped"] == ["/profile/subtitles", "Subtitles"]
    assert out["upped"] == ["/profile/subtitles", "Subtitles"]
    assert out["hub"] == ["/profile", "Profile", True]


def test_security_and_claude_have_their_places_and_devices_goes_back_where_it_came_from() -> None:
    out = _run("securityViews")
    assert out["opened"] == {
        "profile/security": "Security",
        "profile/security/two-step": "Authenticator app",
        "profile/security/codes": "Recovery codes",
        "profile/claude": "Connect Claude",
    }
    assert out["viaSecurity"] == ["Security", "Profile"]
    assert out["viaProfile"] == "Profile"


def test_the_page_is_marked_while_a_view_with_a_saving_foot_shows_and_not_after() -> None:
    assert _run("formFoot") == {"hub": False, "form": True, "back": False, "closed": False}


def test_the_page_is_marked_while_the_pane_is_open_and_only_then() -> None:
    assert _run("openMark") == {"before": False, "shown": True, "closed": False}


def test_the_page_is_not_marked_while_another_group_loads_or_after_it_fails() -> None:
    assert _run("formFootWait") == {
        "form": True,
        "waiting": False,
        "failed": False,
        "title": "Activity",
    }


def test_on_a_phone_the_open_pane_marks_the_page_for_the_bar_under_it() -> None:
    out = _run("navSheet")
    assert out == {
        "before": False,
        "open": True,
        # past the phone's width the pane is a side panel, and back again a sheet
        "widened": False,
        "narrowed": True,
        # closed by its button, or by going back
        "closed": False,
        "back": False,
        "wide": False,
    }


def test_close_answers_whether_the_pane_went_or_was_kept_for_unsaved_changes() -> None:
    out = _run("closeAnswers")
    assert (out["kept"], out["discarded"], out["clean"], out["shut"]) == (False, True, True, False)
    assert out["at"] == "/"


def test_a_tap_on_the_closing_pane_is_swallowed_and_one_on_the_profile_button_opens_it_again() -> (
    None
):
    out = _run("tapWhileClosing")
    assert out["away"] == [True, 0]
    assert out["onPanel"] is True
    assert out["button"] == [True, 1]


def test_stepping_back_by_back_or_the_browser_puts_the_focus_on_the_row_that_led_there() -> None:
    out = _run("backToRow")
    assert out["stepped"] == "title"
    assert out["byButton"] == ["/profile", "to-email"]
    assert out["byBrowser"] == ["/profile", "to-email"]


def test_a_section_that_covers_its_link_on_a_phone_takes_the_focus_to_the_title() -> None:
    out = _run("sectionOnPhone")
    assert out == {"at": "/settings/connections", "focus": "title"}
