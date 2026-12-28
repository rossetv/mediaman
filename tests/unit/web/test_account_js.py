"""account.js run under node against a fake DOM: the Profile page's email form and sign-ins."""

from __future__ import annotations

import re
from pathlib import Path

from tests.helpers.node_batch import run_harness

WEB = Path(__file__).parents[3] / "src" / "mediaman" / "web"
HARNESS = Path(__file__).parent / "js" / "account_harness.js"


def _run(scenario: str, zone: str = "UTC") -> dict:
    # The page shows dates in the reader's zone, so the expected days hold in one zone only.
    return run_harness(HARNESS, scenario, env={"TZ": zone}, timeout=60)


def test_live_sign_ins_are_listed_and_the_others_can_be_signed_out() -> None:
    out = _run("sessions")
    assert (out["first"]["rows"], out["first"]["disabled"]) == (2, False)
    assert "30\u00a0May," in out["first"]["text"] and "1\u00a0Jun," in out["first"]["text"]
    assert out["posts"] == 1
    assert (out["after"]["rows"], out["after"]["disabled"]) == (1, True)
    assert out["after"]["say"][0].endswith(" ok")


def test_the_sign_in_of_this_device_is_told_from_the_others() -> None:
    rows = _run("thisDevice")
    assert [("This device" in row) for row in rows] == [True, False, False]


def test_a_sign_in_names_its_device_as_text_or_has_its_dates_alone() -> None:
    here, unnamed, old = _run("thisDevice")
    assert here.startswith("Chrome on macOS") and "Signed in 30\u00a0May," in here
    assert unnamed.startswith("Signed in 30\u00a0May,") and unnamed.count("Signed in") == 1
    assert old.startswith("<b>Safari on iPhone")


def test_every_sign_in_stacks_its_dates_whether_or_not_it_has_a_button() -> None:
    assert _run("dateBlocks") == [["DIV", "DIV"], ["DIV", "DIV"]]


def test_a_sign_in_kept_signed_in_says_so() -> None:
    here, other = _run("remembered")
    assert "Kept signed in" in here and "Kept signed in" not in other


def test_a_date_of_another_year_has_its_year() -> None:
    here, _unnamed, old = _run("thisDevice")
    assert "2026" not in here and "Nov 2025," in old


def test_one_device_is_signed_out_by_its_own_button() -> None:
    out = _run("signOutOne")
    assert (out["own"], out["label"]) == (False, "Sign out: Safari on iPhone")
    # one request for each press, however often it is pressed meanwhile
    assert out["sent"] == ["/api/users/sessions/a%2Fb"] * 3 + ["/api/users/sessions/id3"]
    # only a spinner at the width the button had, and the words for a screen reader
    assert out["busy"] == ["", "20px", "Signing out…"]
    assert out["labelAfter"] == out["label"]
    question, password = out["words"]
    assert question["confirmLabel"] == "Sign out"
    assert password == {"what": "sign out a device"}


def test_a_sign_in_stays_where_the_question_about_ending_it_is_turned_down() -> None:
    out = _run("signOutNo")
    assert (out["sent"], out["rows"]) == ([], 2)
    assert out["asked"] == ["Sign out a device?", "Sign out other devices?"]


def test_a_device_that_would_not_sign_out_stays_and_says_so() -> None:
    out = _run("signOutOne")
    assert out["refused"] == {
        "rows": 3,
        "says": "Sign out",
        "toasts": ["error: No luck"],
        "focusKept": True,
    }
    assert out["cancelled"] == {"rows": 3, "toasts": []}


def test_a_device_signed_out_leaves_the_list_and_hands_the_focus_on() -> None:
    out = _run("signOutOne")
    assert out["gone"] == {
        "rows": 2,
        "toasts": ["Signed out Safari on iPhone."],
        "onNext": True,
        "why": False,
    }
    assert out["last"] == {
        "rows": 1,
        "focused": "account-sessions",
        "disabled": True,
        "why": True,
    }


def test_only_the_list_of_sign_ins_asked_last_is_shown() -> None:
    assert _run("lateList") == 1


def test_a_list_asked_before_a_device_was_signed_out_does_not_bring_it_back() -> None:
    assert _run("listBeforeSignOut") == 1


