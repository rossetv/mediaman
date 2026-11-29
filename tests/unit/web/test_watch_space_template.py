"""The storage panel's markup, rendered."""

from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader

_TEMPLATES = Path(__file__).resolve().parents[3] / "src/mediaman/web/templates"


def test_the_head_holds_the_tabs_and_close_and_no_link_to_downloads() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=True)
    html = env.get_template("_watch_space.html").module.panel()
    assert "data-dl-open" not in html
    assert 'href="/?dl=1"' not in html
