"""Stop on the TV: a person takes back their own request of a title, and nobody else's."""

# ruff: noqa: F811 - the fixtures shared from the other TV tests are taken as arguments

from __future__ import annotations

from datetime import date

import pytest

from mediaman.domain.downloads import titles
from mediaman.domain.engine import current
from mediaman.domain.engine.api import Release, TitleKey, TitleStatus
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.media_actions import withdraw
from mediaman.shared.time import now_utc
from mediaman.web.routes import downloads_act
from tests.unit.web.test_tv_app_routes import (  # noqa: F401 - fixtures
    _DUNE,
    amy,
    app,
    bob,
    clock,
    device_app,
    fresh_requests,
    home,
    lookups,
    person,
    plex,
    tv,
)

FILM = TitleKey("movie", _DUNE["tmdb_id"])
_NOW = f"app/title/tmdb-movie-{_DUNE['tmdb_id']}/now"
_ROW = f"movie-{_DUNE['tmdb_id']}"


@pytest.fixture
def engine(monkeypatch):
    fake = FakeEngine(now=now_utc())
    fake.know_movie(FILM.tmdb_id, "Dune", year=2021)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _ask(tv, conn, who: str) -> None:
    tv.choose(conn, who)
    assert tv.post("app/request", _DUNE).status_code < 500
    titles.forget_built()


def _wanted(engine) -> bool:
    found = engine.states([FILM]).get(FILM)
    return found is not None and found.status is not TitleStatus.NOT_WANTED


def _mail_owed(conn) -> list[str]:
    rows = conn.execute("SELECT username FROM download_notifications WHERE notified != 1")
    return sorted(row[0] for row in rows)


def _stop(tv):
    titles.forget_built()
    return tv.post("app/stop", {"key": _ROW})


def test_a_persons_own_request_is_taken_back_once_with_its_mail(tv, home, conn, engine):
    _ask(tv, conn, "amy")
    assert tv.get(_NOW).json()["stop"] == _ROW
    assert _mail_owed(conn) == ["amy"]

    answer = _stop(tv)

    assert (answer.status_code, answer.json()["outcome"]) == (200, "stopped")
    assert not _wanted(engine) and _mail_owed(conn) == []
    now = tv.get(_NOW).json()
    assert (now["item"], now["stop"]) == (None, None)
    assert _stop(tv).status_code == 404


def test_a_stop_from_the_tv_waits_its_turn_with_the_webs_presses(
    tv, home, conn, engine, monkeypatch
):
    held = []
    monkeypatch.setattr(
        withdraw,
        "withdraw",
        lambda *args: held.append(downloads_act._PRESS_LOCK.locked()) or "gone",
    )
    _ask(tv, conn, "amy")

    _stop(tv)

    assert held == [True]


def test_a_title_somebody_else_asked_for_too_goes_on_for_them(tv, home, conn, engine):
    _ask(tv, conn, "bob")
    _ask(tv, conn, "amy")

    assert _stop(tv).json()["outcome"] == "shared"

    assert _wanted(engine) and _mail_owed(conn) == ["bob"]
    assert tv.get(_NOW).json()["stop"] is None
    assert _stop(tv).status_code == 404
    assert _wanted(engine) and _mail_owed(conn) == ["bob"]


def test_somebody_elses_request_offers_no_stop_and_cannot_be_taken(tv, home, conn, engine):
    _ask(tv, conn, "bob")
    tv.choose(conn, "amy")

    now = tv.get(_NOW).json()
    assert now["item"] is not None and now["stop"] is None
    assert _stop(tv).status_code == 404
    assert _wanted(engine) and _mail_owed(conn) == ["bob"]


def test_a_film_that_has_just_arrived_is_not_stopped_and_keeps_its_file(tv, home, conn, engine):
    _ask(tv, conn, "amy")
    release = Release(
        key=FILM,
        guid="d1",
        indexer_id=1,
        indexer="Indexer A",
        name="Dune.2021.1080p.WEB-DL-d1",
        quality="WEBDL-1080p",
        size_bytes=4_000,
        age_days=2,
    )
    engine.offer(release)
    engine.finish(engine.grab(release))
    titles.forget_built()

    assert tv.get(_NOW).json()["stop"] is None
    assert _stop(tv).status_code in (404, 409)
    assert engine.files_of(FILM) and _mail_owed(conn) == ["amy"]


def test_one_stop_takes_back_every_season_of_a_show_the_person_asked_for(tv, home, conn, engine):
    aired = [date(2020, 1, 1)] * 2
    engine.know_show(601, "Harbour Lights", tvdb_id=9601, seasons={1: aired, 2: aired})
    tv.choose(conn, "amy")
    show = {"media_type": "tv", "tmdb_id": 601, "title": "Harbour Lights"}
    assert tv.post("app/request", show).status_code == 200
    titles.forget_built()
    now = tv.get("app/title/tmdb-tv-601/now").json()
    assert now["stop"] == "tv-601"

    assert tv.post("app/stop", {"key": now["stop"]}).json()["outcome"] == "stopped"

    found = engine.states([TitleKey("tv", 601)]).get(TitleKey("tv", 601))
    assert found is None or found.status is TitleStatus.NOT_WANTED
    after = tv.get("app/title/tmdb-tv-601/now").json()
    assert after["stop"] is None and [s["part"] for s in after["seasons"]] == [None, None]


@pytest.mark.parametrize("others", [[], ["bob"]], ids=["nobody else", "somebody else waits"])
def test_a_title_asked_for_again_straight_after_a_stop_is_taken(tv, home, conn, engine, others):
    for who in [*others, "amy"]:
        _ask(tv, conn, who)
    _stop(tv)
    titles.forget_built()

    answer = tv.post("app/request", _DUNE)

    # With somebody else waiting, the person joins them: theirs again all the same.
    said = "already_asked" if others else "queued"
    assert (answer.status_code, answer.json()["outcome"]) == (200, said)
    titles.forget_built()
    assert _wanted(engine) and _mail_owed(conn) == sorted([*others, "amy"])
    assert tv.get(_NOW).json()["stop"] == _ROW
