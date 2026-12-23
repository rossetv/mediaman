"""The settings page scripts keep rows, forms and the save bar in step with what people do.

The real scripts run under node against a small fake DOM, so these check what
the page ends up showing, not how the scripts are written.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from mediaman.app import _TEMPLATE_DIR
from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
from mediaman.web.bundles import BUNDLES
from mediaman.web.models.settings import SettingsUpdate
from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "settings_harness.js"


def _run(scenario: str, *args: str) -> dict:
    result = run_node(HARNESS, scenario, *args, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_leaving_row_goes_when_its_height_closes_and_hands_focus_on() -> None:
    out = _run("leave")
    # the opacity fade ending first must not remove the row
    assert out["afterOpacity"] == {"present": True, "done": 0}
    assert out["afterHeight"] == {"present": False, "done": 1}
    assert out["focusOnNext"] is True
    # the focus handed on must not scroll the page
    assert out["noScroll"] is True
    # with no transition event at all the row still goes, and focus goes to the row before
    assert out["fallbackRemoved"] is True
    assert out["focusOnPrev"] is True


def test_discard_puts_back_the_last_saved_values() -> None:
    out = _run("savebar")
    assert out["dirty"] is True
    assert out["afterDiscard"] == {"value": "http://a", "checked": True, "dirty": False}
    # a save moves the point Discard returns to
    assert out["afterSave"] == {"value": "kept", "flag": False}
    assert out["afterSaveDiscard"] == {"value": "http://c", "flag": True}


def test_discard_asks_from_its_button_even_when_the_press_gave_it_no_focus() -> None:
    # Escape on the question gives the focus back to what had it as it opened.
    assert _run("savebar")["askedFromDiscard"] == [True, True, True]


def test_the_pages_room_for_the_bar_follows_the_bars_height() -> None:
    assert _run("saveBarHeight") == [{"--save-bar": "61px"}, {"--save-bar": "258px"}]


def test_a_save_bar_that_wraps_to_more_lines_eases_its_height_and_not_under_reduced_motion() -> (
    None
):
    out = _run("saveBarEases")
    assert out["full"] == [[["69px", "79px"], 200, "ease-out"]]
    assert out["calm"] == []


def test_unsaved_edits_anywhere_on_the_page_still_hold_a_redirect_once_settings_loads() -> None:
    assert _run("unsavedTogether") == {
        "elsewhereOnly": True,
        "neither": False,
        "askedOnce": True,
        "settingsOnly": True,
        "ownOnly": True,
    }


def test_a_settings_copy_replaced_by_a_fresh_load_no_longer_counts_as_unsaved() -> None:
    assert _run("unsavedAfterReload") == {"dirtyFirst": True, "afterReload": False}


def test_an_edit_made_during_a_save_stays_unsaved() -> None:
    out = _run("editDuringSave")
    unsaved = {"on": True, "button": "Save Settings", "disabled": False}
    assert out["during"] == unsaved
    assert "since" in out["status"]
    # the notice has a class the phone layout shows it by, and its live region stays in the page
    assert out["partial"] == [True, False]
    assert out["emptied"] is False
    assert out["keptPlace"] is True
    # Discard waits for the reply, then goes back to what was sent
    assert (out["discardWhileSending"], out["discardAfter"]) == (True, False)
    assert out["discarded"] == "first"
    assert (out["said"], out["after"]) == ("Saved ✓", unsaved)
    assert out["quiet"] == {"on": False, "button": "Save Settings", "disabled": False}


def test_any_edit_after_a_failed_save_puts_the_bar_back_to_unsaved() -> None:
    out = _run("editAfterFailure")
    failed = out["failed"]
    assert (failed["button"], failed["error"]) == ("Try again", True)
    assert failed["status"] == "That’s a lot at once. Wait a minute, then try again."
    for edited in ("typed", "switched"):
        assert out[edited] == {
            "button": "Save Settings",
            "primary": True,
            "error": False,
            "status": "Edits apply to every section at once.",
        }


def test_new_rows_land_where_the_server_lists_them() -> None:
    out = _run("insertOrder")
    assert out["userRows"] == ["1", "2", "3", "4", "5"]
    # the accessible name starts with the visible text
    assert out["roleName"] == {"text": "Viewer", "aria": "Viewer: role of bob"}
    # a row that comes in leaves the notes of the forms in the rows already there
    assert out["hints"] == [2, 2, 2, 2]


def test_the_team_list_shows_each_person_s_own_picture_as_decoration() -> None:
    assert _run("avatars") == [
        {"src": "/static/avatars/avatar-03.svg", "alt": "", "hidden": "true"},
        {"src": "/api/avatars/2?v=ab&s=224", "alt": "", "hidden": "true"},
    ]


def test_the_team_list_says_whose_plex_is_linked_and_offers_unlink_for_others_only() -> None:
    assert _run("plexLinks")["states"] == [
        {"text": "Plex linked 1\u00a0Oct", "unlink": None},
        {"text": "Plex linked 12\u00a0Nov", "unlink": "Unlink Plex"},
        None,
    ]


def test_unlinking_someone_s_plex_folds_their_state_away_and_hands_the_focus_on() -> None:
    out = _run("plexLinks")
    assert out["declined"] == {"sent": [], "there": True}
    assert out["sent"] == ["/api/users/2/plex-link"]
    assert out["gone"] is True
    # once unlinked, the menu offers it no more, and the focus is back on the menu's button
    assert out["offered"] is False
    assert out["focused"] == "more"
    assert out["toasts"] == ["Unlinked bob’s Plex account."]


def test_a_link_already_gone_is_unlinked_and_a_failed_unlink_stays_and_says_why() -> None:
    assert _run("plexUnlinkRefused", "404") == {"there": False, "errors": [], "busy": None}
    assert _run("plexUnlinkRefused", "500") == {"there": True, "errors": ["why"], "busy": None}


def test_add_user_form_that_is_sending_stays_open_with_what_was_typed() -> None:
    out = _run("busyAddForm")
    assert out == {"hidden": False, "value": "typed"}


def test_rate_limited_service_is_not_counted_as_not_connected() -> None:
    out = _run("rail")
    assert "warn" in out["plex"].split()
    assert out["badge"] == "1"


def test_the_list_says_how_many_services_are_not_answering_or_how_many_are_connected() -> None:
    # Plex and TMDB set up; Email, which mediaman needs, is not; the rest, which it can do
    # without, are only not set up.
    out = _run("listLine")
    assert out["down"]["text"].replace("\u00a0", " ") == (
        "2 services need attention · 1 connected · 2 not set up"
    )
    assert out["down"]["bad"] is True
    assert out["up"]["text"].replace("\u00a0", " ") == (
        "Email not set up · 2 connected · 2 not set up"
    )
    assert out["up"]["bad"] is True


def test_a_refused_key_reads_as_refused_and_is_counted_apart_from_not_answering() -> None:
    out = _run("refusedKey")
    first = out["first"]
    assert first["plex"] == {"label": "Not answering", "refused": False, "err": True}
    for svc in ("tmdb", "ai"):
        assert first[svc]["refused"] is True and first[svc]["err"] is True
        assert "refused" in first[svc]["label"].lower()
        assert "answering" not in first[svc]["label"].lower()
    # the list's line is the shared summary, which counts every service needing attention
    assert first["line"].replace("\u00a0", " ") == (
        "4 services need attention · 0 connected · 1 not set up"
    )
    assert first["badge"] == "3"
    assert first["aria"].startswith("Integrations, 4\u00a0services\u00a0need\u00a0attention")
    assert out["after"] == {"label": "Not answering", "refused": False, "err": True}


def test_pressed_test_that_is_rate_limited_warns_and_is_not_counted() -> None:
    out = _run("manualRateLimit")
    assert "warn" in out["pill"].split()
    assert "err" not in out["pill"].split()
    assert out["label"].strip().endswith("Rate limited")
    assert out["badge"] is None


def test_new_user_row_enters_only_after_the_add_form_has_closed() -> None:
    out = _run("addUserOrder")
    assert out["afterCreate"] == {"rows": 1, "open": True}
    assert out["whileClosing"] == {"rows": 1, "shut": True, "hidden": False}
    assert out["afterClose"] == {"rows": 2, "hidden": True, "submitDisabled": False}
    # focus goes back to the button without scrolling the page to it
    assert out["refocus"] == {"onButton": True, "preventScroll": True}
    # ...and the button is scrolled into view only once the fold has ended
    assert out["scrollWhileClosing"] == 0
    assert out["scrollAfterClose"] == [{"block": "nearest", "behavior": "smooth"}]


def test_form_message_clears_when_the_person_types_again() -> None:
    out = _run("clearOnInput")
    assert out["shown"] and out["afterInput"] == ""
    assert out["nlShown"] and out["afterChange"] == ""


def test_account_message_clears_on_edit_but_not_while_sending() -> None:
    out = _run("accountClearOnInput")
    assert out["shown"] and out["afterInput"] == ""
    assert out["whileSending"] == {"text": "Saving…", "disabled": True}


def test_newsletter_panel_ignores_its_toggle_and_cancel_while_sending() -> None:
    out = _run("newsletterBusy")
    assert out["whileSending"] == {"hidden": False, "toggle": "Send now", "disabled": True}
    assert out["afterwards"] == {"toggle": "Send now"}


def test_the_weekly_email_s_send_now_keeps_its_name_open_and_shut_and_says_which_it_is() -> None:
    assert _run("newsletterToggle") == {
        "open": ["Send now", "true"],
        "shut": ["Send now", "false"],
    }


def test_newsletter_is_sent_only_after_confirming_how_many_people_get_it() -> None:
    out = _run("newsletterConfirm")
    assert len(out["asked"]) == 1 and "3 people" in out["asked"][0]
    assert out["sentBefore"] == 0
    assert out["declined"] == {"sent": 0, "disabled": False}
    assert "1 person?" in out["one"]
    assert out["sent"] == [["a@x"]]
    assert out["asks"] == 3


def test_a_newsletter_sent_in_the_background_is_followed_and_its_outcome_told_in_a_toast() -> None:
    out = _run("newsletterFollows")
    sent = out["sent"]
    # nothing is told until the send is over, and the button waits for it
    assert sent["sending"] == {"disabled": True, "told": 0}
    assert sent["reads"] == 2
    assert sent["said"] == {"ok": ["Sent to 2 recipients"], "err": []}
    assert out["partly"]["said"]["err"] == ["Sent to 1 of 3 (2 failed)"]
    assert out["failed"]["said"] == {"ok": [], "err": ["Mail refused"]}
    for case in ("shapeless", "lost"):
        assert out[case]["said"]["ok"] == [] and len(out[case]["said"]["err"]) == 1, case
    # a send that was accepted and then lost track of is never put as one to try again
    for case in ("lost", "halfSent", "unanswered"):
        words = out[case]["said"]["err"][0]
        assert re.fullmatch(r"This started at \d\d:\d\d and may already have gone out\.", words), (
            case
        )
    # a send the server named is followed by its name, so a newer send's outcome is not taken
    assert out["named"]["urls"] == ["/api/newsletter/send/status?send_id=a%20b"] * 2
    assert out["sent"]["urls"] == ["/api/newsletter/send/status"] * 2
    for case, seen in out.items():
        assert seen["disabled"] is False, case
        assert "undefined" not in seen["shown"], case


def test_the_line_beside_the_send_button_says_when_the_last_one_went_and_to_how_many() -> None:
    out = _run("newsletterFollows")
    latest = r"Last sent today at \d\d:\d\d to 2 people\."
    assert out["line"]["before"] == "Last sent 6\u00a0Mar 2020 to 1 person."
    assert re.fullmatch(latest, out["line"]["after"])
    assert out["sent"]["before"] == out["sent"]["after"] == ""  # never sent
    # after losing track, it is read again, also when mediaman does not answer at once
    for case in ("halfSent", "unanswered"):
        assert re.fullmatch(latest, out[case]["after"]), case


def test_panels_say_whether_they_are_open_and_give_the_focus_back() -> None:
    out = _run("panelToggles")
    ids = ("newsletter-send-panel", "add-user-fold")
    shut = [["false", i] for i in ids]
    assert out["shut"] == out["shutAgain"] == shut
    assert out["open"] == [["true", i] for i in ids]
    assert (out["taken"], out["sentFocus"], out["cancelFocus"]) == (True, True, True)
    # someone who went elsewhere during the send keeps their place
    assert out["movedOn"] is True


def test_the_newsletter_buttons_keep_the_focus_after_a_click_that_gave_them_none() -> None:
    assert _run("newsletterWithoutFocus") == dict.fromkeys(("open", "close"), True)


def test_the_bar_does_not_say_saving_while_the_password_is_asked_for() -> None:
    out = _run("reauthWait")
    ((look, words),) = out["asked"]
    assert look == {
        "text": "Save Settings",
        "disabled": True,
        "status": "Confirm it’s you to save.",
    }
    assert words == {"title": "Confirm it’s you"}
    assert out["cancelled"] == {
        "text": "Try again",
        "disabled": False,
        "status": "Not saved. Confirm it’s you to save.",
    }


def test_a_refused_field_leaves_save_on_the_button_and_a_server_fault_try_again() -> None:
    out = _run("refusedButton")
    assert out["outOfRange"] == {"text": "Save Settings", "danger": False}
    assert out["serverFault"] == {"text": "Try again", "danger": True}


def test_the_save_bar_is_hidden_when_its_slide_away_ends_and_not_before() -> None:
    out = _run("barLeaves")
    assert out["shown"] == {"on": True, "leaving": False}
    assert out["discarded"] == {"on": False, "leaving": True}
    assert out["gone"] == out["timed"] == {"on": False, "leaving": False}
    assert out["back"] == {"on": True, "leaving": False}


def test_a_save_from_a_card_gives_the_focus_back_only_for_a_key_press() -> None:
    assert _run("saveFrom") == {"pointer": False, "keyboard": True}


def test_an_address_for_tvs_from_a_page_left_open_is_not_refused() -> None:
    # Nothing reads it any more, so what such a page sends is never a reason to refuse the save.
    for sent in ("http://localhost", "watch.example.org", "https://u:p@watch.example.org/x?y"):
        assert SettingsUpdate(tv_address=sent).tv_address == sent
    long = "https://watch.example.org/" + "x" * 5000
    assert SettingsUpdate(tv_address=long).tv_address == long


def test_a_refused_save_brings_the_refused_field_out_from_under_the_bar() -> None:
    assert _run("refusedInView") == {
        "revealed": ["setg-row"],
        "focus": "base_url",
        "roomAboveBar": 11,
    }


def test_refused_field_is_named_by_its_label_in_a_sentence() -> None:
    text = _run("fieldError")["text"]
    assert "Web address: enter an address that starts with http:// or https://." in text
    assert "enter a number from 1 to 365 days." in text
    # a label that already names the unit does not have it said twice
    assert "Minimum age: enter a number from 1 to 365 days." in text
    assert "in days must" not in text
    # a field the page does not show falls back to its key in words
    assert "Mystery key: that value can’t be saved." in text
    assert "base_url" not in text and "got" not in text


def test_each_refused_field_is_marked_with_its_reason_until_it_is_edited() -> None:
    out = _run("refusedMarks")
    reason_class = "fld-sub is-err setg-refused"
    assert out["url"] == {
        "invalid": "true",
        "reasonClass": reason_class,
        "reason": "Web address: add a server name after http:// or https://.",
        "describedBy": "base_url-refused",
    }
    assert out["age"] == {
        "invalid": "true",
        "reasonClass": reason_class,
        "reason": "Minimum age: enter a number from 1 to 365 days.",
        "describedBy": "min_age_days-refused",
    }
    assert out["ageReasonEndsRow"] == "min_age_days-refused"
    assert out["focus"] == "base_url"
    unmarked = {"invalid": None, "reason": None, "reasonClass": None, "describedBy": None}
    assert out["afterEdit"] == {"url": unmarked, "age": out["age"]}
    assert out["afterNextSave"] == unmarked


def test_a_refused_address_is_left_out_and_the_other_edits_are_saved() -> None:
    out = _run("urlRefusedOthersSaved")
    reason = "Plex URL can’t be used: its server can’t be found, or mediaman may not connect to it."
    mixed = out["mixed"]
    assert mixed["sent"] == [
        {"plex_url": "http://plex.bad", "site_name": "new"},
        {"site_name": "new"},
    ]
    assert mixed["after"] == {
        # what was typed stays in the field, marked with the server's reason
        "plex": "http://plex.bad",
        "invalid": "true",
        "reason": reason,
        "saved": {"plex_url": "http://plex.old", "site_name": "new"},
        "status": "Saved, except Plex URL.",
        "button": "Save Settings",
        "danger": False,
        "dirty": True,
    }
    assert out["mended"] is None
    assert out["next"]["sent"] == [{"plex_url": "http://plex.good"}]
    assert out["next"]["after"]["saved"] == {"plex_url": "http://plex.good", "site_name": "new"}
    alone = out["alone"]
    assert alone["sent"] == [{"plex_url": "http://plex.bad"}]
    assert alone["after"]["invalid"] == "true"
    assert alone["after"]["status"] == reason
    assert alone["after"]["saved"]["plex_url"] == "http://plex.good"


def test_a_number_outside_its_range_is_refused_before_it_is_sent() -> None:
    out = _run("rangeChecked")
    assert out["sentHigh"] == 0
    assert out["status"] == "Grace period: enter a number from 1 to 90 days."
    assert (out["invalid"], out["focus"]) == ("true", True)
    assert out["sentLow"] == 0
    assert out["sentInRange"] == [90]
    assert out["invalidAfter"] is None


def test_a_save_refused_for_lost_admin_rights_says_so() -> None:
    lost = "You no longer have admin access. Reload the page."
    assert _run("noAdmin")["said"] == [
        lost,
        lost,
        "You must change your password before continuing.",
    ]


def test_an_admin_resets_someone_elses_password_and_sees_it_once() -> None:
    out = _run("userReset")
    assert (out["ownHasButton"], out["shutAtFirst"]) == (False, True)
    assert out["notConfirmed"] == {"sent": 0, "open": False}
    assert out["shown"] == {
        "sent": ["/api/users/2/reset-password"],
        "open": True,
        "value": "Abcd-Efgh-2345-Jkmn",
        "readOnly": True,
        "focused": True,
        "asked": "Confirm it’s you",
    }
    assert out["copied"] == ["Abcd-Efgh-2345-Jkmn"]
    # Done forgets the password and gives the focus back to the button
    assert out["done"] == {"open": False, "value": "", "focused": True}
    assert out["refused"] == {
        "open": False,
        "errors": ["Too many changes. Try again in 1 minute."],
        "label": "Actions for bob",
        "busy": None,
    }


def test_role_change_updates_the_row_in_place_and_keeps_focus() -> None:
    out = _run("roleInPlace")
    assert out == {
        "sameRow": True,
        "text": "Admin",
        "admin": True,
        "checked": ["admin"],
        "focused": True,
        "busy": None,
    }


def test_enter_twice_on_the_pill_just_after_a_role_change_sends_nothing_more() -> None:
    out = _run("roleTwice")
    # the menu opens on the role just chosen, so the second Enter picks it again: nothing to send
    assert out == {"sent": ["admin"], "focusedOn": "admin", "text": "Admin", "focused": True}


def test_the_role_and_actions_menus_answer_the_keys_people_use() -> None:
    out = _run("menuKeys")
    keys = ["open", "ArrowDown", "ArrowDown", "ArrowDown", "ArrowUp", "ArrowUp", "Home", "End"]
    # the role menu opens on the role the user has; past either end the arrows wrap round
    role = ["viewer", "admin", "viewer", "admin", "viewer", "admin", "viewer", "admin"]
    more = ["email", "reset", "delete", "email", "delete", "reset", "email", "delete"]
    for menu, at in (("role", role), ("more", more)):
        got = out[menu]
        assert got["steps"] == [list(s) for s in zip(keys, at, strict=True)], menu
        # Escape is the menu's, so the sheet round Settings stays; the focus goes back to the button
        assert got["escape"] == {"taken": True, "open": "false", "onButton": True}, menu
        # Tab shuts the menu and goes on from the button, as the browser moves it
        assert got["tab"] == {"taken": False, "open": "false", "onButton": True}, menu
        assert got["fromUp"] == at[-1], menu


def test_a_role_change_refused_or_cancelled_goes_back_to_the_role_the_user_has() -> None:
    out = _run("roleRefused")
    chosen = {"text": "Admin", "admin": True}
    back = {"text": "Viewer", "admin": False}
    assert out["refused"]["during"] == {**chosen, "errors": []}
    assert out["refused"]["after"] == {**back, "errors": ["Too many changes."]}
    # a cancelled password says nothing more
    assert out["cancelled"]["during"] == {**chosen, "errors": ["Too many changes."]}
    assert out["cancelled"]["after"] == {**back, "errors": ["Too many changes."]}


def test_an_admin_changes_someones_email_in_their_row() -> None:
    out = _run("userEmail")
    assert (out["ownHasButton"], out["shutAtFirst"]) == (False, True)
    assert out["opened"] == {"open": True, "value": "old@x.example", "focused": True}
    assert out["refused"] == {
        "open": True,
        "value": " ann@x.example ",
        "msg": "Another user has this address.",
        "focused": True,
        "sub": "old@x.example · joined 2\u00a0Jan",
    }
    assert out["clearedOnInput"] == ""
    assert out["cancelled"] == {"open": True, "msg": ""}
    assert out["sending"] == {"sent": 1, "open": True, "busy": "true"}
    assert out["saved"] == {
        "open": False,
        "sub": "new@x.example · joined 2\u00a0Jan",
        "focused": True,
        "sent": ["/api/users/2/email", "ann@x.example"],
        "busy": None,
    }
    assert out["again"] == out["forgotten"] == "new@x.example"
    assert out["removed"] == {
        "sub": "new@x.example · joined 2\u00a0Jan",
        "sent": ["/api/users/2/email", ""],
        "msg": "An email address can be changed but not removed.",
        "open": True,
    }


def test_focus_comes_back_after_a_change_whose_button_took_none() -> None:
    assert _run("userEmailSavedWithoutFocus") == {
        "email": True,
        "role": True,
        "delete": True,
        "addUser": True,
    }


def test_a_role_change_or_delete_is_sent_once_from_a_control_that_keeps_the_focus() -> None:
    out = _run("rowActions")
    assert out["role"] == {
        "dropped": False,
        "busy": "true",
        "runs": 1,
        "meanwhile": {"text": "Admin", "open": "false"},
        "again": None,
        "text": "Viewer",
        "focused": True,
    }
    assert out["delete"] == {
        "dropped": False,
        "busy": "true",
        "label": "Deleting bob",
        "runs": 1,
        "again": None,
        "idle": True,
        "focused": True,
    }


def test_the_password_dialog_for_a_delete_names_the_delete() -> None:
    words = _run("deleteWords")
    assert words["title"] == "Confirm it’s you"
    assert "delete bob" in words["descText"]
    assert words["confirmVariant"] == "danger"
    assert "delete" in words["confirmLabel"] and "save" not in json.dumps(words)


def test_a_form_shut_by_a_click_hands_the_focus_to_what_opened_it() -> None:
    assert _run("shutWithoutFocus") == {
        "emailCancel": True,
        "emailAgain": True,
        "addCancel": True,
        "addAgain": True,
    }


def test_library_count_never_says_more_are_selected_than_plex_has() -> None:
    assert _run("libraryCount") == {
        "unreachable": "3 selected",
        "none": "3 selected",
        "oneGone": "3 of 4 selected",
    }


def test_services_show_how_they_last_answered_and_are_tested_one_by_one_when_due() -> None:
    out = _run("keptThenTested")
    assert out["first"] == {
        "ai": "Not answering",
        "omdb": "Connected",
        "tmdb": "Connected 2 days ago",
        "plex": "Testing…",
    }
    assert out["one"] == ["tmdb"]
    # The one that failed comes last, and the one answered lately is left alone.
    assert out["order"] == ["tmdb", "plex", "openai"]
    assert (out["then"]["tmdb"], out["then"]["plex"]) == ("Connected", "Connected")


def test_a_failed_service_is_tested_each_minute_while_someone_looks_until_it_answers() -> None:
    out = _run("keptThenTested")
    assert out["unseen"] == 3
    assert out["again"] == ["openai"]
    assert (out["healed"], out["left"]) == ("Connected", 0)


def test_the_libraries_and_disks_are_read_only_once_their_section_is_shown() -> None:
    out = _run("librariesOnShow")
    assert (out["before"], out["after"]) == (0, ["/api/plex/libraries"])
    # What a save sends does not wait for them.
    assert out["kept"] == {"libs": ["1"], "disk": {"1": {"path": "/tv"}}}
    assert not out["changes"]


def test_two_libraries_on_one_folder_ask_the_disk_once() -> None:
    assert _run("diskUsageAsks") == {
        "asked": [
            "/api/settings/disk-usage?path=%2Fmovies",
            "/api/settings/disk-usage?path=%2Ftv",
        ]
    }


def test_a_test_says_test_and_tells_nothing_of_saved_settings_while_its_card_is_edited() -> None:
    out = _run("testWhileUnsaved")
    plain = ["Test", "Test"]
    assert out["clean"] == out["putBack"] == out["saved"] == out["discarded"] == plain
    assert out["edited"] == out["afterTest"] == plain
    assert out["quiet"] == 0
    # a stale "Test saved" left in the button is put right by the next repaint
    assert out["textKept"] is False
    assert out["told"] == []


def test_a_save_sends_only_the_settings_that_were_changed() -> None:
    out = _run("changedOnly")
    # text the browser kept from before the page was left is an unsaved edit
    assert out["leftTyped"] is True
    # and a switch is saved as it is drawn
    assert out["hidden"] == "false"
    assert out["restored"] == {"scan_time": "10:00"}
    assert out["one"] == {"keep_free_gb": 20}
    assert out["two"] == {"base_url": "http://b", "openai_model": "other"}
    # a day count that is no whole number goes as typed, for the server to refuse, never cut down
    assert out["fraction"] == {"keep_free_gb": "30.5"}


def test_a_cleared_scan_time_is_refused_in_the_bar_and_not_said_to_be_saved() -> None:
    out = _run("blankScanTime")
    refused = out["refused"]
    assert refused["sent"] == 0
    assert refused["error"] is True
    assert "Scan time" in refused["status"]
    assert "saved" not in refused["status"].lower()
    assert out["fixed"] == {"scan_time": "11:30", "base_url": "http://b"}


def test_an_edit_that_is_put_back_leaves_nothing_unsaved() -> None:
    out = _run("putBack")
    assert out["start"] is False
    for edited in ("text", "path", "pill"):
        assert out[edited] == [True, False], edited
    assert out["failed"] == [True, False, False]
    assert (out["whileSaving"], out["saved"], out["after"]) == (True, "Saved ✓", False)


def test_a_retry_after_the_password_sends_what_was_first_sent() -> None:
    out = _run("retryAfterPassword")
    assert out["sent"] == [["1", "2"], ["1", "2"]]
    # with the selection it was changed from, so the server can tell what was changed
    assert out["bases"] == [["1"], ["1"]]
    # what was chosen while the dialog was open is still unsaved
    assert out["unsaved"] is True
    assert out["discarded"] == ["1", "2"]


def test_a_librarys_folder_survives_every_redraw_and_only_a_cleared_one_is_sent_as_cleared() -> (
    None
):
    out = _run("diskRows")
    # the threshold nothing reads is kept as stored: none for a library that never had one
    assert out["firstSave"] == {"1": {"path": "/a", "threshold": 0}}
    assert out["afterAnotherPill"] == "/a"
    assert out["typedBeforeSaving"] == out["selectedAgain"] == "/b"
    assert out["restored"] == "/a"
    assert out["discarded"] == ["", "/b"]
    assert out["afterFailure"] == "/new"
    assert out["late"] == "/a"
    # nothing is sent of a library whose folder was not changed
    assert out["deselectedSave"] == {"2": {"path": "/b", "threshold": 0}}
    assert out["clearedSave"] == {"1": {"path": "", "threshold": 0}}
    assert out["afterFailureSave"] == {"2": {"path": "/new", "threshold": 0}}
    for untouched in (
        "afterAnotherPillSave",
        "discardedSave",
        "beforeListSave",
        "unreadableSave",
        "unreachableSave",
    ):
        assert out[untouched] is None


def test_a_stored_threshold_nothing_reads_is_sent_back_with_a_changed_folder() -> None:
    out = _run("keptThreshold")
    assert out == {"1": {"path": "/new", "threshold": 80}}


def test_thresholds_stored_as_no_object_do_not_stop_the_page_saving() -> None:
    out = _run("strayThresholds")
    saved = {"base_url": "b", "disk_thresholds": {"1": {"path": "/a", "threshold": 0}}}
    assert out == {"odd": saved, "5": saved, "true": saved}


def test_what_a_failed_save_may_have_stored_stays_unsaved_until_one_is_answered() -> None:
    out = _run("unanswered")
    unsaved, refused = [True, True], [False, False]
    assert out["on"] == {"undefined": unsaved, "0": unsaved, "503": unsaved, "422": refused}
    assert "may have been stored" in out["says"][0]
    # with the class by which phones show it
    assert out["says"][1] is True
    assert out["refused"] is True
    assert out["next"] == {"base_url": "a"}
    assert (out["answered"], out["forgotten"]) == (False, False)


def test_an_undo_never_overrides_what_another_page_has_set_since() -> None:
    out = _run("undo")
    library, folder, higher, days = (
        out[c] for c in ("otherLibrary", "otherPath", "otherHigher", "otherDays")
    )
    assert (library["sent"], library["pills"]) == ([], ["4"])
    assert (folder["sent"], folder["limit"]) == ([], "/b")
    # what else was edited is still sent
    assert (higher["sent"], higher["limit"]) == ([{"base_url": "b"}], "/d")
    assert (days["sent"], days["days"][0]) == ([], "3")
    # a value that evicts more than the one put back is the other page's all the same
    lower, address = out["otherLowerDays"], out["otherAddress"]
    assert (lower["sent"], lower["days"][0]) == ([], "40")
    assert (address["sent"], address["url"]) == ([], "c")
    for case, name in (
        (library, "L3"),
        (folder, "folder of L1"),
        (higher, "folder of L1"),
        (days, "Keep free gb"),
        (lower, "Keep free gb"),
        (address, "Base url"),
    ):
        assert name.lower() in case["told"].lower()
        assert case["on"] is False


def test_an_undo_of_a_save_that_never_arrived_sends_nothing() -> None:
    out = _run("undo")["notStored"]
    assert (out["sent"], out["told"], out["on"]) == ([], "", False)
    assert (out["pills"], out["limit"], out["days"][0], out["url"]) == (["1"], "/a", "14", "a")


def test_an_undo_that_lets_no_more_be_evicted_is_sent_over_what_the_lost_save_stored() -> None:
    out = _run("undo")["undone"]
    (sent,) = out["sent"]
    assert sorted(sent.pop("plex_libraries")) == ["1", "4"]
    assert sorted(sent.pop("plex_libraries_base")) == ["1", "3", "4"]
    assert sent == {
        "keep_free_gb": 14,
        "base_url": "a",
        "disk_thresholds": {"1": {"path": "/a", "threshold": 80}},
    }
    # 4 was selected by another page
    assert (out["pills"], out["told"], out["on"]) == (["1", "4"], "", False)


def test_an_undo_that_lets_more_be_evicted_is_left_to_the_person() -> None:
    out = _run("undo")
    less = out["lessRoom"]
    assert (less["sent"], less["on"]) == ([], False)
    assert (less["pills"], less["limit"], less["days"]) == (["1"], "/a", ["5"])
    for name in ("L3", "Keep free gb"):
        assert name in less["told"]
    # a folder given back to a library lets its disk be evicted from again
    assert (out["refolder"]["sent"], out["refolder"]["limit"]) == ([], "")
    assert "older of L1" in out["refolder"]["told"]
    assert out["chosenAgain"] == {
        "plex_libraries": ["4", "3"],
        "plex_libraries_base": ["4"],
    }
    assert out["oldValueChosen"] == {"keep_free_gb": 14}


def test_a_stored_value_its_field_cannot_hold_leaves_nothing_unsaved() -> None:
    out = _run("undo")["held"]
    assert (out["sent"], out["url"], out["on"]) == ([], "", False)


def test_an_edit_a_lost_save_sent_that_is_not_put_back_is_sent_again() -> None:
    out = _run("undo")["kept"]
    (sent,) = out["sent"]
    assert sorted(sent.pop("plex_libraries")) == ["1", "3", "4"]
    assert sorted(sent.pop("plex_libraries_base")) == ["1", "4"]
    assert sent == {
        "keep_free_gb": 20,
        "base_url": "b",
        "disk_thresholds": {"1": {"path": "/b", "threshold": 80}},
    }
    assert (out["told"], out["on"]) == ("", False)


def test_an_undo_whose_own_save_is_lost_still_gives_way_to_another_page() -> None:
    out = _run("undo")["undoLost"]
    assert (out["sent"], out["days"][0], out["on"]) == ([], "40", False)
    assert "Keep free gb" in out["told"]


def test_nothing_is_saved_while_the_server_cannot_be_asked_about_a_lost_save() -> None:
    out = _run("undo")["unknown"]
    assert (out["sent"], out["days"][0], out["on"], out["error"]) == ([], "14", True, True)
    assert "nothing was saved" in out["says"]


def test_what_is_typed_while_the_server_is_asked_about_a_lost_save_stays_unsaved() -> None:
    out = _run("undo")["meanwhile"]
    assert out["sent"] == [{"base_url": "b"}]
    assert (out["limit"], out["url"], out["on"]) == ("/mid ", "typing", True)
    # beside what the server has
    assert (out["pills"], out["days"][0]) == (["1", "2"], "40")


def test_discard_after_a_failed_save_goes_back_to_what_the_server_has() -> None:
    out = _run("discardUnanswered")
    assert out["notStored"] == {
        "on": False,
        "field": "a",
        "pills": ["1"],
        "limit": "",
        "toasts": 0,
        "puts": 1,
    }
    assert out["stored"] == {
        "on": False,
        "field": "b",
        "pills": ["1", "2"],
        "limit": "/a",
        "toasts": 1,
        "puts": 1,
    }
    for name in ("Base url", "whether L2 is looked after", "folder of L1"):
        assert name in out["told"]
    assert out["forgotten"] is False
    assert out["after"] == [True, {"base_url": "a"}]
    # nothing is thrown away while the server cannot be asked
    assert out["unknown"] == {
        "on": True,
        "field": "b",
        "pills": ["1", "2"],
        "limit": "/a",
        "toasts": 0,
        "puts": 1,
    }
    assert out["error"] is True


def test_a_secret_a_failed_save_may_have_stored_is_named_when_it_cannot_be_put_back() -> None:
    out = _run("unansweredSecret")
    ((told,), puts) = out["putBack"]
    assert told.count("Plex token") == 1 and puts == 0
    assert out["savedAgain"] == [{"plex_token": "new"}, ""]
    assert out["discarded"][0] == "****" and "Plex token" in out["discarded"][1][0]
    assert out["gone"] == ["", 1]


def test_the_bar_does_not_call_saved_changes_unsaved() -> None:
    out = _run("savedWords")
    assert out["before"] == "Unsaved changes"
    assert (out["saved"]["msg"], out["saved"]["button"]) == ("No unsaved changes", "Saved ✓")
    # with nothing to discard, Discard does not ask
    assert out["discardDisabled"] is True
    assert (out["edited"]["msg"], out["edited"]["button"]) == ("Unsaved changes", "Save Settings")
    assert out["gone"] == [False, "Unsaved changes", False]


def test_a_save_that_left_an_undo_out_says_so_in_the_bar() -> None:
    out = _run("keptWords")
    kept = out["kept"]
    assert kept["button"] == "Save Settings"
    # the bar names it, and no toast says it again
    assert kept["status"] == "Saved. Keep free gb was left as it was stored."
    # with the class by which phones show it
    assert (kept["msg"], kept["partial"]) == ("No unsaved changes", True)
    assert (kept["on"], kept["told"]) == (True, 0)
    assert out["gone"] == [False, False]
    assert "since" in out["edited"] and "Keep free gb was left" in out["edited"]
    # where the save then failed, the bar says that and the toast names it
    assert "try again" in out["failed"]["status"].lower()
    assert len(out["failed"]["told"]) == 1 and "Keep free gb" in out["failed"]["told"][0]
    assert out["still"] is True
    assert out["beside"] == 0


def test_what_was_left_as_stored_is_told_once_when_an_edit_ends_the_bar_that_says_it() -> None:
    out = _run("keptWords")
    for after in (out["early"], out["undone"]):
        assert "as it was stored" not in after["status"]
        assert len(after["told"]) == 1 and "Keep free gb" in after["told"][0]
    assert (out["early"]["on"], out["undone"]["on"]) == (True, False)
    assert out["earlyOnce"] == 1


def test_a_save_gives_the_focus_back_when_it_is_answered_and_not_when_the_bar_goes() -> None:
    out = _run("keptWords")
    assert out["focusAtAnswer"] is True
    assert out["hidden"] == {"on": False, "focus": True, "told": 0}


def test_an_emptied_secret_is_removed_only_after_confirming() -> None:
    out = _run("clearSecret")
    removed = out["removed"]
    assert len(removed["asked"]) == 1 and "Plex Token" in removed["asked"][0]
    assert removed["atAsk"] == {"button": "Save Settings", "sent": 0}
    assert removed["sent"] == [{"plex_token": "__CLEAR__"}]
    assert (removed["field"], removed["on"]) == ("", False)
    assert out["after"] == {"base_url": "b"}
    # said no: the field shows the stored secret again
    assert out["kept"] == {
        "asked": 1,
        "sent": 0,
        "field": "****",
        "on": False,
        "disabled": False,
        "focus": True,
    }
    assert out["keptRest"] == {
        "sent": [],
        "field": "****",
        "url": "b",
        "on": True,
        "disabled": False,
    }
    assert out["then"] == {"base_url": "b"}


def test_removing_several_secrets_names_them_and_what_stops_in_one_sentence_each() -> None:
    assert _run("clearSecret")["several"] == (
        "mediaman will delete the saved Plex Token and OMDB API Key. "
        "What uses them stops working until you enter them again."
    )


def test_the_bar_does_not_answer_while_a_confirmed_removal_is_sent() -> None:
    assert _run("clearSecret")["removing"] == {
        "sent": 1,
        "save": True,
        "discard": True,
        "label": "Saving…",
        "labelAfterEdit": "Saving…",
    }


def test_keeping_a_secret_the_server_still_has_ends_the_doubt_of_its_lost_removal() -> None:
    out = _run("clearSecret")
    assert out["keptAfterLost"] == {"field": "****", "on": False, "sent": 0}
    # but what a lost replacement stored is as unknown as before
    assert out["keptAfterLostReplacement"] == {"field": "****", "on": True, "sent": 0}


def test_an_edit_inside_the_mask_never_replaces_the_saved_secret() -> None:
    out = _run("secretMask")
    for typed, after in out["sent"].items():
        assert (after["sent"], after["field"], after["on"]) == ([], "****", False), typed
        assert "Plex Token stays" in after["says"] or "for Plex Token" in after["says"], typed
        # what was typed beside the mask breaks the rule; asterisks alone are nothing new
        assert ("Nothing new" in after["says"]) is (not typed.strip("*")), typed
        assert ("can’t start or end with ****" in after["says"]) is bool(typed.strip("*")), typed
    rest = out["rest"]
    assert (rest["sent"], rest["field"], rest["on"]) == ([{"base_url": "b"}], "****", False)
    assert "Plex Token" in rest["says"]
    assert out["real"] == [{"plex_token": "a*b*"}]


def test_a_mask_typed_where_no_secret_is_stored_is_refused_by_the_rule() -> None:
    for typed, after in _run("secretMask")["none"].items():
        assert (after["sent"], after["field"]) == ([], ""), typed
        assert "can’t start or end with ****" in after["says"], typed
        assert "Nothing new" not in after["says"], typed


def _saved_secret_field() -> str:
    """The Plex token's field as the server renders it for a stored token, as fake-DOM arrays."""
    from tests.unit.web.test_settings_ai_card import _ENV, _Spec

    html = _ENV.from_string(
        '{% import "_components.html" as c %}'
        '{{ c.inp_secret("plex_token", value="****", placeholder="Paste the token",'
        ' aria_label="Plex token") }}'
    ).render()
    assert "****" not in html
    parser = _Spec()
    parser.feed(html)
    return json.dumps(parser.root[2])


