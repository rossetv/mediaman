"""Titles with punctuation, asked of an indexer that knows no id and matches words as written."""

from __future__ import annotations

import re

import pytest

from mediaman.domain.engine.decide.types import Unit

from .everyday_home import Home, Indexer, post


class Literal(Indexer):
    """Finds nothing by id, and by words only the posts that hold each of them."""

    def search(self, *_args, ids=None, query=None, **_kwargs):
        if ids or not query:
            return []
        asked = set(query.casefold().split())
        return [i for i in self._posted() if asked <= set(re.split(r"[.\-]", i.title.casefold()))]


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


def _literal(home: Home, name: str) -> None:
    home.indexer(post(name)).__class__ = Literal


def test_a_film_with_an_apostrophe_is_found_by_its_words(home):
    release = "The.Keepers.Lamp.2019.1080p.WEB-DL.H264-GRP"
    _literal(home, release)

    home.press(home.film("The Keeper's Lamp"))

    assert home.client.sent == [release]


def test_a_show_with_a_colon_is_found_by_its_words(home):
    release = "Harbour.Nightfall.S01E01.1080p.WEB-DL.H264-GRP"
    _literal(home, release)

    home.press(Unit("tv", home.show("Harbour: Nightfall")))

    assert home.client.sent == [release]


def test_a_film_posted_without_its_stroked_letters_is_taken_for_it(home):
    release = "Brodhosten.2019.1080p.WEB-DL.H264-GRP"
    _literal(home, release)

    home.press(home.film("Brødhøsten"))

    assert home.client.sent == [release]


def test_a_film_with_a_dotless_i_and_a_barred_h_is_found_in_plain_letters(home):
    release = "Yildiz.Hal.2019.1080p.WEB-DL.H264-GRP"
    _literal(home, release)

    home.press(home.film("Yıldız Ħal"))

    assert home.client.sent == [release]


def test_a_show_posted_without_its_stroked_letters_is_taken_for_it(home):
    release = "Brodhosten.S01E01.1080p.WEB-DL.H264-GRP"
    _literal(home, release)

    home.press(Unit("tv", home.show("Brødhøsten")))

    assert home.client.sent == [release]
