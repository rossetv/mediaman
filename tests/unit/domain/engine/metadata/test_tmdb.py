"""TMDB engine client: a whole series, a movie, groups, /find and /changes, and its errors."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.domain.engine.decide.whose import name_of
from mediaman.domain.engine.metadata.refresh import _of_one_name
from mediaman.domain.engine.metadata.tmdb import (
    EpisodeGroupSummary,
    FoundEpisode,
    TmdbAuthError,
    TmdbError,
    TmdbMetadataClient,
    TmdbNotFoundError,
    TmdbRateLimitedError,
    TmdbResponseError,
    TmdbUnreachableError,
)
from mediaman.platform.http.client import SafeHTTPError, SafeHTTPRateLimited

TOKEN = "tok-sekrit-9f3a"

Route = Callable[[str, dict[str, Any]], Any]


def _client(route: Route) -> tuple[TmdbMetadataClient, MagicMock]:
    """A client whose HTTP answers come from *route(path, params)*; an exception is raised."""
    http = MagicMock()

    def get(path: str, **kwargs: Any) -> MagicMock:
        answer = route(path, kwargs.get("params") or {})
        response = MagicMock()
        if isinstance(answer, ValueError):  # the body was not JSON
            response.json.side_effect = answer
        elif isinstance(answer, Exception):
            raise answer
        else:
            response.json.return_value = answer
        return response

    http.get.side_effect = get
    return TmdbMetadataClient(TOKEN, http=http), http


def _appends(params: dict[str, Any]) -> list[str]:
    return params.get("append_to_response", "").split(",")


def _episode(season: int, number: int) -> dict[str, Any]:
    return {
        "id": 9000 + season * 1000 + number,
        "season_number": season,
        "episode_number": number,
        "name": f"Chapter {number}",
        "air_date": f"2020-0{season + 1}-{number:02d}" if number < 28 else "",
    }


def _series_route(episode_counts: dict[int, int]) -> Route:
    """A made-up show whose seasons hold the given number of episodes."""

    def route(path: str, params: dict[str, Any]) -> Any:
        if path == "/tv/42":
            show = {
                "id": 42,
                "name": "Harbour Lights",
                "first_air_date": "2020-01-05",
                "original_language": "en",
                "status": "Ended",
                "seasons": [
                    {"season_number": n, "episode_count": c} for n, c in episode_counts.items()
                ],
                "external_ids": {"tvdb_id": 7001, "imdb_id": "tt0000042"},
                "alternative_titles": {
                    "results": [
                        {"title": "Lights of the Harbour"},
                        {"title": "Lights of the Harbour"},
                        {"title": " "},
                        {"title": "Hafenlichter"},
                    ]
                },
            }
            for item in _appends(params):
                if item.startswith("season/"):
                    n = int(item.split("/")[1])
                    show[item] = {
                        "season_number": n,
                        "episodes": [_episode(n, e) for e in range(1, episode_counts[n] + 1)],
                    }
            return show
        # /tv/42/season/S/episode/E/external_ids
        parts = path.split("/")
        season, number = int(parts[4]), int(parts[6])
        return {"id": 9000 + season * 1000 + number, "tvdb_id": 500000 + season * 1000 + number}

    return route


def test_a_series_that_came_with_fewer_episodes_than_its_seasons_count_is_not_whole() -> None:
    def route(path: str, params: dict[str, Any]) -> Any:
        show = _series_route({1: 3, 2: 2})(path, params)
        if "season/2" in show:
            show["season/2"]["episodes"].pop()
        return show

    assert _client(route)[0].series(42).whole is False
    assert _client(_series_route({1: 3, 2: 2}))[0].series(42).whole is True


def test_a_series_comes_back_with_every_season_and_episode() -> None:
    client, http = _client(_series_route({0: 1, 1: 3, 2: 2}))
    series = client.series(42)

    assert (series.tmdb_id, series.title, series.tvdb_id, series.imdb_id) == (
        42,
        "Harbour Lights",
        7001,
        "tt0000042",
    )
    assert (series.year, series.original_language, series.status) == (2020, "en", "Ended")
    assert [(s.season_number, len(s.episodes)) for s in series.seasons] == [(0, 1), (1, 3), (2, 2)]
    ep = series.seasons[1].episodes[1]
    assert (ep.season_number, ep.episode_number, ep.title) == (1, 2, "Chapter 2")
    # TVDB episode ids cost a call per episode, so a series never carries them.
    assert (ep.tmdb_episode_id, ep.tvdb_episode_id) == (10002, None)
    assert {c.args[0] for c in http.get.call_args_list} == {"/tv/42"}
    assert ep.air_date_utc == "2020-02-02"
    assert series.seasons[1].episodes[0].air_date_utc == "2020-02-01"
    assert [a.title for a in series.alt_titles] == ["Lights of the Harbour", "Hafenlichter"]


@pytest.mark.parametrize(
    ("kind", "by_date"),
    [("Talk Show", True), ("News", True), ("Scripted", False), ("Reality", False), (None, False)],
)
def test_talk_shows_and_news_are_posted_by_date(kind, by_date) -> None:
    route = _series_route({1: 1})
    client, _ = _client(lambda path, params: {**route(path, params), "type": kind})
    assert client.series(42).by_date is by_date


@pytest.mark.parametrize(
    ("genres", "language", "origins", "anime"),
    [
        (["Drama", "Comedy", "Animation"], "ja", ["JP"], True),
        (["Animation"], "en", ["US", "JP"], True),
        (["Animation"], "ja", None, True),
        (["Animation"], "en", ["US"], False),
        (["Drama"], "ja", ["JP"], False),
        (None, "ja", ["JP"], False),
    ],
)
def test_animation_from_japan_is_anime(genres, language, origins, anime) -> None:
    route = _series_route({1: 1})
    record = {
        "genres": genres and [{"name": g} for g in genres],
        "original_language": language,
        "origin_country": origins,
    }
    client, _ = _client(lambda path, params: {**route(path, params), **record})
    assert client.series(42).anime is anime


def test_seasons_are_fetched_in_batches_within_the_append_limit() -> None:
    client, http = _client(_series_route(dict.fromkeys(range(0, 25), 1)))
    series = client.series(42)

    assert [s.season_number for s in series.seasons] == list(range(25))
    season_batches = [
        _appends(c.kwargs["params"])
        for c in http.get.call_args_list
        if c.args[0] == "/tv/42" and c.kwargs["params"]["append_to_response"].startswith("season/")
    ]
    assert [len(b) for b in season_batches] == [20, 5]


def test_tvdb_episode_ids_are_read_only_for_the_episodes_asked() -> None:
    client, http = _client(_series_route({1: 45, 2: 3}))
    ids = client.tvdb_episode_ids(42, [(1, 44), (2, 1)])

    assert ids == {(1, 44): 501044, (2, 1): 502001}
    assert [c.args[0] for c in http.get.call_args_list] == [
        "/tv/42/season/1/episode/44/external_ids",
        "/tv/42/season/2/episode/1/external_ids",
    ]


def test_an_episode_tvdb_does_not_know_is_none_in_the_answer() -> None:
    client, _ = _client(lambda path, params: {"id": 10001, "tvdb_id": None})
    assert client.tvdb_episode_ids(42, [(1, 1)]) == {(1, 1): None}


def test_an_answer_without_the_tvdb_id_key_is_a_response_error() -> None:
    client, _ = _client(lambda path, params: {"id": 10001, "imdb_id": None})
    with pytest.raises(TmdbResponseError, match="season 1 episode 1"):
        client.tvdb_episode_ids(42, [(1, 1)])


def test_latest_seasons_reads_only_the_last_regular_seasons() -> None:
    client, http = _client(_series_route({0: 2, 1: 3, 2: 2, 3: 4}))
    seasons = client.latest_seasons(42, 2)

    assert [(s.season_number, len(s.episodes)) for s in seasons] == [(2, 2), (3, 4)]
    appended = [
        _appends(c.kwargs["params"])
        for c in http.get.call_args_list
        if "season/" in c.kwargs["params"].get("append_to_response", "")
    ]
    assert appended == [["season/2", "season/3"]]


def test_latest_seasons_needs_a_count_of_at_least_one() -> None:
    client, _ = _client(_series_route({1: 1}))
    with pytest.raises(ValueError):
        client.latest_seasons(42, 0)


def test_a_season_missing_from_the_answer_fails_instead_of_returning_a_short_series() -> None:
    base = _series_route({1: 2, 2: 2})

    def route(path: str, params: dict[str, Any]) -> Any:
        answer = base(path, params)
        if path == "/tv/42":
            answer.pop("season/2", None)
        return answer

    with pytest.raises(TmdbResponseError, match="season 2"):
        _client(route)[0].series(42)


def test_an_episode_numbered_zero_is_left_out() -> None:
    base = _series_route({1: 2})

    def route(path: str, params: dict[str, Any]) -> Any:
        answer = base(path, params)
        if "season/1" in answer:
            answer["season/1"]["episodes"][0]["episode_number"] = 0
        return answer

    episodes = _client(route)[0].series(42).seasons[0].episodes
    assert [e.episode_number for e in episodes] == [2]


def test_a_series_without_a_name_is_a_response_error() -> None:
    base = _series_route({1: 1})

    def route(path: str, params: dict[str, Any]) -> Any:
        answer = base(path, params)
        if path == "/tv/42":
            answer["name"] = ""
        return answer

    with pytest.raises(TmdbResponseError):
        _client(route)[0].series(42)


def _movie(releases: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": 77,
        "title": "The Quiet Pier",
        "imdb_id": "tt0000077",
        "release_date": "2019-06-14",
        "original_language": "fr",
        "alternative_titles": {"titles": [{"title": "Le Quai Calme"}, {"title": "Quiet Pier"}]},
        "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": releases}]},
    }


def test_a_movie_takes_the_earliest_date_of_each_kind_across_countries() -> None:
    payload = _movie(
        [
            {"type": 3, "release_date": "2019-06-14T00:00:00.000Z"},
            {"type": 4, "release_date": "2019-09-01T00:00:00.000Z"},
            {"type": 5, "release_date": "2019-10-01T00:00:00.000Z"},
            {"type": 6, "release_date": "2018-01-01T00:00:00.000Z"},
        ]
    )
    payload["release_dates"]["results"].append(
        {
            "iso_3166_1": "FR",
            "release_dates": [
                {"type": 3, "release_date": "2019-05-20T00:00:00.000Z"},
                {"type": 4, "release_date": "2019-12-01T00:00:00.000Z"},
            ],
        }
    )
    client, http = _client(lambda path, params: payload)
    movie = client.movie(77)

    assert (movie.title, movie.imdb_id, movie.year, movie.original_language) == (
        "The Quiet Pier",
        "tt0000077",
        2019,
        "fr",
    )
    assert movie.cinema_date == "2019-05-20T00:00:00+00:00"
    assert movie.digital_date == "2019-09-01T00:00:00+00:00"
    assert movie.physical_date == "2019-10-01T00:00:00+00:00"
    assert [a.title for a in movie.alt_titles] == ["Le Quai Calme", "Quiet Pier"]
    assert http.get.call_args.kwargs["params"]["append_to_response"] == (
        "alternative_titles,release_dates"
    )


def test_a_movie_with_no_release_of_a_kind_has_none_for_it() -> None:
    client, _ = _client(lambda path, params: _movie([{"type": 3, "release_date": "bad"}]))
    movie = client.movie(77)
    assert (movie.cinema_date, movie.digital_date, movie.physical_date) == (None, None, None)


def test_episode_groups_are_listed_and_one_groups_order_is_read() -> None:
    def route(path: str, params: dict[str, Any]) -> Any:
        if path == "/tv/42/episode_groups":
            return {
                "results": [
                    {
                        "id": "g1",
                        "name": "Absolute",
                        "type": 2,
                        "episode_count": 5,
                        "group_count": 1,
                    },
                    {"name": "no id"},
                ]
            }
        assert path == "/tv/episode_group/g1"
        return {
            "id": "g1",
            "name": "Absolute",
            "type": 2,
            "groups": [
                {
                    "order": 1,
                    "episodes": [
                        {"id": 11, "order": 0, "season_number": 1, "episode_number": 1},
                        {"id": 12, "order": 1, "season_number": 2, "episode_number": 1},
                    ],
                },
                {"order": 2, "episodes": [{"id": 13, "order": 0, "season_number": 2}]},
            ],
        }

    client, _ = _client(route)
    assert client.episode_groups(42) == (EpisodeGroupSummary("g1", "Absolute", 2, 5, 1),)
    group = client.episode_group("g1")
    assert [(e.tmdb_episode_id, e.group_order, e.episode_order) for e in group.episodes] == [
        (11, 1, 0),
        (12, 1, 1),
    ]
    assert (group.episodes[1].season_number, group.episodes[1].episode_number) == (2, 1)


def test_find_by_tvdb_id_returns_the_series_and_the_episodes_it_matches() -> None:
    def route(path: str, params: dict[str, Any]) -> Any:
        assert (path, params) == ("/find/7001", {"external_source": "tvdb_id"})
        return {
            "tv_results": [{"id": 42}],
            "tv_episode_results": [
                {"id": 11002, "show_id": 42, "season_number": 1, "episode_number": 2},
                {"id": 5, "show_id": 42, "season_number": 1},
            ],
        }

    found = _client(route)[0].find_by_tvdb(7001)
    assert found.series_tmdb_id == 42
    assert found.episodes == (FoundEpisode(42, 11002, 1, 2),)


def test_find_by_tvdb_id_with_no_match_is_empty_not_an_error() -> None:
    found = _client(lambda p, q: {"tv_results": [], "tv_episode_results": []})[0].find_by_tvdb(1)
    assert (found.series_tmdb_id, found.episodes) == (None, ())


def test_changed_ids_reads_every_page_and_sends_the_dates() -> None:
    pages = {
        1: {"results": [{"id": 3}, {"id": 4}], "total_pages": 2},
        2: {"results": [{"id": 9, "adult": False}], "total_pages": 2},
    }
    client, http = _client(lambda path, params: pages[params["page"]])

    assert client.changed_ids("tv", date(2026, 12, 1), date(2026, 12, 3)) == (3, 4, 9)
    first = http.get.call_args_list[0]
    assert first.args[0] == "/tv/changes"
    assert first.kwargs["params"]["start_date"] == "2026-12-01"
    assert first.kwargs["params"]["end_date"] == "2026-12-03"


def test_changed_ids_refuses_a_kind_it_does_not_know() -> None:
    with pytest.raises(ValueError):
        _client(lambda p, q: {})[0].changed_ids("person", date(2026, 12, 1), date(2026, 12, 2))


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (SafeHTTPError(401, "bad", "api.themoviedb.org/3/tv/1"), TmdbAuthError),
        (SafeHTTPError(403, "bad", "api.themoviedb.org/3/tv/1"), TmdbAuthError),
        (SafeHTTPError(404, "none", "api.themoviedb.org/3/tv/1"), TmdbNotFoundError),
        (SafeHTTPError(503, "down", "api.themoviedb.org/3/tv/1"), TmdbError),
        (
            SafeHTTPError(0, "transport error: ReadTimeout", "api.themoviedb.org/3/tv/1"),
            TmdbUnreachableError,
        ),
        (requests.ConnectionError("reset"), TmdbUnreachableError),
        (ValueError("not json"), TmdbResponseError),
        ([1, 2], TmdbResponseError),
    ],
)
def test_a_failed_call_raises_a_typed_error(raised: object, expected: type[Exception]) -> None:
    client, _ = _client(lambda path, params: raised)
    with pytest.raises(expected):
        client.series(42)


def test_a_rate_limit_carries_the_retry_after() -> None:
    limited = SafeHTTPRateLimited(429, "slow", "api.themoviedb.org/3/tv/1", 12.0)
    with pytest.raises(TmdbRateLimitedError) as caught:
        _client(lambda path, params: limited)[0].movie(1)
    assert caught.value.retry_after == 12.0


def test_the_token_is_sent_as_a_header_and_never_shows_in_an_error() -> None:
    leaky = SafeHTTPError(
        500, f"Bearer {TOKEN} rejected", f"api.themoviedb.org/3/tv/1?api_key={TOKEN}", (TOKEN,)
    )
    client, http = _client(lambda path, params: leaky)
    with pytest.raises(TmdbError) as caught:
        client.series(42)

    assert TOKEN not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    call = http.get.call_args
    assert call.kwargs["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in str(call.args) + str(call.kwargs["params"])
    assert call.kwargs["redact"] == (TOKEN,)


def test_the_size_cap_fits_a_very_large_series() -> None:
    client, http = _client(_series_route({1: 1}))
    client.series(42)
    assert {c.kwargs["max_bytes"] for c in http.get.call_args_list} == {20 * 1024 * 1024}


def _with_runtimes(show_run_time: list[Any], episode_runtimes: dict[int, Any]) -> Route:
    """The made-up show with its show-level run times and its episodes' own runtimes."""
    base = _series_route({1: 3})

    def route(path: str, params: dict[str, Any]) -> Any:
        answer = base(path, params)
        if path == "/tv/42":
            answer["episode_run_time"] = show_run_time
            for number, runtime in episode_runtimes.items():
                if "season/1" in answer:
                    answer["season/1"]["episodes"][number - 1]["runtime"] = runtime
        return answer

    return route


