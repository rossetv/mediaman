"""What a show's page says of each season, and which of them the person may ask for."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library import catalog as catalog
from mediaman.web.routes.watch.title_seasons import (
    fill_seasons_request,
    missing_seasons,
    season_standings,
)
from tests.helpers.factories import (
    insert_admin_user,
    insert_audit_log,
    insert_media_item,
    insert_scheduled_action,
    insert_settings,
)

SHOW = TitleKey("tv", 77)


def _sonarr_season(number, files=0, total=8, monitored=False):
    """Season *number* of *total* episodes, *files* of them on disk; *monitored* wants it."""
    return number, files, total, monitored


def _view(*seasons, answering=True):
    """What the engine says of the show tracking *seasons*; not *answering*, a view of nothing."""
    if not answering:
        return catalog.DownloadView()
    now = datetime.now(UTC)
    engine = FakeEngine(now=now)
    if not seasons:
        return catalog.EngineView(engine=engine)
    aired = now.date() - timedelta(days=30)
    dates = {
        number: [aired if monitored or files else None] * total
        for number, files, total, monitored in seasons
    }
    engine.know_show(SHOW.tmdb_id, "Glass Coast", tvdb_id=5500, seasons=dates)
    engine.add_title(SHOW, frozenset(dates))
    for number, files, _total, monitored in seasons:
        if files:
            episodes = tuple(EpisodeRef(number, n) for n in range(1, files + 1))
            guid = f"s{number}"
            release = Release(
                SHOW, guid, 1, "Indexer A", guid, "WEBDL-1080p", 100, 1,
                episodes=episodes, season_pack=True,
            )  # fmt: skip
            engine.offer(release)
            engine.finish(engine.grab(release))
        if not monitored:
            engine.set_wanted(SHOW, False, frozenset({number}))
    return catalog.EngineView(engine=engine)


def _page(*numbers, held=()):
    return {
        "title": "Glass Coast",
        "seasons": [
            {
                "number": n,
                "episode_count": 8,
                "in_library": n in held,
                "key": f"50{n}" if n in held else None,
            }
            for n in numbers
        ],
        "more_seasons": [],
        "seasons_request": None,
    }


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")


@pytest.fixture
def people(conn):
    insert_admin_user(conn, username="amy", role="viewer")
    insert_admin_user(conn, username="boss", role="admin")
    insert_settings(conn, plex_libraries='["1"]')
    return conn


def _fill(conn, page, view, username="amy", tmdb_seasons=()):
    said = season_standings(
        conn,
        view,
        username,
        tmdb_id=77,
        tvdb_id=5500,
        title=page["title"],
        seasons=[*page["seasons"], *page["more_seasons"]],
        air_dates={s["number"]: s.get("air_date") for s in tmdb_seasons},
    )
    return {n: (s["status"], s["asked"], s["askable"], s["refusal"]) for n, s in said.items()}


def _delete(conn, season):
    audit = insert_audit_log(conn, media_item_id="502", action="deleted", actor="boss")
    conn.execute(
        "INSERT INTO deleted_media (audit_id, media_type, tvdb_id, season_number, title)"
        " VALUES (?, 'tv_season', 5500, ?, 'Glass Coast')",
        (audit, season),
    )
    conn.commit()


def test_a_tracked_show_says_what_can_be_asked_for(people):
    view = _view(
        _sonarr_season(1, files=8),
        _sonarr_season(2, files=3),
        _sonarr_season(3, monitored=True),
        _sonarr_season(4),
    )

    assert _fill(people, _page(1, 2, 3, 4, 5), view) == {
        1: ("held", False, False, None),
        2: ("partly_held", False, True, None),
        3: ("asked", True, False, None),
        4: ("not_asked", False, True, None),
        5: ("not_asked", False, False, "not_listed"),
    }


def test_a_show_not_tracked_can_be_asked_for_all_of(people):
    page = _page(1, 2, 3)
    page["seasons"][1]["episode_count"] = 0
    tmdb = [{"number": 1, "air_date": "2020-01-01"}, {"number": 3, "air_date": "2099-01-01"}]

    assert _fill(people, page, _view(), tmdb_seasons=tmdb) == {
        1: ("not_asked", False, True, None),
        2: ("not_out", False, True, None),
        3: ("not_out", False, True, None),
    }


def test_an_unmonitored_season_is_out_or_not_as_tmdb_dates_it(people):
    tmdb = [{"number": 1, "air_date": "2020-01-01"}, {"number": 2, "air_date": "2099-01-01"}]

    found = _fill(
        people, _page(1, 2), _view(_sonarr_season(1), _sonarr_season(2)), tmdb_seasons=tmdb
    )

    assert [found[1][0], found[2][0]] == ["not_asked", "not_out"]


def test_without_an_answer_nothing_is_claimed_or_offered(people):
    assert _fill(people, _page(1, 2, held=[1]), _view(answering=False)) == {
        1: ("held", False, False, None),
        2: (None, False, False, None),
    }


@pytest.mark.parametrize(
    ("column", "value", "status"),
    [("unlisted", 0, "held"), ("unlisted", 1, "not_asked"), ("plex_library_id", 9, "not_asked")],
)
def test_a_season_the_last_scan_listed_is_held_though_the_engine_has_nothing_of_it(
    people, column, value, status
):
    insert_media_item(
        people, id="502", media_type="tv_season", season_number=2, show_title="Glass Coast"
    )
    people.execute(f"UPDATE media_items SET tvdb_id = 5500, {column} = ?", (value,))

    assert _fill(people, _page(2), _view(_sonarr_season(2)))[2][0] == status


@pytest.mark.parametrize(("username", "askable"), [("amy", False), ("boss", True)])
def test_a_season_mediaman_deleted_is_told_so_and_offered_to_an_admin_alone(
    people, username, askable
):
    _delete(people, 2)

    found = _fill(people, _page(2, 3), _view(_sonarr_season(2), _sonarr_season(3)), username)

    assert found[2] == ("not_asked", False, askable, "removed")
    assert found[3] == ("not_asked", False, True, None)


def test_a_part_of_a_season_that_is_leaving_is_offered_to_nobody(people):
    insert_media_item(
        people, id="502", media_type="tv_season", season_number=2, show_title="Glass Coast"
    )
    people.execute("UPDATE media_items SET tvdb_id = 5500")
    insert_scheduled_action(people, media_item_id="502", action="scheduled_deletion")

    found = _fill(people, _page(2), _view(_sonarr_season(2, files=3)), "boss")

    assert found[2] == ("partly_held", False, False, "leaving")


def test_what_asks_for_seasons_is_the_picks_own_route_or_searchs(people):
    pick, show = _page(1), _page(1)
    fill_seasons_request(
        pick, _view(), tmdb_id=77, tvdb_id=5500, download_url="/api/watch/picks/7/download"
    )
    fill_seasons_request(show, _view(_sonarr_season(1)), tmdb_id=None, tvdb_id=5500)

    assert pick["seasons_request"] == {"url": "/api/watch/picks/7/download", "body": {}}
    assert show["seasons_request"] == {
        "url": "/api/search/download",
        "body": {"media_type": "tv", "tmdb_id": 77, "title": "Glass Coast"},
    }


def test_the_seasons_only_tmdb_knows_of_come_beside_plexs_and_have_a_status_too(people):
    page = _page(0, 2, held=(0, 2))
    tmdb = [{"number": n, "name": f"Season {n}", "episode_count": 8} for n in (1, 2, 3)]
    page["more_seasons"] = missing_seasons(page["seasons"], tmdb)

    said = _fill(people, page, _view(_sonarr_season(1), _sonarr_season(2), _sonarr_season(3)))

    assert [s["number"] for s in page["seasons"]] == [0, 2]
    assert [(s["number"], s["key"], s["in_library"]) for s in page["more_seasons"]] == [
        (1, None, False),
        (3, None, False),
    ]
    assert (said[1][2], said[3][2]) == (True, True)


def test_with_downloads_switched_off_there_is_no_way_to_ask(people, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    page = _page(1)

    said = _fill(people, page, _view(answering=False))
    fill_seasons_request(page, _view(answering=False), tmdb_id=77, tvdb_id=5500)

    assert page["seasons_request"] is None
    assert said[1][2] is False


@pytest.mark.parametrize("linked", ["id", "folder"])
def test_a_season_deleted_under_plexs_name_is_not_offered_on_a_page_under_another(people, linked):
    view = _view(_sonarr_season(1, files=8), _sonarr_season(2))
    folder = view.engine.title_for("tv", tmdb_id=SHOW.tmdb_id).folder
    insert_media_item(
        people,
        id="501",
        media_type="tv_season",
        season_number=1,
        show_title="The Glass Coast",
        file_path=f"{folder}/Season 01" if linked == "folder" else "/tv/elsewhere/Season 01",
    )
    if linked == "id":
        people.execute("UPDATE media_items SET tvdb_id = 5500")
    audit = insert_audit_log(people, media_item_id="502", action="deleted", actor="boss")
    people.execute(
        "INSERT INTO deleted_media (audit_id, media_type, season_number, title)"
        " VALUES (?, 'tv_season', 2, 'The Glass Coast')",
        (audit,),
    )
    people.commit()

    found = _fill(people, _page(2), view)

    assert found[2][2:] == (False, "removed")


@pytest.mark.parametrize(("files", "status"), [(0, "not_asked"), (1, "partly_held")])
def test_a_season_somebody_stopped_part_of_can_be_asked_for_again(people, files, status):
    view = _view(_sonarr_season(1, files=files, total=2, monitored=True))
    view.engine.set_episodes_wanted(
        SHOW, frozenset(EpisodeRef(1, n) for n in (1 + files, 2)), False
    )

    found = _fill(people, _page(1), view)

    assert found[1] == (status, False, True, None)


@pytest.mark.parametrize(
    ("here", "beside"), [([1], [0, 2]), ([2025, 2026], [0]), ([1, 2026], [0]), ([], [0, 1, 2])]
)
def test_tmdbs_seasons_stand_beside_plexs_unless_plex_numbers_the_show_by_the_year(here, beside):
    found = missing_seasons([{"number": n} for n in here], [{"number": n} for n in (0, 1, 2)])

    assert [s["number"] for s in found] == beside
