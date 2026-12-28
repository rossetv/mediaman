"""The replay harness itself: its states reach the app's real figures, both people can sign in
and see the library, and frames of a transition come out of both browsers, motion instant under
reduced motion. The screens have their own tests."""

from __future__ import annotations

import http.client
import json
import socket
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.watch import capture
from tests.e2e.watch.app import WatchApp
from tests.e2e.watch.library import GB

pytestmark = pytest.mark.e2e


def _api(app: WatchApp, path: str) -> Any:
    return app.get_json(path, who="amy")


def _gb(n: int) -> float:
    return round(n / GB, 1)


def test_smoke_usual_state_is_the_made_up_library(watch_app: WatchApp) -> None:
    watch_app.state("usual")
    stats = _api(watch_app, "/api/dashboard/stats")
    storage = stats["storage"]
    kinds = {
        k: (v.get("titles"), v.get("kept"), _gb(v["reclaimable_bytes"]))
        for k, v in storage["kinds"].items()
    }
    assert kinds == {
        "movie": (35, 8, 488.0),
        "tv": (15, 1, 598.0),
        "anime": (7, 1, 103.0),
        "other": (None, None, 0.0),
    }
    assert (_gb(storage["free_bytes"]), _gb(storage["available_bytes"])) == (45.0, 1194.0)
    evicted = _api(watch_app, "/api/dashboard/evicted")
    assert (evicted["titles"], evicted["size"]) == (6, "98.7 GB")
    assert stats["last_evicted"]["title"] == "Windward"


def test_smoke_a_film_left_playing_can_go_in_the_next_state(watch_app: WatchApp) -> None:
    def films() -> int:
        kinds = _api(watch_app, "/api/dashboard/stats")["storage"]["kinds"]
        return int(kinds["movie"]["reclaimable_titles"])

    watch_app.state("usual")
    before = films()
    status, body = watch_app.post(
        "/api/watch/stream", {"rating_key": "1003", "quality": "original"}, who="amy"
    )
    assert status == 200, body
    watch_app.state("usual")
    assert films() == before


@pytest.mark.parametrize(
    ("state", "mode", "available_gb", "held"),
    [
        ("trial", "off", 45.0, {}),
        ("untrusted", "on", 493.0, {"/media/tv": "untrusted"}),
        ("limit", "on", 493.0, {"/media/tv": "limit"}),
    ],
)
def test_smoke_a_state_is_one_call_away(
    watch_app: WatchApp, state: str, mode: str, available_gb: float, held: dict[str, str]
) -> None:
    watch_app.state(state)
    stats = _api(watch_app, "/api/dashboard/stats")
    disks = {d["key"]: d["state"] for d in stats["storage"]["disks"] if d["state"] != "ok"}
    assert (stats["mode"], _gb(stats["storage"]["available_bytes"]), disks) == (
        mode,
        available_gb,
        held,
    )


def test_smoke_making_room_steps_evict_then_land(watch_app: WatchApp) -> None:
    watch_app.state("making_room")
    assert _api(watch_app, "/api/dashboard/stats")["storage"]["disks"][1]["state"] == "making_room"
    did = []
    while (step := watch_app.step()) is not None:
        did.append(step)
    assert did[0] == "evicted Dockside · Season 2" and did[-1] == "Brightwater · Season 2 landed"
    storage = _api(watch_app, "/api/dashboard/stats")["storage"]
    assert (_gb(storage["free_bytes"]), [d["state"] for d in storage["disks"]]) == (
        55.0,
        ["ok", "ok"],
    )


@pytest.mark.parametrize(
    ("state", "title"), [("waiting", "Paper Lanterns"), ("making_room", "Brightwater")]
)
def test_smoke_the_download_held_for_room_is_one_the_viewer_asked_for(
    watch_app: WatchApp, state: str, title: str
) -> None:
    watch_app.state(state)
    items = watch_app.get_json("/api/downloads/strip", who="bob")["items"]
    assert [(i["title"], i["mine"]) for i in items] == [(title, True)]


def test_smoke_an_evicted_season_is_named_with_its_show_once(watch_app: WatchApp) -> None:
    season = "The Long Coast · Season 2"
    watch_app.state("usual")
    groups = _api(watch_app, "/api/dashboard/evicted")["groups"]
    titles = [i["title"] for g in groups for i in g["items"] if i["season_number"] is not None]
    assert season in titles
    assert all(t.count("Season") == 1 and " · " in t for t in titles), titles


