"""The pane over Watch that holds settings, disk space and the rest (watch/you.js), run under node
with the real address.js, modal-a11y.js and ui-feedback.js against a fake history."""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "watch_you_harness.js"


_run = partial(run_harness, HARNESS, timeout=60)


def test_the_notification_settings_link_opens_its_own_view() -> None:
    out = _run("notificationsLink")
    assert (out["at"], out["title"], out["upHidden"]) == (
        "/profile/notifications",
        "Your emails",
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
    assert (out["after"], out["back"]) == ("up", "last")
    assert out["page"] == [True, "true"]


def test_only_the_button_that_opened_the_pane_says_it_is_open() -> None:
    out = _run("whoSaysOpen")
    # [the profile button, the downloads button]
    assert out == {
        "profile": [["true", "false"], ["false", "false"]],
        "downloads": [["false", "true"], ["false", "false"]],
        "disk": [["false", "false"], ["false", "false"]],
    }


def test_an_old_settings_link_opens_its_page_and_closing_gives_the_focus_back() -> None:
    out = _run("focusReturns")
    assert out["opened"] == ["/settings/connections", "Connections", ["/pane/connections"]]
    # Escape on a page behind the tiles goes to the tiles first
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


_OLD_PLACES = {
    "settings/general": "settings/connections",
    "settings/integrations": "settings/connections",
    "settings/integrations/docker": "settings/connections",
    "settings/integrations/plex": "settings/connections/plex",
    "settings/integrations/tmdb": "settings/connections/tmdb",
    "settings/integrations/omdb": "settings/connections/omdb",
    "settings/integrations/email": "settings/email",
    "settings/newsletter": "settings/email",
    "settings/integrations/ai": "settings/ai",
    "settings/integrations/openai": "settings/ai",
    "settings/integrations/anthropic": "settings/ai",
    "settings/files": "settings/libraries",
    "settings/profiles": "settings/libraries",
    "settings/media": "settings/libraries",
    "settings/files/paths": "settings/libraries/paths",
    "settings/files/choose": "settings/libraries/choose",
    "settings/files/not-taken": "settings/libraries/not-taken",
    "settings/files/library-2": "settings/libraries/library-2",
    "settings/files/not-taken/library-2": "settings/libraries/not-taken/library-2",
    "settings/files/doubts": "settings/libraries",
    "settings/files/turned": "settings/libraries",
    "settings/files/turned/library-2": "settings/libraries",
    "settings/files/new": "settings/libraries",
    "settings/files/rules-3": "settings/libraries",
    "settings/indexers": "downloads",
    "settings/clients": "downloads",
    "settings/engine": "downloads",
    "settings/downloading": "downloads",
    "settings/downloading/indexer-new": "downloads/indexer-new",
    "settings/downloading/indexer-3": "downloads/indexer-3",
    "settings/downloading/order": "downloads/order",
    "settings/downloading/nzbget": "downloads/nzbget",
    "settings/downloading/library-tv": "downloads/library-tv",
    "settings/overview": "settings",
    "settings/overview/plex": "settings/setup/plex",
    "settings/overview/email": "settings/setup/email",
    "settings/cleanup": "storage",
    "settings/tvs": "tvs",
    "settings/downloading/nothing": "profile",
}
_OLD_ADDRESSES = {
    "/settings#setg-general": "settings/connections",
    "/settings#setg-integrations": "settings/connections",
    "/settings#setg-files": "settings/libraries",
    "/settings#setg-newsletter": "settings/email",
    "/settings#setg-clients": "downloads",
    "/settings#setg-cleanup": "storage",
    "/settings#intg-plex": "settings/connections/plex",
    "/settings#intg-email": "settings/email",
    "/settings#intg-ai": "settings/ai",
    "/settings#intg-openai": "settings/ai",
    "/settings#intg-docker": "settings/connections",
    "/?dl=1": "downloads",
    "/downloads": "downloads",
    "/#storage": "storage",
    "/#storage-reclaimable": "storage/reclaimable",
    "/#storage-evicted": "storage/evicted",
    "/storage/films": "storage/films",
    "/account": "profile",
}


def test_every_old_address_leads_to_where_its_page_is_now() -> None:
    wanted = dict(_OLD_ADDRESSES)
    for old, new in _OLD_PLACES.items():
        wanted[f"/?you={old}"] = new
        wanted[f"/{old}"] = new

    out = _run("movedAddresses", json.dumps(list(wanted)))

    assert out == {old: f"/{new}" for old, new in wanted.items()}


def test_the_weekly_email_s_old_address_shows_email_in_the_bar_in_place_of_it() -> None:
    assert _run("oldWeekly") == {
        "/settings/newsletter": ["/settings/email", 2],
        "/?you=settings/newsletter": ["/settings/email", 2],
    }


def test_a_guard_is_told_where_the_step_it_asks_about_goes() -> None:
    assert _run("guardToldWhere") == {
        "asked": "Leave for profile/password?",
        "thrown": ["profile/password"],
    }


def test_the_old_email_address_is_rewritten_to_notification_settings_in_place() -> None:
    assert _run("oldEmail") == {
        "/profile/email": ["/profile/notifications", "Your emails", 2],
        "/?you=profile/email": ["/profile/notifications", "Your emails", 2],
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


def test_a_viewer_gets_their_tiles_and_no_admin_s_page_by_address_step_or_link() -> None:
    out = _run("viewerPlaces")
    assert out["own"] == ["You", "/settings"]
    assert out["closed"] == {"at": "/", "fetched": [], "entries": 1}


def test_each_group_and_each_asset_loads_once_styles_then_scripts_in_order() -> None:
    out = _run("assetsOnce")
    assert out["fetched"] == ["/pane/profile", "/pane/activity?action=plays"]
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
    # Only from the frame the slide starts with: a busy page can be long about it.
    assert not out["full"]["early"]
    assert 260 in out["full"]["waits"] and not out["full"]["hidden"]
    # Gone as it shuts, with no timer run: a wait of nothing still lets a frame be drawn first.
    assert out["calm"]["hidden"]
    assert 260 not in out["calm"]["waits"] and 160 not in out["calm"]["waits"]


def test_a_form_no_script_took_is_kept_from_posting_to_watch() -> None:
    assert _run("submits") == {"loose": True, "logout": False}


def test_a_page_is_shown_by_its_pane_or_its_path_and_scrolls_in_its_own_body() -> None:
    out = _run("shownAndScroller")
    assert out["shown"] == [True, True, False]
    assert out["scroller"] == "ai-body"
    assert out["told"] == ["shown ai settings/ai"]
    # Opened from no page of the pane, Back leads to the tiles.
    assert out["back"] == [False, "Settings"]


def test_the_pane_opened_over_a_title_closes_it() -> None:
    assert _run("overATitle") == "/profile"


def test_every_way_back_from_a_view_opened_from_a_title_leads_to_the_title() -> None:
    out = _run("fromATitle")
    # Named after the title; a phone's corner only says Back.
    for width, name in (("", "Quarry"), (" phone", "Back")):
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
    assert out["told"] == ["hidden activity history", "shown activity history"]
    assert out["fetched"] == ["/pane/activity"]


def test_a_sheet_pulled_shut_while_its_group_loads_stays_shut_when_it_comes() -> None:
    out = _run("pullWhileLoading")
    assert out["pulled"] == ["/", False]
    assert out["after"] == ["/", False, True, False]
    assert out["told"] == ["hidden activity history"]


def test_a_fragment_s_styles_and_scripts_load_only_from_the_app_s_own_static_files() -> None:
    out = _run("foreignAssets")
    assert out["assets"] == ["/static/css/ok.css", "/static/js/ok.js"]
    # a script it may not load leaves the group not loaded
    assert out["lost"] is not None


def test_history_is_fetched_with_only_its_own_keys_from_the_address() -> None:
    assert _run("historyKeys") == ["/pane/activity?action=plays"]


def test_profile_is_fetched_ahead_only_on_intent_and_what_its_tiles_open_once_it_shows() -> None:
    out = _run("prefetch")
    hub = ["/pane/profile", "/pane/activity", "/pane/tiles"]
    for got in (out["admin"], out["viewer"]):
        assert got["before"] == []
        # an idle page asks for nothing: only the pointer, a press or the focus on the button does
        assert got["idle"] == []
        assert got["opened"] == ["Profile", 1]
        assert got["hub"] == hub
        # Activity asked for with other filters than it was fetched ahead with is fetched afresh
        assert (got["filtered"], got["title"]) == (["/pane/activity?action=plays"], "Activity")
        assert got["toasts"] == []


def test_a_fetch_ahead_that_fails_says_nothing_and_is_asked_for_again_on_opening() -> None:
    out = _run("prefetchFails")
    assert out["quiet"] == [[], False, "/"]
    assert out["opened"] == ["Profile", ["/pane/profile", "/pane/profile"], []]


def test_the_pointer_on_the_profile_button_fetches_profile_ahead_once() -> None:
    out = _run("prefetchOnButton")
    assert out["hovered"] == ["/pane/profile"]
    assert out["pressed"] == ["/pane/profile"]


def test_a_step_to_a_group_on_its_way_slides_the_old_view_out_and_puts_the_focus_on_the_title() -> (
    None
):
    out = _run("stepWhileLoading")
    assert out["waiting"] == {
        "on": [],
        "loading": True,
        "focus": "title",
        "hubInert": True,
    }
    assert (out["came"], out["title"]) == (["history"], "Activity")


def test_stepping_back_to_a_view_that_is_in_ends_the_wait_for_the_group_left_behind() -> None:
    out = _run("steppedAway")
    assert out["waiting"] == [True, "activity"]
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


def test_a_profile_view_a_step_below_another_goes_back_to_that_one() -> None:
    out = _run("nestedProfile")
    assert out["deep"] == ["/profile/subtitles/language", "Subtitle language", False]
    assert out["escaped"] == ["/profile/subtitles", "Subtitles"]
    assert out["upped"] == ["/profile/subtitles", "Subtitles"]
    assert out["hub"] == ["/profile", "Profile", False]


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


def test_a_tile_hands_the_focus_to_the_title_and_back_gives_it_to_the_tile() -> None:
    out = _run("fromATile")
    assert out["there"] == ["/settings/connections", "title"]
    assert out["back"] == ["/settings", "tile-connections"]


def test_three_backs_from_a_list_opened_by_address_pass_its_page_the_tiles_and_home() -> None:
    out = _run("backFromAnAddress")
    assert out["steps"] == [
        ["/storage/evicted", "Evicted", "Disk space"],
        ["/storage", "Disk space", "Settings"],
        ["/settings", "Settings", None],
    ]
    assert out["home"] == ["/", False]
    # No entry was added on the way: the home under the pane, where it closes to, and the pane's own.
    assert (out["entries"], out["index"]) == (["/", "/settings"], 0)


def test_back_goes_to_the_page_come_from_and_says_so() -> None:
    out = _run("backToWhereFrom")
    for way in ("button", "escape", "browser"):
        assert out[way] == ["Downloads", "/downloads", "Settings"], way


def test_loaded_again_two_pages_deep_back_keeps_its_name_and_close_leaves_from_any_depth() -> None:
    out = _run("reloadedDeep")
    assert out["loaded"] == ["/storage/evicted", "Evicted", "Disk space"]
    assert out["back"] == ["/storage", "Disk space", "Downloads"]
    assert out["closed"] == ["/", 0, False]


def test_a_step_past_what_is_done_with_leaves_it_out_of_the_way_back() -> None:
    out = _run("pastWhatIsDone")
    assert out["reloaded"] == ["/storage", "Settings", 2]
    assert out["byAddress"] == ["/storage", "Settings", 1]
    assert out["fromAbove"] == ["/storage", "Settings", 1]


def test_a_view_is_found_by_its_name_or_its_pattern_and_titled_by_its_frame() -> None:
    assert _run("framesAndViews") == [
        ["settings/users", "People", "Settings"],
        ["settings/users/*", "amy", "People"],
        # A * may stand after part of a word, and a view of that exact place wins over it.
        ["downloads/indexer-*", "Indexer", "amy"],
        ["downloads/indexer-new", "Add an indexer", "Indexer"],
        ["downloads/copies/*", "Other copies", "Add an indexer"],
        ["settings/libraries/*", "One library", "Other copies"],
    ]


def test_going_to_the_page_one_is_on_scrolls_it_to_its_top_and_adds_no_entry() -> None:
    assert _run("samePlace") == {"scrolled": [0], "entries": 2}


def test_what_a_view_asked_to_keep_comes_back_with_back_and_after_a_reload() -> None:
    out = _run("remembered")
    assert out == {"byBack": ["archivist"], "afterReload": ["later"]}


def test_each_event_names_the_pane_and_place_and_says_when_it_is_reached_by_going_back() -> None:
    assert _run("backFlag") == [
        ["shown", "downloads", "downloads", False],
        ["hidden", "downloads", "downloads", False],
        ["shown", "disk", "storage", False],
        ["hidden", "disk", "storage", True],
        ["shown", "downloads", "downloads", True],
        ["hidden", "downloads", "downloads", False],
        ["shown", "disk", "storage", False],
    ]


def test_back_after_a_filtering_of_activity_leads_to_where_activity_came_from() -> None:
    assert _run("filtered") == {"said": "Downloads", "at": "/downloads"}


def test_replacing_a_page_with_the_one_before_it_steps_back_to_it() -> None:
    assert _run("replacedByThePageBefore") == {"at": "/downloads", "index": 1, "back": "Settings"}


def test_a_tile_grows_into_its_page_and_nothing_moves_under_reduced_motion() -> None:
    out = _run("transitions")
    there, back = out["full"]
    tile, page = "connections", "you__views"
    assert there == {"kind": "grow", "before": [["page", tile]], "after": [["page", page]]}
    assert back == {"kind": "grow", "before": [["page", page]], "after": [["page", tile]]}
    assert out["calm"] == []
    # A browser without view transitions fades the new view in.
    assert out["fade"] == [150]


def test_a_page_seen_for_the_first_time_is_pictured_once_it_has_drawn_or_in_time() -> None:
    out = _run("firstDrawing")
    assert not out["drawn"]["early"] and not out["late"]["early"]
    assert sorted(out["drawn"]["pictured"]) == ["disk-fig", "page"]
    # one that has not drawn is pictured all the same, so a press never hangs on the server
    assert "page" in out["late"]["pictured"]


def test_an_open_menu_takes_escape_before_the_pane_goes_a_step() -> None:
    out = _run("escapeTaken")
    assert out["kept"] == ["/downloads", True]
    assert out["gone"] == ["/", False]


def test_the_browser_s_back_after_a_filter_tells_activity_to_list_again() -> None:
    out = _run("filterThenBack")

    assert out == {"told": ["shown activity history"], "filter": "", "title": "Activity"}


def test_the_pane_opens_in_a_page_loaded_anew_where_google_s_cast_script_has_been() -> None:
    out = _run("castPress")
    for way, place, asked in (
        ("press", "profile", "/pane/profile"),
        ("link", "history&h=action%3Dplays", "/pane/activity?action=plays"),
    ):
        got = out[way]
        # Nothing is drawn where the script is: the entry is made, and the page asked for at it.
        assert (got["left"]["open"], got["left"]["fetched"]) == (False, []), way
        assert got["left"]["reloads"] == [f"/?you={place}"], way
        assert (got["there"]["open"], got["there"]["reloads"]) == (True, []), way
        assert (got["there"]["fetched"][0], got["there"]["entries"]) == (asked, 2), way
        # One Back shuts it, on the same page.
        assert (got["back"]["at"], got["back"]["open"]) == ("/", False), way


def test_the_pane_loaded_anew_over_a_title_still_leads_back_to_it() -> None:
    out = _run("castFromATitle")
    assert out == {"label": "Quarry", "at": "/movie/1", "open": False}


def test_forward_to_the_pane_loads_the_page_anew_once_where_the_cast_script_has_been() -> None:
    out = _run("castForward")
    assert (out["left"]["open"], out["left"]["fetched"]) == (False, [])
    assert out["left"]["reloads"] == ["/?you=profile"]
    there = out["there"]
    assert (there["open"], there["reloads"], there["entries"]) == (True, [], 2)


def test_the_pane_opens_in_place_while_google_s_cast_script_is_not_on_the_page() -> None:
    out = _run("castNotAdded")
    assert (out["open"], out["reloads"], out["fetched"][0]) == (True, [], "/pane/profile")


def test_a_disks_addresses_open_after_a_reload_and_back_leads_up_to_disk_space() -> None:
    out = _run("diskPlaces")
    assert out["disk"] == [["Disk", "Disk space"], ["Disk space", "/storage"]]
    assert out["step"] == [
        ["Add a disk", "Add a disk"],
        ["Add a disk", "/storage/add"],
        ["Disk space", "/storage"],
    ]
    assert out["viewer"] == "/"
