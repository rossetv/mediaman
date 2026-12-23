"""What plays now, from the web player, the TVs and Plex, and which rows of the library it holds."""

from __future__ import annotations

import json

import pytest

from mediaman.domain.eviction.playing import PlayingNow, playing_now
from mediaman.domain.library.activity.sources import PlexActivity, PlexSession
from mediaman.domain.library.metadata.plex_watch import PlexUnavailable
from mediaman.domain.tv.players import Choice, Play, Players
from tests.helpers.factories import insert_media_item

_TV = "hash-of-the-tvs-token"


class _Streams:
    def __init__(self, *keys: str) -> None:
        self._keys = frozenset(keys)

    def playing_keys(self) -> frozenset[str]:
        return self._keys


class _Page:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def close(self) -> None:
        pass


class _PlexHttp:
    def __init__(self, xml: str) -> None:
        self._xml = xml

    def get(self, url, **kwargs):
        return _Page(self._xml.encode())


def _none() -> list[PlexSession]:
    return []


def _session(**keys: str) -> PlexSession:
    return PlexSession("theo", "TV", "tv", "t", False, True, 0.0, **keys)


@pytest.fixture
def library(conn):
    """A show of two seasons (episodes 11, 12 and 21) and a movie."""
    for season, number, episodes in (("s1", 1, ["11", "12"]), ("s2", 2, ["21"])):
        insert_media_item(
            conn,
            id=season,
            plex_rating_key=season,
            media_type="tv",
            show_title="Brass Sparrow",
            season_number=number,
            show_rating_key="show",
        )
        conn.execute(
            "UPDATE media_items SET episode_keys = ? WHERE id = ?",
            (json.dumps([{"key": k, "number": i} for i, k in enumerate(episodes, 1)]), season),
        )
    insert_media_item(conn, id="film", plex_rating_key="film", title="Kestrel Point")
    insert_media_item(conn, id="other", plex_rating_key="other", title="Idle")
    conn.commit()
    return conn


def _now(conn, sessions=_none, *, streams=None, players=None) -> PlayingNow:
    return playing_now(conn, sessions, streams=streams or _Streams(), players=players or Players())


def test_nothing_playing_is_readable_and_holds_nothing(library):
    assert _now(library) == PlayingNow(frozenset(), frozenset(), True)


def test_an_episode_on_the_web_player_holds_its_season_and_its_whole_show(library):
    got = _now(library, streams=_Streams("12"))
    assert (got.media_ids, got.show_keys) == (frozenset({"s1"}), frozenset({"show"}))


def test_a_movie_on_the_web_player_holds_the_movie_alone(library):
    got = _now(library, streams=_Streams("film"))
    assert (got.media_ids, got.show_keys) == (frozenset({"film"}), frozenset())


def test_an_episode_on_a_tv_holds_its_season_and_show(library):
    tvs = Players(clock=lambda: 1000.0)
    tvs.poll(_TV, ack=0, active=True, report=None)
    tvs.begin(_TV, Play("vic", 1, "21", {"title": "x"}, Choice(), 0, 0, 0), over=None)

    got = _now(library, players=tvs)
    assert (got.media_ids, got.show_keys) == (frozenset({"s2"}), frozenset({"show"}))


def test_a_plex_session_on_any_client_holds_what_it_plays(library):
    got = _now(library, lambda: [_session(rating_key="11", season_key="s1", show_key="show")])
    assert got == PlayingNow(frozenset({"s1"}), frozenset({"show"}), True)


def test_an_episode_plex_has_not_been_scanned_into_a_season_still_holds_its_show(library):
    got = _now(library, lambda: [_session(rating_key="99", season_key="s9", show_key="show")])
    assert (got.media_ids, got.show_keys) == (frozenset(), frozenset({"show"}))


def test_the_players_are_joined_into_one_answer(library):
    got = _now(
        library, lambda: [_session(rating_key="film")], streams=_Streams("21"), players=Players()
    )
    assert got.media_ids == frozenset({"film", "s2"})
    assert "other" not in got.media_ids


@pytest.mark.parametrize("error", [PlexUnavailable("down"), TimeoutError(), ValueError("junk")])
def test_plex_failing_to_answer_is_unreadable_but_what_mediaman_plays_is_kept(library, error):
    def broken():
        raise error

    got = _now(library, broken, streams=_Streams("film"))
    assert (got.readable, got.media_ids) == (False, frozenset({"film"}))


def test_plex_sessions_carry_the_keys_of_what_plays():
    xml = (
        '<MediaContainer><Video type="episode" title="e" ratingKey="11" parentRatingKey="s1"'
        ' grandparentRatingKey="show" grandparentTitle="Brass Sparrow" parentIndex="2" index="5">'
        '<Media><Part file="/tv/other.mkv"/></Media>'
        '<Media selected="1"><Part file="/tv/e.mkv"/></Media>'
        '<User title="theo"/><Player state="paused"/></Video>'
        '<Video type="movie" title="m" year="2020" ratingKey="film"><Player state="playing"/>'
        "</Video></MediaContainer>"
    )
    episode, movie = PlexActivity("http://plex.test", "tok", http=_PlexHttp(xml)).sessions()
    assert (episode.rating_key, episode.season_key, episode.show_key) == ("11", "s1", "show")
    assert (movie.rating_key, movie.season_key, movie.show_key) == ("film", "", "")
    # And what tells one the library does not list yet from another title.
    assert (episode.media, episode.name, episode.season, episode.number) == (
        "episode", "Brass Sparrow", 2, 5,
    )  # fmt: skip
    assert (episode.path, episode.paused) == ("/tv/e.mkv", True)
    assert (movie.media, movie.name, movie.year, movie.paused) == ("movie", "m", 2020, False)
