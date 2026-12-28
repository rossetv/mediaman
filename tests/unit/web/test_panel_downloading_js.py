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
