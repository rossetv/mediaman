"""The Downloads page's indexers, order, NZBGet and folders, run under node against a small fake
DOM, and the pane an admin gets with downloads switched off."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mediaman.app import create_app
from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.session_store import create_session
from mediaman.domain.engine.problems import CODES
from mediaman.platform.db import set_connection
from mediaman.web.cookies import HOST_SESSION_COOKIE
from mediaman.web.routes.settings.engine_indexers import _Indexer, _IndexerNew
from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_downloading_harness.js"
INDEXER = "/api/engine/indexers/1"


def _run(scenario: str, **args: Any) -> Any:
    return run_harness(HARNESS, scenario, json.dumps(args))


def test_the_page_has_words_for_every_code_the_server_gives() -> None:
    assert set(_run("words")) == set(CODES)


def test_a_folder_still_being_checked_is_asked_about_until_a_minute_is_up() -> None:
    out = _run("checking")
    assert out["asked"] == 2
    assert out["later"] == out["all"]


def test_the_page_of_an_indexer_that_is_gone_goes_back() -> None:
    assert _run("gone") == ["downloads"]


def test_renewing_from_29_february_gives_the_28th_and_undo_sends_the_old_date() -> None:
    assert _run("renew") == [
        ["PUT", INDEXER, {"expires_on": "2029-02-28"}],
        ["PUT", INDEXER, {"expires_on": "2028-02-29"}],
    ]


def test_the_downloads_page_has_the_indexers_the_order_nzbget_and_the_folders() -> None:
    out = _run("home")
    assert out["heads"] == ["Found onCheck now", "Downloaded by", "Filed into"]
    assert [to for to, _ in out["rows"]] == [
        "downloads/indexer-1",
        "downloads/indexer-2",
        "downloads/indexer-new",
        "downloads/order",
        "downloads/nzbget",
        "downloads/library-movie",
        "downloads/library-tv",
        "downloads/library-anime",
    ]
    assert "Paid until 20 February 2027" in out["rows"][1][1]
    assert out["unmarked"] == []
    assert out["checked"] == [["POST", "/api/engine/downloading/check", {"what": "all"}]]


def test_many_indexers_are_folded_until_asked_for() -> None:
    out = _run("home", many=True)
    assert len([to for to, _ in out["rows"] if "indexer-" in to and "new" not in to]) == 6
    assert out["after"] == len(out["rows"]) + 3


def test_trouble_shows_on_its_row_and_what_has_no_row_gets_a_line() -> None:
    out = _run("trouble")
    assert len(out["note"]) == 1
    rows = dict(out["rows"])
    assert "Refuses your key" in rows["downloads/indexer-1"]
    assert "Connect NZBGet" in rows["downloads/nzbget"]


def test_a_switch_saves_at_once_and_undo_puts_it_back() -> None:
    out = _run("indexer")
    assert out["unmarked"] == []
    assert out["title"] == "Working"
    assert out["switched"] == [["PUT", INDEXER, {"enabled": False}]]
    assert out["undone"] == [["PUT", INDEXER, {"enabled": True}]]


@pytest.mark.parametrize(
    ("of", "before"), [("switch", {"enabled": False}), ("list", {"priority_user": 100})]
)
def test_undo_after_two_quick_changes_puts_the_first_one_back(
    of: str, before: dict[str, object]
) -> None:
    assert _run("twice", of=of) == [before]


def test_a_limit_is_sent_as_a_number_and_a_wrong_one_is_not_sent() -> None:
    assert _run("limit", value="1,000")["writes"] == [["PUT", INDEXER, {"daily_query_limit": 1000}]]
    wrong = _run("limit", value="lots")
    assert wrong["writes"] == []
    assert "whole number" in wrong["said"]


def test_an_address_waits_for_save() -> None:
    out = _run("address", typed="https://new.example.com")
    assert out["before"] == 0
    assert out["writes"][0][:2] == ["PUT", INDEXER]
    assert out["writes"][0][2]["base_url"] == "https://new.example.com"


def test_a_pasted_api_address_is_saved_as_its_parts() -> None:
    out = _run("address", typed="https://new.example.com/api?apikey=made-up")
    assert out["writes"][0][2] == {"base_url": "https://new.example.com", "api_key": "made-up"}


def test_a_refused_address_is_said_under_its_field_and_keeps_what_was_typed() -> None:
    out = _run("address", typed="https://gone.example.com", refuse=True)
    assert "nothing was changed" in out["said"]
    assert out["held"] == "https://gone.example.com"


def test_a_refused_key_keeps_the_dialog_and_says_who_refused_it() -> None:
    out = _run("key", answer="refused")
    assert out["open"]
    assert out["said"] == "Harbour Index refused this key. Nothing is saved."
    assert out["writes"] == [["PUT", INDEXER, {"api_key": "made-up-key"}]]


def test_an_accepted_key_closes_the_dialog() -> None:
    out = _run("key", answer="ok")
    assert out["title"] == "New API key"
    assert not out["open"]
    assert out["says"] == ["Saved."]


def test_a_key_whose_answer_was_lost_is_not_said_to_be_unsaved() -> None:
    out = _run("key", answer="lost")
    assert not out["open"]
    assert "may have the new key" in out["says"][0]


@pytest.mark.parametrize(
    ("of", "gone"), [("indexer", INDEXER), ("nzbget", "/api/engine/clients/2")]
)
def test_removing_asks_first_and_has_no_undo(of: str, gone: str) -> None:
    out = _run("remove", of=of, yes=True)
    assert out["asked"][0][1:] == ["Remove", True]
    assert out["writes"] == [["PUT", gone, "DELETE"]]
    assert out["gone"] == ["up"]
    assert out["undo"] == 0
    declined = _run("remove", of=of, yes=False)
    assert declined["writes"] == []
    assert declined["gone"] == []


def test_adding_names_the_indexer_from_its_address_and_goes_back() -> None:
    out = _run("add", url="https://index.example.com", key="made-up-key")
    assert out["writes"] == [
        [
            "POST",
            "/api/engine/indexers",
            {"base_url": "https://index.example.com", "api_key": "made-up-key", "name": "Index"},
        ]
    ]
    assert out["gone"] == ["up"]
    assert out["says"] == ["Index is searched from now on."]


def test_adding_says_what_is_wrong_and_sends_nothing() -> None:
    missing = _run("add", url="https://index.example.com", key="")
    assert missing["writes"] == []
    assert missing["said"] == "Paste the key."
    refused = _run("add", url="https://index.example.com", key="bad", refuse=True)
    assert "nothing was saved" in refused["said"]
    assert refused["gone"] == []


def test_a_row_of_the_order_offers_the_moves_and_saves_with_undo() -> None:
    out = _run("order", how="first")
    assert out["unmarked"] == 0
    assert "Let all take turns" not in out["menu"]
    assert out["writes"] == [["PUT", "/api/engine/indexers/order", {"levels": [[2], [1]]}]]
    assert out["titles"] == ["First", "Then"]
    assert out["undone"] == [["PUT", "/api/engine/indexers/order", {"levels": [[1, 2]]}]]


def test_an_older_undo_leaves_a_later_order_alone() -> None:
    out = _run("olderOrder")
    assert out["writes"] == 2
    assert "changed since" in out["said"]


SINCE = "Nothing to undo: it has been changed since."


@pytest.mark.parametrize(
    ("of", "later", "sent", "said"),
    [
        ("list", "saved", [], SINCE),
        ("list", "elsewhere", [], SINCE),
        ("list", "failed", [{"priority_user": 50}], "Undone."),
        ("list", "other", [{"priority_user": 50}], "Undone."),
        ("list", "undone", [{"priority_user": 100}, {"priority_user": 50}], "Undone."),
        ("category", "saved", [], SINCE),
        ("category", "failed", [{"category_tv": ""}], "Undone."),
    ],
)
def test_an_undo_sends_only_while_what_it_saved_still_stands(
    of: str, later: str, sent: list[dict[str, object]], said: str
) -> None:
    assert _run("olderUndo", of=of, later=later) == {"writes": sent, "said": said}


@pytest.mark.parametrize(
    ("of", "none", "before"),
    [
        ("switch", False, {"enabled": True}),
        ("list", False, {"priority_user": 50}),
        ("limit", False, {"daily_query_limit": 500}),
        ("category", True, {"category_tv": "one"}),
    ],
)
def test_the_undo_of_a_change_made_before_the_first_was_answered_puts_back_what_was_held(
    of: str, none: bool, before: dict[str, object]
) -> None:
    assert _run("refusedFirst", of=of, none=none)["undone"] == [before]


@pytest.mark.parametrize(("of", "held"), [("list", "50"), ("limit", "500")])
def test_two_changes_both_turned_down_show_what_is_held(of: str, held: str) -> None:
    assert _run("refusedFirst", of=of, both=True) == {"shows": held, "undone": []}


def test_a_refused_order_is_put_back() -> None:
    out = _run("order", how="first", refuse=True)
    assert out["titles"] == ["All take turns"]


def test_a_dragged_row_takes_its_new_place() -> None:
    out = _run("drag")
    assert out["writes"] == [["PUT", "/api/engine/indexers/order", {"levels": [[2], [1]]}]]


def test_a_handle_that_is_out_of_use_starts_no_drag() -> None:
    out = _run("drag", resting=True)
    assert out["stopped"]
    assert out["writes"] == []


def test_nzbget_s_order_folders_and_password() -> None:
    out = _run("nzbget")
    assert out["unmarked"] == []
    assert out["title"] == "Working"
    assert out["priority"] == [["PUT", "/api/engine/clients/2", {"priority_user": 100}]]
    assert out["folders"] == [
        [
            "POST",
            "/api/engine/path-mappings",
            {"client_id": 2, "remote_prefix": "/downloads", "local_prefix": "/media/downloads"},
        ]
    ]
    assert out["password"] == "New password"


def test_nzbget_is_connected_only_with_a_whole_address() -> None:
    wrong = _run("connect", url="nz bget")
    assert wrong["writes"] == []
    assert wrong["said"]
    out = _run("connect", url="nzbget.example.com:6789")
    assert out["writes"][0] == [
        "POST",
        "/api/engine/clients",
        {"name": "NZBGet", "url": "http://nzbget.example.com:6789"},
    ]
    assert out["gone"] == ["up"]


def test_a_folder_s_category_waits_for_save_and_its_names_can_be_copied() -> None:
    out = _run("library")
    assert out["unmarked"] == []
    assert out["copied"] == ["mm-tv"]
    assert out["before"] == 0
    assert out["writes"] == [["PUT", "/api/engine/clients/2", {"category_tv": "mine"}]]


def test_a_refused_key_stays_in_its_fix_with_the_reason() -> None:
    out = _run("fixkey", how="refused")
    assert out["sent"] == [["PUT", INDEXER, {"api_key": "made-up-key"}]]
    assert out["said"] == "That key is refused, so nothing was saved."
    assert out["held"] == "made-up-key"


def test_a_key_the_check_still_finds_wrong_is_said_to_be_refused_again() -> None:
    out = _run("fixkey", how="still")
    assert out["sent"][1] == [
        "POST",
        "/api/engine/downloading/check",
        {"what": "indexer", "id": 1},
    ]
    assert "Refused again" in out["said"]
    assert out["held"] == "made-up-key"


def test_an_accepted_key_takes_the_fix_away_and_empties_its_field() -> None:
    out = _run("fixkey", how="ok")
    assert (out["form"], out["held"], out["title"]) == (False, "", "Working")


def test_a_key_saved_without_a_check_is_told_as_not_checked() -> None:
    out = _run("fixkey", how="limited")
    assert out["toasts"] == ["Saved, but not checked. Too many tests."]
    assert out["said"] == ""


def test_a_saved_key_whose_check_got_no_answer_is_not_called_refused() -> None:
    out = _run("fixkey", how="silent")
    assert out["toasts"] == ["Saved, but not checked. mediaman didn’t answer."]
    assert out["said"] == "" and out["held"] == ""


@pytest.mark.parametrize(
    ("typed", "what", "sent"),
    [
        ("other.example.com", None, {"base_url": "https://other.example.com"}),
        (
            "https://other.example.com/nab/api?apikey=made-up",
            None,
            {
                "base_url": "https://other.example.com",
                "api_path": "/nab/api",
                "api_key": "made-up",
            },
        ),
        (
            "https://other.example.com/nab",
            "path",
            {"base_url": "https://other.example.com", "api_path": "/nab"},
        ),
        ("https://other.example.com?t=caps", None, None),
    ],
)
def test_an_address_typed_into_a_fix_is_sent_as_what_it_means(
    typed: str, what: str | None, sent: dict[str, str] | None
) -> None:
    out = _run("fixaddress", typed=typed, what=what)
    assert out["writes"] == ([["PUT", INDEXER, sent]] if sent else [])
    if sent is None:
        assert "question mark" in out["said"]


def test_nzbget_s_folder_is_named_by_adding_a_pair_and_checking() -> None:
    out = _run("mapping", typed="/media/tv")
    assert out["sent"] == [
        [
            "POST",
            "/api/engine/path-mappings",
            {"client_id": 2, "remote_prefix": "/share/tv", "local_prefix": "/media/tv"},
        ],
        ["POST", "/api/engine/downloading/check", {"what": "nzbget"}],
    ]


def test_a_folder_that_is_not_there_is_said_at_its_field() -> None:
    out = _run("mapping", typed="/media/nothing", refuse=True)
    assert "can’t find that folder" in out["said"]
    assert out["held"] == "/media/nothing"
    assert _run("mapping", typed="media/tv")["sent"] == []


def test_what_is_typed_before_the_full_answer_stays_and_sends_no_form() -> None:
    assert _run("early") == {"kept": "half-a-ke", "held": True}


def test_nzbget_reads_as_checking_until_it_has_been_asked() -> None:
    assert _run("asking") == ["Checking…", "Working"]


def test_a_read_that_fails_can_be_tried_again() -> None:
    out = _run("lost")
    assert "didn’t load" in out["failed"]
    assert out["after"] == "Working"


def test_a_read_that_comes_late_does_not_replace_a_newer_one() -> None:
    assert _run("stale") == "Harbour Index"


def test_a_fresh_read_keeps_what_is_being_typed() -> None:
    assert _run("redraw") == "Half typ"


def test_a_hidden_page_asks_nothing_and_one_given_up_on_offers_a_check() -> None:
    out = _run("waiting")
    assert out["hidden"] == 0
    assert out["shown"] > 0
    assert "stopped asking" not in out["early"]
    assert "stopped asking" in out["late"]
    assert out["again"]


@pytest.mark.parametrize("of", ["nothing", "away", "setting_up"])
def test_the_page_reads_on_while_mediaman_waits_for_something(of: str) -> None:
    out = _run("polls", of=of)
    assert bool(out["asked"]) is (of != "nothing")
    assert out["after"] == 0


def test_a_test_that_did_not_get_to_the_indexer_does_not_say_checked() -> None:
    out = _run("test", how="skipped")
    assert out["word"] != "Checked"
    assert out["toasts"][0].startswith("Not checked.")


def test_a_test_refused_as_one_too_many_says_so_and_can_be_pressed_again() -> None:
    out = _run("test", how="limited")
    assert out["toasts"][0] == "Too many tests."
    assert (out["ended"], out["word"], out["checks"]) == (True, "", 2)


def test_resume_asks_nzbget_to_go_on() -> None:
    out = _run("resume")
    assert out["sent"] == [["POST", "/api/engine/downloading/resume", {}]]
    assert out["errors"] == []


def test_a_resume_that_leaves_nzbget_paused_says_so() -> None:
    assert _run("resume", still=True)["errors"] == [
        "NZBGet is still paused. Resume it there; its settings may hold an error."
    ]


@pytest.mark.parametrize(
    ("place", "name"),
    [("downloads/nzbget", "Show Password"), ("downloads/indexer-new", "Show API key")],
)
def test_a_new_key_can_be_shown_while_it_is_typed(place: str, name: str) -> None:
    assert _run("eyes", place=place) == {"name": name, "input": "key", "type": "text"}


def test_a_cleared_date_is_sent_as_cleared_and_a_half_typed_one_is_not_sent() -> None:
    assert _run("date")["writes"] == [["PUT", INDEXER, {"expires_on": None}]]
    half = _run("date", half=True)
    assert half["writes"] == []
    assert half["said"]


def test_what_an_indexer_s_page_sends_is_what_the_route_takes() -> None:
    out = _run("fields")
    assert out["unsent"] == 0
    assert out["bodies"] == [
        {"name": "Renamed"},
        {"categories": [2000, 5000]},
        {"api_path": "/nab/api"},
        {"expires_on": "2027-03-01"},
        {"daily_grab_limit": 25},
        # Emptied, the name goes back to the one taken from the address.
        {"name": "Harbour-index"},
    ]
    for body in out["bodies"]:
        _Indexer.model_validate(body)


def test_a_pasted_address_falls_into_its_parts_and_names_the_indexer_until_one_is_typed() -> None:
    out = _run("addwhole")
    assert out["split"] == ["https://index.example.com", "made-up-key", "/nab/api", "Index"]
    assert (out["followed"], out["own"]) == ("Lantern", "Mine")
    method, url, body = out["post"]
    assert (method, url) == ("POST", "/api/engine/indexers")
    assert body["categories"] == [2000, 5000]
    assert body["expires_on"] == "2027-03-01"
    _IndexerNew.model_validate(body)


def test_a_daily_limit_says_what_it_leaves_and_never_counts_past_itself() -> None:
    out = _run("limits")
    assert "picks up new releases here once a day" in out["few"]
    assert "searches here once a day by itself" in out["few_no_releases"]
    assert "Half of each limit" in out["enough"]
    assert "Today’s 1 search is used up" in out["spent"]
    assert "23 of 1" not in out["spent"]


def test_an_indexer_s_own_page_leaves_its_name_out_only_where_a_sentence_is_left() -> None:
    assert _run("headings") == ["Harbour Index is used up for today", "Refuses your key"]


def test_a_refused_connection_stays_on_the_page_at_the_input_at_fault() -> None:
    out = _run("refusedconnect")
    assert "refuses the login" in out["said"]
    assert (out["wrong"], out["held"], out["gone"]) == ("true", "wrong", [])


@pytest.mark.parametrize("lost", [False, True])
def test_nzbget_is_sent_only_what_changed(lost: bool) -> None:
    out = _run("changed", lost=lost)
    assert out["user"] == ["PUT", "/api/engine/clients/2", {"username": "other"}]
    assert out["password"] == [
        "PUT",
        "/api/engine/clients/2",
        {"password": "made-up-password"},
    ]
    assert ("may have the new password" in out["toasts"][-1]) is lost


def test_nzbget_s_page_says_when_a_download_last_went_through() -> None:
    assert "went through on 3 December" in _run("proven")


def test_downloads_under_way_are_counted_before_nzbget_is_removed() -> None:
    out = _run("remove", of="nzbget", yes=False)
    assert "2 downloads there are no longer followed" in out["text"]


def test_a_library_s_page_speaks_of_its_own_folder_alone() -> None:
    out = _run("ownfolder")
    assert "none of it is downloaded" in out["movie"]
    assert "anime is filed with TV" in out["anime"]
    assert "/media/tv" in out["tv"]
    assert "/media/movie" not in out["tv"]


def test_an_indexer_switched_off_is_not_named_in_the_order() -> None:
    assert _run("answers") == [
        "Copper first",
        "Beacon and Copper first, taking turns",
        "Only Copper is on",
        "All switched off",
    ]


def test_letting_all_take_turns_sends_one_place() -> None:
    assert _run("together") == [["PUT", "/api/engine/indexers/order", {"levels": [[1, 2]]}]]


def test_a_read_under_a_held_row_does_not_move_it() -> None:
    out = _run("held")
    assert "Renamed" not in out["during"]
    assert "Renamed" in out["after"]


@pytest.mark.parametrize(
    ("code", "what", "place"),
    [
        ("no_folders", "plex", "settings/connections/plex"),
        ("no_folders", None, "settings/libraries"),
        ("no_tmdb", None, "settings/connections"),
    ],
)
def test_what_has_no_row_has_a_button_to_where_it_is_put_right(
    code: str, what: str | None, place: str
) -> None:
    out = _run("over", code=code, what=what)
    assert out["go"] == place
    assert ("Plex" in out["title"]) is (what == "plex")


@pytest.mark.parametrize("on", [True, False])
def test_with_downloads_off_the_pane_holds_none_of_this(
    conn, monkeypatch, secret_key, on: bool
) -> None:
    monkeypatch.setenv("MEDIAMAN_FINGERPRINT_MODE", "off")
    monkeypatch.setattr("mediaman.web.routes.panes._render.engine_settings_shown", lambda: on)
    set_connection(conn)
    app = create_app()
    app.state.config = SimpleNamespace(secret_key=secret_key)
    create_user(conn, "amy", "Correct-Horse-9-battery", enforce_policy=False, role="admin")
    client = TestClient(app)
    client.cookies.set(HOST_SESSION_COOKIE, create_session(conn, "amy"))

    pane = client.get("/pane/downloads").text

    held = [
        "data-dl-settings",
        "downloads/indexer-new",
        "downloads/order",
        "downloads/nzbget",
        "downloads/library-tv",
        "panel/downloading/",
    ]
    assert [name for name in held if name in pane] == (held if on else [])
