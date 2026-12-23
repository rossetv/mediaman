"""The Asked row while the download engine is on."""

# ruff: noqa: F811 - the fixtures shared from test_watch_asked_api are taken as arguments

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EpisodeRef, Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.library.metadata.tmdb import TmdbClient
from tests.unit.web.watch.test_watch_asked_api import (  # noqa: F401 - fixtures
    NOW,
    _ask,
    _audit,
    _body,
    _film,
    _fresh,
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


def _episode_release() -> Release:
    return Release(
        key=SHOW,
        guid="s1",
        indexer_id=1,
        indexer="Indexer A",
        name="Salt.Road.S01E01.1080p.WEB-DL-s1",
        quality="WEBDL-1080p",
        size_bytes=1_000,
        age_days=2,
        episodes=(EpisodeRef(1, 1),),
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
