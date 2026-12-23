"""Activity: what was done over 30 days, as an admin and anyone else read it."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.domain.downloads import requested
from mediaman.web.repository import activity
from mediaman.web.repository.history import viewer_for
from mediaman.web.routes.activity import router
from tests.helpers.factories import insert_audit_log, insert_media_item

NOW = datetime(2026, 6, 20, 15, tzinfo=UTC)
_TEMPLATES = Jinja2Templates(
    directory=str(Path(__file__).parents[3] / "src" / "mediaman" / "web" / "templates")
)


@pytest.fixture
def people(conn):
    for name, role in (("root", "admin"), ("ana", "viewer"), ("bob", "viewer")):
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, role, created_at)"
            " VALUES (?, 'x', ?, '2026-01-01T00:00:00+00:00')",
            (name, role),
        )
    conn.commit()
    return conn


def _event(
    conn, kind, title, *, hours=1.0, tmdb_id=7, episodes=(), replaced=False, title_kind="", ref="r"
):
    conn.execute(
        "INSERT INTO engine_events (at, kind, ref, title_kind, tmdb_id, title, episodes, replaced)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            (NOW - timedelta(hours=hours)).isoformat(),
            kind,
            ref,
            title_kind or ("tv" if episodes else "movie"),
            tmdb_id,
            title,
            json.dumps(episodes),
            int(replaced),
        ),
    )
    conn.commit()


def _swapped(conn, files, ref="r", *, of=None):
    """The grab *ref*, which imported *of* files, *files* of them taking an old one's place."""
    conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state_since,"
        " created_at, updated_at) VALUES (?, 'tv', 1, 'Pack', 'search', '', '', '')",
        (ref,),
    )
    grab = conn.execute("SELECT id FROM engine_grabs WHERE tracking_id = ?", (ref,)).fetchone()[0]
    for n in range(of or files):
        conn.execute(
            "INSERT INTO engine_import_steps"
            " (grab_id, source_path, target_path, old_file_id, step, updated_at)"
            " VALUES (?, ?, ?, ?, 'done', '')",
            (grab, f"/in/{n}", f"/tv/{n}", n + 1 if n < files else None),
        )
    conn.commit()


def _deed(conn, action, detail, *, hours=1.0, **fields):
    insert_audit_log(
        conn, action=action, detail=detail, created_at=NOW - timedelta(hours=hours), **fields
    )


def _told(conn, name="root", zone=UTC):
    """Each line as it reads, with what stands under it, by its day."""
    return [
        (day.name, [" ".join(f"{x.before} {x.title} {x.after}".split()) for x in day.lines])
        for day in activity.days(conn, viewer_for(conn, name), NOW, zone)
    ]


def _under(conn, name="root"):
    [day] = activity.days(conn, viewer_for(conn, name), NOW, UTC)
    return [line.more for line in day.lines]


def test_an_admin_is_told_what_came_in_was_replaced_removed_or_not_got_and_who_asked(people):
    _event(people, "imported", "Glass Harbour", hours=1)
    _event(people, "imported", "Dry Coast", hours=2, replaced=True)
    _event(people, "gave_up", "Lost Reel", hours=3)
    _deed(people, "deleted", "Deleted 'Old Tide' by ana", hours=4, media_item_id="x", actor="ana")
    _deed(people, "evicted", "for:Glass Harbour", hours=5, media_item_id="y")
    people.execute(
        "INSERT INTO deleted_media (audit_id, media_type, season_number, title)"
        " SELECT id, 'tv_season', 2, 'Night Ferry' FROM audit_log WHERE action = 'evicted'"
    )
    _deed(people, "downloaded", "Added film 'Glass Harbour' by bob [tmdb:7]", hours=6, actor="bob")
    _deed(people, "downloaded", "Asked for a copy of 'Dry Coast' by root", hours=7, actor="root")

    assert _told(people) == [
        (
            "Today",
            [
                "Glass Harbour came in",
                "A new copy of Dry Coast replaced the old one",
                "No working copy of Lost Reel was found",
                "ana removed Old Tide",
                "Night Ferry was removed",
                "bob asked for Glass Harbour",
                "You asked for another copy of Dry Coast",
            ],
        )
    ]
    assert _under(people)[4] == "Season 2 · To make room"