def _secret_field() -> dict[str, Any]:
    return _run("secretField", _saved_secret_field())


def test_a_saved_secret_stands_as_saved_and_never_puts_the_mask_in_its_input() -> None:
    out = _secret_field()
    assert out["loaded"] == {
        "value": "****",
        "typed": "",
        "type": "password",
        "on": False,
        "saved": True,
        "replacing": False,
    }
    # Replace gives an empty input to type in, and changes nothing until something is typed
    assert out["replacing"]["typed"] == "" and out["replacing"]["replacing"] is True
    assert out["replacing"]["focused"] is True and out["replacing"]["on"] is False


def test_show_reveals_what_is_typed_and_cancel_goes_back_to_saved() -> None:
    out = _secret_field()
    assert (out["shown"]["type"], out["shown"]["value"], out["shown"]["on"]) == (
        "text",
        "new-secret",
        True,
    )
    assert out["cancelled"] == {
        "value": "****",
        "typed": "",
        "type": "password",
        "on": False,
        "saved": True,
        "replacing": False,
        "focused": True,
    }


def test_an_untouched_saved_secret_is_not_sent_and_stays_stored() -> None:
    out = _secret_field()
    assert out["untouched"] == [{"base_url": "b"}]
    # Replace with nothing typed is no change
    assert not any("plex_token" in sent for sent in out["emptyReplace"]["sent"])
    assert out["emptyReplace"]["state"]["on"] is False


