"""What each card of the TV's Downloads row says a title on its way is doing: the server's state
for it (tv_app.py), and the words over its picture (static/js/tv/rows.js)."""

# The fixtures of test_tv and test_tv_device_app are imported, and named again as each test
# takes them.
# ruff: noqa: F811

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediaman.domain.downloads import titles
from mediaman.domain.engine import current
from mediaman.shared.time import now_utc
from mediaman.web.responses import respond_ok
from mediaman.web.routes import tv_app
from tests.helpers.fake_engine import FakeEngine
from tests.helpers.node_batch import run_node
from tests.unit.web._css import style
from tests.unit.web.test_tv import clock, lookups, person, plex  # noqa: F401
from tests.unit.web.test_tv_app_routes import _DUNE, app, fresh_requests  # noqa: F401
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
        ("needs_attention", 0, "needs_attention"),
        ("stuck", 0, "stuck"),
        ("searching", 0, "searching"),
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


_SAID = [
    "38% · 12 min left",
    "Almost ready",
    "Waiting its turn",
    "Getting it",
    "Still looking",
    "On its way",
    "Still looking",
    None,
]


def _js(scenario: str):
    result = run_node(HARNESS, scenario, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_each_card_on_its_way_is_dimmed_and_says_what_it_is_doing() -> None:
    out = _js("home")
    assert out["said"] == _SAID
    assert out["dimmed"] == [True] * 7 + [False]
    assert out["errors"] == []


def test_homes_hero_says_what_the_focused_title_on_its_way_is_doing() -> None:
    heroes = _js("home")["heroes"]
    assert [h.removeprefix("2024Film") or None for h in heroes] == _SAID


def test_a_title_a_librarys_disk_holds_up_is_on_hold() -> None:
    assert _js("stopped")["said"][0] == "On hold"


def test_what_only_the_filing_stopped_is_still_on_its_way() -> None:
    assert _js("stopped")["said"][1] == "On its way"


def test_a_films_day_in_short_stands_with_downloads_off() -> None:
    assert _js("dates") == [
        "Home 14\xa0Dec",
        "Cinema 14\xa0Dec",
        "Home 14\xa0Dec 2028",
        "On hold",
    ]


def test_a_film_not_out_yet_is_given_the_sentence_its_page_says(monkeypatch) -> None:
    said = {("movie", 9): {"text": "At home from 1 June"}}
    view = SimpleNamespace(says=lambda kind, number: said.get((kind, number)))
    monkeypatch.setattr(tv_app.catalog, "download_view", lambda: view)

    assert tv_app._download({"key": "movie-9", "state": "coming"})["says"] == "At home from 1 June"
    assert "says" not in tv_app._download({"key": "movie-9", "state": "queued"})


def test_a_cards_words_on_its_way_sit_on_one_line_within_the_picture() -> None:
    pill = style(".tvc-st", "tv-rows.css")
    picture = style(".tvc-pic", "tv-rows.css")
    assert pill["white-space"] == "nowrap" and "width" not in pill
    assert int(pill["max-width"].removesuffix("px")) < int(picture["width"].removesuffix("px"))


_STRIP = {
    "tmdb-movie-501": ("needs_attention", 0),
    "tmdb-movie-502": ("queued", 0),
    "tmdb-movie-503": ("almost_ready", 100),
}


def _search_finds(monkeypatch, *items) -> None:
    monkeypatch.setattr(tv_app, "_strip_held", lambda request: _STRIP, raising=False)
    monkeypatch.setattr(
        tv_app, "api_watch_search", lambda q, username: respond_ok({"items": list(items)})
    )


def _found(n: int, state: str, pct: int | None) -> dict[str, object]:
    return {
        "tmdb_ref": f"tmdb-movie-{n}",
        "title": f"Title {n}",
        "kind": "movie",
        "download_state": state,
        "download_pct": pct,
    }


def test_a_search_card_says_what_homes_downloads_row_says_of_the_same_title(tv, home, monkeypatch):
    _search_finds(
        monkeypatch,
        _found(501, "downloading", 100),
        _found(502, "downloading", 25),
        _found(503, "queued", None),
        _found(504, "queued", None),
        _found(505, "downloading", 40),
    )
    cards = tv.get("app/search?q=ti&only=library").json()["library"]
    assert [c["state"] for c in cards] == [
        "needs_attention",
        "queued",
        "importing",
        "wanted",
        "downloading",
    ]


def test_a_library_show_found_says_what_the_downloads_row_says_of_it(tv, home, monkeypatch):
    monkeypatch.setattr(
        tv_app, "_strip_held", lambda request: {"show-77": ("downloading", 54)}, raising=False
    )
    found = [
        {"ref": "show-77", "title": "Glass", "kind": "show"},
        {"ref": "show-78", "title": "Glade", "kind": "show"},
    ]
    monkeypatch.setattr(
        tv_app, "api_watch_search", lambda q, username: respond_ok({"items": found})
    )
    cards = tv.get("app/search?q=gl&only=library").json()["library"]
    assert [c["state"] for c in cards] == ["downloading", None]


@pytest.mark.parametrize("state", ["searching", "stuck"])
def test_a_title_no_search_runs_for_is_said_to_be_wanted(tv, home, monkeypatch, state):
    items = [{**_item(201, state, 0), "looking": False}]
    monkeypatch.setattr(
        tv_app, "api_downloads_strip", lambda request, username: respond_ok({"items": items})
    )
    (card,) = tv.get("app/row/downloads").json()["items"]
    assert card["state"] == "wanted"


def test_a_card_on_its_way_carries_its_row_of_downloads(tv, home, conn, monkeypatch):
    fake = FakeEngine(now=now_utc())
    fake.know_movie(_DUNE["tmdb_id"], "Dune", year=2021)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    tv.choose(conn, "amy")
    assert tv.post("app/request", _DUNE).status_code == 200
    titles.forget_built()

    (card,) = tv.get("app/row/downloads").json()["items"]

    assert card["download"]["state"] == "searching"
    # No indexer is set up, which the card says as Find and the title's page do.
    assert card["outage"] is None and card["setup"].endswith("setting up downloads.")


def test_a_card_whose_disk_is_away_says_that_it_cannot_be_played():
    out = _js("away")
    assert out["said"] == ["Can’t play now", "On its way", None]
    assert out["dimmed"] == [True, False, False]
    assert "Can’t be played right now" in out["hero"]
    assert out["errors"] == []
