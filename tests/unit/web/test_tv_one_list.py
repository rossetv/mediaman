"""What a TV is told of what its chosen person asked for: the list under its headings, what is
ready, the light check for what arrives, and how a found title stands."""

# ruff: noqa: F811 - the fixtures shared from the TV's tests are taken as arguments

from __future__ import annotations

import json
from datetime import timedelta

import pytest
import requests

from mediaman.domain.downloads import titles
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable, EpisodeRef, Release, TitleKey
from mediaman.domain.engine.fake import FAILURE_CAP, FakeEngine
from mediaman.domain.library import catalog
from mediaman.domain.library.metadata.plex_watch import PlexWatch
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.time import now_utc
from mediaman.web.repository.watch_progress import save_progress
from tests.helpers.factories import insert_download_notification, insert_media_item
from tests.unit.web.test_tv_app_routes import (  # noqa: F401 - fixtures
    amy,
    app,
    bob,
    clock,
    device_app,
    home,
    lookups,
    person,
    plex,
    tv,
)
from tests.unit.web.test_tv_device_app import App
from tests.unit.web.watch.test_watch_catalog_api import _fresh_memo, tmdb  # noqa: F401 - fixtures

MOVING, LOOKING, GIVEN_UP, SOON, BOBS = 501, 502, 503, 504, 505
ARRIVED, WATCHED, BEGUN = 506, 507, 508
SHOW, SHOW_KEY, TVDB = 900, "700", 9900
NAMES = {
    MOVING: "Paper Lanterns",
    LOOKING: "Paper Harbour",
    GIVEN_UP: "Paper Sparrow",
    SOON: "Paper Orbit",
    BOBS: "Paper Quarry",
    ARRIVED: "Low Tide",
    WATCHED: "North Window",
    BEGUN: "Brass Weather",
}


def _release(key: TitleKey, n: int = 1) -> Release:
    return Release(
        key, f"{key.tmdb_id}-{n}", 1, "Indexer A", f"Release.{n}", "WEBDL-1080p", 4_000, 1
    )


@pytest.fixture
def engine(monkeypatch):
    """Downloads on, with one film downloading, one looked for, one given up and one not out."""
    fake = FakeEngine(now=now_utc())
    later = now_utc().date() + timedelta(days=90)
    for number, name in NAMES.items():
        fake.know_movie(number, name, year=2024, release_date=later if number == SOON else None)
    for number in (MOVING, LOOKING, GIVEN_UP, SOON, BOBS):
        fake.add_title(TitleKey("movie", number))
    release = _release(TitleKey("movie", MOVING))
    fake.offer(release)
    fake.progress(fake.grab(release), 3_000)
    for n in range(FAILURE_CAP):
        failing = _release(TitleKey("movie", GIVEN_UP), n)
        fake.offer(failing)
        fake.fail(fake.grab(failing), "unpack failed")
    fake.searched(TitleKey("movie", GIVEN_UP), looking=False)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _ask(conn, number: int, who: str = "amy", days_ago: int = 1, *, there: bool = False) -> None:
    insert_download_notification(
        conn,
        title=NAMES[number],
        tmdb_id=number,
        username=who,
        email=f"{who}@example.com",
        notified=int(there),
        created_at=now_utc() - timedelta(days=days_ago),
    )


def _in_library(conn, number: int) -> str:
    key = str(number - 400)
    insert_media_item(
        conn,
        id=key,
        plex_rating_key=key,
        plex_library_id=1,
        title=NAMES[number],
        added_at=now_utc() - timedelta(days=30),
    )
    conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (number, key))
    return key


def _played(conn, key: str, *, watched: bool) -> None:
    save_progress(
        conn,
        username="amy",
        rating_key=key,
        media_item_id=key,
        show_rating_key=None,
        position_s=6000 if watched else 1200,
        duration_s=6000,
        played_s=6000 if watched else 1200,
        now=now_utc(),
    )


