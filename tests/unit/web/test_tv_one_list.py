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
from mediaman.domain.library import catalog
from mediaman.domain.library.metadata.plex_watch import PlexWatch
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.time import now_utc
from mediaman.web.repository import asked as asked_rows
from mediaman.web.repository.watch_progress import save_progress
from tests.helpers.factories import insert_download_notification, insert_media_item
from tests.helpers.fake_engine import FAILURE_CAP, FakeEngine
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
    # What is ready is all told: none of it waits on the downloads.
    assert answer["ready_complete"] is True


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


def _arrival(tv) -> tuple[set[str], int | None]:
    """The names the TV says the one ready card once each by, and the season it calls new."""
    (card,) = tv.get("app/arrived").json()["ready"]
    return set(card["arrivals"]), card["new_season"]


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
    names = _arrival(tv)[0]
    (asked_at,) = conn.execute("SELECT created_at FROM download_notifications").fetchone()
    assert names == {f"tv-{SHOW}{part}@{asked_at}" for part in ("", ":s1", ":s2", ":s3")}
    # The one name an older page noted, by which the TV knows it has told of this show.
    (card,) = tv.get("app/arrived").json()["ready"]
    assert card["arrival"] == f"tv-{SHOW}:s1@{asked_at}"

    for watched in (1, 2):
        _watch_season(conn, watched)
        assert _arrival(tv)[0] == names
    _season(conn, 3, days_ago=0, added=3)  # a file of an older season put in anew
    assert _arrival(tv)[0] == names

    _season(conn, 4, days_ago=0, added=9)
    later = _arrival(tv)[0]
    (new,) = later - names
    assert new.startswith(f"tv-{SHOW}:s4@") and names < later
    _ask_show(conn, 4, days_ago=1)  # one season asked for on top of the whole show
    assert _arrival(tv)[0] == later


def test_the_newest_season_being_deleted_is_no_news_of_an_older_one(tv, home, conn):
    _ask_show(conn, None, days_ago=40)
    for number in (1, 2, 3):
        _season(conn, number)
    names = _arrival(tv)[0]
    _delete_season(conn, 3)
    assert _arrival(tv)[0] < names

    _ask_show(conn, 3, days_ago=0)  # asked for again, and not back yet
    assert _arrival(tv)[0] < names
    _season(conn, 3, added=12)
    (new,) = _arrival(tv)[0] - names
    assert new.startswith(f"tv-{SHOW}:s3@")


@pytest.mark.parametrize("then", [2, None], ids=["a second season", "the whole show"])
def test_evicting_the_season_asked_for_first_adds_no_name(tv, home, conn, then):
    _ask_show(conn, 1, days_ago=40)
    _season(conn, 1)
    _ask_show(conn, then, days_ago=30)
    _season(conn, 2)
    names = _arrival(tv)[0]
    _delete_season(conn, 1)
    assert _arrival(tv)[0] < names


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


class _Downloads:
    """Downloads on, with three episodes of each of two seasons of the show to be had."""

    def __init__(self, conn, monkeypatch) -> None:
        self.monkeypatch = monkeypatch
        aired = [now_utc().date() - timedelta(days=400)] * 3
        self.engine = FakeEngine(now=now_utc())
        self.engine.know_show(SHOW, "Harbour Lights", tvdb_id=TVDB, seasons={1: aired, 2: aired})
        self.engine.add_title(TitleKey("tv", SHOW))
        self.states = self.engine.states
        monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
        self.up()

    def land(self, season: int, *episodes: int) -> None:
        for number in episodes or (1, 2, 3):
            release = Release(
                TitleKey("tv", SHOW), f"s{season}e{number}", 1, "Indexer A",
                f"Release.{season}.{number}", "WEBDL-1080p", 4_000, 1,
                episodes=(EpisodeRef(season, number),),
            )  # fmt: skip
            self.engine.offer(release)
            self.engine.finish(self.engine.grab(release))
        titles.reset()

    def starting(self) -> None:
        self.monkeypatch.setattr(current, "_published", [None])
        titles.reset()

    def failing(self) -> None:
        def fails(*_args):
            raise EngineUnavailable("busy")

        self.monkeypatch.setattr(self.engine, "states", fails)
        titles.reset()

    def up(self) -> None:
        self.monkeypatch.setattr(self.engine, "states", self.states)
        self.monkeypatch.setattr(current, "_published", [self.engine])
        titles.reset()
        catalog.clear_library_index()


