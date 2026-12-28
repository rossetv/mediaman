"""What the Downloads page says for a problem and on a row, run under node."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from mediaman.domain.engine.problems import Facts, judge
from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_downloading_words_harness.js"
NOW = "2026-12-22T13:12:00+00:00"
INDEXER = {"id": 1, "name": "Harbour Index", "base_url": "https://harbour.example.com"}
CLIENT = {"url": "http://nzbget.example.com:6789", "username": "mediaman", "enabled": True}


def _calls(*calls: list[Any]) -> list[Any]:
    return run_harness(HARNESS, json.dumps(calls))


def _problem(code: str, **more: Any) -> dict[str, Any]:
    about = (
        "nzbget"
        if code.startswith("nzbget")
        else "indexer"
        if code.startswith("indexer_")
        else "library"
    )
    return {
        "code": code,
        "level": "stop",
        "about": about,
        "id": 1 if about == "indexer" else None,
        "kinds": [],
        "worked": True,
        "text": f"Server words for {code}.",
        **more,
    }


def _data(*problems: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {
        "now": NOW,
        "problems": list(problems),
        "indexers": [INDEXER],
        "nzbget": CLIENT,
        **more,
    }


def _said(*problems: dict[str, Any]) -> list[dict[str, Any]]:
    return _calls(*(["problem", p, _data(p)] for p in problems))


def _acts(words: dict[str, Any]) -> list[str]:
    return [act[0] for act in words["acts"]]


def test_each_cause_of_files_not_reaching_the_library_says_what_to_do_about_it() -> None:
    folder, unpack, write, other, unknown = _said(
        *(
            _problem("cannot_file", what=what, path=path)
            for what, path in (
                ("no_folder", None),
                ("not_unpacked", None),
                ("not_writable", "/shows"),
                ("not_filed", None),
                ("brand_new", None),
            )
        )
    )
    assert "category folders" in folder["todo"]
    assert "Unpack" in unpack["todo"]
    assert "/shows" in write["title"]
    assert "permissions" in write["todo"]
    # A cause not known here is not said to be one that is.
    assert unknown["todo"] == other["todo"]
    assert "NZBGet and mediaman share" in other["todo"]
    assert all("check:all" in _acts(w) for w in (folder, unpack, write, other))


def test_a_pause_offers_resume_only_where_resume_ends_it() -> None:
    plain, space, post = _said(
        *(_problem("nzbget_paused", what=what) for what in (None, "space", "post"))
    )
    assert _acts(plain) == ["resume"]
    assert (_acts(space), "once there is room" in space["text"]) == ([], True)
    assert _acts(post) == ["visit", "check:nzbget"]


def test_renaming_is_told_with_the_server_s_reason_or_how_to_stop_it() -> None:
    hand, refused = _said(
        _problem("nzbget_renames", level="warn"),
        _problem("nzbget_renames", level="warn", what="refused", text="It could not be saved."),
    )
    assert "RenameAfterUnpack" in hand["todo"]
    assert "It could not be saved." in refused["text"]
    assert refused["todo"] == ""


def test_what_mediaman_cannot_be_sure_of_is_not_claimed() -> None:
    never_in, was_in, never_key, was_key, silent, erring = _said(
        _problem("nzbget_login", worked=False),
        _problem("nzbget_login", worked=True),
        _problem("indexer_key", worked=False),
        _problem("indexer_key", worked=True),
        _problem("indexer_never", worked=False),
        _problem("indexer_never", worked=False, text="It answers with an error (HTTP 503)."),
    )
    assert "running" not in never_in["text"]
    assert "address" in never_in["text"]
    assert "NZBGet itself is running" in was_in["text"]
    assert "address" in never_key["text"]
    assert all("address is right" not in w["text"] for w in (never_key, was_key))
    assert silent["title"].startswith("Nothing answers")
    assert "trouble of its own" in erring["title"]

    row = {**INDEXER, "enabled": True, "state": "indexer_never"}
    p = _problem("indexer_never", text="It answers with an error (HTTP 503).")
    [line] = _calls(["indexerLine", row, _data(p)])
    assert "never answered" not in line[1]


def test_downloading_that_did_not_start_asks_for_a_restart_and_no_log() -> None:
    (found,) = judge(Facts("on", datetime(2026, 6, 1, tzinfo=UTC), not_started=True))
    [words] = _said(_problem("not_started"))
    for said in (words["text"], found.text):
        assert "Restart mediaman" in said
        assert " log " not in said


def test_folders_that_may_not_be_deleted_from_are_all_named_with_the_setting() -> None:
    [words] = _said(
        _problem(
            "may_not_delete",
            level="warn",
            kinds=["movie", "tv"],
            folders=[["movie", "/media/films"], ["tv", "/media/tv"]],
        )
    )
    assert "/media/films and /media/tv" in words["todo"]
    assert "MEDIAMAN_DELETE_ROOTS" in words["todo"]
    assert "restart" in words["todo"]


def test_a_folder_that_takes_no_writing_is_not_called_out_of_reach() -> None:
    page = "settings/libraries/library-1"
    asks = {"folder": "films", "page": page}
    shut = _problem("library_away", kinds=["movie"], asks=asks)
    away = _problem("library_away", kinds=["movie"], level="warn")
    other = _problem("library_away", kinds=["movie"], level="warn", what="other")
    library = {"kind": "movie", "folder": "/media/films", "more": 0, "state": "library_away"}
    said = _said(shut, away, other)
    lines = _calls(*(["libraryLine", library, _data(p)] for p in (shut, away, other)))

    assert "can’t write to the films folder" in said[0]["title"]
    assert said[0]["acts"][0][0] == f"go:{page}"
    assert "can’t reach the films folder" in said[1]["title"]
    assert said[1]["text"] == "Server words for library_away."
    assert "another films folder" in said[2]["title"]
    assert "Can’t write" in lines[0][1]
    assert lines[1] == ["care", "Its folder can’t be reached"]
    assert lines[2] == ["care", "Another of its folders can’t be reached"]


def test_a_code_the_page_does_not_know_shows_the_server_s_words() -> None:
    [words] = _said(_problem("brand_new", text="The disk is wearing out."))
    assert words["text"] == "The disk is wearing out."
    assert _acts(words) == ["check:all"]


def test_a_row_is_red_where_nothing_downloads_and_amber_where_something_still_does() -> None:
    refused = {**INDEXER, "enabled": True, "state": "indexer_key"}
    off = {**INDEXER, "enabled": False, "state": "off"}
    client = {**CLIENT, "enabled": False, "state": "nzbget_off"}
    lines = _calls(
        ["indexerLine", refused, _data(_problem("indexer_key"))],
        ["indexerLine", refused, _data(_problem("indexer_key", level="warn"))],
        ["indexerLine", off, _data()],
        ["indexerLine", off, _data(_problem("indexers_off"))],
        ["nzbgetLine", _data(_problem("nzbget_off"), nzbget=client)],
    )
    assert [tone for tone, _ in lines] == ["bad", "care", "off", "bad", "bad"]


@pytest.mark.parametrize(("state", "full"), [("ok", True), ("slow", True), ("library_away", False)])
def test_a_disk_is_called_full_only_where_the_library_is_there(state: str, full: bool) -> None:
    library = {"kind": "tv", "folder": "/media/tv", "more": 0, "state": state, "full": True}
    [line] = _calls(["libraryLine", library, _data()])
    assert (line == ["bad", "The disk is full"]) is full


@pytest.mark.parametrize(
    ("since", "day"),
    [("2026-12-22T09:30:00+00:00", False), ("2026-12-20T09:30:00+00:00", True)],
)
def test_a_time_that_is_not_today_s_is_told_with_its_day(since: str, day: bool) -> None:
    said = _said(_problem("indexer_down", since=since), _problem("nzbget_down", since=since))
    for words in said:
        assert "09:30" in words["text"]
        assert ("20 December" in words["text"]) is day
