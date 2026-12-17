"""The storage panel's markup, rendered."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

from tests.helpers.node_batch import run_node

_TEMPLATES = Path(__file__).resolve().parents[3] / "src/mediaman/web/templates"


def test_the_head_holds_the_tabs_and_close_and_no_link_to_downloads() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=True)
    html = env.get_template("_watch_space.html").module.panel()
    assert "data-dl-open" not in html
    assert 'href="/?dl=1"' not in html


GB = 1024**3
_HARNESS = Path(__file__).parent / "js" / "watch_space_harness.js"


def _stats(level: str = "", **over: object) -> dict[str, object]:
    storage = {
        "configured": True,
        "readable": True,
        "level": level,
        "would_be": False,
        "total_bytes": 1638 * GB,
        "free_bytes": 45 * GB,
        "reclaimable_bytes": 1189 * GB,
        "available_bytes": 1194 * GB,
        "disks": [{"key": "/media/movies"}],
    } | dict(over.pop("storage", {}))  # type: ignore[call-overload]
    return {"mode": "on", "storage": storage, "notices": [], "show_storage": True} | over


class _Shape(HTMLParser):
    """A meter's markup in the shape the harness gives the one space.js draws."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[list[object]] = [[]]
        self.button: list[object] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "button":
            self.button = [a["class"], a["aria-label"], "aria-busy" in a]
            return
        style = re.fullmatch(r"(--held|--used): ?([0-9.e-]+)", a.get("style") or "")
        node: list[object] = [
            tag,
            a.get("class") or "",
            a.get("aria-label") or a.get("href") or "",
            f"{style[1]}:{style[2]}" if style else "",
        ]
        self.stack[-1].append(node)
        if tag != "use":
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        if tag not in ("button", "use"):
            self.stack.pop()

    def handle_data(self, data: str) -> None:
        self.stack[-1].append(data)


@pytest.mark.parametrize(
    "stats",
    [
        _stats(),
        _stats("warn"),
        _stats("bad", storage={"would_be": True, "available_bytes": 45 * GB}),
        _stats(storage={"free_bytes": 1700 * GB, "reclaimable_bytes": 0}),
        _stats(storage={"free_bytes": 4644 * 1024**4, "reclaimable_bytes": 0}),
        _stats(storage={"readable": False}),
        _stats(storage={"readable": False, "disks": []}),
        _stats(storage={"readable": False, "total_bytes": 0}, show_storage=False),
    ],
    ids=[
        "usual",
        "warn",
        "trial",
        "more-free-than-total",
        "petabytes",
        "unread",
        "no-paths",
        "no-plex",
    ],
)
def test_the_server_draws_the_meter_as_space_js_redraws_it(stats) -> None:
    """The first frame is the meter's final one: nothing in the bar moves once the page loads."""
    env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=True)
    page = _Shape()
    page.feed(str(env.get_template("_watch_space.html").module.meter(stats)))
    drawn = run_node(_HARNESS, "meterDrawn", json.dumps(stats))
    assert drawn.returncode == 0, drawn.stderr
    assert [*page.stack[0], page.button] == json.loads(drawn.stdout)


def test_the_meter_reads_what_is_available() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=True)
    html = str(env.get_template("_watch_space.html").module.meter(_stats()))
    assert ">1.17&nbsp;TB<" in html and " available<" in html
    assert (
        'aria-label="Storage: 1.17&nbsp;TB available of 1.6&nbsp;TB: 45&nbsp;GB free and 1.16&nbsp;TB reclaimable"'
        in html
    )


def test_the_panel_has_the_four_tabs_and_the_way_to_cleanup_settings_and_no_scan() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=True)
    html = env.get_template("_watch_space.html").module.panel()
    tabs = re.findall(r'data-space-tab="(\w+)"', html)
    assert tabs == ["storage", "reclaimable", "evicted", "activity"]
    assert 'href="/settings#setg-cleanup"' in html and "Evicts only when a disk needs" in html
    assert "Scan now" not in html and "Clear schedule" not in html