def test_smoke_a_saved_trial_run_lists_nothing_as_evicted(watch_app: WatchApp) -> None:
    watch_app.state("trial")
    groups = _api(watch_app, "/api/dashboard/evicted")["groups"]
    titles = [i["title"] for g in groups for i in g["items"]]
    assert not [t for t in titles if t.startswith("Dockside")], titles


def test_smoke_a_stopped_disk_names_the_season_with_its_show(watch_app: WatchApp) -> None:
    watch_app.state("stopped")
    notices = _api(watch_app, "/api/dashboard/stats")["notices"]
    assert [n["title"] for n in notices if n["kind"] == "stopped"] == ["Dockside · Season 2"]


@pytest.mark.parametrize("ref", ["movie-1000", "show-3002", "tmdb-movie-6000"])
def test_smoke_tmdb_knows_each_title_a_page_shows(watch_app: WatchApp, ref: str) -> None:
    watch_app.state("usual")
    page = _api(watch_app, f"/api/watch/title/{ref}")
    assert page["title"] and page["overview"] and page["director"]
    assert len(page["cast"]) >= 3


def test_smoke_a_download_s_status_is_of_the_title_asked_for(watch_app: WatchApp) -> None:
    watch_app.state("usual")
    status = _api(watch_app, "/api/download/status?tmdb_id=6001&service=radarr")
    assert status["title"] == "The Lantern Keepers"


def test_smoke_an_evicted_film_s_page_follows_its_way_back(watch_app: WatchApp) -> None:
    watch_app.state("usual")

    def seen() -> tuple[object, object, object]:
        page = _api(watch_app, "/api/watch/title/tmdb-movie-6000")
        now = page["now"]
        item = now.get("item") or {}
        return item.get("state"), bool(now.get("evicted")), page["in_library"]

    steps = [seen()]
    for stage, percent in (("queued", 0), ("downloading", 40), ("ready", 0)):
        watch_app.download("Windward", stage, percent)
        steps.append(seen())
    assert steps == [
        (None, True, False),
        ("queued", True, False),
        ("downloading", True, False),
        # Back, the film is in the library: its page plays it, with no download left to follow.
        (None, False, True),
    ]


def test_smoke_a_show_s_page_has_its_seasons_and_the_one_evicted(watch_app: WatchApp) -> None:
    watch_app.state("usual")
    page = _api(watch_app, "/api/watch/title/show-3002")
    held = [s["number"] for s in page["seasons"]]
    gone = [s["number"] for s in page["more_seasons"]]
    assert (held, gone) == ([1, 3], [2])
    assert [s["number"] for s in page["now"]["seasons"] if s["evicted"]] == [2]


def test_smoke_a_download_goes_queued_downloading_ready(watch_app: WatchApp) -> None:
    watch_app.state("usual")
    seen = []
    for stage, percent in (("queued", 0), ("downloading", 40)):
        watch_app.download("Windward", stage, percent)
        (row,) = _api(watch_app, "/api/downloads")["items"]
        seen.append((row["title"], row["state"], row["percent"]))
    watch_app.download("Windward", "ready")
    found = _api(watch_app, "/api/watch/search?q=Windward")["items"]
    assert seen == [("Windward", "queued", None), ("Windward", "downloading", 40)]
    assert any(i["title"] == "Windward" and i["ref"] for i in found)


def test_smoke_stopped_state_clears_once_the_disk_is_checked_again(watch_app: WatchApp) -> None:
    watch_app.state("stopped")

    def tv() -> tuple[str, float]:
        storage = _api(watch_app, "/api/dashboard/stats")["storage"]
        return storage["disks"][1]["state"], _gb(storage["free_bytes"])

    held = tv()
    assert watch_app.step() == "stopped on /media/tv until the disk is checked again"
    pressed, _ = watch_app.post("/api/eviction/check-again", {"disk_key": "/media/tv"}, who="amy")
    assert watch_app.step().endswith("making room again")  # type: ignore[union-attr]
    assert (held, pressed, tv()) == (("stopped", 45.0), 200, ("making_room", 56.0))