def test_the_pane_guards_a_changed_email_and_a_typed_password_on_the_way_out() -> None:
    out = _run("guard")
    assert (out["group"], out["guards"]) == ("profile", 1)
    assert (out["title"], out["body"]) == (
        "Discard what you typed?",
        "Your email and password stay as they were.",
    )
    # from: email to hub, email to closed, email to itself, password to hub, hub to history
    assert out["clean"] == [False, False, False, False, False]
    assert out["sameEmail"] == [False, False, False, False, False]
    assert out["email"] == [True, True, False, False, False]
    assert out["old"] == out["fresh"] == [False, False, False, True, False]


def test_discarding_puts_the_email_back_and_empties_the_password() -> None:
    out = _run("guard")
    assert out["emailDiscarded"] == ["was@example.com", True, [False] * 5]
    assert out["passwordDiscarded"] == ["", "", [False] * 5]


def test_the_rule_for_a_new_password_is_back_when_its_field_is_emptied() -> None:
    rule = "12 characters or more"
    assert _run("passwordRule") == [rule, rule + ", 3 so far", rule, rule]


def test_the_view_and_the_hubs_row_say_when_the_password_changed() -> None:
    never, this_year, earlier = _run("passwordChanged")
    effect = "It signs out the others."
    assert never == [effect, ""]
    assert this_year == [f"14\u00a0Mar {effect}", "Changed 14\u00a0Mar"]
    assert earlier[1] == "Changed 14\u00a0Mar 2025"


def test_the_day_the_password_changed_is_the_readers_own() -> None:
    _never, this_year, _earlier = _run("passwordChanged", zone="Pacific/Honolulu")
    assert this_year[1] == "Changed 13\u00a0Mar"


def test_the_form_says_how_many_devices_and_tvs_a_new_password_signs_out() -> None:
    none, one, both, tvs, no_list, no_tvs = _run("devicesLine")
    assert none == "You have no other device to sign out."
    assert one == "Signs out your other device."
    assert both == "Signs out your 2 other devices and your TV."
    assert tvs == "Signs out your 3 TVs."
    # what the view says without the numbers
    assert no_list == no_tvs == "It signs out the others."


def test_the_words_that_stay_are_apart_from_what_fades_beside_them() -> None:
    css = (WEB / "static" / "css" / "_profile.css").read_text()
    assert "#account-password-sub.is-new > span:not(.is-fresh) { animation: fade-in" in css
    assert "#account-password-sub.is-new {" not in css
    for out in _run("passwordDone"):
        assert out["faded"] == [out["says"]]


def test_the_password_view_is_ready_to_type_in_and_listens_to_no_resize_of_the_window() -> None:
    assert _run("passwordView") == {"ready": True, "resized": 0}


def test_what_a_new_password_signed_out_is_drawn_said_and_kept_in_the_row() -> None:
    some, none, many = _run("passwordDone")
    for out in (some, none, many):
        assert out["live"] == "Password changed. " + out["says"]
        assert out["sub"] == "Changed just now."
        assert out["hub"] == "Changed just now"
        assert out["after"] == "Changed just now. " + out["says"]
        assert out["left"] is False
    assert some["says"] == "Your 2 other devices were signed out, and your TV was unpaired."
    assert (some["icons"], some["more"]) == ("laptop phone phone tv", "")
    assert (none["says"], none["icons"]) == ("You had no other device to sign out.", "")
    # as many as there is room for, a TV among them
    assert (many["icons"], many["more"]) == ("laptop phone phone phone tv", "+6")


def test_email_save_is_pressable_only_once_it_differs_and_a_wrong_one_is_refused_unsent() -> None:
    out = _run("emailSave")
    assert out["out"] == [False, True, False, True]
    (tone, words), invalid, focused = out["bad"]
    assert tone == "me-msg err" and words
    assert (invalid, focused) == ("true", "account-email")
    assert out["undone"] == ["was@example.com", False, ""]