@pytest.fixture
def asked(conn, home, engine):
    """Amy asked for all but Bob's; three arrived weeks ago, one of them watched since and one
    begun."""
    for number in (MOVING, LOOKING, GIVEN_UP, SOON):
        _ask(conn, number)
    _ask(conn, BOBS, "bob")
    for number in (ARRIVED, WATCHED, BEGUN):
        _ask(conn, number, days_ago=40, there=True)
        _in_library(conn, number)
    _played(conn, "107", watched=True)
    _played(conn, "108", watched=False)
    conn.commit()


def _titles(cards) -> list[str]:
    return [card["title"] for card in cards]


def test_the_list_groups_what_this_person_asked_for_as_the_web_tells_a_viewer(tv, asked):
    answer = tv.get("app/asked").json()
    assert {name: _titles(answer[name]) for name in ("ready", "way", "later", "gone")} == {
        "ready": ["Low Tide"],
        "way": ["Paper Lanterns", "Paper Harbour"],
        "later": ["Paper Orbit"],
        "gone": ["Paper Sparrow"],
    }
    assert answer["complete"] is True
    # Downloads are on with no indexer yet: a state of its own.
    assert answer["outage"] is None
    assert answer["setup"].endswith("an admin has to finish setting up downloads.")
    moving, looking = answer["way"]
    assert (moving["download"]["state"], moving["download"]["percent"]) == ("downloading", 25)
    assert looking["download"]["state"] == "searching"
    assert answer["later"][0]["download"]["day"]
    assert answer["gone"][0]["download"]["state"] == "given_up"
    (there,) = answer["ready"]
    assert (there["rating_key"], there["download"]) == ("106", None)
    assert there["poster"].startswith("/api/tv/device/img/")
    assert not {"href", "can", "poster_url"} & set(moving["download"])


def test_an_admin_on_the_tv_is_told_only_their_own_and_in_a_viewers_words(tv, asked, engine, conn):
    conn.execute("UPDATE admin_users SET role = 'admin' WHERE username = 'amy'")
    conn.commit()
    (ref,) = [q.ref for q in engine.queue() if q.key.tmdb_id == MOVING]
    engine.hold(ref, "NZBGet did not unpack this download")
    titles.reset()
    answer = tv.get("app/asked").json()
    everything = [c for name in ("ready", "way", "later", "gone") for c in answer[name]]
    assert "Paper Quarry" not in _titles(everything)
    (held,) = [c["download"] for c in everything if c["title"] == "Paper Lanterns"]
    assert held["stuck"] == "admin"
    assert not {"why", "who", "last_look"} & set(held)
    assert "Settings" not in answer["setup"]


def test_with_downloads_off_what_is_still_owed_is_listed_to_be_told_as_on_hold(
    tv, asked, conn, monkeypatch
):
    # Once mailed it arrived, and the library no longer holds it: nothing is owed.
    insert_download_notification(
        conn, title="Ink and Iron", tmdb_id=599, username="amy", email="amy@example.com",
        notified=1,
    )  # fmt: skip
    conn.commit()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    monkeypatch.setattr(current, "_published", [])
    answer = tv.get("app/asked").json()
    assert _titles(answer["ready"]) == ["Low Tide"]
    assert sorted(_titles(answer["way"])) == [
        "Paper Harbour",
        "Paper Lanterns",
        "Paper Orbit",
        "Paper Sparrow",
    ]
    assert {card["download"] for card in answer["way"]} == {None}
    assert (answer["complete"], answer["outage"]) == (False, "unavailable")


def test_a_title_given_up_on_and_searched_again_is_on_the_way(tv, asked, engine):
    engine.searched(TitleKey("movie", GIVEN_UP), looking=True)
    answer = tv.get("app/asked").json()
    assert "Paper Sparrow" in _titles(answer["way"])
    assert answer["gone"] == []


def test_the_light_check_asks_nothing_outside_and_keeps_a_title_until_it_is_played(
    tv, asked, conn, monkeypatch
):
    def outside(*_args, **_kwargs):
        raise AssertionError("asked outside mediaman")

    monkeypatch.setattr(requests.Session, "request", outside)
    monkeypatch.setattr(PlexWatch, "__init__", outside)
    monkeypatch.setattr(titles, "built", outside)
    (card,) = tv.get("app/arrived").json()["ready"]
    assert (card["key"], card["rating_key"], bool(card["arrival"])) == ("movie-506", "106", True)

    _played(conn, "106", watched=False)
    conn.commit()
    assert tv.get("app/arrived").json()["ready"] == []


