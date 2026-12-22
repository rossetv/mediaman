"""TVmaze client: lookup through its redirect, episodes with specials, typed errors."""

from __future__ import annotations

import io
import json
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.domain.engine.metadata.tvmaze import (
    TvmazeClient,
    TvmazeError,
    TvmazeNotFoundError,
    TvmazeRateLimitedError,
    TvmazeResponseError,
)
from mediaman.platform.http.client import SafeHTTPError, SafeHTTPRateLimited
from mediaman.platform.http.client import _core as http_core

SHOW = {
    "id": 77,
    "name": "Harbour Lights",
    "premiered": "2020-01-05",
    "status": "Ended",
    "externals": {"thetvdb": 7001, "imdb": "tt0000042"},
}


def _client(answer: Any, url: str = "https://api.tvmaze.com/shows/77") -> tuple[TvmazeClient, Any]:
    http = MagicMock()
    if isinstance(answer, Exception) and not isinstance(answer, ValueError):
        http.get.side_effect = answer
    else:
        response = MagicMock()
        response.url = url
        if isinstance(answer, ValueError):
            response.json.side_effect = answer
        else:
            response.json.return_value = answer
        http.get.return_value = response
    return TvmazeClient(http=http), http


def _served(monkeypatch: pytest.MonkeyPatch, routes: dict[str, Any]) -> list[str]:
    """Serve *routes* (url -> JSON body, or a redirect target) through the real client's
    redirect handling; return the urls the transport was asked for."""
    hit: list[str] = []

    def dispatch(caller: Any, method: str, url: str, **kwargs: Any) -> requests.Response:
        hit.append(url)
        answer = routes[url]
        response = requests.Response()
        response.url = url
        if isinstance(answer, str):
            response.status_code = 301
            response.headers["Location"] = answer
            body = b""
        else:
            response.status_code = 200
            response.headers["Content-Type"] = "application/json"
            body = json.dumps(answer).encode()
        response.raw = io.BytesIO(body)
        return response

    monkeypatch.setattr(http_core, "_dispatch", dispatch)
    return hit


LOOKUP = "https://api.tvmaze.com/lookup/shows"
SHOW_URL = "https://api.tvmaze.com/shows/77"