def test_a_replaced_secret_is_sent_and_then_stands_as_saved() -> None:
    replaced = _secret_field()["replaced"]
    assert replaced["sent"][-1] == {"plex_token": "fresh"}
    # what was typed does not stay in the input once it is stored
    assert (replaced["state"]["typed"], replaced["state"]["saved"]) == ("", True)
    assert (replaced["state"]["replacing"], replaced["state"]["on"]) == (False, False)


def test_discard_puts_a_replaced_secret_back_to_saved() -> None:
    assert _secret_field()["discarded"]["typed"] == ""
    assert _secret_field()["discarded"]["saved"] is True


def test_remove_asks_the_server_to_delete_the_saved_secret() -> None:
    out = _secret_field()
    assert (out["removing"]["value"], out["removing"]["saved"], out["removing"]["on"]) == (
        "",
        False,
        True,
    )
    assert out["removing"]["focused"] is True
    assert out["removed"]["sent"] == [{"plex_token": "__CLEAR__"}]
    assert out["removed"]["state"]["saved"] is False


def test_remove_stands_as_removed_when_you_save_with_focus_on_undo() -> None:
    out = _secret_field()
    assert out["removing"]["removed"] is True and out["removing"]["typing"] is False


def test_undo_of_a_remove_goes_back_to_saved_with_nothing_to_save() -> None:
    undone = _secret_field()["undone"]
    assert (undone["value"], undone["saved"], undone["removed"]) == ("****", True, False)
    assert undone["on"] is False and undone["focused"] is True