def test_a_new_address_waits_for_its_link_and_can_be_sent_again_or_dropped() -> None:
    out = _run("emailPending")
    asked = out["asked"]
    assert (asked["field"], asked["row"], asked["save"]) == (
        "was@example.com",
        [False, "new@example.com"],
        True,
    )
    assert asked["head"] != "new@example.com"
    assert "new@example.com" in asked["toast"] and "link" in asked["toast"]
    assert out["resent"]["row"] == [False, "new@example.com"]
    assert "new@example.com" in out["resent"]["toast"]
    assert out["cancelled"]["row"][0] is True
    assert out["cancelled"]["focused"] == "account-email"
    assert [s[0] for s in out["sent"]] == ["patch", "post", "delete"]


def test_why_the_others_cannot_be_signed_out_is_said_while_there_are_none() -> None:
    assert _run("onlySession") == {"disabled": True, "why": True}
    out = _run("sessions")
    # not while there are others, nor beside the word that they were just signed out
    assert (out["first"]["why"], out["after"]["why"]) == (False, False)


def test_sign_ins_that_cannot_be_listed_can_still_be_ended_and_a_failure_is_said() -> None:
    out = _run("sessionsFail")
    assert len(out["first"]["rows"]) == 1 and "Couldn’t load" in out["first"]["rows"][0]
    assert out["first"]["disabled"] is False
    assert out["after"] == {
        "focused": "account-revoke-others",
        "disabled": False,
        "say": ["me-msg err", "No luck"],
    }


def test_signing_out_the_others_keeps_the_focus_and_ends_it_on_the_list() -> None:
    out = _run("sessions")
    assert out["whileSending"] == "account-revoke-others"
    assert out["after"]["focused"] == "account-sessions"


def test_a_new_password_is_sent_once_keeps_the_focus_and_reloads_the_sign_ins() -> None:
    out = _run("password")
    assert [sorted(body) for body in out["sent"]] == [["new_password", "old_password"]]
    assert out["whileSending"] == "account-submit-password"
    # the password is asked for in the pane, which stays where it is
    assert out["asked"] == [{"what": "change it"}]
    assert out["went"] == []
    # a discard empties nothing while it is sent, nor while it is drawn
    assert (out["working"][2], out["drawn"]) == ("Copper lantern 41", True)
    # the form is back, emptied and as it was
    assert (out["back"], out["resets"], out["focused"]) == (True, 1, "account-old-password")
    assert (out["left"], out["says"]) == (["", ""], "Save new password")
    assert out["toasts"] == []
    assert out["rows"] == 1


def test_a_password_is_out_of_the_page_as_soon_as_it_is_saved() -> None:
    out = _run("passwordForgotten")
    assert out["left"] == ["", ""]
    assert out["state"] == [False, False, "false"]


def test_a_discard_as_the_saved_form_is_drawn_does_not_strand_it() -> None:
    assert _run("passwordDiscardedAsItIsDrawn") == [1, False, "false", False]


def test_the_rest_of_the_pane_works_where_the_form_s_script_did_not_load() -> None:
    assert _run("passwordWithout") == {"submit": True, "rows": 1, "email": True, "dirty": False}


def test_one_who_moved_on_while_the_tick_was_drawn_keeps_their_place() -> None:
    assert _run("passwordLeft") == ["account-email", False]


def test_a_new_password_on_its_way_is_said_and_typing_meanwhile_leaves_the_words() -> None:
    said, shown, _shut = _run("password")["working"]
    assert said == shown == "Saving…"


def test_a_refused_new_password_is_explained_beside_the_field_to_put_right() -> None:
    out = _run("passwordRefusals")
    for refusal, name, words in (
        ("old", "old", "Enter your current password"),
        ("new", "new", "7 more characters"),
        ("known", "new", "you have now"),
        # a whole sentence, whatever the server says
        ("wrong", "old", "No."),
        ("weak", "new", "a digit."),
        ("same", "new", "No."),
    ):
        field = f"account-{name}-password"
        assert words in out[refusal]["words"], refusal
        assert out[refusal]["said"] == [field + "-why"], refusal
        assert out[refusal]["focused"] == field, refusal
        assert out[refusal]["last"] == [field, field + "-why"], refusal
        assert out[refusal]["typed"] == [], refusal