def test_a_tv_of_somebody_else_is_given_nothing_of_what_this_person_asked_for(
    app, asked, bob, conn
):
    theirs = App(app)
    theirs.pair(bob)
    theirs.choose(conn, "bob")
    answer = theirs.get("app/asked").json()
    listed = [card for name in ("ready", "way", "later", "gone") for card in answer[name]]
    assert _titles(listed) == ["Paper Quarry"]
    assert theirs.get("app/arrived").json()["ready"] == []


def test_home_says_how_many_are_ready(tv, asked):
    assert tv.get("app/home").json()["ready"] == 1


def test_home_says_it_cannot_tell_how_many_are_ready_rather_than_failing(tv, asked, monkeypatch):
    def broken(*_args):
        raise RuntimeError("no")

    monkeypatch.setattr("mediaman.web.routes.tv_app.ready_cards", broken)
    answer = tv.get("app/home")
    assert (answer.status_code, answer.json()["ready"]) == (200, None)


def test_a_found_title_says_how_it_stands_whoever_asked_for_it(tv, asked, conn, tmdb):
    later = (now_utc().date() + timedelta(days=200)).isoformat()
    audit = log_audit(conn, "9", "evicted", "for:Low Tide")
    record_deleted_media(
        conn, audit, media_type="movie", tmdb_id=610, tvdb_id=None, season_number=None,
        title="Paper Moth",
    )  # fmt: skip
    conn.commit()
    tmdb.search_results = [
        {"id": number, "media_type": "movie", "title": title, **more}
        for number, title, more in (
            (MOVING, "Paper Lanterns", {}),
            (BOBS, "Paper Quarry", {}),
            (609, "Paper Comet", {"release_date": later}),
            (610, "Paper Moth", {"release_date": "2020-01-01"}),
        )
    ]
    answer = tv.get("app/search?q=paper").json()
    found = {card["title"]: card for card in answer["elsewhere"]}
    assert found["Paper Comet"]["key"] == "movie-609"
    assert tv.get("app/search?q=low&only=library").json()["library"][0]["key"] == "movie-506"
    moving, theirs = found["Paper Lanterns"]["download"], found["Paper Quarry"]["download"]
    assert (moving["percent"], moving["mine"]) == (25, True)
    assert (theirs["state"], theirs["mine"]) == ("searching", False)
    assert found["Paper Comet"]["release_date"] == later
    assert found["Paper Moth"]["evicted"] is True
    assert "release_date" not in found["Paper Moth"]
    assert found["Paper Comet"]["download"] is None
    assert (answer["outage"], "admin has to finish" in answer["setup"]) == (None, True)


def test_a_found_title_that_is_held_and_cannot_play_says_why_as_the_web_does(
    tv, asked, engine, tmdb
):
    key = TitleKey("movie", 611)
    engine.advance(timedelta(days=-90))
    engine.know_movie(611, "Paper Kiln", year=2024)
    engine.add_title(key)
    release = _release(key)
    engine.offer(release)
    engine.finish(engine.grab(release))
    engine.advance(timedelta(days=90))
    tmdb.search_results = [
        {"id": number, "media_type": "movie", "title": title}
        for number, title in ((611, "Paper Kiln"), (612, "Paper Comet"))
    ]
    kiln, comet = tv.get("app/search?q=paper").json()["elsewhere"]
    assert (kiln["title"], kiln["unplayed"]) == ("Paper Kiln", "File can’t be found")
    assert "unplayed" not in comet


def test_a_search_goes_on_where_how_its_titles_stand_cannot_be_read(tv, asked, conn, monkeypatch):
    def broken(*_args):
        raise RuntimeError("no")

    monkeypatch.setattr(titles, "built", broken)
    answer = tv.get("app/search?q=low&only=library")
    assert answer.status_code == 200
    assert _titles(answer.json()["library"]) == ["Low Tide"]
    assert answer.json()["outage"] == "unavailable"


