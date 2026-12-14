"""The settings page's libraries, overview and newsletter say what is true and follow a change.

The real scripts run under node against a small fake DOM, so these check what
the page ends up showing, not how the scripts are written.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from mediaman.app_factory import _TEMPLATE_DIR

HARNESS = Path(__file__).parent / "js" / "settings_sections_harness.js"


def _run(scenario: str, *args: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario, *args], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_library_is_a_button_that_says_whether_it_is_chosen() -> None:
    def look(pressed: str) -> list[str]:
        return ["BUTTON", "button", pressed]

    on, off = look("true"), look("false")
    out = _run("pills")
    assert out["before"] == [on, off]
    assert out["after"] == [off, on]
    assert out["restored"] == [on, off]
    assert out["shown"] == [off, on]


def test_a_late_read_of_another_folder_is_not_shown() -> None:
    assert _run("lateRead") == "10% used"


def test_a_card_says_what_an_unreadable_folder_means_for_its_library() -> None:
    out = _run("unreadDisk")
    assert "Folder not found" in out["missing"]
    for case in ("missing", "hidden"):
        assert "nothing in this library is evicted" in out[case], case
    assert out["slow"] == "Failed to read disk usage."
    assert out["lost"] == "No connection."


def test_the_libraries_section_speaks_of_eviction_and_not_of_scans_or_limits() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True)
    libraries = env.get_template("settings/_sec_libraries.html").render(settings={})
    assert "share one line of what is evicted next" in libraries
    assert "A library with no folder is never evicted from" in libraries
    for gone in ("Scan now", "Scheduled scans", "Scan above", "disk thresholds"):
        assert gone not in libraries, gone


def test_the_libraries_say_to_set_up_plex_only_when_it_is_not_set_up() -> None:
    out = _run("plexAnswers")
    hints = {name: pills for name, (pills, _) in out.items()}
    assert "Save the Plex URL" in hints["notSetUp"]
    assert "load the Plex libraries" in hints["failed"]
    assert "No libraries found" in hints["none"]
    assert "paths are unchanged" in out["failed"][1]


def test_the_overview_shows_the_saved_weekly_email_day_and_its_next_date() -> None:
    out = _run("overview")
    # the schedule the server has, not what the browser put back over it; several days name no date
    assert out["loaded"]["scan"] == "Mon, Thu 09:00 Timezone: Asia/Kolkata"
    assert out["saved"]["scan"] == "Tuesday 15 Dec, 10:00 Timezone: Europe/London"
    # on Saturday 12 December at 10:00 the Saturday email at 10:00 is a week away, at 10:01 it is today
    assert out["sameDay"]["scan"].startswith("Saturday 19 Dec, 10:00")
    assert out["laterToday"]["scan"].startswith("Saturday 12 Dec, 10:01")
    # what the save sent, not what was chosen since
    assert out["during"]["scan"].startswith("Sunday 13 Dec, 10:00")
    # a blank day is no schedule: no weekday, time or timezone
    assert out["unscheduled"]["scan"].strip() == "Not scheduled"
    # nor the line on how often it runs, until a day is set again
    assert out["unscheduled"]["support"] is False
    assert out["rescheduled"]["support"] is True


def test_open_recipients_follow_the_subscribers_and_keep_what_was_chosen() -> None:
    out = _run("recipients")

    def person(n: int, ticked: bool = True) -> list[object]:
        return [f"p{n}@example.com", ticked]

    assert out["opened"] == [person(1), person(2)]
    assert out["added"] == [person(1), person(2), person(3)]
    # once someone is left out, nobody new is put in unasked
    assert out["addedAfterAChoice"] == [person(1), person(2, False), person(3), person(4, False)]
    assert out["focusKept"] is True
    assert out["removed"] == [person(2, False), person(3), person(4, False)]
    assert out["optedOut"] == 3
    assert "Nobody gets the weekly email" in out["none"]
    assert out["again"] == [[person(6)], False]


def test_recipients_that_cannot_be_read_again_stay_as_they_were_and_say_so() -> None:
    out = _run("staleRecipients")
    kept = [["p1@example.com", True], ["p2@example.com", False]]
    assert out["failed"]["ticks"] == kept
    assert "out of date" in out["failed"]["note"]
    assert out["failed"]["subscribers"] == ["p1@example.com", "p2@example.com"]
    assert len(out["failed"]["errors"]) == 1
    # the next answer that comes brings the list up to date, and leaves out who was left out
    assert out["recovered"]["ticks"] == [
        *kept,
        ["p3@example.com", False],
        ["p4@example.com", False],
    ]
    assert out["recovered"]["note"] == ""
    assert len(out["recovered"]["subscribers"]) == 4
    assert out["failedAgain"]["ticks"] == 4 and out["failedAgain"]["note"]
    assert out["reopened"] == {"ticks": 3, "note": ""}


def test_the_send_panel_asks_for_the_base_url_while_it_is_empty_and_escape_shuts_it() -> None:
    out = _run("panelWords")
    assert out["filled"] == ""
    assert out["emptyOnOpen"] == "Set Base URL under General & Schedule first"
    assert "is-err" in out["noteClass"].split()
    assert out["typed"] == ""
    assert out["cleared"] == "Set Base URL under General & Schedule first"
    assert out["escape"] == {"open": False, "expanded": "false", "focused": True}


def test_escape_on_the_button_that_opened_the_send_panel_shuts_it() -> None:
    out = _run("escapeFromOpener")
    opened = {"open": True, "label": "Send now", "expanded": "true", "focused": True}
    shut = {"open": False, "label": "Send now", "expanded": "false", "focused": True}
    assert out["before"] == opened
    # nothing happens while the send is under way, or for another key
    assert out["sending"] == opened
    assert out["otherKey"] == opened
    assert out["after"] == shut
    assert out["again"] == shut


def test_the_send_panel_asks_for_what_the_chosen_mail_provider_needs() -> None:
    out = _run("providerNotes")
    missing = "Set up Email under Integrations first"
    assert out["mailgun"] == ""
    assert out["sesEmpty"] == missing
    assert out["sesNoFrom"] == missing
    assert out["ses"] == ""
    assert out["smtpEmpty"] == missing
    assert out["smtp"] == ""
    # A provider never chosen is Mailgun, which has all it needs here.
    assert out["unset"] == ""


def test_the_send_panel_waits_for_a_save_of_every_field_of_the_chosen_provider() -> None:
    out = _run("unsavedMail")
    assert out["none"] == ""
    for field in ("smtp_port", "smtp_security", "smtp_username", "smtp_password"):
        assert out[field].startswith("Save Settings first"), field
    # a field of a provider that is not chosen does not count
    assert out["mailgun_domain"] == ""


def test_the_send_panel_names_what_is_missing_as_the_server_does() -> None:
    out = _run("setupNotes")
    mail = "set up Email under Integrations"
    base = "set Base URL under General & Schedule"
    assert out["noMail"] == "Set up Email under Integrations first"
    assert out["nothing"] == f"Set up Email under Integrations and {base} first"
    assert (
        out["mailAndFtp"]
        == f"{mail[0].upper()}{mail[1:]} and make Base URL start with http:// or https:// first"
    )
    assert out["ftp"] == "Make Base URL start with http:// or https:// first"
    assert out["unsaved"].startswith("Save Settings first")
    assert out["saved"] == ""


def test_the_note_is_read_again_after_a_save_and_when_focus_or_a_pointer_returns() -> None:
    out = _run("noteRefresh")
    assert out["typed"].startswith("Save Settings first")
    assert out["stale"] == out["typed"]
    assert (out["afterSave"], out["afterFocus"], out["afterPointer"]) == ("", "", "")


def test_a_refused_send_says_the_missing_setting_once_where_the_note_stood() -> None:
    out = _run("refusedOnce")
    words = "Set Base URL under General & Schedule first"
    assert out["before"] == words
    assert out["note"] == words
    assert out["status"] == ""
    assert out["noteAfterFocus"] == words
    # a changed setting makes the answer stale and the note speaks for the new state
    assert out["changed"] == {
        "note": "Make Base URL start with http:// or https:// first",
        "status": "",
    }


def test_removing_someone_who_unsubscribed_says_that_it_is_forgotten() -> None:
    active, opted_out = _run("removalWords")
    assert "add them again" in active and "unsubscribed" not in active
    assert "have unsubscribed" in opted_out and "forgets that" in opted_out


def test_the_focus_of_a_recipient_taken_off_the_list_goes_to_the_one_beside_it() -> None:
    out = _run("recipientFocus")
    assert out["to"] == [
        "recipient-g-p3_example_com",
        "recipient-g-p1_example_com",
        "btn-send-newsletter",
        "btn-send-newsletter",
    ]
    # and the page stays where it is
    assert out["still"] == [True, True, True]


def test_the_weekly_email_summary_says_no_guests_in_place_of_a_count_of_none() -> None:
    assert _run("weeklyNoGuests") == "1 person gets the weekly email: 1 with an account, no guests."


def test_the_page_says_the_libraries_are_loading_until_plex_answers() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True)
    html = env.get_template("settings/_sec_libraries.html").render(settings={})
    assert "Loading" in html
    assert "Save Plex URL" not in html


def test_the_weekly_email_lists_users_who_get_it_users_who_turned_it_off_and_guests() -> None:
    out = _run("weeklyPeople")
    assert out["summary"] == "3 people get the weekly email: 2 with an account, 1 guest."
    assert out["heads"] == ["Users", "Guests"]
    assert out["items"] == [
        ["amy@example.com", True, False, False],
        ["bob@example.com", True, False, False],
        ["cy@example.com", False, True, True],
        ["p1@example.com", True, False, False],
    ]
    # Select none and Select all never touch a user who turned it off
    assert out["none"] == [False, False, False, False]
    assert out["all"] == [True, True, False, True]


def test_adding_a_guest_who_is_a_user_points_to_the_users_list() -> None:
    said = _run("guestIsUser")
    assert "belongs to a user in the list above" in said
