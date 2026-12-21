"""XEM client: scene mapping, scene names, the User-Agent, and "no mapping" answers."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from mediaman import __version__
from mediaman.domain.engine.metadata.xem import (
    XemClient,
    XemError,
    XemRateLimitedError,
    XemResponseError,
)
from mediaman.platform.http.client import SafeHTTPError, SafeHTTPRateLimited


def _client(answer: Any) -> tuple[XemClient, Any]:
    http = MagicMock()
    if isinstance(answer, Exception) and not isinstance(answer, ValueError):
        http.get.side_effect = answer
    else:
        response = MagicMock()
        if isinstance(answer, ValueError):
            response.json.side_effect = answer
        else:
            response.json.return_value = answer
        http.get.return_value = response
    return XemClient(http=http), http


def _row(tvdb: tuple[int, int, int], scene: tuple[int, int, int]) -> dict[str, Any]:
    keys = ("season", "episode", "absolute")
    return {
        "tvdb": dict(zip(keys, tvdb, strict=True)),
        "scene": dict(zip(keys, scene, strict=True)),
    }


def test_mapping_pairs_tvdb_and_scene_numbers() -> None:
    client, http = _client(
        {
            "result": "success",
            "data": [_row((2, 1, 13), (1, 13, 13)), _row((2, 2, 14), (1, 14, 14))],
        }
    )
    episodes = client.mapping(7001)
    assert [(e.season_number, e.episode_number, e.absolute_number) for e in episodes] == [
        (2, 1, 13),
        (2, 2, 14),
    ]
    assert (episodes[0].scene_season, episodes[0].scene_episode, episodes[0].scene_absolute) == (
        1,
        13,
        13,
    )
    kwargs = http.get.call_args.kwargs
    assert kwargs["params"] == {"origin": "tvdb", "id": 7001}
    assert kwargs["headers"]["User-Agent"] == f"mediaman/{__version__}"
    assert kwargs["max_bytes"] > 0


@pytest.mark.parametrize(
    "answer",
    [
        {"result": "failure", "data": [], "message": "no show with the tvdb-id 1"},
        {"result": "success", "data": []},
        {"result": "success"},
    ],
)
def test_no_mapping_is_an_empty_result_not_an_error(answer: dict[str, Any]) -> None:
    client, _ = _client(answer)
    assert client.mapping(1) == ()


def test_mapping_skips_rows_it_cannot_use() -> None:
    client, _ = _client(
        {
            "result": "success",
            "data": [{"tvdb": {"season": 1, "episode": 0}}, "junk", _row((1, 1, 0), (1, 1, 0))],
        }
    )
    (episode,) = client.mapping(1)
    assert (episode.episode_number, episode.absolute_number, episode.scene_absolute) == (
        1,
        None,
        None,
    )


def test_names_pick_the_series_and_read_season_scoped_ones() -> None:
    client, http = _client(
        {
            "result": "success",
            "data": {
                "7001": ["Harbour Lights", {"The Harbour Lights": 2}, {"HL": -1}, "Harbour Lights"],
                "9": ["Other Show"],
            },
        }
    )
    names = {(n.title, n.season_number) for n in client.names(7001)}
    assert names == {("Harbour Lights", None), ("The Harbour Lights", 2), ("HL", None)}
    assert http.get.call_args.kwargs["headers"]["User-Agent"] == f"mediaman/{__version__}"


def test_names_for_an_unknown_series_or_a_failure_answer_are_empty() -> None:
    client, _ = _client({"result": "success", "data": {"9": ["Other Show"]}})
    assert client.names(7001) == ()
    client, _ = _client({"result": "failure", "data": {}})
    assert client.names(7001) == ()


def test_failures_are_typed() -> None:
    client, _ = _client(SafeHTTPRateLimited(429, "slow", "https://thexem.info/x", 3.0))
    with pytest.raises(XemRateLimitedError) as caught:
        client.mapping(1)
    assert caught.value.retry_after == 3.0
    for failure in (SafeHTTPError(503, "x", "https://thexem.info/x"), requests.Timeout()):
        client, _ = _client(failure)
        with pytest.raises(XemError):
            client.mapping(1)
    for bad in (ValueError("not json"), ["a list"]):
        client, _ = _client(bad)
        with pytest.raises(XemResponseError):
            client.mapping(1)