def _season(conn, number: int, *, days_ago: int = 1, added: int = 0) -> None:
    """Season *number* of Harbour Lights as the scan has it, its newest file *days_ago* old.
    Plex numbers what it adds in turn: by the season, or as *added* says."""
    key = str(700 + (added or number))
    conn.execute(
        "DELETE FROM media_items WHERE show_rating_key = ? AND season_number = ?",
        (SHOW_KEY, number),
    )
    insert_media_item(
        conn,
        id=key,
        plex_rating_key=key,
        plex_library_id=1,
        title="Harbour Lights",
        show_title="Harbour Lights",
        media_type="tv_season",
        season_number=number,
        show_rating_key=SHOW_KEY,
        added_at=now_utc() - timedelta(days=days_ago),
    )
    conn.execute(
        "UPDATE media_items SET tmdb_id = ?, tvdb_id = ?, episode_count = 1, episode_keys = ?"
        " WHERE id = ?",
        (SHOW, TVDB, json.dumps([{"key": f"{key}1", "number": 1}]), key),
    )
    conn.commit()


def _ask_show(conn, season: int | None, days_ago: int) -> None:
    insert_download_notification(
        conn,
        title="Harbour Lights",
        media_type="tv",
        service="sonarr",
        tmdb_id=SHOW,
        tvdb_id=TVDB,
        season_number=season,
        username="amy",
        email="amy@example.com",
        notified=1,
        created_at=now_utc() - timedelta(days=days_ago),
    )
    conn.commit()


def _arrival(tv) -> tuple[str, int | None]:
    (card,) = tv.get("app/arrived").json()["ready"]
    return card["arrival"], card["new_season"]


def test_only_a_season_that_was_asked_for_is_news_and_only_once(tv, home, conn):
    _ask_show(conn, 1, days_ago=40)
    _season(conn, 1, days_ago=30)
    first = _arrival(tv)
    assert first[1] == 1

    _season(conn, 1, days_ago=20)  # a new episode
    assert _arrival(tv) == first
    _season(conn, 2, days_ago=10)  # nobody here asked for it
    assert _arrival(tv) == first

    _ask_show(conn, 4, days_ago=9)
    _season(conn, 4, days_ago=5)
    fourth = _arrival(tv)
    assert (fourth[0] != first[0], fourth[1]) == (True, 4)
    _season(conn, 4, days_ago=1)
    assert _arrival(tv) == fourth

    _watch_season(conn, 4)
    assert _arrival(tv)[0] == fourth[0]


def test_of_a_whole_show_asked_for_only_a_season_that_came_out_later_is_named(
    tv, home, conn, monkeypatch
):
    today = now_utc().date()
    fake = FakeEngine(now=now_utc())
    fake.know_show(
        SHOW,
        "Harbour Lights",
        tvdb_id=TVDB,
        seasons={1: [today - timedelta(days=400)], 2: [today - timedelta(days=10)]},
    )
    fake.add_title(TitleKey("tv", SHOW))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])

    def land(number: int) -> None:
        release = Release(
            TitleKey("tv", SHOW), f"s{number}", 1, "Indexer A", f"Release.{number}",
            "WEBDL-1080p", 4_000, 1, episodes=(EpisodeRef(number, 1),),
        )  # fmt: skip
        fake.offer(release)
        fake.finish(fake.grab(release))
        _season(conn, number, days_ago=3 - number)

    fake.set_wanted(TitleKey("tv", SHOW), False, frozenset({2}))
    _ask_show(conn, None, days_ago=40)
    land(1)
    first = _arrival(tv)
    assert first[1] is None

    fake.set_wanted(TitleKey("tv", SHOW), True, frozenset({2}))
    land(2)
    second = _arrival(tv)
    assert (second[0] != first[0], second[1]) == (True, 2)


