"""The Asked row while the download engine is on."""

# ruff: noqa: F811 - the fixtures shared from test_watch_asked_api are taken as arguments

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.downloads import titles
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.library.catalog import clear_library_index, library_index
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.web.repository import asked
from mediaman.web.repository import watch_library as lib
from tests.helpers.fake_engine import FakeEngine
from tests.unit.web.watch.test_watch_asked_api import (  # noqa: F401 - fixtures
    ADDRESS,
    NOW,
    _ask,
    _audit,
    _body,
    _film,
    _fresh,
    _played,
    _season,
    aoife,
    client_of,
    engine,
)

FILM = TitleKey("movie", 501)
SHOW = TitleKey("tv", 601)


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [None])


@pytest.fixture
def fake(monkeypatch):
    engine = FakeEngine(now=NOW)
    engine.know_movie(FILM.tmdb_id, "Paper Lanterns", year=2024)
    past, soon = NOW.date() - timedelta(days=30), NOW.date() + timedelta(days=9)
    engine.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [past], 2: [soon]})
    monkeypatch.setattr(current, "_published", [engine])
    return engine


def _film_release() -> Release:
    return Release(
        key=FILM,
        guid="f1",
        indexer_id=1,
        indexer="Indexer A",
        name="Paper.Lanterns.2024.1080p.WEB-DL-f1",
        quality="WEBDL-1080p",
        size_bytes=4_000,
        age_days=2,
        episodes=(),
    )


def _episode_release(number: int = 1) -> Release:
    return Release(
        key=SHOW,
        guid=f"s{number}",
        indexer_id=1,
        indexer="Indexer A",
        name=f"Salt.Road.S01E0{number}.1080p.WEB-DL-s1",
        quality="WEBDL-1080p",
        size_bytes=1_000,
        age_days=2,
        episodes=(EpisodeRef(1, number),),
    )


def _by_title(client) -> dict[str, dict]:
    return {i["title"]: i for i in _body(client)["items"]}


def test_a_film_the_engine_downloads_shows_downloading(conn, aoife, fake):
    _ask(conn, "Paper Lanterns", FILM.tmdb_id)
    fake.add_title(FILM)
    fake.offer(_film_release())
    fake.progress(fake.grab(_film_release()), 1_000)
    card = _by_title(aoife)["Paper Lanterns"]
    assert (card["state"], card["download_state"]) == ("downloading", "downloading")


def test_a_season_asked_by_its_tvdb_id_that_has_not_aired_is_coming(conn, aoife, fake):
    _ask(conn, "Salt Road", tvdb_id=9701, season_number=2)
    fake.add_title(SHOW, frozenset({2}))
    card = _by_title(aoife)["Salt Road"]
    assert card["state"] == "coming"
    assert card["release_date"] == (NOW.date() + timedelta(days=9)).isoformat()


@pytest.mark.parametrize("days", [500, None], ids=["over-a-year-off", "no-date"])
def test_a_film_far_off_or_without_a_date_is_coming_and_not_queued(conn, aoife, fake, days):
    day = NOW.date() + timedelta(days=days) if days else None
    fake.know_movie(777, "Far Lantern", year=NOW.year + 2, release_date=day)
    _ask(conn, "Far Lantern", tmdb_id=777, media_type="movie")
    fake.add_title(TitleKey("movie", 777))

    card = _by_title(aoife)["Far Lantern"]

    assert card["state"] == "coming"
    assert card["release_date"] == (day.isoformat() if day else None)
    assert card["comes"].startswith(f"In cinemas from {day.day}\xa0" if day else "Not out yet")


@pytest.mark.parametrize("found_nothing", [False, True], ids=["never searched", "found nothing"])
def test_a_title_still_looked_for_says_what_every_other_page_says_of_it(
    conn, aoife, fake, monkeypatch, found_nothing
):
    from mediaman.domain.downloads import card_words

    monkeypatch.setattr(card_words, "setup_note", lambda *_: "")
    _ask(conn, "Paper Lanterns", tmdb_id=FILM.tmdb_id, media_type="movie")
    fake.add_title(FILM)
    if found_nothing:
        fake.searched(FILM)

    card = _by_title(aoife)["Paper Lanterns"]

    assert card["state"] == "queued"
    assert card["says"] == card_words.of_titles(conn)["movie-501"]["text"]
    assert card["says"] == ("Still looking" if found_nothing else "Finding it…")


