"""A title somebody waits for reads the same wherever it is told: how far it is, and, of one not
out to watch at home, the day it is."""

# ruff: noqa: F811 - the fixtures shared from test_states_agree are taken as arguments

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from mediaman.domain.downloads import request_updates, requested, titles
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.library import catalog
from mediaman.shared.time import now_utc
from tests.helpers.factories import insert_download_notification
from tests.unit.web.test_states_agree import (  # noqa: F401 - fixtures
    _fresh_memo,
    amy,
    app,
    bob,
    clock,
    device_app,
    fake,
    home,
    lookups,
    pages,
    person,
    plex,
    tmdb,
    tv,
)

KEY = "0123456789abcdef" * 4
SHOW, FILM = TitleKey("tv", 621), TitleKey("movie", 521)


def _grab(fake, key, *episodes) -> str:
    release = Release(
        key, f"g{len(fake.queue())}-{episodes}", 1, "Indexer A", f"R.{episodes}", "WEBDL-1080p",
        1_000, 1, episodes=tuple(EpisodeRef(*e) for e in episodes),
    )  # fmt: skip
    fake.offer(release)
    return fake.grab(release)


def _ask(conn, key: TitleKey) -> None:
    at = now_utc() - timedelta(hours=1)
    requested.record(conn, "amy", key.kind, key.tmdb_id, at)
    insert_download_notification(
        conn, title="Made up", tmdb_id=key.tmdb_id, username="amy", email="a@example.com",
        created_at=at, media_type=key.kind, service="sonarr" if key.kind == "tv" else "radarr",
    )  # fmt: skip
    conn.commit()


def _glance(conn) -> tuple[dict, dict]:
    """amy's row and home-row entry of the one title they wait for."""
    titles.forget_built()
    told = titles.glance(conn, KEY, "amy", admin=False)
    (row,), (own,) = told["rows"], told["own"]
    return row, own


def _percents(conn, pages) -> dict[str, int]:
    row, own = _glance(conn)
    found = titles.built(conn, KEY)
    page = pages("amy").get(f"/api/watch/title/tmdb-tv-{SHOW.tmdb_id}/now").json()
    (season,) = [s for s in page["seasons"] if s["number"] == 2]
    (card,) = pages("amy").get("/api/watch/asked").json()["items"]
    name = f"tv-{SHOW.tmdb_id}"
    return {
        "row": row["percent"],
        "home row": own["percent"],
        "title": page["item"]["percent"],
        "title's season": season["part"]["percent"],
        "status of the season": titles.season(conn, KEY, found, name, 2)["percent"],
        "card": card["download_pct"],
    }


def test_how_far_a_season_is_leaves_out_the_season_that_is_in(conn, fake, pages, tmdb):
    past = now_utc().date() - timedelta(days=30)
    fake.know_show(
        SHOW.tmdb_id, "Small Hours", tvdb_id=9721, seasons={1: [past] * 3, 2: [past] * 3}
    )
    tmdb.detail[SHOW.tmdb_id] = {"id": SHOW.tmdb_id, "name": "Small Hours"}
    fake.add_title(SHOW)
    _ask(conn, SHOW)
    fake.finish(_grab(fake, SHOW, (1, 1), (1, 2), (1, 3)))
    two = _grab(fake, SHOW, (2, 1), (2, 2))
    fake.progress(two, 500, bytes_per_second=1)
    three = _grab(fake, SHOW, (2, 3))

    before = _percents(conn, pages)
    fake.finish(two)
    fake.progress(three, 1_000, bytes_per_second=1)
    after = _percents(conn, pages)

    assert before == dict.fromkeys(before, 33)
    assert after == dict.fromkeys(after, 66)


def test_a_film_not_out_at_home_is_later_everywhere_until_its_day(
    conn, fake, pages, tmdb, monkeypatch
):
    day = now_utc().date() + timedelta(days=500)
    fake.know_movie(FILM.tmdb_id, "Far Lantern", year=day.year, release_date=day)
    tmdb.detail[FILM.tmdb_id] = {"id": FILM.tmdb_id, "title": "Far Lantern"}
    fake.add_title(FILM)
    _ask(conn, FILM)
    fake.searched(FILM)

    row, own = _glance(conn)
    now = pages("amy").get(f"/api/watch/title/tmdb-movie-{FILM.tmdb_id}/now").json()
    says = catalog.download_view().says("movie", FILM.tmdb_id)

    assert (row["state"], row["out"], row["next_look"], row["look"]) == (
        "later",
        day.isoformat(),
        None,
        False,
    )
    assert (own["state"], own["out"], own["next_look"]) == ("later", day.isoformat(), None)
    assert (now["item"]["state"], now["item"].get("next_look"), now["airs"]) == (
        "coming",
        None,
        day.isoformat(),
    )
    # Short on the card, long where there is room, of one day.
    assert says["text"].startswith(f"Cinema {day.day}\xa0")
    assert says["text"].endswith(str(day.year))
    long = says["text"].replace("Cinema ", "In cinemas from ")
    assert [row["comes"], own["comes"], now["comes"]] == [long] * 3
    # No mail says it was not found.
    assert request_updates.sought(fake, now_utc().date()) == []

    tracked = fake._titles[FILM]
    tracked.title = replace(tracked.title, release_date=now_utc().date())

    row, _ = _glance(conn)
    assert (row["state"], row["none"], row["out"]) == ("looking", "", None)
    (seen,) = titles.glance(conn, KEY, "amy", admin=True)["rows"]
    assert (seen["state"], seen["none"]) == ("looking", "nothing")
    assert [s.key for s in request_updates.sought(fake, now_utc().date())] == [FILM]


def test_a_film_of_this_year_with_no_day_known_is_later_with_none(conn, fake, pages):
    fake.know_movie(FILM.tmdb_id, "Far Lantern", year=now_utc().year + 1)
    fake.add_title(FILM)
    _ask(conn, FILM)
    fake.searched(FILM)

    row, own = _glance(conn)

    assert (row["state"], row["out"], own["state"]) == ("later", None, "later")