def test_smoke_a_title_playing_on_plex_leaves_the_line(watch_app: WatchApp) -> None:
    watch_app.state("usual")
    log = watch_app.data / "server.log"
    before = len(log.read_text())

    def head_and_tag() -> tuple[str, str]:
        line = _api(watch_app, "/api/dashboard/reclaimable?limit=1")["disks"][0]["items"]
        heavy = _api(watch_app, "/api/dashboard/heaviest?kind=movie&limit=100")["items"]
        tag = next(i["tag"] for i in heavy if i["title"] == "Brass Sparrow")
        return line[0]["title"], tag

    idle = head_and_tag()
    watch_app.play("Brass Sparrow", "bob")
    playing = head_and_tag()
    watch_app.play("")
    assert (idle, playing, head_and_tag()) == (
        ("Brass Sparrow", "reclaimable"),
        ("Fourteen Summers", "not_reclaimable"),
        ("Brass Sparrow", "reclaimable"),
    )
    # Nothing playing is still an answer from Plex: none of the warnings an unread one gives.
    assert "Plex did not answer" not in log.read_text()[before:]


def test_smoke_history_has_the_admin_deletions_apart_from_evictions(watch_app: WatchApp) -> None:
    watch_app.state("usual")
    deleted = _api(watch_app, "/api/history?action=deleted")["items"]
    assert [(i["title"], i["actor"]) for i in deleted] == [
        ("Wildflower Protocol", "amy"),
        ("Seventh Mile", "amy"),
    ]


def _watch_errors(page: Any) -> list[str]:
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    return errors


def test_smoke_admin_signs_in_with_the_printed_password_and_sees_settings(
    browser: Any, watch_state: WatchApp
) -> None:
    app = watch_state
    context = capture.new_context(browser, app.url)
    page = context.new_page()
    errors = _watch_errors(page)
    try:
        page.goto(f"{app.url}/login")
        page.fill("input[name=username]", "amy")
        page.fill("input[name=password]", app.people["amy"]["password"])
        page.click("button[type=submit]")
        page.wait_for_url(f"{app.url}/")
        for path in ("/", "/settings"):
            assert page.goto(f"{app.url}{path}").status == 200, path
        assert errors == []
    finally:
        context.close()


def test_smoke_viewer_sees_the_library_on_the_home_page(
    browser: Any, watch_state: WatchApp
) -> None:
    app = watch_state
    context = capture.new_context(browser, app.url, token=app.token("bob"))
    page = context.new_page()
    errors = _watch_errors(page)
    try:
        assert page.goto(f"{app.url}/").status == 200
        page.wait_for_selector("text=The Weight of Rain")
        assert page.locator("text=Quiet Engines").count() > 0
        assert errors == []
    finally:
        context.close()


@pytest.mark.parametrize("viewport", ["390", "1280"])
@pytest.mark.parametrize("reduced", [False, True], ids=["motion", "reduced"])
def test_smoke_frames_of_the_profile_menu_opening(
    browser: Any, watch_state: WatchApp, frames: Path, viewport: str, reduced: bool
) -> None:
    app = watch_state
    context = capture.new_context(
        browser, app.url, viewport=viewport, token=app.token("bob"), reduced=reduced
    )
    page = context.new_page()
    try:
        page.goto(f"{app.url}/")
        capture.settle(page)
        taken = capture.step_frames(
            page,
            lambda: page.click(".profile-btn"),
            frames,
            name="home",
            state="usual",
            viewport=viewport,
            reduced=reduced,
            frames=4,
        )
    finally:
        context.close()
    names = [p.name for p in taken.paths]
    browser_name = browser.browser_type.name
    suffix = "-reduced" if reduced else ""
    assert names[0] == f"home-usual-{browser_name}{suffix}-{viewport}-frame00.png"
    pictures = {p.read_bytes() for p in taken.paths}
    if reduced:
        # Nothing moves: what still changes over time only fades.
        assert taken.properties & capture.MOVING == set(), taken.properties
    else:
        assert taken.properties & capture.MOVING and len(pictures) > 1, taken.properties


def test_smoke_a_paired_tv_shows_the_library_at_tv_size(
    browser: Any, watch_state: WatchApp
) -> None:
    app = watch_state
    context = capture.tv_context(browser, app)
    page = context.new_page()
    errors = _watch_errors(page)
    try:
        page.goto(f"{app.url}/tv")
        page.wait_for_selector(".tva.on .tvc.is-f", timeout=20000)
        assert page.locator(".tvc", has_text="The Weight of Rain").count() > 0
        assert errors == []
    finally:
        context.close()