def test_a_title_asked_for_by_name_alone_shows_as_asked_for(conn, aoife, fake):
    _ask(conn, "Lantern Keepers", media_type="movie")
    assert _by_title(aoife)["Lantern Keepers"]["state"] == "queued"


def test_a_title_asked_for_by_name_alone_holds_no_place_in_the_home_count(
    conn, aoife, fake, monkeypatch
):
    from mediaman.domain.library import catalog
    from mediaman.web.repository import asked
    from mediaman.web.repository import watch_library as lib

    _ask(conn, "Lantern Keepers", media_type="movie")
    assert _by_title(aoife)["Lantern Keepers"]["state"] == "queued"
    catalog.clear_library_index()
    index = catalog.library_index(conn, None, ["1"], lib.library_movies, lib.library_shows)
    assert asked.has_any(conn, "aoife", ["1"], index) is False


def test_while_the_engine_starts_nothing_on_its_way_is_shown_and_the_row_is_incomplete(
    conn, aoife, monkeypatch
):
    monkeypatch.setattr(current, "_published", [None])
    _ask(conn, "Paper Lanterns", FILM.tmdb_id)
    body = _body(aoife)
    assert body["items"] == []
    assert body["complete"] is False


def test_a_season_the_engine_just_imported_whole_is_arriving(conn, aoife, fake):
    _ask(conn, "Salt Road", tvdb_id=9701, season_number=1)
    fake.add_title(SHOW, frozenset({1}))
    release = _episode_release()
    fake.offer(release)
    fake.finish(fake.grab(release))
    # There, and not yet in Plex's library.
    assert _by_title(aoife)["Salt Road"]["state"] == "arriving"


def test_a_film_whose_download_will_not_import_stays_on_the_row(conn, aoife, fake):
    _ask(conn, "Paper Lanterns", FILM.tmdb_id)
    fake.add_title(FILM)
    fake.offer(_film_release())
    fake.hold(fake.grab(_film_release()), "No files to import")

    card = _by_title(aoife)["Paper Lanterns"]

    assert (card["state"], card["download_state"]) == ("downloading", "needs_attention")


@pytest.mark.parametrize(
    ("stopped", "state", "note"),
    [
        ((2, 3), "ready", "1 of 3 episodes is ready"),
        # One stopped and one still to come: the mail does not call it ready yet.
        ((3,), "queued", None),
    ],
    ids=["nothing-more-coming", "more-coming"],
)
def test_a_partly_stopped_season_is_never_ready_without_how_many_episodes_are(
    conn, aoife, fake, stopped, state, note
):
    show = TitleKey("tv", 700)
    fake.know_show(
        700, "Harbour Lights", tvdb_id=7000, seasons={1: [NOW.date() - timedelta(9)] * 3}
    )
    fake.add_title(show)
    first = Release(
        show, "e1", 1, "Indexer A", "e1", "WEBDL-1080p", 100, 1, episodes=(EpisodeRef(1, 1),)
    )
    fake.offer(first)
    fake.finish(fake.grab(first))
    fake.set_episodes_wanted(show, frozenset(EpisodeRef(1, n) for n in stopped), False)
    _season(conn, "s1", "show1", 1, "Harbour Lights", 7000, episodes=("e1",))
    _ask(conn, "Harbour Lights", 700, tvdb_id=7000, season_number=1)

    card = _by_title(aoife)["Harbour Lights"]

    assert (card["state"], card.get("ready_note")) == (state, note)