def test_what_is_not_over_or_no_fact_of_the_library_is_not_told(people):
    _deed(people, "downloaded", "Added film 'Glass Harbour' by bob", hours=2, actor="bob")
    _event(people, "grabbed", "Glass Harbour")
    _event(people, "failed", "Glass Harbour")
    _event(people, "imported", "Long Ago", hours=24 * 30 + 1)
    _deed(people, "sec:login.success", "", actor="bob", media_item_id="_security")
    _deed(people, "eviction_stopped", "no_rise", media_item_id="_disk:1")
    _deed(people, "delete_failed", "Failed 'Old Tide'")

    assert _told(people) == [("Today", ["bob asked for Glass Harbour"])]


def test_a_season_that_came_an_episode_at_a_time_is_one_line_a_day(people):
    for n in (1, 2, 3, 5):
        _event(people, "imported", "Night Ferry", hours=n, episodes=[[2, n]])
    _event(people, "imported", "Night Ferry", hours=20, episodes=[[1, 1], [2, 4]])

    assert _told(people) == [
        ("Today", ["Night Ferry came in"]),
        ("Yesterday", ["Night Ferry came in"]),
    ]
    days = activity.days(people, viewer_for(people, "root"), NOW, UTC)
    assert [day.lines[0].more for day in days] == [
        "Season 2, episodes 1 to 3 and 5",
        "Season 1, episode 1; Season 2, episode 4",
    ]


@pytest.mark.parametrize("files", [0, 1])
def test_a_pack_that_swapped_only_some_files_is_not_said_to_replace_the_season(people, files):
    season = [[1, n] for n in range(1, 7)]
    _event(people, "imported", "Night Ferry", hours=24 * 40, tmdb_id=9, episodes=season)
    _event(people, "imported", "Night Ferry", hours=2, tmdb_id=9, episodes=season, replaced=True)
    _swapped(people, files, of=6)

    assert _came(people, "root") == [("came in", "Season 1, episodes 1 to 6")]


@pytest.mark.parametrize(("episodes", "files"), [(2, 1), (8, 7)])
def test_episodes_replaced_by_a_double_file_are_said_to_be(people, episodes, files):
    season = [[1, n] for n in range(1, episodes + 1)]
    _event(people, "imported", "Night Ferry", tmdb_id=9, episodes=season, replaced=True)
    _swapped(people, files)

    assert _came(people, "root")[0][0] == "replaced the old one"


@pytest.mark.parametrize(
    ("seasons", "said"),
    [
        (
            range(1, 4),
            "Season 1, episodes 1 and 2; Season 2, episodes 1 and 2; Season 3, episodes 1 and 2",
        ),
        (range(1, 9), "Seasons 1 to 8"),
        (range(0, 4), "Specials and seasons 1 to 3"),
    ],
)
def test_more_than_three_seasons_are_named_without_their_episodes(people, seasons, said):
    episodes = [[season, n] for season in seasons for n in (1, 2)]
    _event(people, "imported", "Night Ferry", tmdb_id=9, episodes=episodes)

    assert _came(people, "root") == [("came in", said)]


@pytest.mark.parametrize("name", ["root", "ana"])
def test_a_whole_season_replaced_is_said_to_be_though_it_came_in_long_ago(people, name):
    season = [[1, n] for n in range(1, 9)]
    _event(people, "imported", "Night Ferry", hours=24 * 40, tmdb_id=9, episodes=season)
    _ask(people, "ana", hours=24)
    _event(people, "imported", "Night Ferry", hours=2, tmdb_id=9, episodes=season, replaced=True)
    _swapped(people, 8)

    assert _came(people, name) == [("replaced the old one", "Season 1, episodes 1 to 8")]


def test_the_days_are_those_of_the_home_s_time_zone(people):
    _event(people, "imported", "Glass Harbour", hours=14)  # 01:00 UTC

    assert [day for day, _ in _told(people)] == ["Today"]
    assert [day for day, _ in _told(people, zone=ZoneInfo("America/New_York"))] == ["Yesterday"]