def test_smoke_a_state_is_not_written_over_by_a_request_of_the_one_before(
    watch_state: WatchApp,
) -> None:
    app = watch_state
    body = json.dumps({"updates": False}).encode()
    port = int(app.url.rsplit(":", 1)[1])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    # To the address itself: the tests' name lookup leads off this machine.
    conn.sock = socket.socket()
    conn.sock.settimeout(60)
    conn.sock.connect(("127.0.0.1", port))
    # Its body held back, the request is still being answered as the next state is asked for.
    conn.putrequest("PATCH", "/api/users/me/notifications")
    conn.putheader("Cookie", f"session_token={app.token('bob')}")
    conn.putheader("Origin", app.url)
    conn.putheader("Content-Type", "application/json")
    conn.putheader("Content-Length", str(len(body)))
    conn.endheaders()
    switch = threading.Thread(target=app.state, args=("usual",))
    switch.start()
    # Time enough for a state that did not wait to be put in.
    switch.join(timeout=3)
    conn.send(body)
    assert conn.getresponse().status == 200
    conn.close()
    switch.join(timeout=60)

    assert app.get_json("/api/users/me/notifications", who="bob")["updates"] is True


def test_smoke_a_seeded_eviction_says_the_room_it_kept_free(watch_app: WatchApp) -> None:
    watch_app.state("usual")
    items = _api(watch_app, "/api/history?q=Windward")["items"]
    assert items[0]["summary"].startswith("To keep 20 GB free on Films")


def test_smoke_a_returned_film_still_offers_the_place_its_viewer_left(watch_app: WatchApp) -> None:
    watch_app.state("usual")
    watch_app.download("The Lantern Keepers", "ready")
    page = _api(watch_app, "/api/watch/title/tmdb-movie-6001")
    library_ref = page["library_ref"]
    assert library_ref and library_ref.startswith("movie-")
    assert _api(watch_app, f"/api/watch/title/{library_ref}")["kept_place"] == 41 * 60


def test_smoke_a_returned_season_of_a_show_in_the_library_lists_with_its_kept_place(
    watch_app: WatchApp,
) -> None:
    watch_app.state("usual")
    assert [s["number"] for s in _api(watch_app, "/api/watch/title/show-3002")["seasons"]] == [1, 3]
    watch_app.download("The Long Coast", "ready")
    show = _api(watch_app, "/api/watch/title/show-3002")
    assert [s["number"] for s in show["seasons"]] == [1, 2, 3]
    assert "placeholder" not in show["overview"] and len(show["overview"]) > 20
    season = next(s for s in show["seasons"] if s["number"] == 2)
    episodes = _api(watch_app, f"/api/watch/title/show-3002/season/{season['number']}")["episodes"]
    assert {e["number"]: e.get("kept_place") for e in episodes if e.get("kept_place")} == {
        3: 32 * 60
    }
    assert next(e for e in episodes if e["number"] == 3)["watched"] is False


def test_smoke_an_evicted_title_has_a_poster_and_two_different_genres(watch_app: WatchApp) -> None:
    watch_app.state("usual")
    row = _api(watch_app, "/api/watch/library/library/row?type=evicted&limit=60")["items"]
    assert row
    for card in row:
        status, body = watch_app.get(card["poster_url"], who="amy")
        assert status == 200 and body, card["title"]
    # TMDB is asked with a short timeout and no retry: a busy machine answers the first read bare.
    genres: list[str] = []
    for _ in range(20):
        genres = _api(watch_app, "/api/watch/title/tmdb-movie-6001")["genres"]
        if genres:
            break
        time.sleep(0.5)
    assert len(set(genres)) == len(genres) == 2