def test_a_series_takes_its_runtime_from_the_show_and_each_episode_its_own() -> None:
    client, _ = _client(_with_runtimes([45, 60], {1: 44, 2: 0}))
    series = client.series(42)

    assert series.runtime_minutes == 45
    assert [e.runtime_minutes for e in series.seasons[0].episodes] == [44, None, None]


def test_a_series_without_a_show_runtime_takes_the_median_of_its_episodes() -> None:
    client, _ = _client(_with_runtimes([], {1: 42, 2: 50, 3: 44}))
    assert client.series(42).runtime_minutes == 44


def test_a_series_nobody_gave_a_runtime_has_none() -> None:
    client, _ = _client(_with_runtimes([], {}))
    assert client.series(42).runtime_minutes is None


def test_a_movie_has_its_runtime_and_a_zero_runtime_is_none() -> None:
    client, _ = _client(lambda path, params: {**_movie([]), "runtime": 118})
    assert client.movie(77).runtime_minutes == 118
    client, _ = _client(lambda path, params: {**_movie([]), "runtime": 0})
    assert client.movie(77).runtime_minutes is None


def test_a_movie_keeps_the_years_of_its_premiere_and_cinema_dates_in_any_country() -> None:
    payload = _movie(
        [
            {"type": 1, "release_date": "2018-09-01T00:00:00.000Z"},
            {"type": 3, "release_date": "bad"},
            {"type": 4, "release_date": "2021-01-01T00:00:00.000Z"},
        ]
    )
    payload["release_dates"]["results"].append(
        {
            "iso_3166_1": "FR",
            "release_dates": [
                {"type": 2, "release_date": "2019-02-01T00:00:00.000Z"},
                {"type": 5, "release_date": "2020-01-10T00:00:00.000Z"},
                {"type": 6, "release_date": "2022-01-01T00:00:00.000Z"},
            ],
        }
    )
    client, _ = _client(lambda path, params: payload)
    assert client.movie(77).release_years == (2018, 2019)