def test_a_refused_new_password_is_kept_and_the_rule_it_broke_is_marked() -> None:
    out = _run("passwordRefusals")
    assert [out[refusal]["red"] for refusal in ("weak", "same", "wrong")] == [
        ["common"],
        ["same"],
        [],
    ]
    for refusal in ("wrong", "weak", "same", "limit", "cancelled"):
        assert (out[refusal]["kept"], out[refusal]["busy"]) == (True, "false"), refusal


def test_a_limit_on_new_passwords_is_said_at_the_button_pressed() -> None:
    out = _run("passwordRefusals")["limit"]
    assert out["said"] == ["account-password-result"]
    assert out["focused"] == "account-submit-password"


def test_the_password_dialog_cancelled_says_nothing_and_leaves_the_focus() -> None:
    out = _run("passwordRefusals")["cancelled"]
    assert (out["said"], out["focused"]) == ([], "account-submit-password")


def test_each_new_word_on_a_new_password_is_brought_into_view_by_the_shortest_way() -> None:
    # on a short phone the form is taller than the screen
    out = _run("password")
    assert out["revealedSending"][-1] == ["account-submit-password", "nearest"]
    field = "account-new-password"
    assert out["revealedRefusal"] == [[field, "nearest"], [field + "-why", "nearest"]]
    assert out["revealedEmptied"] == []


def test_a_status_brought_into_view_brings_the_button_beside_it() -> None:
    css = (HARNESS.parents[4] / "src/mediaman/web/static/css/_profile.css").read_text()
    margin = re.search(r"\.me-msg \{[^}]*scroll-margin-bottom: (\d+)px", css)
    # a 44px button centred on one 18px line reaches 13px below it
    assert margin and int(margin.group(1)) >= 13


def test_an_empty_status_takes_no_room_and_can_still_be_announced() -> None:
    css = (HARNESS.parents[4] / "src/mediaman/web/static/css/_profile.css").read_text()
    assert re.search(r"\.me-msg:empty \{ position: absolute; \}", css)
    assert not re.search(r"\.me-msg:empty[^}]*(display|visibility)", css)


def test_the_foot_of_a_view_stays_at_the_bottom_over_what_scrolls() -> None:
    css = (HARNESS.parents[4] / "src/mediaman/web/static/css/_profile.css").read_text()
    rule = re.search(r"\.yo-foot \{([^}]*)\}", css)
    assert rule and "position: sticky" in rule[1] and "bottom:" in rule[1]


def test_a_late_answer_is_brought_into_view_only_for_a_reader_still_at_its_status() -> None:
    out = _run("lateAnswer")
    for which in out:
        assert {where for where, seen in out[which].items() if seen[0]} == set(out[which]), which
    for which in ("sessions", "sessionsRefused"):
        assert [where for where, seen in out[which].items() if seen[1]] == ["there", "around"]


def test_a_late_success_shuts_its_form_without_moving_a_reader_elsewhere() -> None:
    out = _run("lateAnswer")
    for which, field, home in (
        ("email", "account-old-password", "account-email"),
        ("password", "account-email", "account-old-password"),
    ):
        assert out[which]["elsewhere"] == [True, False, field, True]
        assert out[which]["there"] == [True, False, home, True]


def test_a_late_refusal_moves_the_cursor_and_the_page_only_for_a_reader_still_at_its_status() -> (
    None
):
    out = _run("lateAnswer")
    for which in ("emailRefused", "passwordRefused"):
        for where, (_pressed, shown, cursor, said) in out[which].items():
            assert (shown, cursor) == (
                (True, True) if where in ("there", "around") else (False, False)
            )
            assert said, (which, where)


def test_a_refusal_takes_the_place_of_what_the_status_said() -> None:
    assert _run("passwordRefusals")["afterLimit"]["said"] == ["account-old-password-why"]


def test_a_refusal_that_names_no_field_is_said_at_the_button() -> None:
    out = _run("passwordRefusals")["unknown"]
    assert (out["said"], out["focused"]) == (["account-password-result"], "account-submit-password")


def test_the_list_of_sign_ins_takes_the_focus_without_pulling_the_page_to_it() -> None:
    assert _run("focusOnTheList") == {"preventScroll": True}


