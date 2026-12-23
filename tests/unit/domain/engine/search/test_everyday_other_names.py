"""Titles posted under their original name, or marked with the country they come from."""

from __future__ import annotations

import re
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.decide.whose import Show, Told, whose_name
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
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")  # or no feed is read
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


def _literal(home: Home, *names: str) -> list[str]:
    """An indexer of those posts; returns the words it is asked for, as they come."""
    indexer = home.indexer(*map(post, names))
    indexer.__class__, indexer.queries = Literal, []
    return indexer.queries


def _told(
    home: Home, kind: str, title_id: int, record: dict, *found: dict, away: bool = False
) -> None:
    """Keep the other names TMDB's *record* of the title gives, as a refresh does; its search
    finds *found*, or gets no answer while it is *away*."""

    def get(path, **_kwargs):
        if away and path.startswith("/search/"):
            raise requests.ConnectionError
        answer = {"results": list(found)} if path.startswith("/search/") else record
        return MagicMock(json=MagicMock(return_value=answer))

    http = MagicMock()
    http.get.side_effect = get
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


@pytest.mark.parametrize(
    ("country", "release"),
    [
        ("US", "example.show.us.s01e01.1080p.web-dl.h264-grp"),
        ("US", "example.show.Us.s01e01.1080p.web-dl.h264-grp"),
        ("GB", "example.show.uk.s01e01.1080p.web-dl.h264-grp"),
        ("AU", "example.show.au.s01e01.1080p.web-dl.h264-grp"),
        ("AU", "Example.Show.Au.S01E01.1080p.WEB-DL.H264-GRP"),
    ],
)
def test_a_post_in_lower_case_still_says_its_country(home, country, release):
    home.indexer(post(release))

    home.press(Unit("tv", _show(home, country)))

    assert home.client.sent == [release]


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


def _cup(home: Home, *found: dict, away: bool = False) -> Unit:
    """A film whose original title is one word, which TMDB's search finds *found* under."""
    film = home.film("The Poisoned Cup")
    record = {"title": "The Poisoned Cup", "original_title": "Gift", "release_date": "2019-05-01"}
    _told(home, "movie", film.title_id, record, *found, away=away)
    return film


_GIFT = "Gift.2019.1080p.WEB-DL.H264-GRP"
_ITSELF = {"id": 1, "title": "The Poisoned Cup", "original_title": "Gift"}
_OTHER = {"id": 2, "title": "Gift", "original_title": "Gift", "release_date": "2019-02-01"}


@pytest.mark.parametrize("way", ["press", "feed"])
def test_an_original_title_another_film_of_the_year_has_takes_no_post(home, way):
    home.indexer(post(_GIFT))
    film = _cup(home, _ITSELF, _OTHER)

    home.press(film) if way == "press" else home.poll()

    assert home.client.sent == []


@pytest.mark.parametrize("way", ["press", "feed"])
def test_an_original_title_nobody_shares_is_found_under_it(home, way):
    home.indexer(post(_GIFT))
    other_year = {**_OTHER, "release_date": "1990-02-01"}
    film = _cup(home, _ITSELF, other_year)

    home.press(film) if way == "press" else home.poll()

    assert home.client.sent == [_GIFT]


def test_an_original_title_that_could_not_be_checked_is_not_added(home):
    home.indexer(post(_GIFT))
    film = _cup(home, away=True)

    home.press(film)

    assert home.client.sent == []


def test_an_original_title_stored_before_stays_while_tmdb_is_away(home):
    home.indexer(post(_GIFT))
    film = _cup(home, _ITSELF)
    record = {"title": "The Poisoned Cup", "original_title": "Gift", "release_date": "2019-05-01"}
    _told(home, "movie", film.title_id, record, away=True)

    home.press(film)

    assert home.client.sent == [_GIFT]


def test_a_shows_original_title_another_show_has_takes_no_post(home):
    home.indexer(post("Gift.S01E01.1080p.WEB-DL.H264-GRP"))
    show = home.show("The Poisoned Cup")
    record = {"name": "The Poisoned Cup", "original_name": "Gift"}
    theirs = {"id": 2, "name": "Gift", "first_air_date": "1990-02-01"}
    _told(home, "series", show, record, theirs)

    home.press(Unit("tv", show))

    assert home.client.sent == []


def _panels(home: Home) -> tuple[int, int]:
    home.indexer(post("Panel.Night.UK.S01E01.1080p.WEB-DL.H264-GRP"))
    british, namesake = home.show("Panel Night"), home.show("Panel Night UK")
    _told(home, "series", british, {"name": "Panel Night", "origin_country": ["GB"]})
    return british, namesake


@pytest.mark.parametrize("way", ["press", "feed"])
def test_a_shows_own_name_wins_over_another_shows_country_mark(home, way):
    _, namesake = _panels(home)

    home.press(Unit("tv", namesake)) if way == "press" else home.poll()

    taken = home.conn.execute("SELECT title_id FROM engine_grabs").fetchall()
    assert [row[0] for row in taken] == [namesake]


def test_a_show_written_with_its_country_in_full_is_taken(home):
    home.indexer(post(_episode(".Australia")))

    home.press(Unit("tv", _show(home, "AU")))

    assert home.client.sent == [_episode(".Australia")]


def _german_show(home: Home, **fields) -> Unit:
    show = home.show("Die Möwenbrücke", original_language="de", **fields)
    record = {"name": "Die Möwenbrücke", "original_name": "Die Möwenbrücke"}
    _told(home, "series", show, {**record, "original_language": "de"})
    return Unit("tv", show)


