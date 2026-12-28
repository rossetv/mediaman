"""The states the new screens are looked at in hold what each promises. No browser: only the
app's own answers."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any
from urllib.parse import quote

import pytest

from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def _search(app: WatchApp, words: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """What the library and then TMDB answer amy for *words*."""
    q = quote(words)
    return (
        app.get_json(f"/api/watch/search?q={q}", who="amy"),
        app.get_json(f"/api/watch/search/tmdb?q={q}", who="amy"),
    )


def _show(app: WatchApp, name: str, who: str = "amy") -> dict[str, Any]:
    """The page of the show *name*, as *who* is answered."""
    found = app.get_json(f"/api/watch/search?q={quote(name)}", who=who)["items"]
    ref = next(i["ref"] for i in found if i["title"] == name)
    return app.get_json(f"/api/watch/title/{ref}", who=who)


def _seasons(title: dict[str, Any]) -> dict[int, dict[str, Any]]:
    listed = (*title["seasons"], *title["more_seasons"], *title["now"]["seasons"])
    out: dict[int, dict[str, Any]] = {}
    for season in listed:
        out.setdefault(season["number"], {}).update(season)
    return out


@pytest.mark.parametrize("who", ["amy", "bob"])
def test_the_long_show_has_a_season_of_every_kind(watch_app: WatchApp, who: str) -> None:
    watch_app.state("long_show")

    title = _show(watch_app, "Harbour Watch", who)
    seasons = _seasons(title)

    assert sorted(seasons) == list(range(1, 23))
    assert [seasons[n]["watched"] for n in range(1, 8)] == [True] * 6 + [False]
    assert (seasons[12]["status"], seasons[12]["askable"]) == ("partly_held", True)
    assert (seasons[21]["status"], seasons[21]["askable"]) == ("not_asked", True)
    assert seasons[22]["status"] == "not_out"
    ref = title["library_ref"]
    seven = watch_app.get_json(f"/api/watch/title/{ref}/season/7", who=who)
    assert (len(seven["episodes"]), len(seven["missing"])) == (24, 0)
    assert [e["watched"] for e in seven["episodes"]] == [True] * 11 + [False] * 13
    twelve = watch_app.get_json(f"/api/watch/title/{ref}/season/12", who=who)
    assert (len(twelve["episodes"]), len(twelve["missing"])) == (14, 8)


def test_two_seasons_of_the_long_show_are_kept(watch_app: WatchApp) -> None:
    watch_app.state("long_show")

    ref = _show(watch_app, "Harbour Watch")["library_ref"]
    facts = watch_app.get_json(f"/api/watch/admin/title/{ref}", who="amy")
    keeps = {s["number"]: s["keep"]["label"] for s in facts["engine"]["seasons"] if s["keep"]}

    assert keeps == {2: "Kept forever", 16: "Kept for 30 more days"}


def test_the_other_shows_of_the_long_show_state(watch_app: WatchApp) -> None:
    watch_app.state("long_show")

    numbers = {
        name: sorted(_seasons(_show(watch_app, name)))
        for name in ("Night Ferry", "The Tenth Bell", "The Weather Office", "Copperwood")
    }

    assert numbers == {
        "Night Ferry": [1, 2],
        "The Tenth Bell": [1],
        "The Weather Office": [0, 1],
        "Copperwood": list(range(1, 15)),
    }
    copper = _seasons(_show(watch_app, "Copperwood"))
    assert [copper[n]["status"] for n in (1, 2, 3)] == ["not_asked", "not_asked", "held"]
    assert not any(s["watched"] for s in copper.values())


def test_search_many_has_a_word_for_each_kind_of_answer(watch_app: WatchApp) -> None:
    watch_app.state("search_many")

    held, outside = _search(watch_app, "lantern")
    every = [*held["items"], *outside["items"]]
    assert held["items"][0]["title"] == "Lantern"
    assert (held["total"], len(outside["items"])) == (14, 8)
    # A title of TMDB's alone says its kind in its ref, the library's in its own.
    kinds = Counter(
        "show"
        if "-tv-" in str(i.get("tmdb_ref")) or str(i.get("ref")).startswith("show-")
        else "film"
        for i in every
    )
    assert kinds == {"film": 16, "show": 6}
    assert [p["name"] for p in outside["people"]] == ["Ivo Lantern", "Marguerite Lanternay"]

    held, outside = _search(watch_app, "meadow")
    assert (held["total"], len(outside["items"]), outside["people"]) == (1, 9, [])

    held, outside = _search(watch_app, "marigold")
    assert held["total"] == 0
    said = [i["download_says"]["text"] for i in outside["items"]]
    assert sorted(said) == ["Downloading", "Still looking"]

    held, _ = _search(watch_app, "juniper")
    assert held["total"] > 60
    assert {i["ref"].split("-")[0] for i in held["items"]} == {"movie", "show"}


def test_search_many_fills_the_open_box(watch_app: WatchApp) -> None:
    watch_app.state("search_many")

    box = watch_app.get_json("/api/search/assist", who="amy")
    explore = watch_app.get_json("/api/watch/explore", who="amy")

    assert len(box["recent"]) == 6
    assert len(explore["genres"]) == 24
    assert len(explore["people"]) == 6
    assert box["available"]
    page = watch_app.get("/", who="amy")[1].decode()
    data = page.split('id="watch-page-data">')[1].split("</script>")[0]
    taste = json.loads(data)["taste"]
    assert taste["personal"] and taste["favourites"]


def test_hard_posters_stand_together_with_every_state_of_a_card(watch_app: WatchApp) -> None:
    watch_app.state("hard_posters")

    row = watch_app.get_json("/api/watch/library/movies/row", who="amy")["items"]
    asked = watch_app.get_json("/api/watch/asked", who="amy")["items"]

    titles = [c["title"] for c in row]
    assert titles[:7] == [
        "Saltlight",
        "Hollow Hour",
        "The White Room",
        "Carnival of Keys",
        "Twelve Minutes",
        "The Astonishing Winter Voyage of the Paper Lantern",
        "Letters From Ostrava",
    ]
    states = {c["title"]: c.get("says") or c["state"] for c in asked}
    # Beside what every state's amy asked for again.
    assert (
        states.items()
        >= {
            "Small Gardens": "ready",
            "A Bridge to Autumn": "ready",
            "Dead Signal": "Downloading",
            "Notes From Brno": "Downloading",
            "Perigee": "Waiting its turn",
            "The Fox at Number Nine": "Still looking",
        }.items()
    )
    marks = {c["title"]: c for c in row}
    assert marks["Paper Boats"]["watched"]
    assert marks["The Harbour Choir"]["level"] == 1
    assert row[0]["rt"] and row[0]["imdb"]
    picks = watch_app.get_json("/api/watch/recommended", who="amy")["items"]
    assert [c["title"] for c in picks if c.get("new")] == ["Kite Season"]
    bare = row[6]["poster_url"]
    assert watch_app.get(bare, who="amy")[0] == 404
    assert watch_app.get(row[0]["poster_url"], who="amy")[0] == 200


def test_home_rows_puts_one_title_in_every_row(watch_app: WatchApp) -> None:
    watch_app.state("home_rows")

    row = watch_app.get_json("/api/watch/library/movies/row", who="amy")["items"]
    asked = watch_app.get_json("/api/watch/asked", who="amy")["items"]
    picks = watch_app.get_json("/api/watch/recommended", who="amy")
    page = watch_app.get("/", who="amy")[1].decode()

    assert len([c for c in row if c["title"] != "Tidewater Nights"]) >= 14
    assert "Tidewater Nights" in [c["title"] for c in asked]
    assert "Tidewater Nights" in str(picks)
    assert "Juniper Court" in str(picks)
    assert "Tidewater Nights" in page


def test_the_titles_of_a_state_are_gone_after_it(watch_app: WatchApp) -> None:
    for state in ("usual", "search_many", "usual"):
        watch_app.state(state)
        held, outside = _search(watch_app, "lantern")
        names = {i["title"] for i in (*held["items"], *outside["items"])}
        assert ("Lantern" in names) is (state == "search_many")
        assert bool(outside["people"]) is (state == "search_many")
        # Nor what was read of the titles for the open box, nor what was searched for there.
        explore = watch_app.get_json("/api/watch/explore", who="amy")
        box = watch_app.get_json("/api/search/assist", who="amy")
        assert bool(explore["people"]) is (state == "search_many")
        assert bool(box["recent"]) is (state == "search_many")
    watch_app.state("long_show")
    trending = watch_app.get_json("/api/watch/discover", who="amy")
    assert "Harbour Watch" in str(trending)
    watch_app.state("usual")
    assert "Harbour Watch" not in str(watch_app.get_json("/api/watch/discover", who="amy"))
    held, outside = _search(watch_app, "harbour watch")
    assert (held["items"], outside["items"]) == ([], [])