def test_a_saved_removal_gives_the_field_its_own_placeholder_back() -> None:
    removed = _secret_field()["removed"]
    assert removed["look"] == {"typing": False, "removed": False, "placeholder": "Paste the token"}


def test_show_stands_only_beside_what_is_typed_and_hides_it_again_once_emptied() -> None:
    showing = _secret_field()["showing"]
    assert (showing["empty"], showing["typed"]) == (False, True)
    assert showing["cleared"] == {"typing": False, "type": "password"}


def test_autofill_over_a_saved_secret_shows_the_input_it_will_save() -> None:
    filled = _secret_field()["autofilled"]
    assert (filled["value"], filled["on"]) == ("autofilled", True)
    assert (filled["saved"], filled["replacing"]) == (True, True)


def test_a_secret_of_only_spaces_counts_as_emptied() -> None:
    spaces = _run("clearSecret")["spaces"]
    assert spaces == {"asked": 1, "sent": [{"plex_token": "__CLEAR__"}], "on": False}


def test_a_secret_saved_on_this_page_can_be_emptied_and_removed() -> None:
    typed = _run("clearSecret")["typed"]
    assert typed == {"asked": 1, "sent": [{"plex_token": "new"}, {"plex_token": "__CLEAR__"}]}


def test_a_removed_secret_is_not_said_to_be_put_back() -> None:
    lost = _run("clearSecret")["lost"]
    assert (lost["sent"], lost["field"]) == ([], "")
    assert "Plex Token" in lost["told"]