def test_email_is_sent_once_trimmed_and_each_outcome_is_said() -> None:
    out = _run("email")
    assert [body["email"] for _url, body in out["sent"]] == [
        "vic@example.com",
        "nope@example.com",
        "later@example.com",
    ]
    button, field = "account-submit-email", "account-email"
    # folding away hands the focus to the field, as does a refusal; a cancelled password keeps it
    assert out["focus"] == [button, field, field, field, button, field, button, button]
    assert out["saved"] == ["me-msg", "", "Email saved.", True]
    assert out["typed"] == ""
    # an address can be changed but never removed: the field is refused before anything is sent
    assert out["removed"] == [
        "me-msg err",
        "An email address can be changed but not removed.",
        True,
    ]
    assert out["refused"] == ["me-msg err", "Not an email address", False]
    assert out["cancelled"] == ["me-msg", "", False]


def test_a_saved_email_ends_in_the_field_only_when_the_focus_was_on_its_panel() -> None:
    out = _run("emailPressedWithoutFocus")
    # a saved address that put Save away, and then a field put back to what is saved
    assert out["panel"] == ["account-email", "account-email"]
    for where in ("body", "main", "other"):
        assert out[where][1] == out[where][0] != "account-email", where
    assert out["body"][0] == "body"


def test_an_empty_email_from_someone_with_none_is_asked_for_one() -> None:
    out = _run("emailNeverSet")
    assert out["sent"] == []
    assert out["said"] == ["me-msg err", "Enter an email address."]


def test_a_notification_switch_moves_at_once_and_is_saved_alone() -> None:
    out = _run("notifySwitches")
    # one request for the one switch pressed, however often it is pressed meanwhile
    assert out["sent"][0] == ["/api/users/me/notifications", {"weekly": False}]
    assert out["before"] == ["false", "true", "2 of 3 on"]
    assert out["done"] == ["false,true,true | 2 of 3 on", True, "Saved", None]
    assert out["optimistic"] == "false"


def test_a_notification_switch_that_would_not_save_goes_back_and_says_so() -> None:
    out = _run("notifySwitches")
    assert out["sent"][1] == ["/api/users/me/notifications", {"ready": False}]
    assert out["refused"] == [
        "false,true,true | 2 of 3 on",
        ["error: The mail server did not answer."],
    ]


def test_an_older_notification_answer_cannot_undo_a_newer_switch() -> None:
    out = _run("notifyOutOfOrder")
    assert out["busy"] == ["true", "true"]
    assert out["newer"] == out["after"] == "false,false,true | 1 of 3 on"
    assert out["free"] == [None, None]
    assert out["saved"] == [True, "Saved"]


def test_the_first_email_turns_the_notification_switches_on() -> None:
    out = _run("notifyFirstEmail")
    assert out["off"] is True
    assert out["sent"] == ["/api/users/me/email"]
    assert out["toasts"] == ["We’ll email you at vic@example.com."]
    assert out["on"] == [
        False,
        "true",
        "false",
        "2 of 3 on",
        "Each one saves as you switch it.",
        "Where your emails go.",
    ]


def test_changing_an_email_leaves_the_notification_switches_as_they_were() -> None:
    switches, row, toasts = _run("notifyChangedEmail")
    assert (switches, row, toasts) == (["true"] * 3, "All on", ["Email saved."])


def test_the_email_and_the_one_waiting_are_read_again_and_what_is_typed_stays() -> None:
    out = _run("emailAgain")
    assert out["untouched"] == ["new@example.com", True, "next@example.com", "new@example.com"]
    assert out["typed"] == ["half@example", True, "next@example.com", "new@example.com"]


def test_a_web_address_saved_since_lifts_the_note_that_there_was_none() -> None:
    out = _run("webAddressSaved")
    assert out["before"][0].startswith("No email can be saved")
    assert out["after"][:2] == [
        "Add the address you want these sent to.",
        "Add an email to get these.",
    ]
    assert out["after"][2] == "Add an email"
    # once there is one, the pane is not read again
    assert out["reads"] == out["after"][3]


def test_the_plex_card_is_told_after_a_password_may_have_been_given() -> None:
    assert _run("toldOfPassword") == [[0, ["mm:reauth"]]] * 2


