"""Settings, Downloading's first view: what the card says for what the server found, what its
field sends and keeps, and how a real download is followed.

The real scripts run under node against a small fake DOM.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mediaman.domain.engine.problems import CODES, Facts, LibraryFacts, judge, state

HARNESS = Path(__file__).parent / "js" / "settings_downloading_harness.js"


@pytest.fixture(scope="module")
def seen():
    result = subprocess.run(
        ["node", str(HARNESS)],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "TZ": "UTC"},
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_page_has_words_for_every_code_the_server_gives(seen) -> None:
    assert set(seen["words"]["codes"]) == set(CODES)


def test_what_keeps_downloads_out_of_the_library_says_its_cause_and_what_to_do(seen) -> None:
    folder, unpack, write, other, unknown = seen["words"]["cannotFile"]
    assert "category folders" in folder[2]
    assert "Unpack" in unpack[2]
    assert "/shows" in write[0] and "permissions" in write[2]
    assert all("check:all" in acts for *_, acts in (folder, unpack, write, other))
    # A cause not known here is not said to be one that is.
    assert "the folder NZBGet and mediaman share" in other[2] and unknown == other


def test_a_pause_for_want_of_room_ends_by_itself_so_nothing_is_offered(seen) -> None:
    _title, text, todo, acts = seen["words"]["noSpace"]
    assert (text, todo, acts) == ("It goes on by itself once there is room.", "", [])


def test_the_groups_are_not_drawn_before_it_is_known_what_they_hold(seen) -> None:
    assert seen["first"] == {"groups": [], "card": True}


def test_red_is_where_nothing_can_download_and_amber_where_something_still_works(seen) -> None:
    colours = seen["colours"]
    spent = colours["spentAndRunningOut"]
    [(words, tone)] = spent["find"]
    assert (spent["lead"], spent["marks"][0], tone) == ("bad", "bad", "bad")
    assert words.startswith("Used up for today")

    refused = colours["oneRefused"]
    assert (refused["lead"], refused["marks"][0]) == ("care", "care")
    assert [tone for _, tone in refused["find"]] == ["care", "ok"]

    slow = colours["disksSlow"]
    assert (slow["lead"], slow["marks"][2]) == ("bad", "bad")
    assert [tone for _, tone in slow["file"]] == ["bad", "bad"]

    # Off by choice is grey, unless it stops everything.
    assert [tone for _, tone in colours["oneOff"]["find"]] == ["ok", "off"]
    assert [tone for _, tone in colours["allOff"]["find"]] == ["bad", "bad"]
    assert [tone for _, tone in colours["nzbgetOff"]["get"]] == ["bad"]


def test_a_library_whose_disk_is_away_is_told_on_the_card_and_on_its_row(seen) -> None:
    away = seen["colours"]["away"]
    assert away["title"] != "Ready to download"
    assert "/media/movie isn’t connected" in away["card"]
    assert (away["lead"], away["marks"][2]) == ("care", "care")
    (films, tone), (_, other) = away["file"]
    assert "can’t be reached" in films and (tone, other) == ("care", "ok")


def test_a_code_the_page_does_not_know_shows_the_servers_words(seen) -> None:
    card = seen["verdicts"]["unknown"]
    assert "The disk is wearing out." in card["card"]
    assert "Ready to download" not in card["card"]


def test_a_verdict_that_is_not_ready_is_never_drawn_as_ready(seen) -> None:
    assert "Ready to download" not in seen["verdicts"]["unsaid"]["card"]


def test_the_first_problem_leads_the_card_and_every_other_one_is_a_line(seen) -> None:
    several = seen["verdicts"]["several"]
    assert several["title"] == "NZBGet isn’t answering"
    assert "It last answered at 13:04" in several["card"]
    assert several["rows"][0] == "Example Indexer refuses your key"
    assert several["rows"][1].startswith("Example Indexer isn’t answering")


def test_nothing_of_what_nzbget_was_last_heard_to_fail_at_is_shown_while_it_is_asked(seen) -> None:
    got = seen["knownStale"]

    for name in ("down", "login", "address", "paused"):
        early = got[name]["early"]
        assert (early["titles"], early["fields"], early["rows"]) == (["Checking…"], 0, []), name
        assert early["buttons"] == ["Try a real download", "Check now"], name
    # What the database knows is told; the fault of NZBGet's beside it is not.
    assert got["news"]["early"]["rows"] == []
    assert got["news"]["early"]["titles"] == ["Example Indexer refuses your key"]
    assert got["trial"]["early"]["rows"] == []


def test_the_card_holds_the_room_of_the_old_fault_so_that_nothing_under_it_moves(seen) -> None:
    got = seen["knownStale"]

    assert got["login"]["early"]["room"] == ["NZBGet refuses the login"]
    for name, case in got.items():
        assert bool(case["early"]["room"]) is (name != "warned"), name
        assert case["held"] == "300px", name


def test_the_height_held_for_a_passed_fault_is_let_go_once_nothing_is_read_under_it(seen) -> None:
    assert seen["heldLetGo"] == {
        "answered": "300px",
        # A height that changes alone is a phone's address bar going, under the reader's thumb.
        "sameWidth": "300px",
        "narrower": "",
        "backFromNzbget": "",
        "reopened": "",
        "anotherCard": "",
    }


def test_what_needs_no_answer_from_nzbget_is_drawn_while_it_is_still_asked(seen) -> None:
    got = seen["knownFirst"]
    assert got["title"] == "Checking…"
    assert got["groups"] == ["Found on", "Downloaded by", "Filed into"]
    indexer, client, library = got["rows"]
    assert "Example Indexer" in indexer and "Working" not in client
    assert "Checking" in client and "/media/films" in library
    # the buttons to come are in their places, and take no press yet
    assert "Asking NZBGet." in got["card"]
    assert got["held"] == [["Try a real download", "true"], ["Check now", "true"]]
    # what is known to stand in the way is told, and a client switched off is not asked
    assert got["off"]["title"] != "Checking…" and "Asking" not in got["off"]["card"]
    # no mark of the way is ticked before anything has answered
    assert got["marks"] == [True, True, True]


def test_what_is_typed_before_the_full_answer_stays_in_the_field_with_its_caret(seen) -> None:
    got = seen["typedEarly"]
    assert got["landed"] == {"value": "half-a-ke", "focused": True, "caret": [2, 4]}
    # and through leaving the section and coming back to it, still unanswered
    assert got["back"] == "half-a-ke"


def test_the_early_field_sends_nothing_where_the_browser_would_load_the_page_anew(seen) -> None:
    assert (seen["typedEarly"]["held"], seen["typedEarly"]["writes"]) == (True, [])


def test_what_was_typed_goes_only_to_the_field_that_asks_for_the_same(seen) -> None:
    got = seen["typedEarly"]
    assert got["elsewhere"] == {"value": "", "focused": "dlg-now__t"}
    assert got["returned"] == "half-a-ke"


def test_an_address_field_clicked_early_keeps_its_address_and_its_caret(seen) -> None:
    got = seen["clickedAddress"]["known"]
    address = "https://indexer.example"
    assert got == {"early": address, "value": address, "caret": [3, 3]}


def test_an_address_that_comes_after_the_click_has_the_caret_at_its_end(seen) -> None:
    got = seen["clickedAddress"]["unknown"]
    end = len("https://indexer.example")
    assert (got["early"], got["caret"]) == ("", [end, end])


def test_an_address_typed_early_is_saved_with_the_usual_scheme(seen) -> None:
    assert seen["typedAddress"] == [{"base_url": "https://other.example"}]


def test_what_passes_by_itself_leaves_the_card_ready_with_its_line(seen) -> None:
    waiting = seen["verdicts"]["waiting"]
    assert waiting["title"] == "Ready to download"
    assert len(waiting["rows"]) == 1


def test_a_last_real_download_that_failed_is_said(seen) -> None:
    assert "18 December, didn’t work" in seen["verdicts"]["failedRun"]["card"]


def test_a_download_that_went_through_is_said_with_its_day_and_nothing_left_to_prove(seen) -> None:
    for name, day in (("proven", "3 December"), ("provenSince", "20 December")):
        card = seen["verdicts"][name]["card"]
        assert f"went through on {day}" in card
        assert "proves the whole way" not in card and "didn’t work" not in card
        assert "btn--secondary" in dict(seen["verdicts"][name]["buttons"])["Try a real download"]


def test_a_warning_leaves_the_real_download_and_the_check_at_hand(seen) -> None:
    warned = dict(seen["verdicts"]["warned"]["buttons"])
    assert "btn--ghost" in warned["Try a real download"]
    assert "btn--ghost" in warned["Check now"]
    # A card that already checks everything is not given a second button for it.
    undeletable = [label for label, _ in seen["verdicts"]["undeletable"]["buttons"]]
    assert undeletable == ["Check again", "Try a real download"]


def test_folders_that_may_not_be_deleted_from_are_all_named_with_the_setting(seen) -> None:
    card = seen["verdicts"]["undeletable"]["card"]
    assert "/media/films" in card and "/media/tv" in card
    assert "MEDIAMAN_DELETE_ROOTS" in card and "restart" in card


def test_adding_categories_says_that_nzbget_restarts_while_it_is_under_way(seen) -> None:
    assert "while NZBGet restarts" in seen["refused"]["underWay"]
    assert "while NZBGet restarts" not in seen["refused"]["busy"]["card"]


def test_a_refused_key_stays_in_its_field_with_the_reason(seen) -> None:
    refused = seen["key"]["no"]
    assert refused["value"] == "wrong-key"
    assert refused["invalid"] == "true"
    assert "Refused again" in refused["help"]
    assert seen["key"]["sent"] == [
        ["PUT", "/api/engine/indexers/1", {"api_key": "wrong-key"}],
        ["POST", "/api/engine/downloading/check", {"what": "indexer", "id": 1}],
    ]


def test_an_accepted_key_leaves_the_page(seen) -> None:
    key = seen["key"]
    assert key["left"] == ""
    assert key["field"] is False
    assert key["title"] == "Ready to download"


def test_a_save_whose_check_did_not_run_does_not_call_the_key_refused(seen) -> None:
    unchecked = seen["unchecked"]
    assert unchecked["writes"] == ["PUT", "POST"]
    assert unchecked["field"]["value"] == "a-new-key"
    assert "couldn’t be checked" in unchecked["field"]["help"]
    assert "Refused" not in unchecked["field"]["help"]


def test_a_fresh_read_keeps_what_is_being_typed(seen) -> None:
    assert seen["reread"]["field"]["value"] == "half-typ"


def test_a_pasted_api_address_is_saved_as_its_parts(seen) -> None:
    assert seen["address"]["pasted"][2] == {
        "base_url": "https://other.example",
        "api_path": "/nab/api",
        "api_key": "abc123",
    }


def test_an_address_with_a_path_of_its_own_is_saved_whole(seen) -> None:
    assert seen["address"]["behind"][2] == {"base_url": "https://home.example/indexer"}


def test_an_address_with_a_query_that_is_no_key_is_not_sent(seen) -> None:
    assert seen["address"]["bad"]["writes"] == []
    assert seen["address"]["bad"]["field"]["invalid"] == "true"


def test_a_run_going_when_the_page_opens_is_followed_only_while_it_is_on_show(seen) -> None:
    picked = seen["picked"]
    assert picked["running"]["busy"] == ["Download it"]
    assert picked["running"]["timers"] == 1
    assert picked["away"] == 0
    assert picked["back"] == ["Import it into a test folder"]


def test_a_run_that_ends_is_told_and_the_page_is_read_again(seen) -> None:
    picked = seen["picked"]
    assert "all work" in picked["end"]
    assert picked["timers"] == 0
    assert picked["reread"] is True


def test_a_real_download_starts_with_the_suggested_title(seen) -> None:
    assert seen["start"]["offered"] == "Harbour Lights"
    assert seen["start"]["sent"][2] == {"title": "Harbour Lights", "kind": "tv"}


def test_renewing_from_29_february_gives_the_28th_and_undo_sends_the_old_date(seen) -> None:
    assert [put[2] for put in seen["renew"]["puts"]] == [
        {"expires_on": "2029-02-28"},
        {"expires_on": "2028-02-29"},
    ]
    assert seen["renew"]["said"] == "Paid until 28 February 2029."
    # The keyboard is left on the card that took the pressed Undo's place.
    assert seen["renew"]["focused"] == "dlg-now__t"


def test_a_check_refused_as_too_many_says_so_and_can_be_pressed_again(seen) -> None:
    throttled = seen["throttled"]
    assert throttled["toasts"] == ["Too many tests."]
    assert throttled["title"] == "Ready to download"
    assert throttled["pressable"] is None


def test_a_resume_that_does_not_take_points_to_nzbget(seen) -> None:
    resume = seen["resume"]
    assert "still paused" in resume["card"]
    assert resume["link"] == "http://nzbget.example:6789"
    assert resume["resume"] is False


def test_held_titles_are_named_with_why_and_lead_to_downloads(seen) -> None:
    show, film = seen["held"]
    assert show[0] == film[0] == "/downloads"
    assert "Harbour Lights" in show[1]
    assert "S6 · E1, E4 and 3 more" in show[1]
    assert "The disk was full" in show[1]
    assert "The Long Tide" in film[1]


def test_a_refused_start_says_why_and_leaves_no_steps_of_the_run_before(seen) -> None:
    refused = seen["refusedStart"]
    assert refused["before"] == {
        "title": "NZBGet got nothing from its news server",
        "steps": 5,
    }
    assert refused["asked"] is True
    assert refused["steps"] == 0
    assert refused["help"] == "No download client is turned on."


def test_a_run_the_server_no_longer_knows_is_said_and_no_longer_asked_about(seen) -> None:
    lost = seen["lost"]
    assert lost["title"] == "mediaman lost track of the test"
    assert lost["steps"] == 0
    assert lost["timers"] == 0


def test_a_refused_add_of_categories_is_told_in_the_pages_words(seen) -> None:
    busy = seen["refused"]["busy"]
    assert busy["title"] == "NZBGet is downloading"
    assert "Server words" not in busy["card"]
    assert busy["buttons"] == ["Try again"]
    assert busy["rows"] == []


def test_a_refusal_is_gone_after_a_look_at_another_page(seen) -> None:
    buttons = seen["refused"]["left"]["buttons"]
    assert buttons == ["Add it for me", "Show me how", "Try a real download", "Check now"]


def test_a_refusal_that_is_only_done_by_hand_leads_to_the_library(seen) -> None:
    assert "Show TV" in seen["refused"]["byHand"]["buttons"]


def test_a_refusal_outlasts_the_read_after_it_until_the_next_step_is_taken(seen) -> None:
    refused = seen["refused"]
    assert refused["paused"]["title"] == "Saved, but NZBGet is paused"
    assert refused["paused"]["rows"] == []
    assert refused["resumed"]["title"] == "Ready to download"


def test_switching_nzbgets_renaming_off_says_what_it_does_first_and_is_sent(seen) -> None:
    offered = seen["renaming"]["offered"]
    assert offered["title"] == "NZBGet can lose episodes from a season pack"
    assert "Downloading works, but" in offered["card"]
    assert "writes NZBGet’s settings and restarts NZBGet" in offered["card"]
    assert offered["buttons"][:2] == ["Switch it off for me", "Open NZBGet"]
    assert seen["renaming"]["sent"] == [["POST", "/api/engine/downloading/stop-renaming"]]
    assert seen["renaming"]["done"]["title"] == "Ready to download"


def test_where_nzbgets_renaming_can_only_be_switched_off_by_hand_the_card_says_where(seen) -> None:
    for shown in (seen["renaming"]["byHand"], seen["renaming"]["old"]):
        assert "set RenameAfterUnpack to no" in shown["card"]
        assert shown["buttons"][:2] == ["Check again", "Open NZBGet"]


def test_a_refused_switch_off_takes_the_place_of_its_own_problem_only(seen) -> None:
    busy = seen["renaming"]["busy"]
    assert (busy["title"], busy["buttons"]) == ("NZBGet is downloading", ["Try again"])
    assert busy["rows"] == ["NZBGet has no place for TV"]


def test_nzbgets_row_does_not_call_an_nzbget_that_renames_broken(seen) -> None:
    assert seen["renaming"]["line"][0] == "care"


def test_a_check_of_everything_that_skipped_something_does_not_say_all_answers(seen) -> None:
    card = seen["skipped"]["all"]["card"]
    assert "Everything answers" not in card
    assert "Checked just now" not in card
    assert "Not everything could be checked" in card


def test_a_press_on_what_was_not_asked_does_not_say_it_still_does_not_answer(seen) -> None:
    site = seen["skipped"]["site"]
    assert "Still no answer" not in site["card"]
    assert "Not checked" in site["toasts"][0] and "14:00" in site["toasts"][0]


def test_a_saved_field_that_was_not_checked_is_said_to_be(seen) -> None:
    assert "not checked" in seen["skipped"]["fix"]["toasts"][0]


WORDS = Path(__file__).parents[3] / "src/mediaman/web/static/js/settings/downloading/words.js"


def _headline(found, *others) -> str:
    """The line the card puts above its title for *found*, the page's own, beside *others*."""
    script = (
        "global.window = global; require(process.argv[1]);"
        "const W = MM.settings.downloadingWords;"
        "const all = JSON.parse(process.argv[2]);"
        "console.log(W.problem(all[0], {problems: all}).lead[1])"
    )
    problems = [
        {"code": p.code, "level": p.level, "at": p.at, "kinds": list(p.kinds)}
        for p in (found, *others)
    ]
    result = subprocess.run(
        ["node", "-e", script, str(WORDS), json.dumps(problems)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return result.stdout.strip()


@pytest.mark.parametrize(
    ("tv", "headline"),
    [("folder_slow", "Needs a look"), (None, "Downloading works, but")],
)
def test_with_no_library_folder_answering_the_card_does_not_say_downloading_works(tv, headline):
    libraries = (
        LibraryFacts("movie", "/media/films", "folder_slow", "/media/films"),
        LibraryFacts("tv", "/media/tv", tv, "/media/tv"),
    )
    [found] = judge(Facts("on", datetime(2026, 1, 1, tzinfo=UTC), libraries=libraries))

    assert _headline(found) == headline


@pytest.mark.parametrize("tv", ["folder_slow", "folder_checking"])
def test_with_every_library_stuck_for_one_reason_or_another_the_card_says_needs_a_look(tv):
    libraries = (
        LibraryFacts("movie", "/media/films", "folder_missing", "/media/films"),
        LibraryFacts("tv", "/media/tv", tv, "/media/tv"),
    )
    facts = Facts("on", datetime(2026, 1, 1, tzinfo=UTC), libraries=libraries)
    found = judge(facts)

    assert state(facts, found) == "stop"
    assert _headline(*found) == "Needs a look"


@pytest.mark.parametrize(
    ("plex", "place"), [(False, "settings/integrations/plex"), (True, "settings/files")]
)
def test_with_no_folder_chosen_the_button_leads_to_the_step_that_is_next(plex, place):
    libraries = (LibraryFacts("movie", None), LibraryFacts("tv", None))
    [found] = judge(Facts("on", datetime(2026, 1, 1, tzinfo=UTC), libraries=libraries, plex=plex))
    script = (
        "global.window = global; require(process.argv[1]);"
        "const p = JSON.parse(process.argv[2]);"
        "const w = MM.settings.downloadingWords.problem(p, {problems: [p]});"
        "console.log(JSON.stringify([w.acts[0][0], w.to, w.title]))"
    )
    problem = {"code": found.code, "level": found.level, "what": found.what}
    result = subprocess.run(
        ["node", "-e", script, str(WORDS), json.dumps(problem)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )

    act, to, title = json.loads(result.stdout)
    assert (act, to) == ("go:" + place, place)
    assert ("Plex" in title) is not plex


def test_an_empty_folder_that_waits_for_a_yes_leads_to_its_library_and_is_not_called_away(
    seen,
) -> None:
    empty = seen["emptyFolder"]
    assert "The films folder is empty. Say whether its disk is connected." in empty["card"]
    assert "can’t reach" not in empty["card"]
    assert "can’t write to the films folder. Check its permissions." in empty["locked"]
    assert empty["to"] == ["settings/files/library-1"]
    assert empty["file"] == ["Empty. Say whether its disk is connected."]