def test_a_film_evicted_and_asked_for_again_arrives_anew(tv, home, conn):
    _ask(conn, ARRIVED, days_ago=40, there=True)
    _in_library(conn, ARRIVED)
    conn.commit()
    first = _arrival(tv)
    assert first[1] is None

    audit = log_audit(conn, "106", "evicted", "for:Paper Moth")
    record_deleted_media(
        conn, audit, media_type="movie", tmdb_id=ARRIVED, tvdb_id=None, season_number=None,
        title="Low Tide",
    )  # fmt: skip
    _ask(conn, ARRIVED, days_ago=0, there=True)
    # Back, as the next scan has it: under a key of its own.
    conn.execute("DELETE FROM media_items WHERE id = '106'")
    insert_media_item(conn, id="206", plex_rating_key="206", plex_library_id=1, title="Low Tide")
    conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = '206'", (ARRIVED,))
    conn.commit()
    catalog.clear_library_index()
    assert _arrival(tv)[0] != first[0]


def test_one_season_of_a_show_new_to_downloads_is_noted_as_that_season(tv, home, conn, engine):
    engine.know_show(SHOW, "Harbour Lights", tvdb_id=TVDB, seasons={1: [None], 2: [None]})
    answer = tv.post(
        "app/request",
        {
            "media_type": "tv",
            "tmdb_id": SHOW,
            "title": "Harbour Lights",
            "monitored_seasons": [2],
            "search_seasons": [2],
        },
    )
    assert answer.status_code == 200, answer.text
    noted = conn.execute("SELECT season_number FROM download_notifications").fetchall()
    assert [row[0] for row in noted] == [2]


def test_the_light_check_asks_the_engine_no_more_for_a_longer_history(
    tv, asked, engine, conn, monkeypatch
):
    calls: list[str] = []
    for name in ("states", "title_for"):
        real = getattr(engine, name)

        def counted(*args, name=name, real=real, **kwargs):
            calls.append(name)
            return real(*args, **kwargs)

        monkeypatch.setattr(engine, name, counted)
    for number in range(2000, 2030):
        insert_download_notification(
            conn,
            title=f"Old Film {number}",
            tmdb_id=number,
            username="amy",
            email="amy@example.com",
            notified=1,
            created_at=now_utc() - timedelta(days=200),
        )
    conn.commit()
    assert len(tv.get("app/arrived").json()["ready"]) == 1
    assert calls.count("title_for") == 0
    assert calls.count("states") <= 2


def _watch_season(conn, number: int) -> None:
    key = str(700 + number)
    save_progress(
        conn,
        username="amy",
        rating_key=f"{key}1",
        media_item_id=key,
        show_rating_key=SHOW_KEY,
        position_s=6000,
        duration_s=6000,
        played_s=6000,
        now=now_utc(),
    )
    conn.commit()


def _delete_season(conn, number: int) -> None:
    audit = log_audit(conn, str(700 + number), "deleted", "x")
    record_deleted_media(
        conn, audit, media_type="tv_season", tmdb_id=SHOW, tvdb_id=TVDB, season_number=number,
        title="Harbour Lights",
    )  # fmt: skip
    conn.execute(
        "DELETE FROM media_items WHERE show_rating_key = ? AND season_number = ?",
        (SHOW_KEY, number),
    )
    conn.commit()
    catalog.clear_library_index()


def test_an_arrival_keeps_its_name_until_a_season_lands_that_was_not_there(tv, home, conn):
    _ask_show(conn, None, days_ago=40)
    _season(conn, 3, days_ago=30, added=3)
    _season(conn, 2, days_ago=20, added=4)
    _season(conn, 1, days_ago=10, added=5)
    name = _arrival(tv)[0]
    (asked_at,) = conn.execute("SELECT created_at FROM download_notifications").fetchone()
    # The form a TV has noted already: another would be told all over again.
    assert name == f"tv-{SHOW}:s1@{asked_at}"

    for watched in (1, 2):
        _watch_season(conn, watched)
        assert _arrival(tv)[0] == name
    _season(conn, 3, days_ago=0, added=3)  # a file of an older season put in anew
    assert _arrival(tv)[0] == name

    _season(conn, 4, days_ago=0, added=9)
    later = _arrival(tv)[0]
    assert later.startswith(f"tv-{SHOW}:s4@")
    _ask_show(conn, 4, days_ago=1)  # one season asked for on top of the whole show
    assert _arrival(tv)[0] == later