def test_the_history_switch_saves_at_once_and_one_press_at_a_time() -> None:
    out = _run("history")
    assert out["first"] == {"hiddenAtFirst": True, "hidden": False, "state": ["true", True]}
    assert out["off"]["during"] == out["off"]["after"] == ["false", False]
    assert out["sent"][0] == ["/api/search/assist/history", False]
    # two presses each time
    assert [wanted for _url, wanted in out["sent"]] == [False, True, True, True]
    assert len(out["off"]["toasts"]) == 1 and not out["off"]["toasts"][0].startswith("error")
    assert (out["off"]["focused"], out["off"]["busy"]) == ("account-history", None)


def test_a_history_switch_that_could_not_be_saved_goes_back_and_says_so() -> None:
    out = _run("history")
    for failed in (out["refused"], out["offline"]):
        assert failed["during"] == ["true", True]
        assert failed["after"] == ["false", False]
        assert failed["toasts"] == ["error: No luck"]
        assert failed["busy"] is None


def test_a_history_switch_saved_with_its_answer_lost_stands_as_saved() -> None:
    lost = _run("history")["lost"]
    assert lost["after"] == ["true", True]
    assert len(lost["toasts"]) == 1 and not lost["toasts"][0].startswith("error")


def test_the_ask_as_i_type_switch_saves_at_once_and_an_open_search_reloads() -> None:
    out = _run("autoAsk")
    # two presses at once send one request
    assert out["sent"][0] == ["/api/search/assist/history", {"auto": True}]
    assert out["on"]["during"] == out["on"]["after"] == ["true", True]
    assert (out["on"]["loads"], out["on"]["toasts"], out["on"]["busy"]) == (1, [], None)


def test_an_ask_as_i_type_switch_that_could_not_be_saved_goes_back_and_says_so() -> None:
    out = _run("autoAsk")
    refused = out["refused"]
    assert out["sent"][1] == ["/api/search/assist/history", {"auto": False}]
    assert refused["during"] == ["false", False]
    assert refused["after"] == ["true", True]
    assert (refused["loads"], refused["toasts"], refused["busy"]) == (1, ["error: No luck"], None)
    assert len(out["sent"]) == 2


def test_the_show_tonight_switch_says_what_the_account_keeps_and_saves_a_press() -> None:
    out = _run("tonightSwitch")
    assert (out["drawn"], out["after"]) == ("false", "true")
    assert out["sent"] == [["/api/search/assist/history", {"tonight": True}]]
    # an open search follows it
    assert out["loads"] == 1


def test_nothing_about_the_ai_is_shown_without_a_key() -> None:
    assert _run("historyHidden") == [True, True]


def test_recent_searches_are_cleared_only_once_confirmed() -> None:
    out = _run("clearSearches")
    assert (out["no"]["asked"], out["no"]["sent"], out["no"]["toasts"]) == (1, [], [])
    assert out["yes"]["sent"] == ["/api/search/assist/searches"]
    assert len(out["yes"]["toasts"]) == 1 and not out["yes"]["toasts"][0].startswith("error")
    assert out["failed"]["toasts"] == ["error: No luck"]
    assert [out[k]["says"] for k in ("yes", "failed")] == ["Clear", "Clear"]
    assert out["yes"]["busy"] is None
    # The question this tab remembers goes with them.
    assert out["yes"]["left"] == ["other"]
    assert len(out["no"]["left"]) == len(out["failed"]["left"]) == 2


def test_a_persons_tvs_are_listed_as_text_and_with_none_there_is_no_section() -> None:
    out = _run("tvs")
    assert (out["hidden"], out["none"]) == (False, True)
    living, den, long_ago = out["rows"]
    assert living == ["Living room", "On now. Paired 12\u00a0Mar."]
    assert den[0] == "<b>Den" and den[1].startswith("Last seen Sunday, ")
    assert "Last seen 15\u00a0May. " in long_ago[1] or "Last seen 16\u00a0May. " in long_ago[1]


def test_an_admin_sees_the_tvs_of_others_and_unpairs_one_only_after_a_yes() -> None:
    out = _run("tvsOfAll")
    # not their own again
    assert len(out["rows"]) == 1
    assert "Theirs" in out["rows"][0] and "Paired by bob 12\u00a0Mar." in out["rows"][0]
    assert out["asked"][0]["title"] == "Unpair Theirs?"
    assert out["left"] == 1