def test_a_search_by_name_gives_each_shows_names_year_and_popularity():
    def route(path, params):
        assert (path, params["query"]) == ("/search/tv", "Harbour Lights")
        return {
            "results": [
                {"id": 7, "name": "Harbour Lights", "original_name": "Luces", "popularity": 3,
                 "first_air_date": "2024-02-22"},
                {"name": "no id"},
                {"id": 8, "name": "Harbour Lights"},
            ]
        }  # fmt: skip

    client, http = _client(route)
    first, second = client.named("Harbour Lights")
    assert (first.names, first.year, first.popularity) == (("Harbour Lights", "Luces"), 2024, 3.0)
    assert (second.tmdb_id, second.year) == (8, None)
    assert http.get.call_count == 1


def test_a_search_for_films_by_name_asks_for_those_released_in_a_year():
    def route(path, params):
        assert (path, params["query"], params["year"]) == ("/search/movie", "Lantern", "2019")
        return {
            "results": [
                {"id": 7, "title": "Lantern", "original_title": "Laterne", "popularity": 3,
                 "release_date": "2018-12-30"},
            ]
        }  # fmt: skip

    client, _ = _client(route)
    [film] = client.named_films("Lantern", 2019)
    assert (film.names, film.year) == (("Lantern", "Laterne"), 2018)


