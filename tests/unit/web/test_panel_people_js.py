"""People and a person's page: what is drawn of them, what a press sends, and what is said when
the server refuses."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_people_harness.js"


def _run(scenario: str, **args: Any) -> Any:
    return run_harness(HARNESS, scenario, json.dumps(args))


def test_a_name_that_holds_markup_is_text_and_each_row_leads_to_its_page() -> None:
    out = _run("list")
    assert out["count"] == "Two people"
    assert "<img src=x onerror=a()>" in out["rows"][1]
    assert out["made"] == ["/static/a.svg", "/api/avatars/2?v=abc&s=224"]
    # your own row is your Profile
    assert out["hrefs"] == ["/?you=profile", "/?you=settings/users/2"]
    assert "Finished Copper Moon" in out["rows"][0]
    assert out["title"] == "<img src=x onerror=a()>"


def test_how_long_people_stay_signed_in_is_saved_after_confirming() -> None:
    out = _run("keep")
    assert out["writes"] == [["PUT", "/api/settings", {"keep_signed_in": "off"}]]
    assert out["reauths"] == ["save these settings"]
    assert out["sub"] == "A sign-in lasts a day."


def test_the_old_way_stays_signed_in_where_confirming_is_backed_out_of() -> None:
    out = _run("keep", confirm=False)
    assert (out["writes"], out["shows"], out["errors"]) == ([], "anywhere", [])


@pytest.mark.parametrize(
    ("name", "password", "field", "words"),
    [
        ("ri", "Copper lantern 41", "name", "3 characters"),
        ("riley", "short", "pass", "7 more characters"),
    ],
)
def test_what_the_dialog_itself_finds_wrong_is_said_at_its_field_and_not_sent(
    name, password, field, words
) -> None:
    out = _run("add", name=name, password=password)
    assert out["writes"] == [] and out["open"] is True
    assert words in out["why"][field]
    assert out["focused"] == field


@pytest.mark.parametrize(
    ("answer", "field", "words"),
    [
        ({"fail": 409, "message": "User 'riley' already exists"}, "name", "taken"),
        (
            {"fail": 400, "error": "weak_password", "data": {}, "issues": ["Add a digit."]},
            "pass",
            "Add a digit.",
        ),
        ({"fail": 429, "message": "Too many new users."}, "rest", "Too many new users."),
    ],
)
def test_a_refusal_of_a_new_person_is_said_in_place_and_keeps_the_dialog(
    answer, field, words
) -> None:
    out = _run("add", answer=answer)
    assert out["open"] is True
    assert words in out["why"][field]
    assert out["kept"] == "Copper lantern 41"


def test_a_person_added_is_sent_once_said_and_the_password_left_nowhere() -> None:
    out = _run("add", name=" riley ")
    assert out["writes"] == [
        [
            "POST",
            "/api/users",
            {"username": "riley", "password": "Copper lantern 41", "role": "viewer"},
        ]
    ]
    assert out["open"] is False and out["kept"] == ""
    assert out["said"] == ["riley can sign in now"]
    assert out["rows"][-1] == "/?you=settings/users/3"


def test_confirming_backed_out_of_leaves_the_dialog_as_it_was() -> None:
    out = _run("add", cancel=True)
    assert out["open"] is True and out["writes"] == []
    assert out["why"] == {"name": "", "pass": "", "rest": ""}


def test_a_person_s_page_names_what_they_did_and_leads_to_it() -> None:
    out = _run("person")
    assert "Viewer, bob@example.com" in out["words"]
    assert "Here since March" in out["words"]
    assert "Monsoon Hotel" in out["words"] and "Night Ferry" in out["words"]
    assert out["links"] == ["/?you=history&h=user%3Dbob", "/title/night-ferry"]
    assert out["images"] == ["/api/avatars/2?v=abc&s=400"]
    assert out["marked"] == []


@pytest.mark.parametrize(
    ("devices", "tvs", "said"),
    [
        (6, ["Living room"], "6 devices\xa0\u00b7\xa01 TV"),
        (0, ["Living room", "Kitchen"], "2 TVs"),
        (1, [], "1 device"),
    ],
)
def test_a_person_s_devices_and_tvs_are_counted_apart(devices, tvs, said) -> None:
    out = _run("person", person={"devices": devices, "tvs": tvs, "claudes": 0})
    assert f"Signed in{said}Sign out" in out["words"]


def test_a_person_s_name_that_holds_markup_is_text_on_their_page() -> None:
    hostile = "<img src=x onerror=a()>"
    out = _run(
        "person",
        person={"username": hostile, "watched": [], "asked": []},
        users=[
            {"id": 1, "username": "amy", "role": "admin"},
            {"id": 2, "username": hostile, "role": "viewer", "may_ask": True},
        ],
    )
    assert hostile in out["words"]
    assert len(out["images"]) == 1


def test_somebody_without_an_address_is_offered_to_add_one_and_no_weekly_switch() -> None:
    out = _run("person", person={"email": None, "weekly": None})
    assert "Needs an email address" in out["words"] and "Add an address" in out["words"]
    assert "Email address" not in out["words"].replace("Needs an email address", "")


@pytest.mark.parametrize(
    ("key", "verb", "url", "body"),
    [
        ("asks", "PATCH", "/api/users/2/asking", "allowed"),
        ("weekly", "PUT", "/api/users/2/weekly", "on"),
    ],
)
def test_a_switch_is_saved_at_once_and_undo_puts_it_back(key, verb, url, body) -> None:
    out = _run("toggle", key=key, undo=True)
    sent = [[w[0], w[1], w[2]] for w in out["writes"]]
    assert sent == [[verb, url, {body: False}], [verb, url, {body: True}]]
    assert (out["after"], out["end"], out["asked"]) == ("false", "true", 0)


@pytest.mark.parametrize("key", ["asks", "weekly"])
def test_undo_shows_on_a_page_drawn_again_since_the_switch(key) -> None:
    out = _run("toggle", key=key, undo=True, away=True)
    assert (out["after"], out["end"]) == ("false", "true")


@pytest.mark.parametrize("key", ["asks", "weekly"])
def test_the_undo_of_a_switch_since_switched_back_sends_nothing(key: str) -> None:
    out = _run("toggle", key=key, undo=True, twice=True)
    assert len(out["writes"]) == 2
    assert (out["after"], out["end"]) == ("true", "true")
    assert out["said"][-1] == "Nothing to undo: it has been changed since."


@pytest.mark.parametrize("key", ["asks", "weekly"])
def test_a_switch_put_back_after_a_refused_save_has_nothing_to_undo(key: str) -> None:
    assert _run("refusedSwitch", key=key) == {"writes": 2, "undo": False, "shows": "true"}


@pytest.mark.parametrize("key", ["asks", "weekly"])
def test_a_switch_turned_down_twice_shows_what_is_held(key: str) -> None:
    assert _run("refusedSwitch", key=key, both=True) == {
        "writes": 2,
        "undo": False,
        "shows": "true",
    }


def test_a_second_switch_right_after_undo_shows_what_was_saved() -> None:
    assert _run("switchAfterUndo") == "false"


def test_a_refused_switch_goes_back_and_says_why() -> None:
    out = _run(
        "toggle",
        key="asks",
        answer={"at": "PATCH /api/users/2/asking", "said": {"fail": 403, "message": "No"}},
    )
    assert out["end"] == "true"
    assert out["errors"] == ["No"]


def test_signing_out_names_the_tvs_and_claude_and_asks_first() -> None:
    out = _run("act", key="out")
    assert out["asked"][0]["text"] == (
        "On both devices, the TV Living room and their connected Claude. The password stays the same."
    )
    assert out["writes"] == [["POST", "/api/users/2/sign-out", {}]]
    assert out["said"] == ["bob is signed out"]


@pytest.mark.parametrize("key", ["out", "reset", "remove", "plex"])
def test_what_cannot_be_undone_sends_nothing_when_turned_down(key) -> None:
    out = _run("act", key=key, yes=False)
    assert out["writes"] == [] and len(out["asked"]) == 1


def test_removing_asks_first_and_goes_back_to_the_list() -> None:
    out = _run("act", key="remove")
    assert out["writes"] == [["DELETE", "/api/users/2", {}]]
    assert out["went"] == ["up"] and out["said"] == ["bob is removed"]


def test_a_reset_password_is_shown_once_and_can_be_copied() -> None:
    out = _run("act", key="reset")
    assert out["writes"] == [["POST", "/api/users/2/reset-password", {}]]
    assert out["sheet"]["title"] == "A password for now"
    assert "maple-4821-river-0000" in out["sheet"]["words"]
    assert out["copied"] == "maple-4821-river-0000"


def test_unlinking_deletes_the_link_and_takes_one_already_gone() -> None:
    out = _run(
        "act",
        key="plex",
        answers={"DELETE /api/users/2/plex-link": {"fail": 404, "message": "Not linked"}},
    )
    assert out["errors"] == [] and out["said"] == ["Plex account unlinked"]


def test_making_an_admin_asks_first_and_a_refusal_keeps_the_old_role() -> None:
    out = _run(
        "act",
        key="role",
        role="admin",
        answers={"PATCH /api/users/2/role": {"fail": 400, "message": "Not them"}},
    )
    assert out["asked"][0]["title"] == "Make bob an admin?"
    assert "Claude is disconnected" in out["asked"][0]["text"]
    assert out["errors"] == ["Not them"] and out["role"] == "viewer"


def test_a_role_turned_down_is_not_sent() -> None:
    out = _run("act", key="role", role="admin", yes=False)
    assert out["writes"] == [] and out["role"] == "viewer"


@pytest.mark.parametrize(
    ("address", "answer", "why", "open_"),
    [
        ("nonsense", None, "Enter an email address.", True),
        (
            "bob@example.com",
            {"fail": 409, "message": "Another user has this address."},
            "Another user has this address.",
            True,
        ),
        ("bob@example.com", None, "", False),
    ],
)
def test_an_address_is_added_or_refused_in_the_dialog(address, answer, why, open_) -> None:
    out = _run("email", address=address, answer=answer)
    assert (out["why"], out["open"]) == (why, open_)


def test_a_person_no_longer_there_is_said_so() -> None:
    assert "isn’t here any more" in _run("gone")["words"]


def test_your_own_page_is_your_profile() -> None:
    assert _run("own")["went"] == ["profile"]


def test_typing_where_the_dialog_found_something_wrong_takes_the_error_away() -> None:
    for before, after in _run("retype"):
        assert before == [True, "true"]
        assert after == [False, None]


def test_a_leaving_row_goes_when_its_height_has_closed_or_after_a_while() -> None:
    out = _run("leave")

    assert out["faded"] == [True, 0]
    assert out["closed"] == [False, 1, "cy"]
    assert out["silent"] == [False, "amy"]


def test_the_role_row_stops_saying_they_ask_once_asking_is_switched_off() -> None:
    off = _run("toggle", key="asks")["words"]
    assert "Watches" in off and "asks for titles" not in off
    assert "asks for titles" in _run("toggle", key="asks", undo=True)["words"]