def test_a_tv_is_renamed_in_its_row_and_a_failure_keeps_what_was_typed() -> None:
    out = _run("tvRename")
    assert out["drawn"][1:] == ["Cancel", "Save"]
    assert out["empty"] == [0, "true"]
    assert out["failed"] == [1, ["error: Couldn’t rename it. Try again."], True]
    assert out["sent"] == ["/api/tvs/1", {"name": "Den"}]
    assert (out["name"], out["label"]) == ("Den", "Rename: Den")
    assert out["toasts"] == ["Renamed to Den."]


def test_a_tv_shared_with_others_is_left_not_unpaired() -> None:
    out = _run("tvLeave")
    assert out["words"][1] == ["Leave", "Leave: Den"]
    assert out["sent"] == ["/api/tvs/1"] and out["asked"] == ["Leave Den?"]
    assert out["toasts"] == ["You left Den. bob can still play on it."]


def test_one_s_own_tv_is_unpaired_or_left_only_after_a_yes() -> None:
    out = _run("tvOwnNo")
    assert out["sent"] == [] and out["rows"] == 2
    assert out["asked"] == [["Unpair Den?", "Unpair"], ["Leave Loft?", "Leave"]]


def test_leaving_a_tv_as_your_film_plays_says_it_stopped_and_your_place_is_saved() -> None:
    out = _run("tvLeavePlaying")
    assert out["mine"]["order"] == ["GET /api/tvs/1", "DELETE /api/tvs/1"]
    assert out["mine"]["toasts"] == [
        "You left Den. Dune stopped; your place is saved. bob can still play on it."
    ]
    assert out["theirs"]["toasts"] == ["You left Den. bob can still play on it."]


def test_an_unpaired_tv_leaves_the_list_and_the_last_takes_the_section_with_it() -> None:
    out = _run("tvUnpair")
    assert out["look"] == ["btn btn--ghost btn--sm", "btn btn--ghost btn--sm"]
    assert out["failed"] == [2, ["error: Couldn’t unpair it. Try again."]]
    assert out["one"] == [1, False, ["Unpaired. That TV now says it was signed out."]]
    assert out["sent"] == ["/api/tvs/1", "/api/tvs/1", "/api/tvs/2"]
    assert out["last"] == [0, True] and [a[0] for a in out["asked"]] == [
        "Unpair A?",
        "Unpair A?",
        "Unpair B?",
    ]
    # the bar of what plays on a TV lets it go at once, and only once it is unpaired
    assert out["kept"] == 0 and out["dropped"] == [1, 2]


def test_the_hubs_rows_say_what_their_views_hold() -> None:
    out = _run("hub")
    assert out["devices"] == "2 sign-ins\u00a0·\u00a01 TV"
    assert out["saved"] == ["All on", "vic@example.com", False]
    assert out["removed"] == ["All on", "vic@example.com", False]


def test_log_out_is_asked_first_and_sent_only_on_a_yes() -> None:
    out = _run("logout")
    assert out["no"] == {
        "stopped": True,
        "sent": 0,
        "folded": [],
        "asked": ["Sign out?"],
        "leave": [True],
    }
    assert out["yes"]["sent"] == 1
    # the pane it was asked in is what folds back into the avatar
    assert out["yes"]["folded"] == ["pane"]


def test_log_out_pressed_again_while_the_page_leaves_asks_nothing() -> None:
    leaving = _run("logout")["leaving"]
    assert leaving == {"stopped": True, "sent": 0, "folded": [], "asked": [], "leave": []}


def test_the_script_run_again_once_its_fragment_is_in_wires_nothing_twice() -> None:
    out = _run("again")
    assert (out["asked"], out["guards"]) == (1, 1)
    assert out["mounted"] == "account"


def test_no_save_or_refusal_in_the_pane_scrolls_the_window() -> None:
    out = _run("noWindowScroll")
    assert (out["window"], out["opened"], out["outside"]) == ([], 0, [])
    # what is brought into view is so within the pane's own view
    assert out["revealed"] > 0