def test_some_seasons_of_a_series_are_one_call_and_those_it_lacks_are_empty():
    def route(path, params):
        assert _appends(params) == ["external_ids", "season/1", "season/4"]
        return {
            "name": "Harbour Lights", "status": "Ended", "external_ids": {"tvdb_id": 44},
            "season/1": {"episodes": [{**_episode(1, 1), "runtime": 60}]},
        }  # fmt: skip

    client, http = _client(route)
    info = client.some_seasons(7, [4, 1])
    assert (info.tvdb_id, info.runtime_minutes) == (44, 60)
    assert [len(s.episodes) for s in info.seasons] == [1, 0]
    assert http.get.call_count == 1


@pytest.mark.parametrize(
    ("original", "kept"),
    [
        ("Les Lumières du Port", True),
        ("The Quiet Pier", False),
        ("the quiet pier!", False),
        ("静かな桟橋", False),
    ],
)
def test_an_original_title_in_latin_letters_that_differs_is_another_name(original, kept) -> None:
    film, _ = _client(lambda path, params: {**_movie([]), "original_title": original})
    route = _series_route({1: 1})
    record = {"name": "The Quiet Pier", "original_name": original}
    show, _ = _client(
        lambda path, params: {} if path == "/search/tv" else {**route(path, params), **record}
    )

    for info in (film.movie(77), show.series(42)):
        assert [a.title for a in info.alt_titles if a.source == "original"] == (
            [original] if kept else []
        )


