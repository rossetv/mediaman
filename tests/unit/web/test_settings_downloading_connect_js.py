"""Settings, Downloading's saving and checking: what it sends for what was typed, and what it
says is wrong afterwards.

The real script runs under node with no page.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).parent / "js" / "settings_downloading_connect_harness.js"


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


def test_a_pasted_api_address_is_added_as_its_parts_under_a_name_of_its_own(seen) -> None:
    add = seen["add"]
    assert add["requests"] == [
        [
            "POST",
            "/api/engine/indexers",
            {
                "base_url": "https://api.example.test",
                "api_path": "/nab/api",
                "api_key": "abc123",
                "name": "Example 2",
            },
        ],
        ["GET", "/api/engine/downloading"],
    ]
    assert add["asked"] == ["Add this indexer?"]
    assert add["result"] == {
        "id": 4,
        "field": None,
        "text": "",
        "needsPath": False,
        "checked": True,
    }


def test_a_name_comes_from_the_address_and_a_taken_one_is_numbered(seen) -> None:
    assert seen["names"] == ["Lantern", "Lantern 3", "10.0.0.7", "Indexer"]


def test_a_name_made_from_the_address_follows_a_corrected_one_until_it_has_worked(seen) -> None:
    assert seen["renamed"] == {
        "slip": "Lantern",
        "numbered": "Lantern 2",
        "typed": None,
        "retyped": "Mine",
        "worked": None,
        "sameName": None,
    }


def test_what_the_check_finds_names_the_input_that_is_wrong(seen) -> None:
    refused = seen["refused"]
    assert {name: found["field"] for name, found in refused.items()} == {
        "key": "key",
        "path": "path",
        "silent": "address",
        "limited": None,
        "other": None,
    }
    assert refused["path"]["needsPath"] is True
    assert refused["key"]["needsPath"] is False
    assert refused["key"]["id"] == 4
    assert "refuses your key" in refused["key"]["text"]


def test_an_unchanged_value_and_an_empty_secret_are_never_sent(seen) -> None:
    kept = seen["kept"]
    assert kept["writes"] == []
    assert kept["checks"] == 2
    assert kept["asked"] == []


def test_nzbget_is_added_or_changed_and_the_wrong_input_named(seen) -> None:
    client = seen["client"]
    assert client["post"] == [
        "POST",
        "/api/engine/clients",
        {"name": "NZBGet", "url": "http://nzbget.test:6789", "password": "pw"},
    ]
    assert client["added"]["field"] == "password"
    assert client["put"] == [
        "PUT",
        "/api/engine/clients/2",
        {"url": "http://other.test:6789", "enabled": True},
    ]
    assert client["moved"]["field"] == "url"
    assert client["asked"] == ["Change where NZBGet is?"]


def test_what_cannot_be_right_is_said_without_sending_it(seen) -> None:
    assert seen["unsent"] == {"fields": ["address", "key", "address", "url"], "requests": []}


def test_a_refusal_of_the_server_names_the_input_and_saves_nothing(seen) -> None:
    invalid = seen["invalid"]
    assert invalid["result"]["field"] == "address"
    assert invalid["result"]["id"] is None
    assert invalid["result"]["text"] == "The address must not hold a user name or password."
    assert invalid["requests"] == 1


def test_what_the_server_will_not_save_is_told_at_its_input(seen) -> None:
    refused = seen["notWorking"]
    assert refused["result"]["field"] == "key"
    assert refused["result"]["id"] is None
    assert refused["result"]["text"] == "Refused, so nothing was saved."
    assert refused["requests"] == 1


def test_a_check_that_could_not_run_still_tells_what_was_saved(seen) -> None:
    unchecked = seen["unchecked"]
    assert unchecked["result"]["id"] == 4
    assert unchecked["result"]["checked"] is False
    assert "Too many tests." in unchecked["result"]["text"]
    assert unchecked["indexers"] == 1


def test_what_does_not_work_is_told_even_where_it_is_only_to_be_waited_for(seen) -> None:
    waiting = seen["waiting"]
    assert waiting["field"] == "address"
    assert "isn’t answering" in waiting["text"]


def test_what_the_check_did_not_get_to_is_never_taken_as_working(seen) -> None:
    site, client = seen["skipped"]["site"], seen["skipped"]["client"]
    assert site["checked"] is False and client["checked"] is False
    assert "not checked" in site["text"] and "not checked" in client["text"]
    assert "14:00" in site["text"]
    assert site["field"] is None