def test_a_save_checks_again_only_the_services_it_changed() -> None:
    out = _run("recheck")
    failed = ["err", "Not answering"]
    assert out["written"] == [
        ["tmdb?auto=1", "omdb?auto=1"],
        ["ok", "Connected"],
        failed,
        failed,
    ]
    assert out["elsewhere"] == out["refused"] == []
    # OMDb is optional, so its pill left unset is the quiet one.
    assert out["emptied"] == [[], ["is-spare", "Not set up"]]


def test_only_checks_nobody_pressed_are_marked_automatic() -> None:
    out = _run("recheck")
    assert out["atLoad"] == ["tmdb?auto=1", "omdb?auto=1", "plex?auto=1"]
    assert out["pressed"] == ["plex"]


def test_a_service_whose_lost_save_is_settled_is_checked_again() -> None:
    out = _run("recheck")
    assert out["lost"] == [[], ["plex?auto=1"]]
    assert out["discarded"] == ["plex?auto=1"]


def test_a_service_is_checked_once_a_lost_save_is_known_and_the_rest_is_dropped() -> None:
    out = _run("recheck")
    assert out["refusedThenDiscarded"] == ["plex?auto=1"]
    assert out["refusedThenUndone"] == ["plex?auto=1"]


def test_a_check_that_a_newer_one_has_replaced_is_not_made() -> None:
    assert _run("recheck")["twice"] == ["plex?auto=1"]


def test_a_late_check_of_the_old_settings_does_not_replace_the_new_ones() -> None:
    late = _run("recheck")["late"]
    assert late == [2, ["ok", "Connected"], "Testing…"]


def test_the_settings_pane_and_the_page_under_it_load_each_script_once() -> None:
    pane = (_TEMPLATE_DIR / "panes" / "_settings.html").read_text(encoding="utf-8")
    # The pane asks for its scripts by address, so none of them may come in the page's bundles too.
    scripts = [*BUNDLES["app-cast.js"], *BUNDLES["watch-admin.js"]]
    scripts += re.findall(
        r"/static/(js/[^?\s\"]+)\?", re.search(r'data-scripts="([^"]+)"', pane)[1]
    )
    assert "js/settings/savebar.js" in scripts and "js/core/dom.js" in scripts
    assert len(scripts) == len(set(scripts))


def test_a_form_comes_into_view_once_it_has_unfolded() -> None:
    out = _run("revealed")
    assert out["email"]["unfolding"] == []
    assert out["email"]["open"] == [["user-email-2", "nearest", "smooth"]]
    assert out["add"]["open"] == [["add-user-fold", "nearest", "smooth"]]
    # and again with the recipients, which come when they come
    assert out["newsletter"]["opened"] == [["newsletter-send-panel", "nearest", "smooth"]] * 2
    # with reduced motion there is nothing to wait for
    assert out["calm"]["unfolding"] == [["user-email-2", "nearest", "auto"]]


def test_a_forms_status_comes_into_view_when_it_changes() -> None:
    out = _run("revealed")
    # a refusal brings the field it puts the cursor in, then its reason
    assert [what for what, *_ in out["email"]["refused"]] == [
        "inline-form-msg",
        "inp",
        "inline-form-msg err",
    ]
    field = ["new-username", "nearest", "auto"]
    pressed = ["btn-submit-add-user", "nearest", "auto"]
    reason = ["new-username-why", "nearest", "auto"]
    assert out["add"]["tooShort"] == [field, reason]
    assert out["add"]["refused"] == [pressed, field, reason]
    # Safari would scroll to the field later, and the reason out of view
    assert out["add"]["focus"] == {"preventScroll": True}
    sent = ["newsletter-send-status", "nearest", "auto"]
    assert out["newsletter"]["sending"] == [sent]
    assert out["newsletter"]["none"] == [sent]


def test_a_late_answer_comes_into_view_only_for_a_reader_still_there() -> None:
    out = _run("revealed")
    # a button clicked in Safari takes no focus: what is around it has it
    assert out["there"] == out["around"] == {"created": 1, "sent": 1, "listed": 1}
    for away in ("elsewhere", "above", "underTheBottomBar"):
        assert out[away] == {"created": 0, "sent": 0, "listed": 0}, away


def test_a_save_shows_what_another_page_stored_and_keeps_what_is_being_typed() -> None:
    out = _run("mergedReply")
    assert out["quiet"] == {
        "pills": ["1", "3"],
        "rows": ["/a", None, "/c", None],
        "on": False,
    }
    assert out["busy"] == {
        "pills": ["1", "2", "4"],
        "rows": ["/typed ", "/b", None, ""],
        "on": True,
    }
    assert out["sameCard"] is True
    # the next save says what this page changed from what is stored now
    assert out["next"] == {
        "plex_libraries": ["1", "2", "4"],
        "plex_libraries_base": ["1", "2"],
        "disk_thresholds": {"1": {"path": "/typed", "threshold": 60}},
    }
    assert out["discarded"] == [["1", "2", "4"], "/b"]


