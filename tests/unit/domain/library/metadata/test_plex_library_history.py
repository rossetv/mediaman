"""Watch history is read once per library, with the same answers the per-item reads gave."""

from __future__ import annotations

from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

import pytest
import requests

from mediaman.domain.library.metadata import plex as plex_module
from mediaman.domain.library.metadata.plex import PlexClient, PlexResponseTooLarge
from mediaman.domain.library.scanner.fetch import PlexFetcher
from tests.helpers.factories import make_plex_episode, make_plex_season, make_plex_show

_EPISODE_KEYS = {"s1": [11, 12, 13], "s2": [21, 22]}
_MOVIE_KEYS = [501, 502, 503]

# (ratingKey, title, viewedAt, accountID); 99 is an episode Plex no longer lists, and
# the row with a garbage viewedAt is dropped like the per-item read drops it.
_TITLES = {11: "One", 12: "Two", 13: "Three", 21: "Une", 22: "Bis"}
_ROWS = [
    ("501", "Heat", "1740700800", "1"),
    ("12", "Two", "1740700900", "2"),
    ("11", "One", "1740701000", "1"),
    ("12", "Two", "1740701100", "1"),
    ("99", "Gone", "1740701200", "1"),
    ("22", "Bis", "1740701300", "3"),
    ("501", "Heat", "1740701400", "2"),
    ("503", "Alien", "oops", "1"),
    ("21", "Une", "1740701500", "x"),
    ("503", "Alien", "1740701600", "4"),
]


def _xml(rows, total=None):
    videos = "".join(
        f'<Video ratingKey="{k}" title="{t}" viewedAt="{v}" accountID="{a}"/>'
        for k, t, v, a in rows
    )
    size = f' totalSize="{total}"' if total is not None else ""
    return f"<MediaContainer{size}>{videos}</MediaContainer>".encode()


@pytest.fixture
def history_server(fake_http, fake_response):
    """Answer the history endpoint the way Plex does: by item, or by library in pages."""

    def handler(method, url, **kwargs):
        params = kwargs["params"]
        assert urlparse(url).path == "/status/sessions/history/all"
        if "metadataItemID" in params:
            rows = [r for r in _ROWS if r[0] == params["metadataItemID"]]
            body = _xml(rows)
        else:
            start = params["X-Plex-Container-Start"]
            size = params["X-Plex-Container-Size"]
            body = _xml(_ROWS[start : start + size], total=len(_ROWS))
        return fake_response(content=body, headers={"Content-Length": str(len(body))})

    fake_http.handler(handler)
    return fake_http


def _client(monkeypatch=None):
    server = MagicMock()
    server._baseurl = "http://plex:32400"
    server._token = "test-token"
    episodes = {
        name: [make_plex_episode(title=_TITLES[k]) for k in keys]
        for name, keys in _EPISODE_KEYS.items()
    }
    for name, keys in _EPISODE_KEYS.items():
        for ep, key in zip(episodes[name], keys, strict=True):
            ep.ratingKey = key
            ep.index = key % 10
    seasons = [
        make_plex_season(index=1, rating_key=1, episodes=episodes["s1"]),
        make_plex_season(index=2, rating_key=2, episodes=episodes["s2"]),
    ]
    show = make_plex_show(rating_key=100, seasons=seasons)
    movies = [MagicMock(ratingKey=k, media=[]) for k in _MOVIE_KEYS]
    section = MagicMock()
    section.all.side_effect = lambda: movies if section.type == "movie" else [show]
    server.library.sectionByID.return_value = section
    server.fetchItems.return_value = [show]
    server.fetchItem.side_effect = lambda key: next(s for s in seasons if s.ratingKey == key)
    with patch("mediaman.domain.library.metadata.plex.PlexServer", return_value=server):
        client = PlexClient("http://plex:32400", "test-token")
    return client, section


def _per_item_answers(history_server):
    """What the reads gave before a library was read at once: a request per item."""
    client, section = _client()
    section.type = "show"
    answers = {f"season {key}": client.get_season_watch_history(str(key)) for key in (1, 2)}
    answers.update({f"movie {k}": client.get_watch_history(str(k)) for k in _MOVIE_KEYS})
    return answers


def _library_answers():
    client, section = _client()
    section.type = "movie"
    client.get_movie_items("1")
    section.type = "show"
    client.get_show_seasons("2")
    answers = {f"season {key}": client.get_season_watch_history(str(key)) for key in (1, 2)}
    answers.update({f"movie {k}": client.get_watch_history(str(k)) for k in _MOVIE_KEYS})
    return answers


def test_a_library_read_at_once_gives_the_answers_the_per_item_reads_gave(
    history_server, monkeypatch
):
    monkeypatch.setattr(plex_module, "_HISTORY_PAGE_SIZE", 3)
    expected = _per_item_answers(history_server)
    del history_server.calls[:]

    assert _library_answers() == expected
    assert expected["season 1"], "the fake history must hold something to compare"
    assert any(e["episode_title"] == "Two" for e in expected["season 1"])