@pytest.mark.parametrize("season", [1, None], ids=["season", "whole-show"])
@pytest.mark.parametrize(
    ("of_the_rest", "said"),
    [
        ("searched for", ("queued", None)),
        ("downloading", ("downloading", "downloading")),
        ("held", ("downloading", "needs_attention")),
        ("in", ("ready", None)),
    ],
    ids=["searched-for", "downloading", "held", "all-in"],
)
def test_with_some_episodes_to_watch_and_more_coming_the_row_says_how_the_rest_stands(
    conn, aoife, fake, season, of_the_rest, said
):
    show = TitleKey("tv", 700)
    fake.know_show(
        700, "Harbour Lights", tvdb_id=7000, seasons={1: [NOW.date() - timedelta(9)] * 2}
    )
    fake.add_title(show)
    for n in (1, 2):
        release = Release(
            show, f"e{n}", 1, "Indexer A", f"e{n}", "WEBDL-1080p", 100, 1,
            episodes=(EpisodeRef(1, n),),
        )  # fmt: skip
        if n == 2 and of_the_rest == "searched for":
            break
        fake.offer(release)
        ref = fake.grab(release)
        if n == 1 or of_the_rest == "in":
            fake.finish(ref)
        elif of_the_rest == "held":
            fake.hold(ref, "NZBGet did not unpack this download")
        else:
            fake.progress(ref, 40)
    _season(conn, "s1", "show1", 1, "Harbour Lights", 7000, episodes=("e1",))
    _ask(conn, "Harbour Lights", 700, tvdb_id=7000, season_number=season)

    card = _by_title(aoife)["Harbour Lights"]

    assert (card["state"], card["download_state"]) == said
    assert card["held_ref"] == "show-show1"


def test_a_show_just_asked_for_again_stands_first_with_the_percent_downloads_gives(
    conn, aoife, fake, monkeypatch
):
    monkeypatch.setattr(TmdbClient, "from_db", classmethod(lambda *_a, **_k: None))
    _film(conn, "1", "Paper Lanterns", FILM.tmdb_id, added=NOW - timedelta(hours=1))
    _ask(conn, "Paper Lanterns", FILM.tmdb_id, at=NOW - timedelta(days=2))
    # Asked for, stopped, and asked for again: the second ask is held by the audit log alone.
    asked_at = NOW - timedelta(minutes=2)
    _ask(conn, "Salt Road", SHOW.tmdb_id, tvdb_id=9701, season_number=1, at=asked_at, notified=0)
    _audit(conn, "tvdb:9701:s1", at=NOW, detail="Added season 1 of 'Salt Road' by aoife")
    fake.add_title(SHOW, frozenset({1}))
    release = _episode_release()
    fake.offer(release)
    fake.progress(fake.grab(release), 750)

    first = _body(aoife)["items"][0]
    (listed,) = [
        i for i in aoife.get("/api/downloads").json()["items"] if i["key"] == f"tv-{SHOW.tmdb_id}"
    ]
    assert (first["title"], first["state"]) == ("Salt Road", "downloading")
    assert first["download_pct"] == listed["percent"] == 25


def test_a_season_cancelled_half_way_is_ready_with_what_is_there_and_nothing_more_is_coming(
    conn, client_of, monkeypatch
):
    monkeypatch.setattr(TmdbClient, "from_db", classmethod(lambda *_a, **_k: None))
    fake = FakeEngine(now=NOW)
    past = NOW.date() - timedelta(days=30)
    fake.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [past] * 6})
    monkeypatch.setattr(current, "_published", [fake])
    admin = client_of("aoife", "admin", email=ADDRESS)
    _ask(conn, "Salt Road", SHOW.tmdb_id, tvdb_id=9701, season_number=1, notified=0)
    fake.add_title(SHOW, frozenset({1}))
    for number in range(1, 7):
        release = _episode_release(number)
        fake.offer(release)
        ref = fake.grab(release)
        if number <= 3:
            fake.finish(ref)
        else:
            fake.progress(ref, 500, bytes_per_second=1)
    _season(conn, "8101", "81", 1, "Salt Road", 9701, episodes=("e1", "e2", "e3"))
    conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = '8101'", (SHOW.tmdb_id,))
    conn.commit()
    clear_library_index()
    assert admin.get("/api/downloads/strip").json()["rows"]

    shown = [[1, n] for n in range(1, 7)]
    said = admin.post("/api/downloads/tv-601/stop", json={"seasons": [1], "episodes": shown})

    assert said.json()["arrived"] == 3
    # Right after the press, and with the next build.
    for _ in range(2):
        strip = admin.get("/api/downloads/strip").json()
        assert strip["rows"] == []
        (card,) = _body(admin)["items"]
        assert (card["state"], card["download_state"]) == ("ready", None)
        assert card["play"]
        (own,) = [o for o in strip["own"] if o["key"] == "tv-601"] or [None]
        assert own is None or (own["state"], own["fill"]) == ("ready", 100)
        assert [q for q in fake.queue() if q.key == SHOW] == []
        titles.forget_built()