@pytest.fixture
def downloads(conn, home, monkeypatch):
    return _Downloads(conn, monkeypatch)


def _names(tv) -> set[str]:
    """The names the TV says the ready show once each by; none while it is not listed."""
    catalog.clear_library_index()
    ready = tv.get("app/arrived").json()["ready"]
    return set(ready[0]["arrivals"]) if ready else set()


@pytest.mark.parametrize("outage", ["starting", "failing"])
def test_a_ready_show_left_out_for_an_engine_that_cannot_answer_makes_the_list_incomplete(
    tv, downloads, conn, outage
):
    _ask_show(conn, 1, days_ago=2)
    downloads.land(1)
    _season(conn, 1)
    answer = tv.get("app/asked").json()
    assert (_titles(answer["ready"]), answer["complete"]) == (["Harbour Lights"], True)

    getattr(downloads, outage)()
    catalog.clear_library_index()
    answer = tv.get("app/asked").json()
    assert (answer["ready"], answer["complete"], answer["ready_complete"]) == ([], False, False)
    # So that no count goes down by what these two leave out.
    for path in ("app/arrived", "app/home"):
        assert tv.get(path).json()["ready_complete"] is False


def test_a_restart_a_failed_read_and_an_eviction_add_no_name_and_asking_again_adds_one(
    tv, downloads, conn
):
    _ask_show(conn, None, days_ago=40)
    downloads.land(2)
    _season(conn, 2, added=1)
    # Season 1 lands last, though it is not the highest-numbered.
    downloads.land(1)
    _season(conn, 1, added=2)
    noted = _names(tv)
    assert len(noted) >= 2

    for trouble in (downloads.starting, downloads.failing):
        trouble()
        assert _names(tv) <= noted
        downloads.up()
        assert _names(tv) == noted
    # As a restart leaves it: nothing remembered, and the downloads up again.
    asked_rows._shown.clear()
    downloads.up()
    assert _names(tv) == noted

    audit = log_audit(conn, "702", "evicted", "for:Low Tide")
    record_deleted_media(
        conn, audit, media_type="tv_season", tmdb_id=SHOW, tvdb_id=TVDB, season_number=1,
        title="Harbour Lights",
    )  # fmt: skip
    conn.execute("DELETE FROM media_items WHERE id = '702'")
    conn.commit()
    assert _names(tv) <= noted

    _ask_show(conn, 1, days_ago=0)
    assert _names(tv) <= noted
    _season(conn, 1, added=5)
    (new,) = _names(tv) - noted
    assert new.startswith(f"tv-{SHOW}:s1@")


def test_a_season_completed_after_a_later_one_is_named_once_it_is_all_here(tv, downloads, conn):
    _ask_show(conn, 2, days_ago=40)
    downloads.land(1, 1)
    _season(conn, 1, added=1)
    downloads.land(2)
    _season(conn, 2, added=2)
    noted = _names(tv)

    _ask_show(conn, 1, days_ago=1)
    # Some of it is here, and the rest is on its way.
    assert _names(tv) == noted

    downloads.land(1, 2, 3)
    (new,) = _names(tv) - noted
    assert new.startswith(f"tv-{SHOW}:s1@")
    assert tv.get("app/arrived").json()["ready"][0]["arrivals"][new] == 1


def test_a_show_asked_for_by_its_tvdb_id_keeps_its_names_through_a_restart_and_a_failed_read(
    tv, downloads, conn, monkeypatch
):
    insert_download_notification(
        conn, title="Harbour Lights", media_type="tv", service="sonarr", tmdb_id=None,
        tvdb_id=TVDB, season_number=1, username="amy", email="amy@example.com", notified=1,
        created_at=now_utc() - timedelta(days=9),
    )  # fmt: skip
    _ask_show(conn, 2, days_ago=2)
    for season in (1, 2):
        downloads.land(season)
        _season(conn, season)
    # Plex gave the library no TVDB id, so only the engine can tell whose the older ask is.
    conn.execute("UPDATE media_items SET tvdb_id = NULL")
    conn.commit()
    noted = _names(tv)
    assert any(name.startswith(f"tv-{SHOW}:s1@") for name in noted)

    downloads.starting()
    assert _names(tv) <= noted
    downloads.up()
    assert _names(tv) == noted

    real = downloads.engine.title_for

    def fails(*args, **kwargs):
        if kwargs.get("tvdb_id"):
            raise EngineUnavailable("busy")
        return real(*args, **kwargs)

    monkeypatch.setattr(downloads.engine, "title_for", fails)
    assert _names(tv) <= noted