def test_a_library_is_read_in_pages_not_once_per_item(history_server, monkeypatch):
    monkeypatch.setattr(plex_module, "_HISTORY_PAGE_SIZE", 3)

    _library_answers()

    sent = [call[2]["params"] for call in history_server.calls]
    assert not [p for p in sent if "metadataItemID" in p]
    # Both libraries, ten rows, three to a page.
    assert len(sent) == 2 * 4


def test_a_key_not_listed_by_the_library_is_read_on_its_own(history_server):
    client, _ = _client()

    assert [e["account_id"] for e in client.get_watch_history("501")] == [1, 2]
    assert [p["metadataItemID"] for _, _, kw in history_server.calls for p in [kw["params"]]] == [
        "501"
    ]


def test_a_failed_library_read_fails_every_item_after_one_request(fake_http, fake_response):
    fake_http.default(fake_response(status=500, content=b"boom"))
    client, section = _client()
    section.type = "movie"
    client.get_movie_items("1")
    section.type = "show"
    client.get_show_seasons("2")

    for key in _MOVIE_KEYS:
        with pytest.raises(Exception, match="500"):
            client.get_watch_history(str(key))
    for key in (1, 2):
        with pytest.raises(Exception, match="500"):
            client.get_season_watch_history(str(key))
    assert len(fake_http.calls) == 2


def test_an_oversized_library_read_is_refused_like_an_oversized_item_read(fake_http, fake_response):
    client, section = _client()
    section.type = "movie"
    client.get_movie_items("1")
    with (
        patch.object(
            client._http,
            "get",
            side_effect=plex_module.SafeHTTPError(0, "too large", "http://plex"),
        ),
        pytest.raises(PlexResponseTooLarge),
    ):
        client.get_watch_history("501")


def test_the_scanner_skips_every_item_of_a_library_whose_history_failed(fake_http, fake_response):
    fake_http.default(fake_response(status=500, content=b"boom"))
    client, section = _client()
    section.type = "movie"
    fetcher = PlexFetcher(plex_client=client, library_types={"1": "movie"})

    fetched = fetcher.fetch_library_items("1")

    assert fetched.items == []
    assert fetched.skipped_keys == {"501", "502", "503"}
    assert len(fake_http.calls) == 1


def test_the_scanner_gets_each_movie_its_own_history(history_server):
    client, section = _client()
    section.type = "movie"
    fetcher = PlexFetcher(plex_client=client, library_types={"1": "movie"})

    fetched = fetcher.fetch_library_items("1")

    viewings = {f.item["plex_rating_key"]: len(f.watch_history) for f in fetched.items}
    assert viewings == {"501": 2, "502": 0, "503": 1}


def test_relisting_a_library_drops_what_the_earlier_listing_promised(history_server):
    client, section = _client()
    section.type = "movie"
    client.get_movie_items("1")
    assert set(client._movie_histories) == {"501", "502", "503"}
    movies = [MagicMock(ratingKey=777, media=[])]
    section.all.side_effect = lambda: movies
    client.get_movie_items("1")
    assert set(client._movie_histories) == {"777"}


def test_relisting_a_tv_library_keeps_one_listing_of_seasons(history_server):
    client, section = _client()
    section.type = "show"
    client.get_show_seasons("2")
    client.get_show_seasons("2")
    assert set(client._season_histories) == {"1", "2"}
    assert len({id(h) for h, _ in client._season_histories.values()}) == 1


def test_a_failed_library_raises_a_traceback_that_does_not_grow_per_item(fake_http, fake_response):
    import traceback

    fake_http.default(fake_response(status=500, content=b"boom"))
    client, section = _client()
    section.type = "movie"
    client.get_movie_items("1")

    lengths = []
    for _ in range(30):
        with pytest.raises(Exception, match="500") as info:
            client.get_watch_history("501")
        lengths.append(len(traceback.format_exception(info.value)))

    assert lengths[-1] == lengths[1]


def test_paging_that_ignores_the_start_parameter_fails_instead_of_looping(
    fake_http, fake_response, monkeypatch
):
    monkeypatch.setattr(plex_module, "_HISTORY_PAGE_SIZE", 3)
    body = _xml(_ROWS[:3])
    fake_http.default(fake_response(content=body, headers={"Content-Length": str(len(body))}))
    client, section = _client()
    section.type = "movie"
    client.get_movie_items("1")

    with pytest.raises(plex_module.PlexHistoryUnavailable):
        client.get_watch_history("501")
    assert len(fake_http.calls) == 2


def test_a_non_numeric_total_size_is_a_history_error_the_scanner_handles(fake_http, fake_response):
    body = _xml(_ROWS[:3], total="lots")
    fake_http.default(fake_response(content=body, headers={"Content-Length": str(len(body))}))
    client, section = _client()
    section.type = "movie"
    fetcher = PlexFetcher(plex_client=client, library_types={"1": "movie"})

    fetched = fetcher.fetch_library_items("1")

    assert fetched.items == []
    assert fetched.skipped_keys == {"501", "502", "503"}


def test_a_history_request_with_no_answer_is_not_told_as_too_large():
    client, _ = _client()
    silent = plex_module.SafeHTTPError(0, "transport error: ReadTimeout", "http://plex")
    with (
        patch.object(client._http, "get", side_effect=silent),
        pytest.raises(requests.RequestException, match="no answer"),
    ):
        client.get_watch_history("501")