@pytest.mark.parametrize(
    ("name", "origins", "marked"),
    [
        ("Harbour Lights", ["GB"], ["Harbour Lights (UK)"]),
        ("Harbour Lights", ["US"], ["Harbour Lights (US)"]),
        ("Harbour Lights", ["AU"], ["Harbour Lights (AU)", "Harbour Lights (Australia)"]),
        ("Harbour Lights", ["NZ", "CA"], ["Harbour Lights (NZ)", "Harbour Lights (CA)"]),
        ("Harbour Lights", ["FR", "JP"], []),
        ("Harbour Lights", None, []),
        ("Harbour Lights (UK)", ["GB"], []),
        ("Harbour Lights US", ["US"], []),
        ("Between Us", ["US"], ["Between Us (US)"]),
    ],
)
def test_a_show_is_also_known_with_the_mark_of_its_country(name, origins, marked) -> None:
    route = _series_route({1: 1})
    record = {"name": name, "origin_country": origins}
    client, _ = _client(lambda path, params: {**route(path, params), **record})

    assert [a.title for a in client.series(42).alt_titles if a.source == "country"] == marked


def test_the_country_names_cost_no_call_in_the_namesake_lookup() -> None:
    route = _series_route({1: 1})
    record = {"origin_country": ["US", "GB", "AU", "NZ", "CA"], "alternative_titles": {}}
    client, _ = _client(lambda path, params: {**route(path, params), **record})
    asked: list[str] = []

    _of_one_name(client.series(42), lambda name: asked.append(name) or (), name_of)

    assert asked == ["Harbour Lights"]


