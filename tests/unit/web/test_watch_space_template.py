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


def _stats(**over: object) -> dict[str, object]:
    disk = {
        "path": "/media",
        "readable": True,
        "total_bytes": 8192 * GB,
        "used_bytes": 6656 * GB,
        "free_bytes": 1434 * GB,
        "total": "8.0 TB",
        "free": "1.4 TB",
        "used_pct": 81.3,
        "threshold_pct": 90,
        "threshold_shared": True,
        "over_threshold": False,
    }
    storage = {
        "used": "6.5 TB",
        "total": "8.0 TB",
        "free": "1.4 TB",
        "total_bytes": 8192 * GB,
        "used_bytes": 6656 * GB,
        "free_bytes": 1434 * GB,
        "readable": True,
        "disks": [disk],
    } | dict(over.pop("storage", {}))  # type: ignore[call-overload]
    scheduled = {"total": 3, "total_bytes": 0, "total_size": "0 B", "leaving": 0}
    scheduled |= dict(over.pop("scheduled", {}))  # type: ignore[call-overload]
    return {
        "storage": storage,
        "scheduled": scheduled,
        "reclaimed_total_bytes": 0,
        "reclaimed_total": "0 B",
        "unavailable_roots": [],
        "deletions_off": False,
        "arr_unreachable": [],
        "arr_key_unreadable": [],
        "arr_key_saved": [],
        "arr_unplaced": False,
        "dry_run": False,
        "plex_configured": True,
        "show_storage": True,
    } | over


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
        used = re.fullmatch(r"--used: ?([0-9.e-]+)", a.get("style") or "")
        node: list[object] = [
            tag,
            a.get("class") or "",
            a.get("aria-label") or a.get("href") or "",
            used[1] if used else "",
        ]
        self.stack[-1].append(node)
        if tag != "use":
            self.stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        if tag not in ("button", "use"):
            self.stack.pop()

    def handle_data(self, data: str) -> None:
        self.stack[-1].append(data)


_DISK = _stats()["storage"]["disks"][0]  # type: ignore[index]


@pytest.mark.parametrize(
    "stats",
    [
        _stats(),
        _stats(deletions_off=True),
        _stats(dry_run=True, scheduled={"leaving": 1}),
        _stats(arr_unreachable=["Radarr"], scheduled={"leaving": 4}),
        _stats(arr_unreachable=["Radarr", "Sonarr"], arr_key_saved=["Radarr"]),
        _stats(arr_unreachable=["Radarr"], arr_key_saved=["Radarr"]),
        _stats(unavailable_roots=[{"path": "/a", "waiting": 1}, {"path": "/b", "waiting": 2}]),
        _stats(storage={"used_bytes": 8000 * GB, "disks": [_DISK | {"over_threshold": True}]}),
        _stats(
            storage={
                "disks": [
                    _DISK | {"path": "/a", "over_threshold": True, "threshold_pct": 80},
                    _DISK | {"path": "/b"},
                ]
            }
        ),
        _stats(storage={"readable": False}, arr_unplaced=True),
        _stats(storage={"readable": False, "disks": []}, deletions_off=True),
        _stats(storage={"readable": False, "total_bytes": 0}, show_storage=False),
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


def test_a_key_saved_since_the_scan_puts_no_warning_on_the_meter() -> None:
    env = Environment(loader=FileSystemLoader(_TEMPLATES), autoescape=True)
    meter = env.get_template("_watch_space.html").module.meter
    saved = str(meter(_stats(arr_unreachable=["Radarr"], arr_key_saved=["Radarr"])))
    assert "space-meter__warn" not in saved and "paused" not in saved
    down = str(meter(_stats(arr_unreachable=["Radarr", "Sonarr"], arr_key_saved=["Radarr"])))
    assert "space-meter__warn" in down and "deletions are paused" in down