def test_smoke_a_download_of_one_of_two_evicted_seasons_leaves_the_other_evicted(
    watch_app: WatchApp,
) -> None:
    watch_app.state("usual")
    row = _api(watch_app, "/api/watch/library/library/row?type=evicted&limit=60")["items"]
    ref = next(c["ref"] for c in row if c["title"] == "Northern Line")

    def steps() -> dict[int, str | None]:
        seasons = _api(watch_app, f"/api/watch/title/{ref}")["now"]["seasons"]
        return {
            s["number"]: "evicted" if s["evicted"] else s["part"] and s["part"]["state"]
            for s in seasons
        }

    seen = []
    for stage, percent in (("queued", 0), ("downloading", 40), ("ready", 0)):
        watch_app.download("Northern Line", stage, percent, seasons=[1])
        seen.append(steps())
    assert [s.get(2) for s in seen] == ["evicted"] * 3
    assert [s.get(1) for s in seen][:2] == ["queued", "downloading"]
    held = _api(watch_app, f"/api/watch/title/{ref}")["library_ref"]
    page = _api(watch_app, f"/api/watch/title/{held}")
    assert [s["number"] for s in page["seasons"]] == [1]
    assert [s["number"] for s in page["now"]["seasons"] if s["evicted"]] == [2]


def test_smoke_a_show_can_have_three_evicted_seasons_and_still_be_one_title(
    watch_app: WatchApp,
) -> None:
    watch_app.state("usual")
    row = _api(watch_app, "/api/watch/library/library/row?type=evicted&limit=60")["items"]
    assert len(row) == 14
    ref = next(c["ref"] for c in row if c["title"] == "Low Tide Radio")
    page = _api(watch_app, f"/api/watch/title/{ref}")
    assert [s["number"] for s in page["now"]["seasons"] if s["evicted"]] == [1, 2, 3]


def test_smoke_a_film_waiting_in_the_queue_is_up_next_on_its_page(watch_app: WatchApp) -> None:
    watch_app.state("usual")
    watch_app.download("Windward", "queued")
    page = _api(watch_app, "/api/watch/title/tmdb-movie-6000")
    assert page["now"]["item"]["state"] == "queued"


def test_smoke_a_returned_film_keeps_its_last_watch_and_one_year(watch_app: WatchApp) -> None:
    watch_app.state("usual")
    before = _api(watch_app, "/api/watch/admin/title/tmdb-movie-6001")
    watch_app.download("The Lantern Keepers", "ready")
    key = _api(watch_app, "/api/watch/title/tmdb-movie-6001")["library_ref"]
    page = _api(watch_app, f"/api/watch/title/{key}")
    after = _api(watch_app, f"/api/watch/admin/title/{key}")
    assert after["last_watched"] == before["last_watched"]
    assert page["year"] == _api(watch_app, "/api/watch/title/tmdb-movie-6001")["year"] == 2019
    home = _api(watch_app, "/api/watch/library/library/row?limit=60")["items"]
    assert [c["subtitle"] for c in home if c["title"] == "The Lantern Keepers"] == ["Movie · 2019"]
    (card,) = (c for c in home if c["title"] == "The Lantern Keepers")
    assert "Never watched" not in card["admin"]["facts"]


def test_smoke_a_search_outside_the_library_finds_a_title_of_two_words(
    watch_app: WatchApp,
) -> None:
    watch_app.state("usual")
    # The home page loads first; the app stops asking TMDB for a while after it fails twice.
    _api(watch_app, "/api/watch/discover")
    found = _api(watch_app, "/api/watch/search/tmdb?q=Tallow%20Hill")
    assert "Tallow Hill" in [i["title"] for i in found["items"]]


def test_smoke_a_state_forgets_what_the_ai_learned_so_a_provider_keyed_is_not_asked_on_its_own(
    watch_app: WatchApp,
) -> None:
    watch_app.state("ai_anthropic")
    assert watch_app.post("/api/search/assist/searches", {"q": "tallow hill"}, who="amy")[0] == 200
    watch_app.state("ai_anthropic")
    # A search left from before would have phrases made in the background, from the provider.
    assert _api(watch_app, "/api/search/assist")["recent"] == []
    conn = sqlite3.connect(watch_app.data / "mediaman.db")
    try:
        assert conn.execute("SELECT COUNT(*) FROM user_ai_runs").fetchone()[0] == 0
    finally:
        conn.close()


def test_smoke_the_home_page_discover_rows_answer_with_titles(watch_app: WatchApp) -> None:
    watch_app.state("usual")
    rows = _api(watch_app, "/api/watch/discover")["rows"]
    assert rows
    assert all(row["items"] for row in rows)