def test_thresholds_stored_as_no_object_are_mended_by_the_next_save_of_a_folder() -> None:
    out = _run("mendThresholds")
    assert out["refused"] == {"on": True, "says": "why it was refused"}
    assert out["sent"] == {"disk_thresholds": {"1": {"path": "/a", "threshold": 0}}}
    assert out["on"] is False


def test_a_folder_typed_during_a_save_outlives_a_library_chosen_during_it() -> None:
    out = _run("pillDuringSave")
    assert out["shown"] == "/a"
    assert out["unsaved"] is True
    assert out["next"] == {
        "disk_thresholds": {"1": {"path": "/a", "threshold": 0}},
        "plex_libraries": ["1", "2"],
        "plex_libraries_base": ["1"],
    }


def test_rate_limited_test_button_says_try_later_not_failed() -> None:
    out = _run("manualRateLimit")
    assert out["button"] == "Try later"
    assert out["pill"].split()[-1] == "warn"


def test_integration_card_body_folds_open_and_shut() -> None:
    out = _run("integrationFold")
    assert out["fold"] and out["wrapped"]
    assert out["open"] == {"hidden": False, "shut": False, "moving": True}
    assert out["closing"] == {"hidden": False, "shut": True}
    assert out["closed"] == {"hidden": True, "expanded": "false"}


def test_a_panel_opened_into_view_folds_on_until_the_page_is_still() -> None:
    # Safari lays a resting panel's fields out anew, and jumps to a focused one off screen.
    out = _run("openInViewRests")
    assert out["unfolded"] == {"moving": True, "scrolled": [["p", "nearest", "smooth"]]}
    assert out["scrolling"] is True
    assert out["still"] is False
    assert out["closing"] == {"moving": True, "shut": True}


def test_every_focus_handed_back_after_a_request_keeps_the_page_still() -> None:
    js = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/js/settings"
    after_a_request = {
        "rows.js": ["target.focus("],
        "savebar.js": ["saveBtn.focus("],
        "users.js": ["if (there) btn.focus("],
        "newsletter.js": ["if (keepFocus) btnConfirmNL.focus("],
        "integrations.js": ["if (keepFocus) btn.focus(", "if (keepFocus) syncBtn.focus("],
    }
    for name, calls in after_a_request.items():
        text = (js / name).read_text(encoding="utf-8")
        for call in calls:
            found = [m.start() for m in re.finditer(re.escape(call), text)]
            assert found, (name, call)
            for at in found:
                assert text[at:].split(";", 1)[0].endswith("{ preventScroll: true })"), (name, call)


def test_a_save_no_longer_sends_what_the_page_has_no_field_for() -> None:
    keys = _run("payloadKeys")
    assert "plex_url" in keys
    gone = ("sonarr", "radarr", "nzbget", "plex_public", "auto_abandon", "import_")
    assert not [k for k in keys if k.startswith(gone)]


def test_a_failed_test_names_the_service_once_for_a_screen_reader() -> None:
    out = _run("announced")
    assert out["named"] == ["", "Plex refused the token."]
    assert out["unnamed"] == ["", "Plex: Couldn't reach the service."]
    assert out["inside"] == ["", "No Plex server answered at this address."]
    assert out["nameless"] == ["", "Not reachable"]
    assert out["longerWord"] == ["", "Plex: Plexamp answered."]


def test_a_finished_save_tells_the_newsletter_panel() -> None:
    assert _run("savedTellsNewsletter") == {"told": 1}


def test_a_path_whose_disk_cannot_be_read_is_marked_with_the_servers_words_until_edited() -> None:
    out = _run("unreadDiskPath")
    text = "Couldn\u2019t read the disk at /gone. Check the path."
    assert (out["says"], out["invalid"], out["reason"]) == (text, "true", text)
    assert out["afterEdit"] == {"invalid": None, "reason": None}


def _plain(text: str) -> str:
    """The words with the no-break spaces that keep a figure with its unit made ordinary."""
    return text.replace("\u00a0", " ")


def test_overview_draws_what_stays_what_is_reclaimable_and_what_is_free() -> None:
    out = _run("storageFigures")["on"]
    assert _plain(out["big"]) == "305 GB available of 0.98 TB"
    # each type's solid run, then its hatched run; free is the track left empty
    assert out["segments"] == [
        ["", "0 0 20%"],
        ["ov-hatch", "0 0 20%"],
        ["", "0 0 10%"],
        ["ov-hatch", "0 0 10%"],
    ]
    assert out["key"] == ["655 GB", "Reclaimable", "300 GB", "45 GB"]
    assert "evicted only when a disk needs room" in out["note"]
    # Other is named only when something is outside the libraries
    assert [c.split(" ")[0] for c in out["chips"]] == ["Movies", "TV", "Anime"]
    assert _run("storageFigures")["other"]["chips"][-1] == "Other 145 GB"


def test_overviews_storage_card_names_what_makes_up_the_available_figure() -> None:
    out = _run("storageFigures")
    # 300 + 45 - 40 = 305
    assert _plain(out["on"]["sum"]) == (
        "Available: 300 GB reclaimable and 45 GB free, less the 40 GB the disk keeps free."
    )
    assert _plain(out["off"]["sum"]) == "Available: only what is free, with eviction off."
    for case in ("folder", "none", "unreadable", "failed"):
        assert out[case]["sum"] == "", case


def test_removed_files_still_on_the_disk_are_said_with_what_makes_up_the_figure() -> None:
    out = _run("storageFigures")["leaving"]
    assert "12 GB of removed files is still on its way." in _plain(out["sum"])


def test_the_storage_note_does_not_say_titles_are_evicted_while_something_holds_it() -> None:
    (off,) = _run("storageFigures")["held"]
    assert off["note"] == "Downloads are switched off on this server, so nothing is evicted."


def test_cleanups_strip_draws_the_storage_panels_parts_and_their_key() -> None:
    out = _run("storageFigures")["on"]
    # the panel's own parts, sized by share of the whole, the round ends on the outer two
    assert out["strip"] == [
        ["space-seg space-seg--first", "655", "", []],
        ["space-seg", "300", "1", ["space-seg__room space-hatch"]],
        ["space-seg space-seg--free space-c--free space-seg--last", "45", "", []],
    ]
    # the key names each part with the panel's swatch and the panel's figures
    assert [(sw, _plain(t)) for sw, t in out["nowKey"]] == [
        ("space-sw", "Stays 655 GB"),
        ("space-sw space-hatch", "Reclaimable 300 GB"),
        ("space-sw space-sw--free", "Free 45 GB"),
    ]
    assert out["idle"] is False


def test_cleanups_strip_leaves_out_a_part_with_nothing_in_it() -> None:
    out = _run("storageFigures")
    assert [c for c, *_ in out["noRoom"]["strip"]] == [
        "space-seg space-seg--first",
        "space-seg space-seg--free space-c--free space-seg--last",
    ]
    # all of it free: the one part has both round ends
    assert [c for c, *_ in out["allFree"]["strip"]] == [
        "space-seg space-seg--free space-c--free space-seg--first space-seg--last"
    ]
    # an empty part is said in words, never as "0 GB": the key leaves it out
    assert [_plain(t) for _, t in out["noRoom"]["nowKey"]] == ["Stays 955 GB", "Free 45 GB"]
    assert [_plain(t) for _, t in out["allFree"]["nowKey"]] == ["Free 0.98 TB"]
    assert _plain(out["noRoom"]["sum"]).startswith(
        "Available: 45 GB free, less the 40 GB the disk keeps free; nothing is reclaimable."
    )


def test_the_available_sum_names_a_disk_under_its_mark_by_more_than_it_can_reclaim() -> None:
    out = _run("storageFigures")
    # A: 5 GB free of a 20 GB mark with 10 GB to reclaim counts nothing; B: 40 GB free counts 20 GB
    assert _plain(out["underUncovered"]["sum"]).startswith(
        "Available: 10 GB reclaimable and 45 GB free, less the 40 GB the disks "
        "keep free. A disk is 15 GB under what it keeps free, more than it can reclaim."
    )
    assert _plain(out["underNothing"]["sum"]).startswith(
        "Available: 45 GB free, less the 40 GB the disks keep free; nothing is "
        "reclaimable. A disk is 15 GB under what it keeps free, more than it can reclaim."
    )


def test_the_storage_card_and_cleanups_strip_keep_the_room_they_were_served_with() -> None:
    assert _run("storageKeepsRoom") == ["356px", "113px"]


def test_the_available_sum_counts_several_disks_under_their_marks_between_them() -> None:
    words = _plain(_run("storageFigures")["twoUnder"]["sum"])
    assert words.startswith(
        "Available: 100 GB reclaimable and 15 GB free, less the 40 GB the disks "
        "keep free. 2 disks are 25 GB under what they keep free, between them."
    )


def test_the_available_sum_says_in_few_words_that_one_of_several_disks_cannot_cover_its_gap() -> (
    None
):
    words = _plain(_run("storageFigures")["mixedUnder"]["sum"])
    assert (
        "3 disks are 45 GB under what they keep free; one cannot reclaim enough to cover it."
        in words
    )


def test_the_available_sum_does_not_call_a_disk_it_cannot_read_under_its_mark() -> None:
    words = _plain(_run("storageFigures")["unreadableMark"]["sum"])
    assert "under what" not in words
    # the unreadable disk's free space is not counted, so neither is what it keeps free
    assert "45 GB free, less the 40 GB the disk keeps free" in words


def test_the_storage_card_says_petabytes_past_a_thousand_terabytes() -> None:
    out = _run("storageFigures")["petabytes"]
    assert _plain(out["big"]).startswith("4.54 PB available")


def test_the_available_sum_says_when_a_disk_is_under_what_it_keeps_free() -> None:
    words = _plain(_run("storageFigures")["short"]["sum"])
    assert words.startswith(
        "Available: 40 GB reclaimable and 5 GB free, less the 20 GB the disk "
        "keeps free. The disk is 15 GB under what it keeps free."
    )