def test_with_downloads_off_a_title_not_out_is_known_by_the_engines_record(
    tv, home, conn, monkeypatch
):
    later = (now_utc().date() + timedelta(days=200)).isoformat()
    conn.execute(
        "INSERT INTO engine_movies (tmdb_id, title, added_at, release_date) VALUES (?, ?, '', ?)",
        (801, "Glass Ferry", later),
    )
    conn.execute(
        "INSERT INTO engine_series (id, tmdb_id, title, added_at) VALUES (1, 802, 'Salt Road', '')"
    )
    for season, aired in ((1, "2020-01-01"), (2, f"{later}T20:00:00+00:00")):
        conn.execute(
            "INSERT INTO engine_episodes (series_id, season_number, episode_number, air_date_utc)"
            " VALUES (1, ?, 1, ?)",
            (season, aired),
        )
    for number, title, media_type, season in (
        (801, "Glass Ferry", "movie", None),
        (802, "Salt Road", "tv", 2),
    ):
        insert_download_notification(
            conn, title=title, media_type=media_type, tmdb_id=number, season_number=season,
            username="amy", email="amy@example.com",
        )  # fmt: skip
    conn.commit()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    monkeypatch.setattr(current, "_published", [])
    answer = tv.get("app/asked").json()
    assert sorted((c["title"], c["release_date"]) for c in answer["later"]) == [
        ("Glass Ferry", later),
        ("Salt Road", later),
    ]
    assert answer["way"] == []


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
        names |= {name for c in tv.get("app/arrived").json()["ready"] for name in c["arrivals"]}
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    names |= {name for c in tv.get("app/arrived").json()["ready"] for name in c["arrivals"]}
    assert sorted(name.partition("@")[0] for name in names) == [f"tv-{SHOW}", f"tv-{SHOW}:s1"]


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


@pytest.mark.parametrize(
    ("kind", "details", "record", "home_known", "words"),
    [
        ("movie", {"release_date": 30, "home_date": 90}, 90, True, "At home from"),
        ("movie", {"release_date": 90}, 90, False, "In cinemas from"),
        ("movie", {"release_date": 30, "home_date": 90}, None, False, "At home from"),
        ("tv", {}, 90, False, "Out"),
    ],
)
def test_an_asked_title_not_out_comes_in_the_words_of_its_own_page(
    tv, home, conn, monkeypatch, kind, details, record, home_known, words
):
    def day(ahead: int) -> str:
        return (now_utc().date() + timedelta(days=ahead)).isoformat()

    told = {"title": "Glass Ferry", **{key: day(ahead) for key, ahead in details.items()}}
    monkeypatch.setattr(catalog, "held_details", lambda *_a: told)
    if kind == "movie" and record:
        row = conn.execute(
            "INSERT INTO engine_movies (tmdb_id, title, added_at, release_date)"
            " VALUES (801, 'Glass Ferry', '', ?)",
            (day(record),),
        ).lastrowid
        if home_known:
            conn.execute(
                "INSERT INTO engine_meta (key, value) VALUES (?, '1')", (f"home_release:{row}",)
            )
    elif record:
        conn.execute(
            "INSERT INTO engine_series (id, tmdb_id, title, added_at)"
            " VALUES (1, 801, 'Glass Ferry', '')"
        )
        conn.execute(
            "INSERT INTO engine_episodes (series_id, season_number, episode_number, air_date_utc)"
            " VALUES (1, 1, 1, ?)",
            (day(record),),
        )
    insert_download_notification(
        conn, title="Glass Ferry", media_type=kind, tmdb_id=801,
        season_number=1 if kind == "tv" else None, username="amy", email="amy@example.com",
    )  # fmt: skip
    conn.commit()
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    monkeypatch.setattr(current, "_published", [])

    (card,) = tv.get("app/asked").json()["later"]

    assert card["download"] is None
    assert card["comes"].startswith(f"{words}\xa0") or card["comes"].startswith(f"{words} ")
    now = tv.get(f"app/title/tmdb-{kind}-801/now").json()
    # A show's page says it of each season, on its tile, in the same words.
    if kind == "movie":
        assert card["comes"] == now["comes"]
