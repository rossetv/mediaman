"""The card of a title that is not out yet says when it is, in the words of its own page."""

# ruff: noqa: F811 - the fixtures shared from test_states_agree are taken as arguments

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediaman.domain.downloads import card_words
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.library import store
from mediaman.domain.library import catalog
from mediaman.domain.library.catalog import _discover
from mediaman.shared.time import now_utc
from mediaman.web.routes.watch import title_now
from tests.helpers.node_batch import run_node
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

FILM, SHOW = TitleKey("movie", 511), TitleKey("tv", 611)
PAGE = Path(__file__).parent / "js" / "title_words_harness.js"


@pytest.mark.parametrize(
    ("key", "home", "named"),
    [(FILM, False, "Cinema "), (FILM, True, "Home "), (SHOW, False, "Out ")],
    ids=["film", "film-at-home", "show"],
)
def test_the_card_of_a_title_not_out_yet_says_when_in_the_short_words_of_its_page(
    conn, fake, tmdb, pages, monkeypatch, key, home, named
):
    # Until setup is finished every page says that nothing is looked for yet.
    for module in (card_words, title_now):
        monkeypatch.setattr(module, "setup_note", lambda *_a, **_k: None)
    day = now_utc().date() + timedelta(days=40)
    if key.kind == "movie":
        fake.know_movie(key.tmdb_id, "Far Lantern", year=now_utc().year + 1, release_date=day)
    else:
        fake.know_show(key.tmdb_id, "Far Lantern", tvdb_id=9711, seasons={1: [day]})
    tmdb.detail[key.tmdb_id] = {"id": key.tmdb_id, "title": "Far Lantern", "name": "Far Lantern"}
    fake.add_title(key)
    if home:
        movie = store.add_movie(conn, tmdb_id=key.tmdb_id, title="Far Lantern", now="2026-01-01")
        conn.execute("INSERT INTO engine_meta VALUES (?, '1')", (f"home_release:{movie}",))
    conn.commit()
    ref = f"tmdb-{key.kind}-{key.tmdb_id}"
    d = pages("amy").get(f"/api/watch/title/{ref}").json()
    ran = run_node(PAGE, json.dumps([["stand", d, d["now"], False]]))
    assert ran.returncode == 0, ran.stderr

    says = catalog.download_view().says(key.kind, key.tmdb_id)

    stand = json.loads(ran.stdout)[0]
    assert says is not None and says["text"] == stand.get("badge", stand["text"])
    assert says["text"].startswith(f"{named}{day.day}\xa0")
    long = {"Cinema ": "In cinemas from ", "Home ": "At home from ", "Out ": "Out "}[named]
    assert stand["text"] == says["text"].replace(named, long)
    search = catalog.tmdb_card(
        {"id": key.tmdb_id, "media_type": key.kind, "release_date": day.isoformat()}
        if key.kind == "movie"
        else {"id": key.tmdb_id, "media_type": "tv", "first_air_date": day.isoformat()},
        catalog.LibraryIndex(),
        catalog.download_view(),
    )
    # The cached details of a title with a home date are what tell the search of it.
    assert search is not None
    cinema = "In cinemas from " if key.kind == "movie" else "Out "
    assert search["comes"] == says["text"].replace(named, cinema)


def test_the_card_of_a_film_still_in_cinemas_says_when_it_is_at_home(monkeypatch):
    out, home = now_utc().date() - timedelta(days=20), now_utc().date() + timedelta(days=40)
    monkeypatch.setattr(
        _discover, "held_details", lambda *_a: {"home_date": home.isoformat(), "poster_url": None}
    )

    card = catalog.tmdb_card(
        {"id": FILM.tmdb_id, "media_type": "movie", "release_date": out.isoformat()},
        catalog.LibraryIndex(),
        catalog.download_view(),
    )

    assert card is not None
    assert card["comes"] == card_words.date_words("movie", home, at_home=True)
    assert card["release_date"] == home.isoformat()


@pytest.mark.parametrize(
    ("held", "state"),
    [("movie-9", None), (None, "in_library")],
    ids=["listed", "downloaded-not-yet-listed"],
)
def test_the_card_of_a_film_already_in_the_library_names_no_home_date(monkeypatch, held, state):
    out, home = now_utc().date() - timedelta(days=20), now_utc().date() + timedelta(days=40)
    monkeypatch.setattr(
        _discover, "held_details", lambda *_a: {"home_date": home.isoformat(), "poster_url": None}
    )
    view = SimpleNamespace(state=lambda *_a: (state, None), says=lambda *_a, **_k: None)

    card = catalog.tmdb_card(
        {"id": FILM.tmdb_id, "media_type": "movie", "release_date": out.isoformat()},
        catalog.LibraryIndex(),
        view,
        held,
    )

    assert card is not None
    assert "comes" not in card and "release_date" not in card


@pytest.mark.parametrize(
    ("after", "with_year"),
    [(0, False), (300, False), (360, True), (-1, True)],
    ids=["today", "within-eleven-months", "beyond", "gone-by"],
)
def test_a_date_has_its_year_only_where_it_would_be_another_day_without(after, with_year):
    day = now_utc().date() + timedelta(days=after)

    said = card_words.date_words("movie", day.isoformat(), at_home=True)

    assert said.endswith(f"\xa0{day.year}") == with_year
    assert card_words.date_words("show", None, at_home=False) == "Not out yet"