def test_off_says_would_be_reclaimable_and_counts_only_free_space() -> None:
    out = _run("storageFigures")["off"]
    assert _plain(out["big"]) == "45 GB available of 0.98 TB"
    assert out["key"][1] == "Would be reclaimable"
    # one word in both positions, so the strip is no taller with eviction off
    assert _plain(out["nowKey"][1][1]) == "Reclaimable 300 GB"
    assert out["idle"] is True


def test_the_storage_figures_come_from_the_dashboards_one_source() -> None:
    # the meter asks for the same figures as the page opens: one read serves both
    assert _run("storageFigures")["asked"] == ["/api/dashboard/stats (or a recent read)"]


def test_overview_and_the_strip_ask_again_until_the_newest_figures_are_in_and_only_when_seen():
    got = _run("storageFollows")
    steps = [[s[0].replace("\u00a0", " "), *s[1:]] for s in got["out"]]
    assert steps == [
        ["100 GB available of 900 GB", False, [True, True], 1, [2000]],
        ["Couldn’t read the disks.", True, [False, False], 2, [5000]],
        ["200 GB available of 900 GB", False, [False, False], 3, [15000]],
        # an ask that fails otherwise takes nothing off the page
        ["200 GB available of 900 GB", False, [False, False], 4, [60000]],
        ["300 GB available of 900 GB", False, [False, False], 5, []],
        ["400 GB available of 900 GB", False, [False, False], 6, []],
    ]
    assert got["unseen"] == 1
    assert got["asked"] == ["recent", "new", "new", "new", "new", "recent"]
    assert not got["watching"]


def test_the_storage_figures_say_when_no_disk_is_set_up_or_cannot_be_read() -> None:
    out = _run("storageFigures")
    assert out["none"]["big"] == "Not set up" and out["none"]["segments"] == []
    assert out["none"]["strip"] == [] and out["none"]["nowKey"] is None
    for case in ("unreadable", "failed"):
        assert "Couldn’t read the disks" in out[case]["big"], case
        assert out[case]["words"].startswith("The disks can’t be read."), case
    # with no folder per library the media folder is shown, and nothing is said to be reclaimable
    folder = out["folder"]
    assert _plain(folder["big"]) == "45 GB available of 0.98 TB"
    assert folder["key"][1] == "Reclaimable" and "Whole media folder" in folder["note"]
    assert "Give each library a folder" in folder["words"]
    # nothing can be told reclaimable without a folder, so the key does not offer "0 GB"
    assert [t.split(" ")[0] for _, t in folder["nowKey"]] == ["Stays", "Free"]


def test_storage_figures_that_did_not_come_can_be_asked_for_again() -> None:
    out = _run("storageTriedAgain")
    assert out["failed"][:2] == ["Couldn’t read the disks.", True]
    assert out["failed"][2] == "The disks can’t be read. Try again" and out["cards"] == [
        "Try again"
    ]
    # pressed: loading again on both, until the figures come; and nothing asks by itself
    assert out["asking"] == ["Reading the disks…", False, "Reading the disks…", [True, True], 0]
    assert _plain(out["came"][0]) == "20 GB available of 100 GB"
    assert out["came"][3:] == [[False, False], 0]


def test_the_side_list_line_follows_the_eviction_switch_and_discard() -> None:
    out = _run("sideLine")
    assert out == {
        "start": "Evict only when a disk needs room",
        "turnedOff": "Automatic eviction is off",
        "discarded": "Evict only when a disk needs room",
    }


def test_cleanups_line_says_how_the_disks_stand_one_state_at_a_time() -> None:
    out = _run("cleanupLines", str(MIN_FREE_AFTER_BYTES))
    assert {name: case["line"] for name, case in out.items()} == {
        "well": "All disks have room.",
        "short": "Disk 2 is short of room. See why in Storage.",
        "two": "2 disks are short of room. See why in Storage.",
        "limitIdle": "All disks have room.",
        "limitWaits": "Disk 2 is short of room. See why in Storage.",
        "offShort": "Disk 2 is short of room, and eviction is off.",
        "offWell": "All disks have room.",
        "offWaits": "Disk 2 is short of room, and eviction is off.",
        "offStopped": "All disks have room.",
        "offAtLeast": "All disks have room.",
        "downloadsOff": "Downloads are off, so nothing is evicted.",
        "unread": "Disk 2 can’t be read.",
        "none": "The disks can’t be read. Try again",
        "turnedOff": "Disk 2 is short of room, and eviction is off.",
        "turnedOn": "Disk 2 is short of room. See why in Storage.",
    }
    # a press on the line opens Storage; with no disk read there is no bar to open it from
    assert out["well"]["opens"] == "storage" and out["unread"]["bar"] is True
    assert out["none"]["bar"] is False and out["none"]["opens"] is None
    assert out["turnedOff"]["idle"] is True and out["turnedOn"]["idle"] is False


def test_cleanups_rows_follow_their_switches_and_a_save_sends_only_what_was_changed() -> None:
    out = _run("cleanupRows")
    off = out["off"]
    assert off["shown"] == [] and off["sent"] == {"eviction_mode": "off"}
    assert off["values"] == ["20", "true", "true", "250"]
    assert "eviction_mode unless" in off["said"] and "eviction_mode while" not in off["said"]
    assert out["back"] == [
        "keep_free_gb",
        "evict_only_recoverable",
        "daily_limit_on",
        "daily_limit_gb",
    ]
    limit = out["noLimit"]
    assert limit["shown"] == ["keep_free_gb", "evict_only_recoverable", "daily_limit_on"]
    assert limit["value"] == "250" and limit["sent"] == {"daily_limit_on": "false"}
    assert "daily_limit_on unless" in limit["said"]
    assert out["anyCopy"]["sent"] == {"evict_only_recoverable": "false"}
    assert "evict_only_recoverable unless" in out["anyCopy"]["said"]
    assert out["typed"] == {"eviction_mode": "off", "keep_free_gb": 30, "daily_limit_gb": 400}
    assert out["wrong"] == ["keep_free_gb"]
    # the field's own words, without its name
    assert out["ranges"] == ["range of keep_free_gb", "range of daily_limit_gb"]


def test_each_library_card_says_which_libraries_share_its_disk() -> None:
    out = _run("sharedDisks")
    one, two, three, four = out["notes"]
    assert "On the same disk as L2" in one and "On the same disk as L1" in two
    assert "Alone on its disk" in three
    # a library with no folder is told as one nothing is evicted from
    assert four == "Empty: nothing in this library is evicted."
    assert "nothing in this library is evicted" in out["gone"]
    # the card whose folder was changed no longer counts as sharing
    assert "Alone on its disk" in out["afterGone"]


def test_a_folder_plex_does_not_keep_the_library_in_or_outside_the_delete_roots_is_warned_of() -> (
    None
):
    out = _run("folderWarnings")
    # a warning already there when the page opens is not read out: the line is live once edited
    quiet = {"plex": "", "del": "", "hidden": True, "described": True, "status": None}
    # Plex's own folder, or one holding it, inside the delete roots: no warning
    assert out["matching"] == quiet
    assert out["parent"] == quiet
    # a library Plex names no folder for is not guessed at
    assert out["plexSaysNothing"] == quiet
    # a folder above the delete root is judged by where Plex keeps the files, not by itself
    assert out["aboveTheRoot"] == quiet
    assert out["askedAboveTheRoot"] == [["/", "/srv/tv"]]
    # more of Plex's folders than the server judges at once: the rest are left, the disk still read
    assert out["many"] == {"sent": [16], "note": False, "pct": "50% used"}
    # what Plex keeps the library in is said as it is typed; the delete check waits for the read
    assert "Plex keeps this library in /srv/media/anime/." in out["typed"]["plex"]
    assert out["typed"]["del"] == "" and out["typed"]["status"] == "status"
    assert "isn’t allowed to delete in this folder" in out["read"]["del"]
    assert "Plex keeps this library in" in out["read"]["plex"]
    # a folder inside Plex's is not called wrong: only what is in it can go
    assert "only titles inside this folder can be evicted" in out["inside"]
    assert "Use that folder" not in out["inside"]
    # the same folder spelled another way is the same folder
    assert out["spelled"] == ["", "", ""]
    # under a delete folder mediaman refuses to use, adding it again is not the advice
    assert "can’t be used" in out["unusable"] and "Add it to" not in out["unusable"]
    # a folder that cannot be read is not called outside the roots: its own note says why
    assert out["missing"]["del"] == "" and "Plex keeps" in out["missing"]["plex"]
    assert out["empty"] == {**quiet, "status": "status"}
    # the folders a kept card is judged by are those of the latest list from Plex
    assert "Plex keeps this library in /data/films." in out["reloaded"]


def test_a_folder_card_says_when_titles_plex_keeps_elsewhere_cannot_be_deleted_or_evicted() -> None:
    out = _run("folderPlexNamesItsOwnWay")
    # another path in Plex is no fault where mediaman knows the folder, and deletes are judged there
    assert out["placed"] == ""
    assert out["judged"] == ["/media/films"]
    assert "/media/films" in out["anotherFolder"] and "/Volumes" not in out["anotherFolder"]
    # titles that cannot be placed are told of, one folder of a library or all of it
    for told, folder in (
        (out["partly"], "/Volumes/two/more"),
        (out["notPlaced"], "/Volumes/one/anime"),
    ):
        assert folder in told and "Delete refuses" in told and "making room can’t use" in told
    assert "/media/shows" not in out["partly"]
    # A library whose files a scan did not find, or whose folder is typed as Plex names it.
    for said in (out["lost"], out["foundElsewhere"], *out["typedAsPlexs"]):
        assert "Delete and making room can’t work for this library" in said
    # Only a folder its files were found in is told to be entered.
    assert "Enter /media/films here" in out["foundElsewhere"]
    assert "as mediaman sees it" in out["lost"] and "Enter /" not in out["lost"]


