"""What a TV is told of what its chosen person asked for: the list under its headings, what is
ready, the light check for what arrives, and how a found title stands."""

# ruff: noqa: F811 - the fixtures shared from the TV's tests are taken as arguments

from __future__ import annotations

from datetime import timedelta

import pytest
import requests

from mediaman.domain.downloads import titles
from mediaman.domain.engine import current
from mediaman.domain.engine.api import Release, TitleKey
from mediaman.domain.engine.fake import FAILURE_CAP, FakeEngine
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
from tests.unit.web.watch.test_watch_catalog_api import _fresh_memo, tmdb  # noqa: F401 - fixtures

MOVING, LOOKING, GIVEN_UP, SOON, BOBS = 501, 502, 503, 504, 505
ARRIVED, WATCHED, BEGUN = 506, 507, 508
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


def test_with_the_engine_off_what_arrived_is_still_listed_and_the_rest_cannot_be_told(
    tv, asked, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")
    monkeypatch.setattr(current, "_published", [])
    answer = tv.get("app/asked").json()
    assert _titles(answer["ready"]) == ["Low Tide"]
    assert (answer["complete"], answer["outage"]) == (False, "unavailable")


def test_the_light_check_asks_nothing_outside_and_keeps_a_title_until_it_is_played(
    tv, asked, conn, monkeypatch
):
    def outside(*_args, **_kwargs):
        raise AssertionError("asked outside mediaman")

    monkeypatch.setattr(requests.Session, "request", outside)
    monkeypatch.setattr(PlexWatch, "__init__", outside)
    monkeypatch.setattr(titles, "built", outside)
    (card,) = tv.get("app/arrived").json()["ready"]
    assert (card["key"], card["rating_key"], bool(card["at"])) == ("movie-506", "106", True)

    _played(conn, "106", watched=False)
    conn.commit()
    assert tv.get("app/arrived").json()["ready"] == []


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
    moving, theirs = found["Paper Lanterns"]["download"], found["Paper Quarry"]["download"]
    assert (moving["percent"], moving["mine"]) == (25, True)
    assert (theirs["state"], theirs["mine"]) == ("searching", False)
    assert found["Paper Comet"]["release_date"] == later
    assert found["Paper Moth"]["evicted"] is True
    assert "release_date" not in found["Paper Moth"]
    assert found["Paper Comet"]["download"] is None
    assert (answer["outage"], "admin has to finish" in answer["setup"]) == (None, True)


def test_a_search_goes_on_where_how_its_titles_stand_cannot_be_read(tv, asked, conn, monkeypatch):
    def broken(*_args):
        raise RuntimeError("no")

    monkeypatch.setattr(titles, "built", broken)
    answer = tv.get("app/search?q=low&only=library")
    assert answer.status_code == 200
    assert _titles(answer.json()["library"]) == ["Low Tide"]
    assert answer.json()["outage"] == "unavailable"
