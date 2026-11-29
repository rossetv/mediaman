"""The storage panel's markup, rendered."""

from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader

_TEMPLATES = Path(__file__).resolve().parents[3] / "src/mediaman/web/templates"


def test_the_panel_has_a_way_to_downloads_that_is_not_one_of_its_tabs() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=True)
    html = env.get_template("_watch_space.html").module.panel()
    assert 'href="/?dl=1"' in html
    assert 'data-dl-open' in html
    # the tabs keep their own panes: Downloads opens the page, so it is no tab of the tablist
    assert 'data-space-tab="downloads"' not in html
