"""What came of requests and downloads in Activity, as an admin and anyone else read it."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.domain.downloads import requested
from mediaman.domain.library.scanner.repository.audit import AuditRow
from mediaman.web.repository import activity
from mediaman.web.repository.history import (
    SYSTEM,
    Filters,
    action_counts,
    history_page,
    title_counts,
    user_counts,
    viewer_for,
)
from mediaman.web.routes._history_view import outcome_item
from mediaman.web.routes.history import _build_item, router
from mediaman.web.routes.panes.activity import router as activity_pane
from tests.helpers.factories import insert_audit_log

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


def _outcomes(conn, name="root", zone=UTC, **window):
    return activity.outcomes(conn, viewer_for(conn, name), zone, **window)


def _said(conn, name="root"):
    """Each line as it reads, the newest first."""
    return [" ".join(f"{o.before} {o.title} {o.after}".split()) for o in _outcomes(conn, name)]


def _entry_id(entry):
    return entry.id if isinstance(entry, AuditRow) else entry.ref


def test_what_came_of_a_download_is_told_and_what_goes_on_is_not(people):
    _event(people, "imported", "Glass Harbour", hours=1)
    _event(people, "imported", "Dry Coast", hours=2, replaced=True)
    _event(people, "gave_up", "Lost Reel", hours=3)
    _event(people, "grabbed", "Glass Harbour")
    _event(people, "failed", "Glass Harbour")

    assert _said(people) == [
        "Glass Harbour came in",
        "A new copy of Dry Coast replaced the old one",
        "No working copy of Lost Reel was found",
    ]


def test_a_season_that_came_an_episode_at_a_time_is_one_line_a_day_of_the_home(people):
    for n in (1, 2, 3, 5):
        _event(people, "imported", "Night Ferry", hours=n, episodes=[[2, n]])
    # 01:00 UTC, the evening before in New York.
    _event(people, "imported", "Night Ferry", hours=14, episodes=[[1, 1], [2, 4]])

    assert [o.part for o in _outcomes(people)] == [
        "Season 1, episode 1; Season 2, episodes 1 to 5",
    ]
    assert [o.part for o in _outcomes(people, zone=ZoneInfo("America/New_York"))] == [
        "Season 2, episodes 1 to 3 and 5",
        "Season 1, episode 1; Season 2, episode 4",
    ]


def test_only_what_came_between_two_moments_is_named_in_a_day_s_line(people):
    for n in (1, 3, 5):
        _event(people, "imported", "Night Ferry", hours=n, episodes=[[2, n]])

    window = {"since": NOW - timedelta(hours=3), "until": NOW - timedelta(hours=1)}

    assert [o.part for o in _outcomes(people, **window)] == ["Season 2, episode 3"]


@pytest.mark.parametrize("files", [0, 1])
def test_a_pack_that_swapped_only_some_files_is_not_said_to_replace_the_season(people, files):
    season = [[1, n] for n in range(1, 7)]
    _event(people, "imported", "Night Ferry", hours=24 * 40, tmdb_id=9, episodes=season)
    _event(people, "imported", "Night Ferry", hours=2, tmdb_id=9, episodes=season, replaced=True)
    _swapped(people, files, of=6)

    assert _came(people, "root")[1:] == [("came in", "Season 1, episodes 1 to 6")]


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

    assert _came(people, name)[-1:] == [("replaced the old one", "Season 1, episodes 1 to 8")]


def _ask(conn, name, seasons=None, *, hours, kind="tv", tmdb_id=9, copy_of=()):
    asked_for = None if seasons is None else frozenset(seasons)
    at = NOW - timedelta(hours=hours)
    requested.record(conn, name, kind, tmdb_id, at, asked_for=asked_for, copy_of=frozenset(copy_of))


def _came(conn, name):
    """What *name* is told came in or could not be got, with its part, the oldest first."""
    return [
        (o.after, o.part)
        for o in reversed(_outcomes(conn, name))
        if o.what in ("came_in", "not_got", "replaced")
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


@pytest.fixture
def mixed(people):
    """Events, plays and outcomes in turn, two of them at the same moment as an event."""
    for n in range(6):
        _event(people, "imported", f"Film {n}", hours=n, tmdb_id=n)
        _deed(people, "downloaded", f"Added film 'Film {n}' by ana", hours=n + (n % 3) / 2,
              media_item_id=f"Film {n}", actor="ana")  # fmt: skip
        people.execute(
            "INSERT INTO played_titles (username, media_type, title, played_at)"
            " VALUES ('ana', 'movie', ?, ?)",
            (f"Seen {n}", (NOW - timedelta(hours=n)).isoformat()),
        )
    people.commit()
    return people


@pytest.mark.parametrize("per_page", [1, 2, 5, 25])
def test_pages_of_events_plays_and_outcomes_follow_each_other_and_lose_none(mixed, per_page):
    root = viewer_for(mixed, "root")
    whole = history_page(mixed, root, Filters(), per_page=100)
    seen, cursor = [], None
    while cursor or not seen:
        page = history_page(mixed, root, Filters(), cursor=cursor, per_page=per_page)
        seen += page.entries
        cursor = page.next_cursor

    assert whole.total == len(whole.entries) == 18
    assert [*map(_entry_id, seen)] == [*map(_entry_id, whole.entries)]
    assert [e.created_at for e in seen] == sorted((e.created_at for e in seen), reverse=True)


@pytest.mark.parametrize(
    ("filters", "titles"),
    [
        (Filters(action="downloads"), 6),
        (Filters(action="plays"), 0),
        (Filters(action="keeps"), 0),
        (Filters(user=SYSTEM.value), 6),
        (Filters(user="ana"), 0),
        (Filters(q="film 3"), 1),
        (Filters(title="FILM 3"), 1),
        (Filters(title="Film"), 0),
        (Filters(since=NOW - timedelta(hours=2)), 3),
        (Filters(until=NOW - timedelta(hours=2)), 3),
    ],
)
def test_the_filters_and_the_counts_hold_for_outcomes_too(mixed, filters, titles):
    root = viewer_for(mixed, "root")

    page = history_page(mixed, root, filters, per_page=100)

    assert sum(isinstance(e, activity.Outcome) for e in page.entries) == titles
    assert page.total == len(page.entries)


def test_each_menu_counts_the_rows_its_choice_would_show(mixed):
    root = viewer_for(mixed, "root")

    def total(**chosen):
        return history_page(mixed, root, Filters(**chosen), per_page=100).total

    for who, n in user_counts(mixed, root, Filters()):
        assert n == total(user=who.value), who
    for group, n in action_counts(mixed, root, Filters()).items():
        assert n == total(action=group), group
    counted = title_counts(mixed, root, Filters())
    assert {"Film 0", "Seen 0"} <= {t.title for t in counted}
    for title in counted:
        assert title.count == total(title=title.title), title


def test_anyone_else_reads_the_outcomes_of_their_own_asks_alone(people):
    _event(people, "imported", "Glass Harbour", tmdb_id=7)
    _event(people, "imported", "Not Theirs", tmdb_id=8)
    _ask(people, "ana", kind="movie", hours=3, tmdb_id=7)

    def read(name, **chosen):
        page = history_page(people, viewer_for(people, name), Filters(**chosen))
        return [e.title for e in page.entries]

    assert read("ana") == read("ana", user="ana") == ["Glass Harbour"]
    assert read("bob") == read("ana", user="bob") == read("ana", user=SYSTEM.value) == []


def _details(item):
    return {f["key"]: f["value"] for f in item["fields"] if not f["empty"]}


def test_an_outcome_s_details_name_its_releases_to_an_admin_alone(people):
    _event(people, "imported", "Night Ferry", hours=2, tmdb_id=9, episodes=[[1, 1]])
    _event(people, "imported", "Night Ferry", hours=1, tmdb_id=9, episodes=[[1, 2]])
    people.execute(
        "UPDATE engine_events SET release_name = 'Night.Ferry.' || id, quality = 'WEBDL-1080p'"
    )
    _ask(people, "ana", [1], hours=5)

    (shown,) = _outcomes(people, "root")
    full = _details(outcome_item(shown, in_full=True))
    (own,) = _outcomes(people, "ana")

    assert full["release"].split("\n") == ["Night.Ferry.2", "Night.Ferry.1"]
    assert (full["quality"], full["episodes"]) == ("WEBDL-1080p", "Season 1, episodes 1 and 2")
    assert not {"release", "quality"} & set(_details(outcome_item(own, in_full=False)))


@pytest.mark.parametrize("action", ["copy_chosen", "copy_given_up"])
def test_a_copy_chosen_by_hand_is_an_admin_s_to_read_alone(people, action):
    _deed(people, action, "Chose a copy of 'Old Tide': Old.Tide-GRP.", actor="ana")

    def read(name):
        return [e.action for e in history_page(people, viewer_for(people, name), Filters()).entries]

    assert (read("root"), read("ana")) == ([action], [])


@pytest.mark.parametrize(
    ("action", "item", "detail", "label", "under"),
    [
        ("downloaded", "tvdb:5:s2", "Added 'Night Ferry' by ana", "downloaded", "Season 2"),
        ("downloaded", "Dry Coast", "Asked for a copy of 'Dry Coast' by ana",
         "asked for another copy of", ""),
        ("download_cancelled", "tmdb:9:s0", "Cancelled 'Night Ferry' by ana via web",
         "download cancelled", "Specials"),
        ("download_cancelled", "tmdb:9", "Cancelled a new copy of 'Night Ferry' by ana via web",
         "cancelled a new copy of", ""),
        ("copy_chosen", "Old Tide", "Chose a copy of 'Old Tide': Old.Tide.2019-GRP.",
         "chose a copy of", "Old.Tide.2019-GRP"),
        ("copy_given_up", "Old Tide",
         "Stopped waiting for room for a copy of 'Old Tide': Old.Tide.2019-GRP."
         " It could no longer be had.",
         "stopped waiting for room for a copy of", "It could no longer be had"),
    ],
)  # fmt: skip
def test_a_row_says_which_part_and_why(people, action, item, detail, label, under):
    _deed(people, action, detail, media_item_id=item, actor="ana")

    (entry,) = history_page(people, viewer_for(people, "root"), Filters()).entries
    row = _build_item(entry)

    assert (row["action_label"], row["summary"]) == (label, under)


def test_a_deleted_season_is_named_with_its_title(people):
    _deed(people, "deleted", "Deleted 'Old Tide' by ana", media_item_id="x", actor="ana")
    people.execute(
        "INSERT INTO deleted_media (audit_id, media_type, season_number, title)"
        " SELECT id, 'tv_season', 2, 'Old Tide' FROM audit_log"
    )

    (entry,) = history_page(people, viewer_for(people, "root"), Filters()).entries

    assert _build_item(entry)["line_title"] == "Old Tide · Season 2"


def test_the_page_draws_outcomes_before_its_script_does(app_factory, authed_client, conn):
    _event(conn, "imported", "<b>Glass</b> Harbour", replaced=True)
    app = app_factory(router, conn=conn, state_extras={"templates": _TEMPLATES})

    page = authed_client(app, conn).get("/history?pane=1").text

    assert "A new copy of <b>&lt;b&gt;Glass&lt;/b&gt; Harbour</b> replaced the old one" in page


def _island(client, url):
    html = client.get(url).text
    return html, json.loads(re.search(r'id="history-data">(.*?)</script>', html, re.S)[1])


def test_the_pane_comes_with_the_events_its_query_filters_by(app_factory, authed_client, conn):
    _event(conn, "imported", "Glass Harbour")
    app = app_factory(activity_pane, conn=conn, state_extras={"templates": _TEMPLATES})

    html, data = _island(authed_client(app, conn), "/pane/activity?q=harbour")

    assert 'data-view="history"' in html and 'value="harbour"' in html
    assert [i["line_title"] for i in data["items"]] == ["Glass Harbour"]
    assert data["filters"]["q"] == "harbour" and data["admin"] is True


def test_a_film_and_a_show_of_one_name_that_came_in_one_day_are_told_apart() -> None:
    at = datetime(2026, 1, 2, 12, tzinfo=UTC)
    film = activity.Outcome("e:1", at, "came_in", "Dune", kind="movie", tmdb_id=1)
    show = activity.Outcome("e:2", at, "came_in", "Dune", kind="tv", tmdb_id=2)
    assert len(activity._joined([film, show], UTC)) == 2
