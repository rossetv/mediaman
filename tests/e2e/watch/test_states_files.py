"""The states of Settings, Libraries and Activity give their pages what each promises to show:
the app's own answers, and what Overview's card makes of them in a browser."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from playwright.sync_api import Browser, expect

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def _read(app: WatchApp, state: str) -> dict[str, Any]:
    app.state(state)
    return app.get_json("/api/engine/quality-files", who="amy")


def test_files_has_every_part_of_the_page_to_show(watch_app: WatchApp) -> None:
    body = _read(watch_app, "files")

    assert [lib["plex_library_id"] for lib in body["libraries"]] == ["1", "2", "3"]
    assert all(root["exists"] for root in body["roots"])
    assert [m["exists"] for m in body["mappings"]] == [True]
    # Files for every library, some below what its rules ask.
    wanted = {row["library"]: 0 for row in body["stock"]}
    for row in body["stock"]:
        wanted[row["library"]] += row["wanted"]
    assert set(wanted) == {"1", "2", "3"} and min(wanted.values()) > 20


def test_files_first_has_nothing_set_up_and_a_folder_guessed_for_each_library(
    watch_app: WatchApp,
) -> None:
    body = _read(watch_app, "files_first")
    plex = watch_app.get_json("/api/engine/libraries", who="amy")["libraries"]

    assert (body["libraries"], body["roots"], body["mappings"]) == ([], [], [])
    assert [lib["guess_path"] for lib in plex] == ["/media/movies", "/media/tv", "/media/tv"]


def test_files_wrong_has_a_full_locked_folder_and_two_missing_ones(watch_app: WatchApp) -> None:
    body = _read(watch_app, "files_wrong")

    roots = {root["path"]: root for root in body["roots"]}
    films = roots["/media/movies"]
    assert (films["free_bytes"], films["deletable"]) == (0, "no")
    assert roots["/media/tv"]["exists"] is False
    assert [m["exists"] for m in body["mappings"]] == [False]
    assert [lib["plex_library_id"] for lib in body["libraries"]] == ["1", "2"]


def test_files_many_has_long_lists(watch_app: WatchApp) -> None:
    body = _read(watch_app, "files_many")

    assert max(len(p["refused_terms"]) for p in body["profiles"]) >= 30


def test_files_long_has_names_and_paths_that_must_wrap(watch_app: WatchApp) -> None:
    body = _read(watch_app, "files_long")

    assert max(len(root["path"]) for root in body["roots"]) > 80
    assert body["mappings"][0]["remote_prefix"].startswith("D:\\")


def test_a_state_after_files_starts_with_none_of_its_rules_or_titles(watch_app: WatchApp) -> None:
    _read(watch_app, "files")
    body = _read(watch_app, "usual")

    assert sorted(p["name"] for p in body["profiles"]) == ["1080p TV", "1080p films"]
    assert (body["libraries"], body["roots"]) == ([], [])


# --- Settings and Activity --------------------------------------------------------------------

_GB = 1 << 30
_SERIES = "/media/tv"


def _disks(app: WatchApp, state: str) -> tuple[str, dict[str, dict[str, Any]]]:
    app.state(state)
    body = app.get_json("/api/dashboard/stats", who="amy")
    return body["mode"], {disk["path"]: disk for disk in body["storage"]["disks"]}


def _gb(disk: dict[str, Any], key: str) -> int:
    return round(disk[f"{key}_bytes"] / _GB)


@pytest.mark.parametrize(
    ("state", "mode", "free", "evictable"),
    [
        ("settings_well", "on", 1126, 1800),
        ("settings_near", "on", 130, 2662),
        ("settings_full", "on", 130, 0),
        ("settings_off", "off", 60, 2662),
    ],
)
def test_settings_states_stand_the_films_disk_as_they_say(
    watch_app: WatchApp, state: str, mode: str, free: int, evictable: int
) -> None:
    said_mode, disks = _disks(watch_app, state)

    films, series = disks["Films"], disks["TV & Anime"]
    assert (said_mode, _gb(films, "total"), _gb(films, "free")) == (mode, 4096, free)
    assert (_gb(films, "evictable"), _gb(films, "keep_free")) == (evictable, 100)
    assert series["folders"] == ["/media/anime", _SERIES]
    assert (_gb(series, "total"), _gb(series, "free")) == (12288, 3686)
    assert _gb(series, "evictable") == 7066


def test_an_unread_films_disk_is_said_to_be_so(watch_app: WatchApp) -> None:
    _, disks = _disks(watch_app, "settings_unread")

    assert {name: disk["readable"] for name, disk in disks.items()} == {
        "Films": False,
        "TV & Anime": True,
    }


@pytest.mark.parametrize(
    ("state", "spent"),
    [("settings_well", "$3.10 of $10"), ("settings_near", "$8.60 of $10")],
)
def test_settings_states_have_three_readers_of_the_mail_and_an_ai_budget(
    watch_app: WatchApp, state: str, spent: str
) -> None:
    watch_app.state(state)

    assert watch_app.get_json("/api/newsletter/last", who="amy")["last"]["to"] == 3
    # The pane as the page asks for it: the address alone answers Watch.
    status, page = watch_app.get("/settings?pane=1", who="amy")
    assert status == 200 and spent in page.decode()


def test_activity_has_three_days_of_every_kind_of_event(watch_app: WatchApp) -> None:
    watch_app.state("activity")
    items = watch_app.get_json("/api/history?per_page=100", who="amy")["items"]

    # The days of this machine's zone, as a browser beside it tells them.
    days = [str(datetime.fromisoformat(i["created_at"]).astimezone().date()) for i in items]
    assert sorted(set(days)) == ["2026-12-10", "2026-12-11", "2026-12-12"]
    today = [i for i, day in zip(items, days, strict=True) if day == "2026-12-12"]
    together = {i["actor"] for i in today if i["title"] == "The Salt Road"}
    assert together == {"Maya", "Theo"}
    theo = [i["action"] for i in today if i["actor"] == "Theo" and i["is_security"]]
    assert sorted(theo) == sorted(
        ["sec:login.success"] * 3 + ["sec:logout"] + ["sec:login.failed"] * 2
    )
    assert [i["action"] for i in today if i["title"] == "Foxglove Summer"] == [
        "came_in",
        "chosen_bad",
        "copy_chosen",
        "downloaded",
    ]
    assert sum(i["action"] == "deleted" for i in today) == 4
    assert {"replaced", "evicted", "snoozed", "sec:newsletter.sent"} <= {i["action"] for i in items}


def test_a_state_after_activity_keeps_none_of_its_people_or_events(watch_app: WatchApp) -> None:
    watch_app.state("activity")
    watch_app.state("usual")
    items = watch_app.get_json("/api/history?per_page=100", who="amy")["items"]

    assert not {i["actor"] for i in items} & {"Maya", "Theo", "Nora", "Idris"}
    assert "Foxglove Summer" not in {i["title"] for i in items}


# The card waits for NZBGet, both indexers and the services to be asked.
_ASKED_MS = 60000


@pytest.mark.parametrize(
    ("state", "part", "words"),
    [
        ("settings_well", ".dlg-lead", "All well"),
        ("settings_full", ".dlg-now__t", "The Films disk is almost full"),
    ],
)
def test_overview_says_how_the_state_stands(
    browser: Browser, watch_app: WatchApp, state: str, part: str, words: str
) -> None:
    watch_app.state(state)
    context = capture.new_context(
        browser, watch_app.url, viewport="1280", token=watch_app.token("amy"), reduced=True
    )
    try:
        page = context.new_page()
        page.goto(f"{watch_app.url}/settings/overview")

        expect(page.locator(f"#ov-now {part}")).to_have_text(words, timeout=_ASKED_MS)
    finally:
        context.close()