def test_a_list_that_could_not_load_says_so_as_an_error_and_loads_again_from_try_again() -> None:
    out = _run("listRetry")
    for name, endpoint, filled in (
        ("users", "/api/users", ["usr-row"]),
        ("summary", "/api/subscribers", "1 person gets the weekly email."),
    ):
        # the error is a class, which forced colours mark too, not an inline colour
        assert out[name]["cls"] == "fld-sub is-err" and out[name]["color"] == ""
        assert out[name]["retry"] == "Try again"
        assert out[name]["asked"] == [endpoint]
        assert out[name]["rows"] == filled
        # the focus the button had stays in the list it filled
        assert out[name]["focused"] is True


def test_plex_libraries_show_once_a_save_sets_plex_up_and_a_failed_load_can_be_tried_again() -> (
    None
):
    out = _run("plexLibrariesLater")
    assert out["first"]["asked"] == 1 and out["first"]["retry"] is False
    assert "reload" not in out["first"]["note"]
    # a save that leaves Plex as it was asks nothing more
    assert out["otherSaved"] == {"asked": 1, "pills": 0}
    assert out["plexSaved"] == {"asked": 2, "pills": ["1", "2"], "rows": True}
    assert out["failed"]["asked"] == 3 and out["failed"]["retry"] is True
    assert "reload" not in out["failed"]["note"]
    # the library still ticked and not on this server stays, to be unticked
    assert out["retried"] == {"asked": 4, "pills": ["3", "1"]}
    # only the read made as the page opens takes one already on its way
    assert out["tookARecentRead"] == [True, False, False, False]


def test_a_size_reads_as_the_server_says_it() -> None:
    from mediaman.shared.format import format_bytes

    sizes = [
        512,
        1024,
        1536,
        (1 << 20) - 1,
        5 << 30,
        int(99.96 * (1 << 30)),
        (1 << 30) - 1,
        (1 << 40) - 1,
        int(1.27 * (1 << 40)),
        1000 << 40,
        int(4644.53 * (1 << 40)),
        (1 << 50) * 2000,
    ]
    assert _run("bytes", json.dumps(sizes)) == [format_bytes(n) for n in sizes]


def test_another_mail_provider_keeps_what_was_typed_for_the_one_left_out_of_the_save() -> None:
    out = _run("mailSwitch")
    assert out["start"] == ["mailgun"]
    assert out["smtpShown"] == ["smtp"]
    assert out["dirtyWhileSmtp"] is True
    # what was typed for SMTP stays in its fields, but is not sent and cannot refuse a save of Amazon SES
    assert out["hostLeft"] == "not a host!" and out["portLeft"] == "99999"
    assert sorted(out["sent"]) == ["mail_provider", "ses_region"]
    # held typing leaves nothing unsaved while its provider is not shown
    assert out["afterSaveBarOn"] is False
    # shown again, it is there and counts
    assert out["smtpBack"] == "not a host!"
    assert out["smtpBackBarOn"] is True
    assert out["leftAgainBarOn"] is False
    # Discard puts back what was saved, in the provider not shown as well
    assert out["discardedHost"] == ""


def test_the_mail_provider_is_chosen_from_its_cards_by_click_or_arrow_keys() -> None:
    out = _run("mailCards")
    assert out["start"]["look"] == [
        ["mailgun", "true", 0],
        ["ses", "false", -1],
        ["smtp", "false", -1],
    ]
    # left of the first is the last: it is chosen, focused, alone in the tab order, and its fields shown
    left = out["left"]
    assert left["look"] == [["mailgun", "false", -1], ["ses", "false", -1], ["smtp", "true", 0]]
    assert (left["value"], left["shown"], left["focus"], left["bar"]) == (
        "smtp",
        ["smtp"],
        True,
        True,
    )
    assert (out["right"], out["down"], out["tab"], out["clicked"]) == (
        "mailgun",
        "ses",
        "ses",
        "smtp",
    )
    # an arrow with a modifier held is the browser's or the system's, not a choice
    assert out["held"] == ["ses", "ses", "ses", "ses"]
    # Discard puts the saved provider back on the cards as well as in the fields
    discarded = out["discarded"]
    assert discarded["look"] == out["start"]["look"]
    assert (discarded["value"], discarded["shown"], discarded["bar"]) == (
        "mailgun",
        ["mailgun"],
        False,
    )


def test_each_mail_provider_card_says_what_is_known_of_it() -> None:
    out = _run("mailStates")
    assert out["start"] == ["Mailgun: In use", "Amazon SES: Not set up", "SMTP: Not in use"]
    assert out["down"] == ["Mailgun: Not answering", "Amazon SES: Not set up", "SMTP: Not in use"]
    # a check of typed fields is told on the card of the provider shown, and the saved one keeps its own
    assert out["typed"] == ["Mailgun: Not answering", "Amazon SES: Not set up", "SMTP: Connected"]
    assert out["switched"] == [
        "Mailgun: Not answering",
        "Amazon SES: Not set up",
        "SMTP: Connected",
    ]


def test_a_mail_answer_is_shown_only_while_the_values_it_tested_are() -> None:
    out = _run("mailStale")
    assert out["saved"][2] == "SMTP: Connected"
    # an edit of what was tested takes the answer off; putting it back brings it back
    assert out["edited"][2] == "SMTP: In use"
    assert out["unedited"][2] == "SMTP: Connected"
    assert out["typedDown"] == [
        ["Mailgun: Not set up", "Amazon SES: Not set up", "SMTP: Not answering"],
        "err",
    ]
    # Discard: the card has the saved answer again, and the header asks the saved settings again
    said, pill, auto = out["discarded"]
    assert said[2] == "SMTP: Connected" and pill == "untested" and auto == 1
    assert out["sesTyped"][1:] == ["Amazon SES: Connected", "SMTP: Connected"]
    assert out["sesDiscarded"][1:] == ["Amazon SES: Not set up", "SMTP: Connected"]
    # what an SMTP server refuses is a login, not a key
    assert out["refused"] == ["SMTP: Login refused", "Login refused"]


def test_a_card_with_nothing_set_up_keeps_saying_so_over_another_providers_fields() -> None:
    assert _run("mailFresh") == {"other": False}


def test_over_another_providers_fields_the_email_test_still_tests() -> None:
    out = _run("mailTestOther")
    assert out["saved"] == ["Test", None]
    # neither blocked nor relabelled: the press goes to the server with the fields shown
    assert out["ses"] == ["Test", None]
    assert out["posted"] == 1
    assert out["said"] == []
    # the test is still under way when the saved provider is shown again
    assert out["back"] == ["Testing…", None]


def test_a_mail_provider_shut_while_coming_in_does_not_keep_coming_in() -> None:
    out = _run("mailEntering")
    assert out == {"first": ["smtp"], "second": ["ses"], "third": ["smtp"]}


def test_the_card_and_overview_say_which_provider_the_status_is_of() -> None:
    out = _run("mailSaved")
    saved = {"other": False, "cardLogo": "#logo-mailgun", "overviewLogo": "#logo-mailgun"}
    assert out["saved"] == saved
    # the card holds another provider's fields, the overview still answers for the saved one
    assert out["ses"] == {"other": True, "cardLogo": "#logo-email", "overviewLogo": "#logo-mailgun"}
    assert out["back"] == saved
    assert out["afterSave"] == {
        "other": False,
        "cardLogo": "#logo-email",
        "overviewLogo": "#logo-email",
    }


def test_the_smtp_port_suggests_what_its_security_means() -> None:
    assert _run("mailPort") == {"starttls": "587", "tls": "465", "again": "587"}


def test_a_refused_field_of_a_hidden_mail_provider_brings_that_provider_up() -> None:
    out = _run("mailRefusedHidden")
    assert out["chosen"] == "smtp"
    assert out["shown"] == ["smtp"]
    assert out["invalid"] == "true"
    assert out["focus"] == "smtp_host"
    # the row holds the reason under the field, so it is the row that is brought out from under the bar
    assert out["revealed"] == ["fld-row"]
    # the bar says why, as it does for a refusal over a field in view
    assert out["status"].endswith("host: enter a host name or an IP address.")


def test_bringing_up_a_refused_mail_provider_keeps_what_was_typed_for_the_one_left() -> None:
    out = _run("mailRefusedKeepsTyping")
    assert out["chosen"] == "smtp"
    assert out["domain"] == "typed.example.com"
    assert out["invalid"] == "true"


def test_a_refused_field_is_given_the_servers_reason() -> None:
    out = _run("fieldReasons")
    assert out["smtp_port"] == "SMTP port: enter a number from 1 to 65535."
    assert out["ses_region"] == "Amazon SES region: enter an AWS region, such as eu-west-1."
    assert out["smtp_host"] == "SMTP server: enter a host name or an IP address."
    assert out["smtp_from_address"] == "SMTP from address: enter an email address."


def test_a_shorter_email_card_at_the_end_of_the_list_leaves_the_select_where_it_was() -> None:
    out = _run("mailScroll")
    # the list stays at the place the person was at, which it could not reach without room
    assert out["after"] == out["end"] == 700
    assert out["held"] == "100px"
    assert out["heldWhileSettling"] == "100px"
    # a small step up gives back only that much room, and a step down keeps the rest
    assert out["afterStep"] == "70px"
    assert out["afterDown"] == "70px"
    # once they scroll past all of it, the room is gone
    assert out["released"] == ""


def test_a_user_row_shows_the_address_and_which_emails_they_get() -> None:
    assert _run("userChips") == [
        ["a@x.example", ["Weekly email", "Requests"], ""],
        ["b@x.example", ["Requests"], "Change email"],
        ["c@x.example", ["Weekly email"], "Change email"],
        ["d@x.example", ["Emails off"], "Change email"],
        ["No email", [], "Add email"],
    ]


def test_a_ticked_library_plex_no_longer_lists_can_be_unticked() -> None:
    assert _run("goneLibrary") == {
        "down": [],
        "kept": ["1", "9"],
        "up": [["Films", "true"], ["No longer in Plex", "true"]],
        "unticked": [["Films", "true"], ["No longer in Plex", "false"]],
        "sent": ["1"],
    }