def _held_and_drawn(conn, client, above: set[str]) -> tuple[bool, list[tuple[str, str]]]:
    """Whether the page holds a place for the row, and what the browser then draws in it where
    *above* only just arrived: it leaves out those of them that are there (watch/asked.js)."""
    clear_library_index()
    index = library_index(conn, None, ["1"], lib.library_movies, lib.library_shows)
    held = asked.has_any(conn, "aoife", ["1"], index, above, True)
    answer = client.get("/api/watch/asked", params={"arrived": sorted(above)})
    drawn = [
        (i["held_ref"], i["state"])
        for i in answer.json()["items"]
        if i["held_ref"] not in above or i["state"] != "ready"
    ]
    return held, drawn


@pytest.mark.parametrize("seasons", [[2], [1, 2]], ids=["one-ask", "two-asks"])
def test_a_show_that_just_arrived_stands_in_the_row_by_its_season_still_to_come(
    conn, aoife, fake, seasons
):
    _season(conn, "501", "500", 1, "Salt Road", 9701)
    fake.add_title(SHOW, frozenset(seasons))
    if 1 in seasons:
        fake.offer(_episode_release())
        fake.finish(fake.grab(_episode_release()))
    for season in seasons:
        _ask(conn, "Salt Road", tvdb_id=9701, season_number=season, notified=0)

    assert _held_and_drawn(conn, aoife, {"show-500"}) == (True, [("show-500", "coming")])


def test_the_row_goes_by_what_the_page_shows_as_arrived_whatever_the_record_has_in_progress(
    conn, aoife, fake
):
    _season(conn, "501", "500", 1, "Salt Road", 9701)
    # Half played as recorded, which the page may not show: Plex may no longer have it.
    _season(conn, "901", "900", 1, "Other Show", 9801)
    _played(conn, "e1", position=600, show="900")
    fake.add_title(SHOW, frozenset({1, 2}))
    fake.offer(_episode_release())
    fake.finish(fake.grab(_episode_release()))
    for season in (1, 2):
        _ask(conn, "Salt Road", tvdb_id=9701, season_number=season, notified=0)

    assert _held_and_drawn(conn, aoife, {"show-500"}) == (True, [("show-500", "coming")])


def test_a_place_is_held_for_a_season_of_a_show_that_just_arrived_while_more_of_it_comes(
    conn, aoife, fake
):
    past = NOW.date() - timedelta(days=30)
    fake.know_show(SHOW.tmdb_id, "Salt Road", tvdb_id=9701, seasons={1: [past, past]})
    fake.add_title(SHOW, frozenset({1}))
    fake.offer(_episode_release(2))
    fake.progress(fake.grab(_episode_release(2)), 100)
    _season(conn, "501", "500", 1, "Salt Road", 9701, episodes=("e1",))
    _ask(conn, "Salt Road", tvdb_id=9701, season_number=1)
    # What it is doing is known only once the row has been loaded.
    _body(aoife)

    assert _held_and_drawn(conn, aoife, {"show-500"}) == (True, [("show-500", "downloading")])


def test_a_film_only_in_a_library_not_ticked_has_no_card_and_no_place(conn, aoife, fake):
    fake.add_title(FILM)
    fake.offer(_film_release())
    fake.finish(fake.grab(_film_release()))
    _film(conn, "900", "Paper Lanterns", FILM.tmdb_id, library=2)
    _ask(conn, "Paper Lanterns", FILM.tmdb_id, notified=0)

    assert _held_and_drawn(conn, aoife, set()) == (False, [])
