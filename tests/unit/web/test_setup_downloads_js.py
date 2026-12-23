"""Setup's NZBGet and indexer parts (static/js/setup/), driven with made-up answers."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "setup_downloads_harness.js"
LOOK = ["/api/downloads/movie-501/look", {}]


@cache
def _out():
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_each_of_nzbgets_checks_that_fails_says_what_puts_it_right():
    out = _out()["fourChecks"]
    assert (out["stage"], out["checks"]) == ("result", ["ok", "bad", "bad", "bad"])
    news, history, categories = out["fixes"]
    assert "text of nzbget_no_news" in news
    assert "KeepHistory" in history
    assert "text of category_missing" in categories


def test_the_categories_can_be_copied_to_add_them_by_hand():
    assert _out()["fourChecks"]["copies"] == ["mm-tv", "/media/telly/.mediaman-incoming/mm-tv"]


def test_the_part_waits_for_what_mediaman_sets_in_nzbget_and_goes_on_without_a_press():
    out = _out()["setItUp"]
    assert out["during"] == ["checking", ["ok", "ok", "ok", "now"], 0]
    assert out["row"] == "CheckingIt has a folder for each library"
    assert out["refused"] == [
        "result", ["ok", "ok", "ok", "bad"], ["Check again", "Change the login"],
    ]  # fmt: skip
    assert out["posts"] == [["/api/engine/downloading/check", {"what": "nzbget"}], LOOK]
    assert out["notes"] == ["NZBGet is connected. Added it."]


def test_what_still_waits_in_nzbget_keeps_the_part_connected_and_is_said():
    assert _out()["setItUp"]["busy"] == ["done", ["text of category_missing"]]


def test_a_refused_login_leaves_the_rest_unchecked_and_is_put_right_at_the_password():
    out = _out()["refusedLogin"]
    assert out["checks"] == ["bad", "wait", "wait", "wait"]
    assert out["acts"][0] == "Change the login"
    assert out["under"] == "title of nzbget_login. text of nzbget_login"
    assert out["secret"] == ""


def test_a_login_the_server_saved_but_nzbget_refused_is_typed_again_and_changed_not_added():
    out = _out()["saveThatFails"]
    assert out["prefilled"] == ["http://192.168.1.20:6789", "nzbget"]
    assert out["bare"] == {"asked": 0, "under": "Enter the password."}
    assert out["stage"] == "ask"
    assert (out["secret"], out["url"]) == ("", "http://192.168.1.20:6789")
    assert out["under"] == "NZBGet refuses the login."
    assert [(a["password"], a.get("client")) for a in out["asked"]] == [("made-up", None), ("", 7)]


def test_nzbgets_name_for_a_folder_is_saved_and_said_again_where_it_is_still_not_seen():
    out = _out()["otherNames"]
    assert out["bare"] == "Type the whole path, starting with a slash."
    assert out["posts"][0] == [
        "/api/engine/path-mappings",
        {"client_id": 1, "remote_prefix": "/data/films", "local_prefix": "/media/films"},
    ]
    assert out["under"] == "Still not that folder."
    assert out["notes"] == []


def test_an_indexers_address_pasted_with_its_key_goes_into_both_fields():
    out = _out()["pasted"]
    assert out["fields"] == ["https://indexer.example", "abc123"]
    assert out["asked"] == [
        {"address": "https://indexer.example", "key": "abc123", "path": "/newznab"}
    ]
    assert out["notes"] == ["Example works"]
    # A key the server has taken does not stay on the page.
    assert out["taken"] == ""
    assert out["posts"] == [LOOK]


def test_an_indexer_saved_with_a_refused_key_keeps_its_address_and_not_the_key():
    out = _out()["refusedKey"]
    assert (out["stage"], out["address"], out["key"]) == ("fix", "https://indexer.example", "")
    assert out["under"] == "It refuses your key."
    assert (out["reopened"], out["reopenedUnder"]) == (
        "fix",
        "title of indexer_key. text of indexer_key",
    )
    assert out["posts"] == []


def test_a_new_indexer_with_nothing_at_its_path_shows_the_path_and_keeps_what_was_typed():
    out = _out()["refusedPath"]
    assert out["values"] == ["https://indexer.example", "abc123", "/newznab"]
    assert out["under"] == "Nothing at that path."


def test_an_indexer_is_removed_only_on_a_yes():
    out = _out()["removal"]
    assert out["kept"] == 0
    assert out["deleted"] == [["/api/engine/indexers/3"]]
    assert (out["left"], out["toasts"]) == (1, ["Example removed"])


def test_a_part_s_row_says_it_is_being_checked_until_the_check_ends_however_it_ends():
    out = _out()["checking"]
    assert out["nzb"] == [["now", "Checking NZBGet"], ["bad", "NZBGet has no news server yet"]]
    idle = ["", "An indexer finds the files"]
    assert out["search"] == [["now", "Trying a search"], idle, idle]


def test_what_was_typed_for_nzbget_or_an_indexer_is_still_there_after_another_row():
    out = _out()["typedAndLeft"]
    assert out["client"] == ["http://nas.example:6789", "nzbget", "made-up"]
    assert out["indexer"] == ["https://indexer.example", "abc123"]
    # The path pasted with the address goes with it, and what was taken is not offered again.
    assert [(a["key"], a["path"]) for a in out["asked"]] == [("abc123", "/newznab")]
    assert out["next"] == ["", ""]
    assert out["cancelled"] == ""


def test_the_folder_typed_for_nzbgets_name_is_still_there_after_another_row():
    assert _out()["typedFolder"] == "/media/films"


def test_with_no_folders_to_file_into_the_first_button_leads_to_the_plex_row():
    out = _out()["noFolders"]
    assert out["plex"]["acts"] == ["Connect Plex"]
    assert out["libraries"]["acts"] == ["Choose their folders"]
    assert out["plex"]["shown"] == out["libraries"]["shown"] == ["plex"]


def test_a_news_server_fault_stands_at_its_own_check_and_a_folder_fault_asks_for_no_login():
    out = _out()["newsFaults"]
    for code in ("nzbget_news_server", "nzbget_no_news"):
        assert out[code] == ["ok", "bad", "ok", "ok"], code
    assert out["folder"] == ["Check its libraries"]


def test_the_name_nzbget_has_for_our_folder_is_asked_and_saved_the_right_way_round():
    out = _out()["blind"]
    assert "What NZBGet calls /media/films" in out["label"]
    assert out["post"] == [
        "/api/engine/path-mappings",
        {"client_id": 1, "remote_prefix": "/data/films", "local_prefix": "/media/films"},
    ]
    assert (out["acts"][0], out["copies"]) == ("Save and check", 0)
    assert "doesn’t see that one" in out["under"]


def test_the_folder_typed_can_be_saved_whatever_else_nzbget_lacks():
    assert _out()["otherNames"]["lacks"] == "Save and check"


def test_a_folder_put_right_in_nzbget_can_be_checked_without_typing_one():
    assert _out()["otherNames"]["acts"] == ["Save and check", "Check again"]


def test_the_keyboard_goes_to_the_field_that_is_at_fault_not_to_the_first_empty_one():
    assert _out()["silentIndexer"] == "address"


def test_a_news_server_not_yet_proven_does_not_keep_nzbget_from_being_connected():
    assert _out()["newsFaults"]["unproven"] == ["NZBGet is connected"]
