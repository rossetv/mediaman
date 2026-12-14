"""Overview's "Finish setting up" card lists the steps still open and links each to its own setup."""

from __future__ import annotations

import json
from pathlib import Path

import jinja2

from mediaman.app_factory import _TEMPLATE_DIR
from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "setup_checklist_harness.js"


def _run(scenario: str) -> dict:
    result = run_node(HARNESS, scenario, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_card_counts_the_steps_done_and_links_each_one_still_open() -> None:
    out = _run("partly")
    assert out["asked"] == ["/api/setup/state"]
    assert out["hidden"] is False
    assert out["count"] == "3 of 6 done"
    assert out["bar"] == [3, 6]
    links = {r["text"]: r["link"] for r in out["rows"]}
    assert links["Download apps"] == "/setup/apps?single=1"
    assert links["Email"] == "/setup/email?single=1"
    assert links["Web address"] == "/setup/address?single=1"
    assert links["Plex"] is None
    assert [r["done"] for r in out["rows"]] == [True, True, True, False, False, False]
    assert next(r for r in out["rows"] if r["text"] == "Download apps")["why"].startswith(
        "Skipped."
    )


def test_each_row_has_its_step_s_tile_and_every_open_step_says_set_up() -> None:
    rows = _run("partly")["rows"]
    assert [r["tile"] for r in rows] == ["account", "plex", "libraries", "apps", "email", "address"]
    assert [r["end"] for r in rows] == ["Done", "Done", "Done", "Set up", "Set up", "Set up"]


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
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(_TEMPLATE_DIR), autoescape=True)
    html = env.get_template("settings/_sec_overview.html").render(settings={})
    assert "data-setup-checklist hidden" in html
    assert "Finish setting up" in html
