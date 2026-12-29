"""The Connections page: what it says of the services, what it saves and what it leads to."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from mediaman.domain.setup import plex_server
from mediaman.web.routes.panes import router
from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_connections_harness.js"
STORED = {
    "plex_url": "http://plex:32400",
    "plex_token": "made-up",
    "tmdb_read_token": "made-up",
    "omdb_api_key": "made-up",
}
DOWN = {"error": "connection_refused", "message": "Couldn’t reach the service.", "status": 200}


@pytest.fixture
def engine():
    return "on"


@pytest.fixture
def html(app_factory, authed_client, conn, monkeypatch, engine):
    from mediaman.app import create_app

    monkeypatch.setenv("MEDIAMAN_ENGINE", engine)

    templates = create_app().state.templates
    app = app_factory(router, conn=conn, state_extras={"templates": templates})
    return authed_client(app, conn).get("/pane/connections").text


def _run(scenario: str, html: str, **given: Any) -> Any:
    given.setdefault("stored", STORED)
    return run_harness(HARNESS, scenario, json.dumps({"html": html, **given}))


def test_the_page_says_that_everything_answers_and_when_it_was_asked(html) -> None:
    out = _run("status", html, held={"checked_at": "2000-01-02T21:50:00+00:00"})

    assert out["title"] == "Everything answers"
    assert out["when"].startswith("Last checked on ") and " January at " in out["when"]
    assert out["again"] is False
    assert out["leads"] == ["Email", "AI", "Downloads"]
    assert out["mail"] == "Mailgun"


@pytest.mark.parametrize("engine", ["off"])
def test_with_downloads_switched_off_nothing_leads_to_them(html) -> None:
    assert _run("status", html)["leads"] == ["Email", "AI"]


def test_plex_not_answering_is_said_first_with_when_it_was_last_reached(html) -> None:
    out = _run(
        "status",
        html,
        tests={"plex": DOWN},
        held={"plex_reached_at": "2000-01-02T21:40:00+00:00", "failing": {"email": "refused"}},
    )

    assert out["title"] == "Plex isn’t answering"
    assert out["when"].startswith("mediaman last reached it on ")
    assert out["again"] is True
    assert out["plex"] == "Isn’t answering"
    assert out["leads"][0] == "Key refused · Email"


def test_with_no_time_kept_the_page_says_nothing_of_when_plex_was_reached(html) -> None:
    out = _run("status", html, tests={"plex": DOWN})

    assert out["when"] == ""


def test_nzbget_stopping_is_named_at_the_top_with_the_way_to_it(html) -> None:
    out = _run("elsewhere", html)

    assert out["before"]["title"] == "Everything answers"
    assert out["down"]["title"] == "NZBGet isn’t answering"
    assert out["down"]["amber"] is True and out["down"]["again"] is False
    assert out["down"]["open"] == ["Open NZBGet", "/?you=downloads/nzbget"]
    assert out["down"]["rows"] == ["Isn’t answering · Downloads"]
    assert out["back"] == out["before"]


@pytest.mark.parametrize(
    ("failing", "title", "go"),
    [
        ({"email": "refused"}, "Mailgun refused the key", "/?you=settings/email"),
        ({"openai": "down"}, "OpenAI isn’t answering", "/?you=settings/ai"),
    ],
)
def test_a_service_set_up_elsewhere_that_fails_is_named_at_the_top(
    html, failing, title, go
) -> None:
    out = _run("elsewhere", html, held={"failing": failing})

    assert out["before"]["title"] == title
    assert out["before"]["open"][1] == go


def test_why_nothing_is_deleted_from_plex_is_said(html) -> None:
    out = _run("status", html, held={"trouble": "Plex is another server."})

    assert "Plex is another server." in out["trouble"]


def test_an_address_waits_for_its_save(html) -> None:
    out = _run("address", html)

    assert out["unsaved"] == 0
    assert out["puts"] == [{"base_url": "https://mediaman.example.com"}]
    assert out["said"] == ["Web address saved"]


def test_a_removed_omdb_key_is_asked_about_first_and_offers_no_undo(html) -> None:
    out = _run("omdb", html)

    assert out["confirms"] == ["Remove the OMDb key?"]
    assert out["puts"] == [{"omdb_api_key": "__CLEAR__"}]
    assert out["said"] == [{"text": "Removed the OMDb key", "undo": False}]
    assert out["setUp"] is True


def test_omdb_not_set_up_asks_for_its_key_from_the_whole_line(html) -> None:
    out = _run("setUp", html, stored={**STORED, "omdb_api_key": ""})

    assert out["sheets"] == ["Set up OMDb"]


def test_the_address_of_a_service_opens_its_card(html) -> None:
    assert _run("place", html)["open"] == ["cn-tmdb"]


def test_the_endpoint_tells_what_the_settings_do_not_hold(
    app_factory, authed_client, conn, templates_stub
) -> None:
    app = app_factory(router, conn=conn, state_extras={"templates": templates_stub})
    client = authed_client(app, conn)
    plex_server.note_answered(conn)

    body = client.get("/api/panel/connections").json()

    assert datetime.fromisoformat(body["plex_reached_at"]) <= datetime.now(UTC)
    assert (body["checked_at"], body["trouble"], body["failing"]) == (None, None, {})


def test_every_control_that_changes_something_is_marked_as_one(html) -> None:
    """A new button or field fails this until it is named in one list or the other."""
    out = _run("controls", html)

    assert out["changes"] == sorted(
        [
            "Web address",
            "Save Web address",
            "Plex address",
            "Save Plex address",
            "cn-again",
            "cn-set",
            "data-newkey=plex",
            "data-newkey=tmdb",
            "data-newkey=omdb",
            "data-test-service=plex",
            "data-test-service=tmdb",
            "data-test-service=omdb",
            "data-forget=plex",
            "data-forget=tmdb",
            "data-forget=omdb",
        ]
    )
    # The folds of the three cards only show and hide.
    assert out["leads"] == ["cn-omdb-bd", "cn-plex-bd", "cn-tmdb-bd"]


@pytest.mark.parametrize(
    ("service", "how", "title", "line"),
    [
        ("tmdb", ("auth_failed", 200), "TMDB refused the token", "Token refused"),
        ("omdb", ("auth_failed", 200), "OMDb refused the key", "Key refused"),
        ("tmdb", ("rate_limited", 429), "TMDB is limiting requests", "Rate limited"),
    ],
)
def test_a_service_that_refuses_or_limits_is_said_as_that(html, service, how, title, line) -> None:
    error, status = how
    down = {"error": error, "message": "No.", "status": status}

    out = _run("status", html, tests={service: down})

    assert out["title"] == title
    assert out["subs"][["plex", "tmdb", "omdb"].index(service)] == line


def test_the_page_warns_what_a_new_web_address_takes_and_leads_to_signing_in_to_plex(html) -> None:
    assert "new passkeys" in html and "recovery code" in html
    assert 'href="/?you=settings/setup/plex"' in html