def test_anyone_else_is_told_only_what_they_did_and_what_came_of_it(people):
    insert_media_item(people, id="m1", title="Dry Coast", plex_rating_key="m1")
    _event(people, "imported", "Glass Harbour", hours=1, tmdb_id=7)
    _event(people, "imported", "Not Theirs", hours=1, tmdb_id=8)
    _deed(people, "downloaded", "Added film 'Glass Harbour' by ana", hours=3, actor="ana")
    _deed(people, "downloaded", "Added film 'Not Theirs' by bob", hours=3, actor="bob")
    _deed(people, "snoozed", "Kept for 30 days by ana", hours=4, media_item_id="m1", actor="ana")
    requested.record(people, "ana", "movie", 7, NOW - timedelta(hours=3))
    for name, title in (("ana", "Old Tide"), ("bob", "Lost Reel")):
        people.execute(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES (?, 'movie', ?, ?)",
            (name, title, (NOW - timedelta(hours=2)).isoformat()),
        )
    people.commit()

    assert _told(people, "ana") == [
        (
            "Today",
            [
                "Glass Harbour came in",
                "You started Old Tide",
                "You asked for Glass Harbour",
                "You kept Dry Coast",
            ],
        )
    ]


def _ask(conn, name, seasons=None, *, hours, kind="tv", tmdb_id=9, copy_of=()):
    asked_for = None if seasons is None else frozenset(seasons)
    at = NOW - timedelta(hours=hours)
    requested.record(conn, name, kind, tmdb_id, at, asked_for=asked_for, copy_of=frozenset(copy_of))


def _came(conn, name):
    """What *name* is told came in or could not be got, with its part, the oldest first."""
    return [
        (line.after, line.more)
        for day in reversed(activity.days(conn, viewer_for(conn, name), NOW, UTC))
        for line in reversed(day.lines)
        if line.what in ("came_in", "not_got", "replaced")
    ]


def _night_ferry(conn, *episodes, hours, kind="imported", **more):
    _event(conn, kind, "Night Ferry", hours=hours, tmdb_id=9, episodes=list(episodes), **more)


def test_what_came_of_an_ask_is_told_after_its_request_is_forgotten(people):
    _ask(people, "ana", [1], hours=240)
    _night_ferry(people, [1, 1], hours=200)
    requested.settle(people, (), NOW - timedelta(hours=190))
    requested.settle(people, (), NOW)
    assert not people.execute("SELECT 1 FROM user_download_requests").fetchone()

    assert _came(people, "ana") == [("came in", "Season 1, episode 1")]
    assert _came(people, "bob") == []


def test_a_season_somebody_else_asked_for_is_not_told(people):
    _ask(people, "ana", [1], hours=50)
    _ask(people, "bob", [4], hours=40)
    _night_ferry(people, [1, 1], hours=30)
    _night_ferry(people, [4, 1], [4, 2], hours=20)
    # One pack for both.
    _night_ferry(people, [1, 2], [4, 3], hours=10)

    assert _came(people, "ana") == [
        ("came in", "Season 1, episode 1"),
        ("came in", "Season 1, episode 2"),
    ]
    assert _came(people, "bob") == [
        ("came in", "Season 4, episodes 1 and 2"),
        ("came in", "Season 4, episode 3"),
    ]


def test_two_who_asked_for_the_same_season_are_both_told(people):
    _ask(people, "ana", [1], hours=50)
    # On its way already: bob joined.
    _ask(people, "bob", hours=40)
    _night_ferry(people, [1, 1], hours=30)

    assert _came(people, "ana") == _came(people, "bob") == [("came in", "Season 1, episode 1")]


def test_a_weekly_show_goes_on_being_told_to_who_asked_for_it(people):
    _ask(people, "ana", hours=24 * 20)
    for week, days in ((1, 15), (2, 8), (3, 1)):
        _night_ferry(people, [1, week], hours=24 * days)
        requested.settle(people, (), NOW - timedelta(days=days, hours=-2))

    assert _came(people, "ana") == [("came in", f"Season 1, episode {n}") for n in (1, 2, 3)]


def test_a_film_given_up_and_found_later_is_told_both_times(people):
    _ask(people, "ana", kind="movie", hours=200, tmdb_id=7)
    _event(people, "gave_up", "Glass Harbour", hours=100)
    _event(people, "imported", "Glass Harbour", hours=5)

    assert _came(people, "ana") == [("was found", ""), ("came in", "")]