def test_a_german_title_is_asked_for_and_taken_with_its_umlauts_written_out(home):
    release = "Die.Moewenbruecke.S01E01.1080p.WEB-DL.H264-GRP"
    queries = _literal(home, release)

    home.press(_german_show(home))

    assert home.client.sent == [release]
    assert not [q for q in queries if "Mowen" in q]


@pytest.mark.parametrize("spelt", ["Moewenbruecke", "Mowenbrucke"])
def test_a_german_show_is_found_in_either_spelling_of_its_umlauts(home, spelt):
    release = f"Die.{spelt}.S01E01.1080p.WEB-DL.H264-GRP"
    _literal(home, release)

    home.press(_german_show(home))

    assert home.client.sent == [release]


@pytest.mark.parametrize("spelt", ["Moewenbruecke", "Mowenbrucke"])
def test_a_german_film_is_found_in_either_spelling_of_its_umlauts(home, spelt):
    release = f"Die.{spelt}.2019.1080p.WEB-DL.H264-GRP"
    _literal(home, release)
    film = home.film("Die Möwenbrücke", original_language="de")
    record = {"title": "Die Möwenbrücke", "original_title": "Die Möwenbrücke"}
    _told(home, "movie", film.title_id, {**record, "original_language": "de"})

    home.press(film)

    assert home.client.sent == [release]


def test_a_title_written_with_asterisks_is_found_with_its_letters_parted(home):
    release = "Z.A.R.B.S01E01.1080p.WEB-DL.H264-GRP"
    _literal(home, release)
    show = home.show("Z*A*R*B")
    _told(home, "series", show, {"name": "Z*A*R*B"})

    home.press(Unit("tv", show))

    assert home.client.sent == [release]


@pytest.mark.parametrize("spelt", ["Moewenbruecke", "Mowenbrucke", "Möwenbrücke"])
def test_no_file_is_given_up_for_a_post_that_may_be_of_a_namesake_however_spelt(home, spelt):
    home.indexer(post(f"Die.{spelt}.S01E01.1080p.WEB-DL.H264-GRP"))
    have = {1: "Die.Moewenbruecke.S01E01.720p.HDTV.x264-GRP"}
    unit = _german_show(home, have=have, runtime_minutes=45)
    theirs = Show(
        "Die Möwenbrücke",
        2001,
        45,
        {(1, 1): Told(None, "2001-03-01", 45)},
        tmdb_id=2,
        names=("Die Möwenbrücke",),
    )
    kept = [namesakes.as_kept(theirs, ended=True)]
    namesakes.learn(home.conn, unit.title_id, kept, "2026-02-01T00:00:00+00:00")
    home.conn.commit()

    home.press(unit)

    assert home.client.sent == []


@pytest.mark.parametrize("kind", ["tv", "movie"])
def test_a_german_original_title_is_found_with_its_umlauts_dropped(home, kind):
    year = "S01E01" if kind == "tv" else "2019"
    release = f"Die.Mowenbrucke.{year}.1080p.WEB-DL.H264-GRP"
    _literal(home, release)
    name = "name" if kind == "tv" else "title"
    record = {name: "Gull Bridge", f"original_{name}": "Die Möwenbrücke"}
    if kind == "tv":
        unit = Unit("tv", home.show("Gull Bridge", original_language="de"))
    else:
        unit = home.film("Gull Bridge", original_language="de")
    told = "series" if kind == "tv" else "movie"
    _told(home, told, unit.title_id, {**record, "original_language": "de"})

    home.press(unit)

    assert home.client.sent == [release]


def test_a_title_written_with_asterisks_is_one_word(home):
    release = "MASH.S01E01.1080p.WEB-DL.H264-GRP"
    queries = _literal(home, release)
    show = home.show("M*A*S*H")
    _told(home, "series", show, {"name": "M*A*S*H"})

    home.press(Unit("tv", show))

    assert home.client.sent == [release]
    assert not [q for q in queries if "M A S H" in q]


def test_an_asterisk_title_another_show_is_named_like_takes_no_post(home):
    home.indexer(post("MASH.S01E01.1080p.WEB-DL.H264-GRP"))
    show = home.show("M*A*S*H")
    theirs = {"id": 2, "name": "MASH", "first_air_date": "1990-02-01"}
    _told(home, "series", show, {"name": "M*A*S*H"}, theirs)

    home.press(Unit("tv", show))

    assert home.client.sent == []


def test_a_post_with_the_word_us_and_the_american_mark_is_taken(home):
    release = "Between.Us.US.S01E01.1080p.WEB-DL.H264-GRP"
    home.indexer(post(release))
    show = home.show("Between Us")
    _told(home, "series", show, {"name": "Between Us", "origin_country": ["US"]})

    home.press(Unit("tv", show))

    assert home.client.sent == [release]


def _dotted_show(home: Home) -> Unit:
    show = home.show("Q.U.I.L.L.")
    _told(home, "series", show, {"name": "Q.U.I.L.L."})
    return Unit("tv", show)


def test_a_dotted_title_is_asked_for_letter_by_letter(home):
    release = "Q.U.I.L.L.S01E01.1080p.WEB-DL.H264-GRP"
    _literal(home, release)

    home.press(_dotted_show(home))

    assert home.client.sent == [release]


def test_a_dotted_title_is_known_in_a_post_that_joins_its_letters(home):
    release = "QUILL.S01E01.1080p.WEB-DL.H264-GRP"
    home.indexer(post(release))

    home.press(_dotted_show(home))

    assert home.client.sent == [release]
