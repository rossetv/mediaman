"""Titles posted under their original name, or marked with the country they come from."""

from __future__ import annotations

import re
from unittest.mock import MagicMock

import pytest

from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.decide.whose import whose_name
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.metadata.tmdb import TmdbMetadataClient
from mediaman.domain.engine.release.parse_tv import parse_series

from .everyday_home import Home, Indexer, post


class Literal(Indexer):
    """Finds nothing by id, and by words only the posts that hold each of them."""

    def search(self, *_args, ids=None, query=None, **_kwargs):
        if ids or not query:
            return []
        self.queries.append(query)
        asked = set(query.casefold().split())
        return [i for i in self._posted() if asked <= set(re.split(r"[.\-]", i.title.casefold()))]


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


def _literal(home: Home, *names: str) -> list[str]:
    """An indexer of those posts; returns the words it is asked for, as they come."""
    indexer = home.indexer(*map(post, names))
    indexer.__class__, indexer.queries = Literal, []
    return indexer.queries


def _told(home: Home, kind: str, title_id: int, record: dict) -> None:
    """Keep the other names TMDB's *record* of the title gives, as a refresh does."""
    http = MagicMock()
    http.get.return_value.json.return_value = record
    client = TmdbMetadataClient("token", http=http)
    info = client.movie(1) if kind == "movie" else client.series(1)
    for alt in info.alt_titles:
        store.add_alias(home.conn, kind, title_id, alt.title, alt.source)
    home.conn.commit()


def _french_film(home: Home) -> Unit:
    film = home.film("The Silent Orchard")
    record = {"title": "The Silent Orchard", "original_title": "Le Verger Muet"}
    _told(home, "movie", film.title_id, record)
    return film


def test_a_film_posted_under_its_original_title_alone_is_asked_for_by_it(home):
    release = "Le.Verger.Muet.2019.1080p.WEB-DL.H264-GRP"
    queries = _literal(home, release)

    home.press(_french_film(home))

    assert home.client.sent == [release]
    assert queries == ["The Silent Orchard 2019", "Le Verger Muet 2019"]


def test_the_original_title_is_not_asked_for_where_the_own_title_has_a_copy(home):
    release = "The.Silent.Orchard.2019.1080p.WEB-DL.H264-GRP"
    queries = _literal(home, release, "Le.Verger.Muet.2019.1080p.WEB-DL.H264-GRP")

    home.press(_french_film(home))

    assert home.client.sent == [release]
    assert queries == ["The Silent Orchard 2019"]


def _show(home: Home, country: str) -> int:
    show = home.show()
    _told(home, "series", show, {"name": "Example Show", "origin_country": [country]})
    return show


def _episode(mark: str) -> str:
    return f"Example.Show{mark}.S01E01.1080p.WEB-DL.H264-GRP"


def test_a_british_show_takes_a_post_marked_uk(home):
    home.indexer(post(_episode(".UK")))

    home.press(Unit("tv", _show(home, "GB")))

    assert home.client.sent == [_episode(".UK")]


def test_a_british_show_refuses_a_post_marked_us(home):
    home.indexer(post(_episode(".US")))

    home.press(Unit("tv", _show(home, "GB")))

    assert home.client.sent == []


def test_an_american_show_takes_a_post_marked_us(home):
    home.indexer(post(_episode(".US")))

    home.press(Unit("tv", _show(home, "US")))

    assert home.client.sent == [_episode(".US")]


def test_the_word_us_is_not_taken_for_the_american_mark(home):
    home.indexer(post(_episode(".Us")))

    home.press(Unit("tv", _show(home, "US")))

    assert home.client.sent == []


def test_the_mark_is_never_asked_for(home):
    queries = _literal(home)

    home.press(Unit("tv", _show(home, "GB")))

    assert queries
    assert not [q for q in queries if "uk" in q.casefold().split()]


def test_an_unmarked_post_stays_as_good_beside_an_american_show_of_the_name(home):
    home.indexer(post(_episode("")))
    ours, theirs = home.show(), home.show()
    namesakes.link(home.conn)

    def judged():
        show = namesakes.load_show(home.conn, ours)
        other = namesakes.load_show(home.conn, theirs)
        name = parse_series(_episode("").replace(".WEB-DL", ""), "standard")
        found = whose_name(name, show, [(1, 1)], (other,))
        return found.says, found.titled, found.sign, len(found.among)

    before = judged()
    for show, country in ((ours, "GB"), (theirs, "US")):
        _told(home, "series", show, {"name": "Example Show", "origin_country": [country]})
    namesakes.link(home.conn)

    assert judged() == before
    home.press(Unit("tv", ours))
    assert home.client.sent == [_episode("")]
