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
from mediaman.domain.downloads.notifications import record_download_notification as _record_dn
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


def _event(conn, kind, title, *, hours=1.0, tmdb_id=7, episodes=(), replaced=False):
    conn.execute(
        "INSERT INTO engine_events (at, kind, ref, title_kind, tmdb_id, title, episodes, replaced)"
        " VALUES (?, ?, 'r', ?, ?, ?, ?, ?)",
        (
            (NOW - timedelta(hours=hours)).isoformat(),
            kind,
            "tv" if episodes else "movie",
            tmdb_id,
            title,
            json.dumps(episodes),
            int(replaced),
        ),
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
        "Seasons 1 and 2",
    ]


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


def test_what_came_of_an_ask_is_told_for_as_long_as_the_page_goes_back(people):
    """A request that is done is forgotten after a day; what came of it is not."""
    asked = NOW - timedelta(days=9)
    _record_dn(
        people, email="", title="Night Ferry", media_type="tv", tmdb_id=9, tvdb_id=90,
        service="sonarr", username="ana",
    )  # fmt: skip
    people.execute("UPDATE download_notifications SET created_at = ?", (asked.isoformat(),))
    _deed(people, "re_downloaded", "Re-downloaded 'Old Tide' by ana", hours=24 * 9,
          media_item_id="tmdb:8", actor="ana")  # fmt: skip
    for title, tmdb_id in (("Paper Boats", 4), ("Taken Back", 5)):
        detail = f"Added film '{title}' by ana [tmdb:{tmdb_id}]"
        _deed(people, "downloaded", detail, hours=24 * 9, actor="ana")
    for kind, tmdb_id in (("tv", 9), ("movie", 8), ("movie", 5)):
        requested.record(people, "ana", kind, tmdb_id, asked)
    people.execute(
        "INSERT INTO cancelled_requests (user_id, media_type, tmdb_id, cancelled_at)"
        " SELECT id, 'movie', 5, ? FROM admin_users WHERE username = 'ana'",
        ((NOW - timedelta(days=8)).isoformat(),),
    )
    people.commit()
    _event(people, "imported", "Night Ferry", hours=24 * 7, tmdb_id=9, episodes=[[1, 1]])
    _event(people, "imported", "Old Tide", hours=24 * 7, tmdb_id=8)
    _event(people, "imported", "A Show Of That Number", hours=24 * 7, tmdb_id=8, episodes=[[1, 1]])
    _event(people, "imported", "Paper Boats", hours=24 * 7, tmdb_id=4)
    _event(people, "imported", "Taken Back", hours=24 * 7, tmdb_id=5)
    _event(people, "imported", "Not Theirs", hours=24 * 7, tmdb_id=6)
    requested.settle(people, (), NOW - timedelta(days=6))
    requested.settle(people, (), NOW)
    assert not people.execute("SELECT 1 FROM user_download_requests").fetchone()

    lines = [line for _, day in _told(people, "ana") for line in day]

    assert sorted(line for line in lines if line.endswith("came in")) == [
        "Night Ferry came in",
        "Old Tide came in",
        "Paper Boats came in",
    ]
    assert not [line for _, day in _told(people, "bob") for line in day]


def test_the_page_holds_facts_alone(app_factory, authed_client, conn):
    _deed(conn, "deleted", "Deleted '<b>Old</b> Tide' by bob", actor="bob", hours=-24 * 365)
    app = app_factory(router, conn=conn, state_extras={"templates": _TEMPLATES})

    page = authed_client(app, conn).get("/history?pane=1&action=deletions").text

    assert "<b>&lt;b&gt;Old&lt;/b&gt; Tide</b>" in page
    assert not re.search(r"<(a|button|input|form)\b", page)
