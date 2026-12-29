"""The household states give each page what it is named for, by the app's own answers."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.e2e.watch import library as lib
from tests.e2e.watch import states_household
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def _get(app: WatchApp, path: str, who: str = "amy") -> Any:
    return app.get_json(path, who=who)


def _downloads(app: WatchApp, who: str = "amy") -> dict[str, str]:
    return {i["title"]: i["state"] for i in _get(app, "/api/downloads", who)["items"]}


def _disks(app: WatchApp) -> dict[str, str]:
    storage = _get(app, "/api/dashboard/stats")["storage"]
    return {d["path"]: d["state"] for d in storage["disks"]}


def _tvs(app: WatchApp) -> list[tuple[str, bool, bool]]:
    return [(t["name"], t["on"], t["playing"]) for t in _get(app, "/api/tvs/all")["tvs"]]


def test_household_has_the_whole_home(watch_app: WatchApp) -> None:
    watch_app.state("household")

    assert _disks(watch_app) == {"Films": "limit", "TV & Anime": "ok"}
    assert _downloads(watch_app) == {
        "Copper Sky": "ready",
        "The Hollow Archive": "downloading",
        "Paper Lanterns": "waiting_for_space",
        "The Tin Lighthouse": "queued",
        "Northern Reach": "stuck",
        "Copper Kettle": "coming",
        "Winter Orchard": "coming",
    }
    # bob alone asked for anything, and is told of nothing else.
    assert set(_downloads(watch_app, "bob")) == {"Copper Sky", "Paper Lanterns", "Northern Reach"}
    users = [u["username"] for u in _get(watch_app, "/api/users")["users"]]
    assert users == ["amy", "bob", "Nora", "sam", "leo"]
    assert _tvs(watch_app) == [
        ("Living room", True, True),
        ("Bedroom", False, False),
        ("Kitchen tablet", False, False),
    ]
    services = _get(watch_app, "/api/engine/downloading")
    assert services["nzbget"]["state"] == "ok"
    assert [(i["name"], i["state"]) for i in services["indexers"]] == [
        ("Harbour Index", "ok"),
        ("Northgate", "ok"),
    ]
    assert services["problems"] == []
    evicted = _get(watch_app, "/api/dashboard/evicted")
    assert [t["title"] for g in evicted["groups"] for t in g["items"]] == ["Windward"]
    events = _get(watch_app, "/api/history")["items"]
    assert {e["actor"] for e in events if e["action"] == "play"} == {"amy", "bob", "leo"}
    assert {"sec:passkey.added", "evicted", "snoozed"} <= {e["action"] for e in events}


def test_household_says_which_limit_lets_the_held_download_start(watch_app: WatchApp) -> None:
    watch_app.state("household")

    status, body = watch_app.post("/api/dashboard/would-go", {"values": {}}, who="amy")

    assert status == 200, body
    [held] = json.loads(body)["held"]
    assert held["title"] == states_household.HELD
    assert held["limit_gb"] > lib.DAILY_LIMIT_GB


def test_household_downloads_each_have_a_poster(watch_app: WatchApp) -> None:
    # A state that looks for the same films, and is told TMDB has none of them.
    watch_app.state("searching")
    _get(watch_app, "/api/downloads")
    watch_app.state("household")

    for item in _get(watch_app, "/api/downloads")["items"]:
        assert item["poster_url"], item["title"]
        assert watch_app.get(item["poster_url"], who="amy")[0] == 200, item["title"]


def test_household_nzbget_holds_downloads_until_it_answers(watch_app: WatchApp) -> None:
    watch_app.state("household_nzbget")

    assert _get(watch_app, "/api/downloads")["stops"] == ["nzbget_down"]
    assert _get(watch_app, "/api/engine/downloading")["nzbget"]["state"] == "nzbget_down"

    watch_app.step()

    assert _get(watch_app, "/api/downloads")["stops"] == []
    assert _get(watch_app, "/api/engine/downloading")["nzbget"]["state"] == "ok"


def test_household_disk_cannot_read_the_films_disk_until_looked_at_again(
    watch_app: WatchApp,
) -> None:
    watch_app.state("household_disk")

    assert _disks(watch_app) == {"Films": "untrusted", "TV & Anime": "ok"}

    watch_app.step()

    # Read again, it is back to what holds the household's download: today's limit.
    assert _disks(watch_app) == {"Films": "limit", "TV & Anime": "ok"}


def test_household_plex_does_not_answer_until_it_does(watch_app: WatchApp) -> None:
    watch_app.state("household_plex")

    assert _get(watch_app, "/api/plex/libraries")["error"] == "fetch_failed"

    watch_app.step()

    assert len(_get(watch_app, "/api/plex/libraries")["libraries"]) == 3


def test_household_failed_has_a_download_that_says_why(watch_app: WatchApp) -> None:
    watch_app.state("household_failed")

    items = {i["title"]: i for i in _get(watch_app, "/api/downloads")["items"]}
    failed = items[states_household.QUEUED]

    assert failed["state"] == "needs_attention"
    assert "It may be broken or not a video" in failed["why"]


def test_household_near_would_evict_once_eviction_is_switched_on(watch_app: WatchApp) -> None:
    watch_app.state("household_near")
    storage = _get(watch_app, "/api/dashboard/stats")
    films = next(d for d in storage["storage"]["disks"] if d["path"] == "Films")

    assert storage["mode"] == "off"
    assert films["free_bytes"] < films["keep_free_bytes"]
    status, body = watch_app.post(
        "/api/dashboard/would-go", {"values": {"eviction_mode": "on"}}, who="amy"
    )
    assert status == 200, body
    would = json.loads(body)
    assert would["known"] and would["count"] > 0 and would["titles"]


def test_household_new_has_one_person_and_nothing_else(watch_app: WatchApp) -> None:
    watch_app.state("household_new")

    assert [u["username"] for u in _get(watch_app, "/api/users")["users"]] == ["amy"]
    assert _downloads(watch_app) == {}
    assert _tvs(watch_app) == []
    assert _get(watch_app, "/api/history")["items"] == []
    assert _get(watch_app, "/api/dashboard/stats")["storage"]["kinds"]["movie"]["titles"] == 0


def test_a_state_after_a_household_has_none_of_its_people_or_tvs(watch_app: WatchApp) -> None:
    watch_app.state("household_new")
    watch_app.state("household")
    watch_app.state("usual")

    assert [u["username"] for u in _get(watch_app, "/api/users")["users"]] == ["amy", "bob"]
    assert _tvs(watch_app) == []
    # bob, taken out for a while, is still signed in.
    assert watch_app.get("/api/downloads", who="bob")[0] == 200
