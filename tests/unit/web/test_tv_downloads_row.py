"""What each card of the TV's Downloads row says a title on its way is doing: the server's state
for it (tv_app.py), and the words over its picture (static/js/tv/rows.js)."""

# The fixtures of test_tv and test_tv_device_app are imported, and named again as each test
# takes them.
# ruff: noqa: F811

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mediaman.web.responses import respond_ok
from mediaman.web.routes import tv_app
from tests.helpers.node_batch import run_node
from tests.unit.web.test_tv import clock, lookups, person, plex  # noqa: F401
from tests.unit.web.test_tv_app_routes import app  # noqa: F401
from tests.unit.web.test_tv_device_app import amy, bob, home, tv  # noqa: F401
from tests.unit.web.test_tv_device_app import app as device_app  # noqa: F401

HARNESS = Path(__file__).parent / "js" / "tv_downloads_row_harness.js"


def _item(n: int, state: str, percent: int) -> dict[str, object]:
    return {
        "ref": f"movie-{n}",
        "title": f"Title {n}",
        "kind": "movie",
        "state": state,
        "percent": percent,
        "poster_url": None,
    }


@pytest.mark.parametrize(
    ("state", "percent", "shown"),
    [
        ("downloading", 99, "downloading"),
        ("downloading", 100, "importing"),
        ("almost_ready", 100, "importing"),
        ("queued", 0, "queued"),
        ("ready", 100, None),
    ],
)
def test_a_downloads_card_says_whether_it_downloads_imports_or_waits(
    tv, home, monkeypatch, state, percent, shown
):
    items = [_item(201, state, percent)]
    monkeypatch.setattr(
        tv_app, "api_downloads_strip", lambda request, username: respond_ok({"items": items})
    )
    (card,) = tv.get("app/row/downloads").json()["items"]
    assert card["state"] == shown


def test_each_card_on_its_way_is_dimmed_and_says_what_it_is_doing() -> None:
    result = run_node(HARNESS, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["said"] == ["Downloading", "Importing", "Queued", None]
    assert out["dimmed"] == [True, True, True, False]
    assert out["errors"] == []
