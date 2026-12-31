"""The reads the library sync makes of Plex: paged listings, changes, keyed reads and last watches."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit
from xml.etree.ElementTree import fromstring

import pytest

from mediaman.domain.library.metadata import plex as plex_module
from mediaman.domain.library.metadata.plex import PlexClient
from tests.helpers.factories import make_plex_episode, make_plex_season, make_plex_show

SINCE = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


def _client(server):
    server._baseurl = "http://plex:32400"
    server._token = "test-token"
    with patch("mediaman.domain.library.metadata.plex.PlexServer", return_value=server):
        return PlexClient("http://plex:32400", "test-token")


def _paged(elements, asked):
    """Answer a listing as Plex does, a page at a time; note each query asked."""

    def query(key, headers=None, **_kwargs):
        asked.append(key)
        start = int(headers["X-Plex-Container-Start"])
        size = int(headers["X-Plex-Container-Size"])
        page = "".join(elements(key)[start : start + size])
        return fromstring(
            f'<MediaContainer totalSize="{len(elements(key))}">{page}</MediaContainer>'
        )

    return query


def test_the_seasons_of_a_library_are_listed_page_by_page_without_the_specials(monkeypatch):
    monkeypatch.setattr(plex_module, "_LISTING_PAGE_SIZE", 2)
    seasons = [
        f'<Directory ratingKey="{key}" parentRatingKey="9" index="{index}" updatedAt="1777636800"/>'
        for key, index in (("11", 0), ("12", 1), ("13", 2), ("14", 3))
    ]
    server = MagicMock()
    server.query.side_effect = _paged(lambda _key: seasons, asked := [])

    listed = list(_client(server).list_seasons("2"))

    assert [(s.key, s.show_key) for s in listed] == [("12", "9"), ("13", "9"), ("14", "9")]
    assert listed[0].updated_at == SINCE
    assert len(asked) == 2


def test_changes_are_asked_with_plexs_after_filter_and_an_episode_names_its_show():
    answers = {
        "4": ['<Video ratingKey="101" grandparentRatingKey="10"/>'],
        "2": ['<Directory ratingKey="20"/>'],
    }

    def elements(key):
        query = parse_qs(urlsplit(key).query)
        after = query.get("updatedAt>>") or query.get("addedAt>>")
        assert after == [str(int(SINCE.timestamp()))]
        return answers.get(query["type"][0], [])

    server = MagicMock()
    server.query.side_effect = _paged(elements, asked := [])

    changed = _client(server).changed_keys("2", shows=True, since=SINCE)

    assert changed == {"10", "20"}
    assert any("addedAt%3E%3E=" in key for key in asked)


def test_a_shows_seasons_are_built_from_its_episodes_read_in_one_go():
    episodes = [make_plex_episode(title=f"E{n}") for n in (1, 2, 3)]
    for episode, (key, season) in zip(episodes, ((101, 1), (102, 1), (201, 2)), strict=True):
        episode.ratingKey, episode.parentRatingKey, episode.index = key, season, key % 10
    specials = make_plex_season(index=0, rating_key=0)
    seasons = [
        specials,
        make_plex_season(index=1, rating_key=1),
        make_plex_season(index=2, rating_key=2),
    ]
    show = make_plex_show(rating_key=10, seasons=seasons)
    show.type = "show"
    show.episodes.return_value = episodes
    server = MagicMock()
    server.fetchItems.return_value = [show]

    read = _client(server).read_shows("2", ["10"])

    assert [[e["key"] for e in s["episodes"]] for s in read] == [["101", "102"], ["201"]]
    assert not any(season.episodes.called for season in seasons)


def test_the_last_watch_of_each_title_is_kept_and_asked_from_since(fake_http, fake_response):
    rows = [
        ("101", "10", "1777640000"),
        ("101", "10", "1777650000"),
        ("501", "", "1777645000"),
    ]
    asked = []

    def handler(method, url, **kwargs):
        asked.append(kwargs["params"])
        videos = "".join(
            f'<Video ratingKey="{k}" grandparentRatingKey="{show}" viewedAt="{at}" accountID="1"/>'
            for k, show, at in rows
        )
        body = f'<MediaContainer totalSize="3">{videos}</MediaContainer>'.encode()
        return fake_response(content=body, headers={"Content-Length": str(len(body))})

    fake_http.handler(handler)

    latest, show_of = _client(MagicMock()).latest_views("2", since=SINCE)

    assert latest == {
        "101": datetime.fromtimestamp(1777650000, tz=UTC),
        "501": datetime.fromtimestamp(1777645000, tz=UTC),
    }
    assert show_of == {"101": "10"}
    assert asked[0]["viewedAt>"] == int(SINCE.timestamp())


def test_a_count_plex_does_not_give_is_an_error():
    server = MagicMock()
    server.query.return_value = fromstring("<MediaContainer/>")

    with pytest.raises(ValueError):
        _client(server).count_movies("1")


def test_the_episodes_of_a_library_are_listed_page_by_page_each_with_its_season(monkeypatch):
    monkeypatch.setattr(plex_module, "_LISTING_PAGE_SIZE", 2)
    episodes = [
        f'<Video ratingKey="{key}" parentRatingKey="{season}" grandparentRatingKey="9"/>'
        for key, season in (("101", "12"), ("102", "12"), ("201", "13"))
    ]
    server = MagicMock()
    server.query.side_effect = _paged(lambda _key: episodes, asked := [])

    listed = list(_client(server).list_episode_keys("2"))

    assert listed == [("101", "12"), ("102", "12"), ("201", "13")]
    query = parse_qs(urlsplit(asked[0]).query)
    assert query["type"] == ["4"]
    assert {"Media", "Image"} <= set(query["excludeElements"][0].split(","))
    left_out = set(query["excludeFields"][0].split(","))
    assert "summary" in left_out
    assert not {"ratingKey", "parentRatingKey"} & left_out


def test_the_files_of_a_library_are_read_from_its_listing_no_further_than_asked(monkeypatch):
    monkeypatch.setattr(plex_module, "_LISTING_PAGE_SIZE", 2)
    films = [
        f'<Video ratingKey="{n}"><Media><Part file="/data/films/{n}.mkv" size="{n}00"/></Media></Video>'
        for n in range(1, 5)
    ]
    server = MagicMock()
    server.query.side_effect = _paged(lambda _key: films, asked := [])

    files = _client(server).some_files("1", shows=False)

    assert [next(files), next(files)] == [
        {"path": "/data/films/1.mkv", "size": 100},
        {"path": "/data/films/2.mkv", "size": 200},
    ]
    assert len(asked) == 1 and "type=1" in asked[0]
