"""The settings page's libraries, overview and newsletter say what is true and follow a change.

The real scripts run under node against a small fake DOM, so these check what
the page ends up showing, not how the scripts are written.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from mediaman.app import _TEMPLATE_DIR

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
    assert out["saved"]["scan"] == "Tuesday 15\u00a0Dec, 10:00 Timezone: Europe/London"
    # on Saturday 12 December at 10:00 the Saturday email at 10:00 is a week away, at 10:01 it is today
    assert out["sameDay"]["scan"].startswith("Saturday 19\u00a0Dec, 10:00")
    assert out["laterToday"]["scan"].startswith("Saturday 12\u00a0Dec, 10:01")
    # what the save sent, not what was chosen since
    assert out["during"]["scan"].startswith("Sunday 13\u00a0Dec, 10:00")
    # a blank day is no schedule: no weekday, time or timezone
    assert out["unscheduled"]["scan"].strip() == "Not scheduled"
    # nor the line on how often it runs, until a day is set again
    assert out["unscheduled"]["support"] is False
    assert out["rescheduled"]["support"] is True
    # without all that sending needs there is no next date, and nothing is promised
    for missing, needed in (("noAddress", "Base URL"), ("noKey", "Set up email")):
        assert out[missing]["scan"].startswith("Not set up"), missing
        assert needed in out[missing]["scan"] and "Dec" not in out[missing]["scan"], missing
        assert out[missing]["support"] is False, missing


def test_the_open_recipients_are_every_user_who_gets_it_ticked() -> None:
    out = _run("recipients")
    assert out["opened"] == [["p1@example.com", True], ["p2@example.com", True]]
    assert "Nobody gets the weekly email" in out["none"]


def test_recipients_that_cannot_be_read_say_so_and_are_read_from_try_again() -> None:
    out = _run("unreadRecipients")
    assert out["failed"]["ticks"] == []
    assert "Couldn’t load recipients" in out["failed"]["said"]
    assert out["failed"]["retry"] == "Try again"
    assert out["retried"] == [["p1@example.com", True], ["p2@example.com", True]]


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


def test_the_weekly_email_summary_counts_one_person_in_the_singular() -> None:
    assert _run("weeklyOne") == "1 person gets the weekly email."


def test_the_page_says_the_libraries_are_loading_until_plex_answers() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATE_DIR), autoescape=True)
    html = env.get_template("settings/_sec_libraries.html").render(settings={})
    assert "Loading" in html
    assert "Save Plex URL" not in html


def test_the_weekly_email_lists_users_who_get_it_and_users_who_turned_it_off() -> None:
    out = _run("weeklyPeople")
    assert out["summary"] == "3 people get the weekly email."
    assert out["items"] == [
        ["amy@example.com", True, False, False],
        ["bob@example.com", True, False, False],
        ["cy@example.com", False, True, True],
        ["p1@example.com", True, False, False],
    ]
    # Select none and Select all never touch a user who turned it off
    assert out["none"] == [False, False, False, False]
    assert out["all"] == [True, True, False, True]


def test_an_old_link_shows_downloading_and_a_step_held_back_to_ask_shows_nothing_yet() -> None:
    assert _run("sectionSteps") == {"old": ["downloading"], "held": ["downloading"]}


def test_a_tile_of_what_is_not_set_up_yet_is_grey_not_amber() -> None:
    assert _run("unsetTile") == {"tone": "off", "dot": "conn-dot off"}