def test_lookup_by_tvdb_id_follows_the_redirect_to_the_show(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hit = _served(monkeypatch, {LOOKUP: SHOW_URL, SHOW_URL: SHOW})
    show = TvmazeClient().lookup(tvdb_id=7001)
    assert (show.tvmaze_id, show.title, show.tvdb_id, show.imdb_id, show.year) == (
        77,
        "Harbour Lights",
        7001,
        "tt0000042",
        2020,
    )
    assert hit == [LOOKUP, SHOW_URL]


@pytest.mark.parametrize(
    "target",
    [
        "https://elsewhere.example.org/shows/77",
        "https://api.tvmaze.com.elsewhere.example.org/shows/77",
    ],
)
def test_a_redirect_to_another_host_is_refused_before_it_is_asked(
    monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    hit = _served(monkeypatch, {LOOKUP: target, target: SHOW})
    with pytest.raises(TvmazeResponseError):
        TvmazeClient().lookup(tvdb_id=7001)
    assert hit == [LOOKUP]


def test_lookup_sends_the_tvdb_parameter() -> None:
    client, http = _client(SHOW)
    client.lookup(tvdb_id=7001)
    kwargs = http.get.call_args.kwargs
    assert kwargs["params"] == {"thetvdb": 7001}
    assert kwargs["max_bytes"] > 0


def test_lookup_by_imdb_id_sends_the_imdb_parameter() -> None:
    client, http = _client(SHOW)
    client.lookup(imdb_id="tt0000042")
    assert http.get.call_args.kwargs["params"] == {"imdb": "tt0000042"}


def test_lookup_needs_exactly_one_id() -> None:
    client, _ = _client(SHOW)
    with pytest.raises(ValueError):
        client.lookup()
    with pytest.raises(ValueError):
        client.lookup(tvdb_id=1, imdb_id="tt1")


def test_an_answer_from_another_host_is_refused() -> None:
    client, _ = _client(SHOW, url="https://api.tvmaze.com.elsewhere.example.org/shows/77")
    with pytest.raises(TvmazeResponseError):
        client.lookup(tvdb_id=7001)


def test_episodes_group_by_season_and_put_specials_in_season_zero() -> None:
    listing = [
        {"season": 1, "number": 1, "name": "Pilot", "airstamp": "2020-01-05T01:00:00+00:00"},
        {"season": 1, "number": None, "name": "Recap", "airdate": "2020-01-10"},
        {"season": 1, "number": 2, "name": "Tides", "airdate": "2020-01-12"},
        {"season": 2, "number": 1, "name": "Return", "airdate": ""},
        {"season": 2, "number": None, "name": "Behind the Scenes"},
    ]
    client, http = _client(listing)
    seasons = client.episodes(77)
    assert http.get.call_args.kwargs["params"] == {"specials": 1}
    assert [s.season_number for s in seasons] == [0, 1, 2]
    specials = seasons[0].episodes
    assert [(e.episode_number, e.title) for e in specials] == [
        (1, "Recap"),
        (2, "Behind the Scenes"),
    ]
    assert seasons[1].episodes[0].air_date_utc == "2020-01-05T01:00:00+00:00"
    assert seasons[1].episodes[1].air_date_utc == "2020-01-12"
    assert seasons[2].episodes[0].air_date_utc is None


def test_an_episode_list_that_is_not_a_list_is_a_response_error() -> None:
    client, _ = _client({"oops": 1})
    with pytest.raises(TvmazeResponseError):
        client.episodes(77)


def test_a_404_is_not_found() -> None:
    client, _ = _client(SafeHTTPError(404, "nope", "https://api.tvmaze.com/x"))
    with pytest.raises(TvmazeNotFoundError):
        client.lookup(tvdb_id=1)


def test_rate_limit_keeps_retry_after() -> None:
    client, _ = _client(SafeHTTPRateLimited(429, "slow", "https://api.tvmaze.com/x", 7.0))
    with pytest.raises(TvmazeRateLimitedError) as caught:
        client.episodes(77)
    assert caught.value.retry_after == 7.0


def test_other_failures_are_typed() -> None:
    for failure in (SafeHTTPError(500, "x", "https://api.tvmaze.com/x"), requests.Timeout()):
        client, _ = _client(failure)
        with pytest.raises(TvmazeError):
            client.episodes(77)
    client, _ = _client(ValueError("not json"))
    with pytest.raises(TvmazeResponseError):
        client.episodes(77)


def test_an_airstamp_is_stored_in_utc_and_a_bare_date_stays_a_date() -> None:
    listing = [
        {"season": 1, "number": 1, "airdate": "2020-01-05", "airtime": "22:30",
         "airstamp": "2020-01-05T22:30:00-05:00", "runtime": 42},
        {"season": 1, "number": 2, "airdate": "2020-01-12", "airstamp": "bad", "runtime": None},
    ]  # fmt: skip
    client, _ = _client(listing)
    first, second = client.episodes(77)[0].episodes
    assert first.air_date_utc == "2020-01-06T03:30:00+00:00"
    assert (first.aired_on, second.aired_on) == ("2020-01-05", "2020-01-12")
    assert (first.runtime_minutes, second.runtime_minutes) == (42, None)
    assert second.air_date_utc == "2020-01-12"


@pytest.mark.parametrize(
    ("starts", "after"),
    [("00:00", True), ("00:35", True), ("05:00", True), ("05:30", False), ("23:35", False),
     ("", False), (None, False)],
)  # fmt: skip
def test_an_episode_that_starts_in_the_small_hours_is_known_for_one(starts, after) -> None:
    client, _ = _client([{"season": 1, "number": 1, "airdate": "2020-01-05", "airtime": starts}])
    assert client.episodes(77)[0].episodes[0].after_midnight is after


def test_a_show_has_its_average_runtime_else_its_runtime() -> None:
    client, _ = _client({**SHOW, "averageRuntime": 47, "runtime": 60})
    assert client.lookup(tvdb_id=7001).runtime_minutes == 47
    client, _ = _client({**SHOW, "averageRuntime": None, "runtime": 60})
    assert client.lookup(tvdb_id=7001).runtime_minutes == 60
    client, _ = _client(SHOW)
    assert client.lookup(tvdb_id=7001).runtime_minutes is None


def test_no_answer_is_not_told_as_a_refusal_by_the_guard() -> None:
    silent = SafeHTTPError(0, "transport error: ConnectTimeout", "https://api.tvmaze.com/x")
    client, _ = _client(silent)
    with pytest.raises(TvmazeError, match="did not answer") as caught:
        client.lookup(tvdb_id=1)
    assert not isinstance(caught.value, TvmazeResponseError)