def test_the_settings_tile_says_how_settings_last_found_the_services_set_up() -> None:
    out = _run("tiles")
    # a rate-limited check is neither working nor down
    assert out["down"]["settings"] == ["2 services are not answering", True]
    # a service shown twice is counted once
    assert out["oneDown"]["settings"] == ["1 service is not answering", True]
    assert out["fine"]["settings"] == ["Everything is connected", False]
    assert out["none"]["settings"] == ["No services are set up yet", False]
    assert out["own"][0]["settings"] is None


def test_the_settings_tile_counts_a_refused_key_apart_from_a_service_not_answering() -> None:
    out = _run("tiles")
    text, bad = out["refused"]["settings"]
    assert bad is True
    assert "1 not answering" in text
    assert "2 keys refused" in text
    text, bad = out["oneRefused"]["settings"]
    assert bad is True
    assert "not answering" not in text
    assert "refused" in text


def test_the_settings_tile_never_says_all_is_connected_while_setup_lacks_something() -> None:
    text, _bad = _run("tiles")["lacking"]["settings"]
    assert "Everything" not in text


def test_a_service_not_known_to_answer_never_reads_as_everything_connected() -> None:
    out = _run("tiles")
    neutral = ["Libraries and more", False]
    # Settings never opened, a check rate limited, a check still on its way
    assert out["play"][0]["settings"] == neutral
    assert out["limited"]["settings"] == neutral
    assert out["testing"]["settings"] == neutral


def test_opening_the_hub_checks_no_service_and_asks_setup_again_each_time() -> None:
    out = _run("tiles")
    for case in ("play", "down", "fine", "none", "own"):
        asked = (out[case][0] if case in ("play", "own") else out[case])["asked"]
        assert not [u for u in asked if u.startswith("/api/settings")], (case, asked)
    assert out["play"][0]["again"] is True


def test_save_waits_for_the_rules_and_a_press_before_says_what_is_missing() -> None:
    out = _run("passwordHold")
    assert out["empty"] is True
    assert out["pressed"] == ["Enter your current password."]
    assert (out["weak"], out["same"], out["noOld"]) == (True, True, True)
    assert out["ready"] is False
    assert out["sending"] is True


def test_opening_the_password_view_puts_the_cursor_in_its_first_field() -> None:
    assert _run("passwordFocus") == ["account-open-password", "account-old-password"]


def test_opened_straight_on_devices_the_lists_are_not_read_twice() -> None:
    out = _run("devicesFirst")
    assert out["first"] == 0
    assert out["again"] == 2


def test_the_sign_ins_and_tvs_are_read_again_each_time_the_devices_view_shows() -> None:
    out = _run("devicesShown")
    assert out["hub"] == out["first"]
    assert sorted(out["devices"]) == ["/api/tvs", "/api/users/sessions"]


def test_connected_apps_are_listed_and_revoked_one_by_one_down_to_the_connect_row() -> None:
    out = _run("connections")
    first, second, connect = out["first"]
    assert connect == "Connect another Claude"
    assert out["noted"] is True
    assert (
        first.startswith("Claude on iPhone")
        and "Connected 12\u00a0May" in first
        and "Last used today" in first
    )
    assert second.startswith("Claude on the web") and "Never used" in second
    assert out["label"] == "Revoke: Claude on iPhone"
    assert out["sent"] == [f"/api/account/connections/{c}" for c in "aab"]
    assert out["refused"]["rows"] == 3 and out["refused"]["toasts"][0].startswith("error:")
    assert out["one"]["rows"] == 2 and out["one"]["toasts"] == ["Disconnected Claude on iPhone."]
    assert out["last"] == ["Connect Claude"]
    assert out["notedLast"] is False
    assert out["words"] == {"what": "disconnect Claude on iPhone"}
    assert out["question"] == "Revoke Claude on iPhone?"


def test_a_connection_is_revoked_only_after_a_yes() -> None:
    assert _run("connectionsNo") == {"sent": [], "rows": 2}


def test_mediaman_answering_again_reads_the_lists_and_leaves_typing_alone() -> None:
    out = _run("answeredAgain")
    assert set(out["urls"]) >= {"/api/users/sessions", "/api/tvs", "/api/account/connections"}
    assert out["focused"] == "account-open-password"


def test_the_settings_tile_still_says_a_service_is_down_when_setup_cannot_be_read() -> None:
    assert _run("tiles")["stateDown"]["settings"] == ["1 service is not answering", True]