def test_the_newest_season_being_deleted_is_no_news_of_an_older_one(tv, home, conn):
    _ask_show(conn, None, days_ago=40)
    for number in (1, 2, 3):
        _season(conn, number)
    name = _arrival(tv)[0]
    _delete_season(conn, 3)
    assert _arrival(tv)[0] == name

    _ask_show(conn, 3, days_ago=0)  # asked for again, and not back yet
    assert _arrival(tv)[0] == name
    _season(conn, 3, added=12)
    assert _arrival(tv)[0] != name


@pytest.mark.parametrize("outage", ["starting", "one read fails"])
def test_while_the_engine_cannot_answer_no_show_is_news_or_counted(
    tv, home, conn, monkeypatch, outage
):
    today = now_utc().date()
    fake = FakeEngine(now=now_utc())
    fake.know_show(
        SHOW, "Harbour Lights", tvdb_id=TVDB, seasons={1: [today - timedelta(days=400)] * 3}
    )
    fake.add_title(TitleKey("tv", SHOW))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])

    def land(*episodes: int) -> None:
        for number in episodes:
            release = Release(
                TitleKey("tv", SHOW), f"e{number}", 1, "Indexer A", f"Release.{number}",
                "WEBDL-1080p", 4_000, 1, episodes=(EpisodeRef(1, number),),
            )  # fmt: skip
            fake.offer(release)
            fake.finish(fake.grab(release))

    def down() -> None:
        if outage == "starting":
            monkeypatch.setattr(current, "_published", [None])
        else:

            def fails(*_args):
                raise EngineUnavailable("busy")

            monkeypatch.setattr(fake, "states", fails)
        titles.reset()

    def seen() -> tuple[list, int, list]:
        catalog.clear_library_index()
        return (
            tv.get("app/arrived").json()["ready"],
            tv.get("app/home").json()["ready"],
            tv.get("app/asked").json()["ready"],
        )

    _ask_show(conn, 1, days_ago=2)
    land(1)
    _season(conn, 1)
    assert seen() == ([], 0, [])  # one of three is not yet what was asked for
    down()
    assert seen() == ([], 0, [])


def test_an_ask_under_a_tvdb_id_alone_keeps_its_name_as_downloads_start(
    tv, home, conn, monkeypatch
):
    fake = FakeEngine(now=now_utc())
    fake.know_show(SHOW, "Harbour Lights", tvdb_id=TVDB, seasons={1: [None]})
    insert_download_notification(
        conn, title="Harbour Lights", media_type="tv", service="sonarr", tmdb_id=None,
        tvdb_id=TVDB, season_number=1, username="amy", email="amy@example.com", notified=1,
        created_at=now_utc() - timedelta(days=9),
    )  # fmt: skip
    _season(conn, 1)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    names = set()
    for published in (None, fake, None):
        monkeypatch.setattr(current, "_published", [published])
        titles.reset()
        catalog.clear_library_index()
        names |= {card["arrival"] for card in tv.get("app/arrived").json()["ready"]}
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    names |= {card["arrival"] for card in tv.get("app/arrived").json()["ready"]}
    (name,) = names
    assert name.startswith(f"tv-{SHOW}:s1@")


def test_a_play_since_the_first_ask_does_not_rename_a_film_that_is_ready_again(tv, home, conn):
    _ask(conn, ARRIVED, days_ago=40, there=True)
    _in_library(conn, ARRIVED)
    conn.commit()
    first = _arrival(tv)
    conn.execute(
        "INSERT INTO played_titles (username, media_type, tmdb_id, title, played_at)"
        " VALUES ('amy', 'movie', ?, 'Low Tide', ?)",
        (ARRIVED, (now_utc() - timedelta(days=20)).isoformat()),
    )
    _ask(conn, ARRIVED, days_ago=1, there=True)
    conn.commit()
    assert _arrival(tv) == first