def test_a_better_copy_fetched_by_itself_is_no_news_but_a_pack_that_brings_more_is(people):
    _ask(people, "ana", [1], hours=100)
    _night_ferry(people, [1, 1], hours=90)
    _night_ferry(people, [1, 1], hours=60, replaced=True)
    _night_ferry(people, [1, 1], [1, 2], [1, 3], hours=30, replaced=True)

    assert _came(people, "ana") == [
        ("came in", "Season 1, episode 1"),
        ("came in", "Season 1, episodes 1 to 3"),
    ]


def test_one_s_own_ask_for_another_copy_is_told_once_it_replaced_the_old(people):
    _ask(people, "ana", [1], hours=100)
    _night_ferry(people, [1, 1], hours=90)
    _ask(people, "ana", [], hours=50, copy_of=[1])
    _night_ferry(people, [1, 1], hours=40, replaced=True)
    # Then one that mediaman fetched by itself.
    _night_ferry(people, [1, 1], hours=20, replaced=True)

    assert _came(people, "ana") == [
        ("came in", "Season 1, episode 1"),
        ("replaced the old one", "Season 1, episode 1"),
    ]


def test_what_was_taken_back_is_told_again_from_a_new_ask_on(people):
    _ask(people, "ana", [1], hours=100)
    requested.forget(people, "ana", "tv", 9, None, NOW - timedelta(hours=80))
    _night_ferry(people, [1, 1], hours=70)
    _ask(people, "ana", [1], hours=50)
    _night_ferry(people, [1, 2], hours=30)

    assert _came(people, "ana") == [("came in", "Season 1, episode 2")]


def test_taking_back_a_later_ask_leaves_what_came_of_the_one_before(people):
    _ask(people, "ana", [1], hours=50)
    _night_ferry(people, [1, 1], hours=40)
    _ask(people, "ana", [2], hours=30)
    _night_ferry(people, [2, 1], hours=25)
    requested.forget(people, "ana", "tv", 9, None, NOW - timedelta(hours=20))
    # Fetched all the same, for somebody else.
    _night_ferry(people, [2, 2], hours=10)

    assert _came(people, "ana") == [
        ("came in", "Season 1, episode 1"),
        ("came in", "Season 2, episode 1"),
    ]


def test_a_season_that_was_only_searched_for_is_told_to_who_asked_for_it(people):
    _ask(people, "ana", [1], hours=50)
    _ask(people, "bob", [2], hours=50)
    _night_ferry(people, hours=30, kind="gave_up", title_kind="tv", ref="search-tv-9-s2")

    assert _came(people, "ana") == []
    assert _came(people, "bob") == [("was found", "Season 2")]


def test_who_asked_for_another_copy_of_a_film_is_told_it_replaced_the_old_one(people):
    _ask(people, "ana", [], kind="movie", hours=50, tmdb_id=7)
    _event(people, "imported", "Glass Harbour", hours=30, replaced=True)

    assert _came(people, "ana") == [("replaced the old one", "")]


def test_the_page_holds_facts_alone(app_factory, authed_client, conn):
    _deed(conn, "deleted", "Deleted '<b>Old</b> Tide' by bob", actor="bob", hours=-24 * 365)
    app = app_factory(router, conn=conn, state_extras={"templates": _TEMPLATES})

    page = authed_client(app, conn).get("/history?pane=1&action=deletions").text

    assert "<b>&lt;b&gt;Old&lt;/b&gt; Tide</b>" in page
    assert not re.search(r"<(a|button|input|form)\b", page)


def test_a_choice_mediaman_stopped_waiting_for_is_shown_with_why(app_factory, authed_client, conn):
    _deed(
        conn,
        "copy_given_up",
        "Stopped waiting for room for a copy of 'Old Tide': Old.Tide.2019.1080p.WEB-DL-GRP."
        " It could no longer be had.",
        media_item_id="Old Tide",
        hours=-24 * 365,
    )
    app = app_factory(router, conn=conn, state_extras={"templates": _TEMPLATES})

    page = authed_client(app, conn).get("/history?pane=1").text

    assert "Stopped waiting for a copy of <b>Old Tide</b>" in page
    assert '<span class="ac-more">It could no longer be had</span>' in page
