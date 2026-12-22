"""Overview's "Finish setting up" card lists the steps still open and links each to its own setup."""

from __future__ import annotations

import json
import re
from pathlib import Path

import jinja2
import pytest

from mediaman.app import _TEMPLATE_DIR
from tests.helpers.node_batch import run_node
from tests.helpers.templates import with_app_globals

HARNESS = Path(__file__).parent / "js" / "setup_checklist_harness.js"


def _run(scenario: str) -> dict:
    result = run_node(HARNESS, scenario, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_card_counts_the_steps_done_and_links_each_one_still_open() -> None:
    out = _run("partly")
    assert out["asked"] == ["/api/setup/state", "/api/plex/libraries"]
    assert out["hidden"] is False
    assert out["count"] == "3 of 6 done"
    assert out["bar"] == [3, 6]
    links = {r["text"]: r["link"] for r in out["rows"]}
    assert links["Download client"] == "/setup/apps?single=1"
    assert links["Email"] == "/setup/email?single=1"
    assert links["Web address"] == "/setup/address?single=1"
    assert links["Plex"] is None
    assert [r["done"] for r in out["rows"]] == [True, True, True, False, False, False]
    assert next(r for r in out["rows"] if r["text"] == "Download client")["why"].startswith(
        "Skipped."
    )


def test_each_row_has_its_step_s_tile_and_every_open_step_says_set_up() -> None:
    rows = _run("partly")["rows"]
    assert [r["tile"] for r in rows] == ["account", "plex", "libraries", "apps", "email", "address"]
    assert [r["end"] for r in rows] == ["Done", "Done", "Done", "Set up", "Set up", "Set up"]


def test_a_done_step_says_what_is_connected() -> None:
    why = {r["text"]: r["why"] for r in _run("partly")["rows"]}
    assert why["Your account"] == "Signed in as amy"
    assert why["Plex"] == "Living room · 192.168.1.10"
    assert why["Libraries"] == "Films and TV"


def test_with_plex_not_answering_a_done_step_still_says_what_mediaman_knows() -> None:
    why = {r["text"]: r["why"] for r in _run("plexDown")["rows"]}
    assert why["Plex"] == "192.168.1.10"
    assert why["Libraries"] == "2 libraries"


def test_plex_is_not_asked_while_neither_plex_step_is_done() -> None:
    out = _run("appsDone")
    assert out["asked"] == ["/api/setup/state"]
    assert {r["text"]: r["why"] for r in out["rows"]}["Download client"] == "NZBGet"


def test_where_settings_has_downloading_the_download_step_opens_it() -> None:
    row = _run("clientsTodo")["rows"][3]
    assert (row["text"], row["link"]) == ("Download client", "#setg-downloading")
    assert "NZBGet" in row["why"]


@pytest.mark.parametrize("scenario", ["clientSaved", "overviewShown"])
def test_the_card_reads_again_once_a_client_is_saved_or_overview_is_shown(scenario: str) -> None:
    out = _run(scenario)
    assert out["asked"].count("/api/setup/state") == 2
    assert (out["title"], out["badge"]) == ("All set", None)


def test_the_card_is_not_read_again_for_another_section() -> None:
    out = _run("otherShown")
    assert out["asked"].count("/api/setup/state") == 1
    assert out["badge"] == "1"


def test_all_set_stays_shown_when_the_card_is_read_again() -> None:
    out = _run("allSetShownAgain")
    assert (out["hidden"], out["title"]) == (False, "All set")


def test_overview_in_the_section_list_counts_the_steps_still_open() -> None:
    out = _run("partly")
    assert (out["badge"], out["badgeLabel"]) == ("3", "Overview, 3 setup steps left")
    finished = _run("finished")
    assert (finished["badge"], finished["badgeLabel"]) == (None, None)


def test_a_missing_indexer_and_tmdb_key_keep_the_card_open_with_a_link_each() -> None:
    out = _run("gaps")
    assert (out["title"], out["badge"]) == ("Finish setting up", "2")
    links = {r["text"]: r["link"] for r in out["rows"]}
    assert links["Indexer"] == "#setg-downloading"
    assert links["TMDB key"] == "#setg-integrations"


@pytest.mark.parametrize(("scenario", "hidden"), [("gaps", False), ("finishedSeen", True)])
def test_the_line_on_downloading_is_told_once_the_card_is_up_or_gone(scenario, hidden) -> None:
    assert _run(scenario)["told"][-1:] == [hidden]


def test_all_done_says_all_set_once_and_the_card_is_gone_after() -> None:
    first = _run("finished")
    assert (first["hidden"], first["title"], first["listHidden"], first["seen"]) == (
        False,
        "All set",
        True,
        True,
    )
    assert first["count"] == "Everything is connected. This card goes away next time."
    assert _run("finishedSeen")["hidden"] is True


def test_a_step_undone_after_all_set_brings_the_card_back() -> None:
    out = _run("undoneSeen")
    assert (out["hidden"], out["title"], out["seen"]) == (False, "Finish setting up", False)


def test_the_card_stays_hidden_for_a_viewer_and_on_failure() -> None:
    for scenario in ("viewer", "failed"):
        assert _run(scenario)["hidden"] is True, scenario


def test_overview_holds_the_card_hidden_until_it_has_progress() -> None:
    env = with_app_globals(
        jinja2.Environment(loader=jinja2.FileSystemLoader(_TEMPLATE_DIR), autoescape=True)
    )
    html = env.get_template("settings/_sec_overview.html").render(settings={})
    assert "data-setup-checklist hidden" in html
    assert "Finish setting up" in html


def _overview(settings: dict) -> str:
    env = with_app_globals(
        jinja2.Environment(loader=jinja2.FileSystemLoader(_TEMPLATE_DIR), autoescape=True)
    )
    return env.get_template("settings/_sec_overview.html").render(settings=settings)


def test_extras_list_only_what_is_not_set_up_yet() -> None:
    fresh = _overview({})
    assert re.findall(r'aria-label="((?:Add|Turn on) [^"]+)"', fresh) == [
        "Add Library folders",
        "Turn on Cleanup",
    ]
    some = _overview(
        {
            "disk_thresholds": {"1": {"path": "/media/films", "threshold": 90}},
            "eviction_mode": "off",
        }
    )
    assert re.findall(r'aria-label="((?:Add|Turn on) [^"]+)"', some) == ["Turn on Cleanup"]


def test_extras_go_once_everything_in_them_is_set_up() -> None:
    paths = {"disk_thresholds": {"1": {"path": "/media/films"}}}
    # An unset eviction mode is off, so Cleanup is still offered.
    assert "Turn on Cleanup" in _overview(paths)
    assert "ov-extras" not in _overview({**paths, "eviction_mode": "on"})


def test_the_card_links_to_download_clients_only_where_settings_has_them() -> None:
    env = with_app_globals(
        jinja2.Environment(loader=jinja2.FileSystemLoader(_TEMPLATE_DIR), autoescape=True)
    )
    template = env.get_template("settings/_sec_overview.html")
    assert "data-clients" in template.render(settings={}, engine_settings=True)
    assert "data-clients" not in template.render(settings={}, engine_settings=False)