@pytest.mark.parametrize(
    ("name", "language", "spelt"),
    [
        ("Die Möwenbrücke", "de", ["Die Moewenbruecke"]),
        ("Möwenbrücke", "sv", []),
        ("M*A*S*H", "en", ["MASH"]),
        ("Harbour Lights", "de", []),
    ],
)
def test_a_show_is_also_known_as_posts_write_its_name(name, language, spelt) -> None:
    route = _series_route({1: 1})
    record = {"name": name, "original_name": name, "original_language": language}
    record["alternative_titles"] = {}
    client, _ = _client(
        lambda path, params: {} if path == "/search/tv" else {**route(path, params), **record}
    )

    assert [a.title for a in client.series(42).alt_titles if a.source == "tmdb"] == spelt


def test_a_german_original_title_is_also_known_with_its_umlauts_written_out() -> None:
    record = {"title": "Gull Bridge", "original_title": "Möwenbrücke", "original_language": "de"}
    client, _ = _client(
        lambda path, params: {} if path == "/search/movie" else {**_movie([]), **record}
    )

    assert "Moewenbruecke" in [a.title for a in client.movie(77).alt_titles]


@pytest.mark.parametrize(
    ("others", "spelt"),
    [([], ["Die Moewenbruecke"]), ([{"id": 2, "title": "Die Moewenbruecke"}], [])],
)
def test_a_films_written_out_spelling_is_left_to_another_film_that_is_named_so(others, spelt):
    record = {"title": "Die Möwenbrücke", "original_language": "de", "release_date": "2019-05-01"}
    record["alternative_titles"] = {}
    found = {"results": [{**o, "release_date": "2019-03-01"} for o in others]}
    client, _ = _client(
        lambda path, params: found if path == "/search/movie" else {**_movie([]), **record}
    )

    assert [a.title for a in client.movie(77).alt_titles if a.source == "tmdb"] == spelt
