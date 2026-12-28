"""The services of the panel: how each stands, its test, and saving its key after a good one."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_services_harness.js"


def _run(scenario: str, **args: Any) -> Any:
    return run_harness(HARNESS, scenario, json.dumps(args))


def test_typed_values_are_tested_in_place_of_the_saved_ones_and_are_not_its_standing() -> None:
    out = _run("typed", how="ok")
    [(url, body)] = out["tests"]
    assert url == "/api/settings/test/plex"
    # spaces alone are no value, and the server keeps the saved secret for an empty one
    assert body == {"plex_url": "http://10.0.0.9:32400", "plex_token": ""}
    assert out["asked"] == ["test Plex with what you typed"]
    assert out["answer"]["word"] == "Connected"
    assert out["after"] == out["before"]


def test_a_shut_password_dialog_tests_nothing() -> None:
    out = _run("typed", how="ok", confirms=False)
    assert out["answer"]["cancelled"] is True and out["tests"] == []


@pytest.mark.parametrize(
    ("how", "tone", "word", "standing"),
    [
        ("ok", "ok", "Connected", "ok"),
        ("refused", "refused", "Key refused", "refused"),
        ("down", "err", "Not answering", "err"),
        # neither says anything of the service itself
        ("limited", "warn", "Rate limited", "warn"),
        ("silent", "err", "Not answering", "err"),
    ],
)
def test_a_pressed_test_says_how_the_service_answered(how, tone, word, standing) -> None:
    out = _run("saved", how=how)
    assert (out["answer"]["tone"], out["answer"]["word"]) == (tone, word)
    assert out["tests"] == [["/api/settings/test/plex"]]
    assert out["state"]["tone"] == standing
    assert out["events"][-1][1]["state"]["tone"] == standing


def test_settings_that_cannot_be_read_fail_the_test_and_say_why() -> None:
    out = _run("unread")
    for answer in (out["pressed"], out["typed"], out["own"], out["state"]):
        assert answer["tone"] == "err" and "didn’t answer" in answer["message"]
    assert out["waiting"] == 0 and out["tests"] == 0
    assert out["dialog"]["open"] is True and out["dialog"]["readOnly"] is False
    assert "didn’t answer" in out["dialog"]["said"]
    assert out["later"] == {"state": "ok", "tests": [["/api/settings/test/plex?auto=1"]]}


def test_a_service_not_set_up_is_not_asked() -> None:
    out = _run("unset")
    assert out["state"]["word"] == "Not set up" and out["tests"] == []
    mailgun, smtp = out["mail"]
    assert (mailgun["word"], smtp["word"]) == ("In use", "Not set up")


def test_a_service_that_goes_on_failing_is_asked_less_and_less_often() -> None:
    out = _run("failing", answers=["down"], minutes=38)
    assert out["at"] == [0, 1, 3, 8, 18, 28, 38]
    assert out["urls"] == ["/api/settings/test/plex?auto=1"]


def test_a_success_brings_the_next_failure_s_test_back_to_a_minute() -> None:
    answers = ["down", "down", "down", "ok", "down", "down", "down"]
    assert _run("failing", answers=answers, minutes=71)["at"] == [0, 1, 3, 8, 68, 69, 71]


def test_the_page_s_own_check_that_is_rate_limited_keeps_what_is_shown() -> None:
    out = _run("failing", answers=["ok", "limited"], minutes=60)
    assert out["at"] == [0, 60] and out["state"]["tone"] == "ok"


def test_nothing_is_asked_again_while_the_panel_is_shut() -> None:
    assert _run("closed") == {"shut": 1, "shown": 2}


def test_a_save_checks_again_only_the_services_it_changed() -> None:
    out = _run("afterSave")
    assert out["tests"] == [["/api/settings/test/plex?auto=1"]]
    assert (out["plex"], out["omdb"]) == ("ok", "err")


def test_a_late_answer_of_the_old_settings_does_not_replace_the_newer_one() -> None:
    assert _run("late") == {"tone": "err"}


def test_a_key_that_passes_its_test_is_saved() -> None:
    out = _run("save", how="ok")
    assert out["puts"] == [{"omdb_api_key": "new-key"}]
    assert out["result"]["saved"] is True
    assert out["toasts"] == ["OMDb is connected"] and out["said"] == ""


@pytest.mark.parametrize(
    ("how", "said"),
    [
        ("refused", "OMDb refused this key. Nothing is saved."),
        ("down", "Couldn’t reach the service. Nothing is saved."),
    ],
)
def test_a_key_that_fails_its_test_is_not_saved_and_says_why_under_its_field(how, said) -> None:
    out = _run("save", how=how)
    assert out["puts"] == [] and out["result"]["saved"] is False
    assert out["said"] == said and out["marked"] is True
    assert out["edited"] == {"said": "", "marked": False}


def test_a_password_not_given_saves_nothing_and_accuses_no_key() -> None:
    out = _run("save", how="ok", confirms=False)
    assert out["puts"] == [] and out["result"]["saved"] is False and out["said"] == ""


def test_the_dialog_stays_until_the_key_passes() -> None:
    out = _run("dialog", answers=["empty", "refused", "ok"])
    empty, refused, passed = out["steps"]
    assert empty["open"] is True and empty["tests"] == 0
    assert refused == {
        "open": True,
        "said": "OMDb refused this key. Nothing is saved.",
        "puts": 0,
        "tests": 1,
    }
    assert passed["open"] is False and passed["puts"] == 1
    assert out["result"]["saved"] is True
    assert out["options"] == {"title": "New OMDb API key", "ok": "Check and save"}
    assert out["type"] == "password"


def test_a_dialog_shut_while_the_key_is_checked_saves_nothing() -> None:
    out = _run("dialog", answers=["ok"], giveUp=True)
    assert out["steps"][0]["puts"] == 0 and out["result"] == {"saved": False}


@pytest.mark.parametrize("fail", [True, False])
def test_a_key_another_route_checks_keeps_its_dialog_when_refused(fail) -> None:
    out = _run("route", fail=fail)
    assert out["sent"] == ["new-key"] and out["open"] is fail
    if fail:
        assert out["said"] == "Harbour Index refused this key. Nothing is saved."
    else:
        assert out["result"] == {"saved": True}


def test_the_key_typed_into_the_dialog_can_be_shown() -> None:
    out = _run("dialog", answers=["ok"])
    assert out["shown"] == ["text", "Show New OMDb API key"]
    assert out["type"] == "password"


def test_what_a_pass_leaves_unchecked_is_said_beside_the_test() -> None:
    out = _run("note")
    assert out["checked"] == ["Sending shows only when the first email goes out.", "intg-acts"]
    assert out["refused"] is None


def test_a_card_folds_shows_its_standing_and_tests_what_is_typed() -> None:
    out = _run("card", how="refused")
    assert out["open"] == [True, True, False]
    assert out["changes"] is True
    assert out["own"] == [["/api/settings/test/email?auto=1"]]
    assert out["before"]["radios"] == ["Mailgun: Connected *", "SMTP: Not set up"]
    assert out["chosen"]["radios"] == ["Mailgun: Connected", "SMTP: Not set up *"]
    tested = out["tested"]
    assert "is-refused" in tested["conn"].split()
    assert tested["word"] == "Login refused"
    assert tested["why"] == "The service rejected the credentials."
    [(url, body)] = out["posts"]
    assert url == "/api/settings/test/email" and body["smtp_host"] == "mail.example.com"
    # an answer of typed values goes once they are edited
    assert out["edited"]["why"] == "" and "is-refused" not in out["edited"]["conn"].split()
