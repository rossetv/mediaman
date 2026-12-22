"""Tests for the unified TMDB client and shaping helpers."""

from __future__ import annotations

import pytest
import requests

from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.platform.crypto import encrypt_value
from mediaman.platform.db import init_db
from mediaman.platform.http import SafeHTTPError


@pytest.fixture
def conn(db_path):
    c = init_db(str(db_path))
    yield c
    c.close()


def _set_token(conn, value, encrypted=0):
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) "
        "VALUES ('tmdb_read_token', ?, ?, datetime('now'))",
        (value, encrypted),
    )
    conn.commit()


def _movie_search_payload():
    return {
        "results": [
            {
                "id": 438631,
                "title": "Dune",
                "release_date": "2021-10-22",
                "overview": "A noble family...",
                "poster_path": "/p.jpg",
                "vote_average": 8.012,
            }
        ]
    }


def _movie_details_payload():
    return {
        "id": 438631,
        "title": "Dune",
        "release_date": "2021-10-22",
        "tagline": "Fear is the mind-killer.",
        "overview": "A noble family...",
        "poster_path": "/p.jpg",
        "runtime": 155,
        "genres": [{"name": "Sci-Fi"}, {"name": "Adventure"}],
        "vote_average": 8.0,
        "videos": {
            "results": [
                {"site": "YouTube", "type": "Teaser", "key": "teaser1"},
                {"site": "YouTube", "type": "Trailer", "key": "abc123"},
            ]
        },
        "credits": {
            "crew": [
                {"job": "Writer", "name": "Unknown"},
                {"job": "Director", "name": "Denis Villeneuve"},
            ],
            "cast": [{"name": f"Actor {i}", "character": f"Role {i}"} for i in range(10)],
        },
    }


def _tv_details_payload():
    return {
        "id": 12345,
        "name": "Arcane",
        "first_air_date": "2021-11-06",
        "tagline": "Welcome to the Playground.",
        "overview": "Amid the stark discord...",
        "poster_path": "/a.jpg",
        "episode_run_time": [42, 45],
        "genres": [{"name": "Animation"}],
        "vote_average": 8.8,
        "created_by": [{"name": "Christian Linke"}, {"name": "Alex Yee"}],
        "videos": {"results": [{"site": "YouTube", "type": "Trailer", "key": "vid123"}]},
        "credits": {
            "cast": [{"name": "Hailee Steinfeld", "character": "Vi"}],
        },
    }


class TestFromDb:
    def test_returns_none_when_token_missing(self, conn, secret_key):
        assert TmdbClient.from_db(conn, secret_key) is None

    def test_returns_none_when_token_blank(self, conn, secret_key):
        _set_token(conn, "")
        assert TmdbClient.from_db(conn, secret_key) is None

    def test_builds_client_with_plain_token(self, conn, secret_key):
        _set_token(conn, "plain-token")
        client = TmdbClient.from_db(conn, secret_key)
        assert client is not None
        assert client._headers["Authorization"] == "Bearer plain-token"

    def test_decrypts_encrypted_token(self, conn, secret_key):
        ct = encrypt_value("real-token", secret_key, conn=conn, aad=b"tmdb_read_token")
        _set_token(conn, ct, encrypted=1)
        client = TmdbClient.from_db(conn, secret_key)
        assert client is not None
        assert client._headers["Authorization"] == "Bearer real-token"

    def test_returns_none_on_decrypt_failure(self, conn, secret_key):
        _set_token(conn, "garbage-that-cant-be-decrypted", encrypted=1)
        assert TmdbClient.from_db(conn, secret_key) is None

    def test_a_client_that_does_not_retry_is_not_the_one_that_does(
        self, conn, secret_key, fake_http, fake_response, monkeypatch
    ):
        monkeypatch.setattr("time.sleep", lambda _s: None)
        _set_token(conn, "token")
        fake_http.default(fake_response(status=503))

        tries = []
        for retry in (True, False):
            client = TmdbClient.from_db(conn, secret_key, timeout=3.0, retry=retry)
            fake_http.calls.clear()
            client.details("movie", 1)
            tries.append(len(fake_http.calls))

        assert tries == [3, 1]
        assert fake_http.calls[0][2]["timeout"] == (3.0, 3.0)


class TestSearch:
    def test_movie_search_returns_first_result(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(json_data=_movie_search_payload()))
        client = TmdbClient("token")
        result = client.search("Dune")
        assert result["id"] == 438631
        _, url, kwargs = fake_http.calls[0]
        assert kwargs["headers"]["Authorization"] == "Bearer token"
        assert url.endswith("/search/movie")
        params = kwargs["params"]
        assert params["query"] == "Dune"
        assert "year" not in params

    def test_movie_search_with_year(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(json_data=_movie_search_payload()))
        client = TmdbClient("token")
        client.search("Dune", year=2021, media_type="movie")
        assert fake_http.calls[0][2]["params"]["year"] == 2021

    def test_tv_search_uses_first_air_date_year(self, fake_http, fake_response):
        fake_http.queue(
            "GET",
            fake_response(
                json_data={"results": [{"id": 1, "name": "X", "first_air_date": "2021-01-01"}]}
            ),
        )
        client = TmdbClient("token")
        client.search("Arcane", year=2021, media_type="tv")
        _, url, kwargs = fake_http.calls[0]
        assert url.endswith("/search/tv")
        assert kwargs["params"]["first_air_date_year"] == 2021

    def test_search_results_or_raise_raises_on_a_failure_and_gives_every_result_or_none(
        self, fake_http, fake_response
    ):
        client = TmdbClient("token")
        fake_http.queue("GET", fake_response(json_data={"results": []}))
        assert client.search_results_or_raise("Dune") == []

        found = [{"id": 1, "title": "Dune"}, {"id": 2, "title": "Dune"}]
        fake_http.queue("GET", fake_response(json_data={"results": found}))
        assert client.search_results_or_raise("Dune") == found

        fake_http.queue("GET", fake_response(status=500))
        with pytest.raises(SafeHTTPError):
            client.search_results_or_raise("Dune", year=2021)

    @pytest.mark.parametrize("media_type", ["movie", "tv"])
    def test_a_title_search_gives_no_adult_title(self, fake_http, fake_response, media_type):
        found = [{"id": 1, "title": "Dune", "adult": True}, {"id": 2, "title": "Dune"}]
        fake_http.queue("GET", fake_response(json_data={"results": found}))
        results = TmdbClient("token").search_results_or_raise("Dune", media_type=media_type)
        assert [r["id"] for r in results] == [2]
        assert fake_http.calls[0][2]["params"]["include_adult"] == "false"

    def test_returns_none_on_empty_results(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(json_data={"results": []}))
        client = TmdbClient("token")
        assert client.search("Nothing") is None

    def test_returns_none_on_http_error(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(status=500, text="no"))
        client = TmdbClient("token")
        assert client.search("Dune") is None

    def test_returns_none_on_exception(self, fake_http):
        fake_http.raise_on("GET", requests.ConnectionError("timeout"))
        client = TmdbClient("token")
        assert client.search("Dune") is None

    def test_a_non_object_payload_is_a_failed_search(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(json_data=["not", "an", "object"]))
        client = TmdbClient("token")
        assert client.search("Dune") is None
        fake_http.queue("GET", fake_response(json_data="text"))
        with pytest.raises(ValueError):
            client.search_results_or_raise("Dune")


class TestSearchMulti:
    def test_returns_raw_first_result(self, fake_http, fake_response):
        fake_http.queue(
            "GET",
            fake_response(
                json_data={
                    "results": [
                        {"media_type": "person", "id": 999},
                        {"media_type": "movie", "id": 1, "poster_path": "/x.jpg"},
                    ]
                }
            ),
        )
        client = TmdbClient("token")
        result = client.search_multi("Anything")
        assert result["id"] == 999

    def test_returns_none_on_failure(self, fake_http):
        fake_http.raise_on("GET", requests.ConnectionError("boom"))
        client = TmdbClient("token")
        assert client.search_multi("x") is None

    def test_a_non_object_payload_returns_none(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(json_data=["not", "an", "object"]))
        client = TmdbClient("token")
        assert client.search_multi("x") is None
        fake_http.queue("GET", fake_response(json_data={"results": ["not", "an", "object"]}))
        assert client.search_multi("x") is None


class TestLists:
    def test_adult_titles_and_people_are_neither_asked_for_nor_listed(
        self, fake_http, fake_response
    ):
        results = [{"id": 1, "adult": True}, {"id": 2, "adult": False}, {"id": 3}]
        fake_http.queue("GET", fake_response(json_data={"results": results}))

        found = TmdbClient("token").search_multi_paged("x")

        assert [r["id"] for r in found] == [2, 3]
        assert fake_http.calls[0][2]["params"]["include_adult"] == "false"


class TestDetails:
    def test_movie_details_appends_videos_credits_and_release_dates(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(json_data=_movie_details_payload()))
        client = TmdbClient("token")
        data = client.details("movie", 438631)
        assert data["id"] == 438631
        _, url, kwargs = fake_http.calls[0]
        assert url.endswith("/movie/438631")
        assert kwargs["params"]["append_to_response"] == "videos,credits,release_dates"

    def test_tv_details_uses_tv_endpoint(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(json_data=_tv_details_payload()))
        client = TmdbClient("token")
        client.details("tv", 12345)
        assert fake_http.calls[0][1].endswith("/tv/12345")
        params = fake_http.calls[0][2]["params"]
        assert params["append_to_response"] == "videos,credits,content_ratings,external_ids"

    def test_returns_none_on_http_error(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(status=500))
        client = TmdbClient("token")
        assert client.details("movie", 1) is None

    def test_returns_none_on_exception(self, fake_http):
        fake_http.raise_on("GET", requests.ConnectionError("down"))
        client = TmdbClient("token")
        assert client.details("movie", 1) is None


class TestPosterPath:
    def test_the_poster_is_read_with_one_plain_request_that_appends_nothing(
        self, fake_http, fake_response
    ):
        fake_http.queue("GET", fake_response(json_data={"id": 7, "poster_path": "/p.jpg"}))
        assert TmdbClient("token").poster_path("tv", 7) == "/p.jpg"
        _, url, kwargs = fake_http.calls[0]
        assert url.endswith("/tv/7")
        assert "append_to_response" not in (kwargs.get("params") or {})

    def test_a_title_without_a_poster_gives_none(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(json_data={"id": 7, "poster_path": None}))
        assert TmdbClient("token").poster_path("movie", 7) is None

    def test_a_failed_request_raises_so_an_outage_is_not_a_missing_poster(self, fake_http):
        fake_http.raise_on("GET", requests.ConnectionError("down"))
        with pytest.raises(SafeHTTPError):
            TmdbClient("token", retry=False).poster_path("movie", 7)


class TestSeason:
    def test_a_season_is_asked_for_by_its_number(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(json_data={"overview": "A start.", "episodes": []}))

        assert TmdbClient("token").season(77, 2)["overview"] == "A start."
        assert fake_http.calls[0][1].endswith("/tv/77/season/2")

    def test_an_answer_without_episodes_is_no_season(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(json_data={"success": False}))

        with pytest.raises(ValueError):
            TmdbClient("token").season(77, 2)


class TestFindByTvdb:
    def test_returns_first_tv_result_id(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(json_data={"tv_results": [{"id": 77}, {"id": 8}]}))
        assert TmdbClient("token").find_by_tvdb(555) == 77
        _, url, kwargs = fake_http.calls[0]
        assert url.endswith("/find/555")
        assert kwargs["params"] == {"external_source": "tvdb_id"}

    def test_returns_none_when_no_match(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(json_data={"tv_results": []}))
        assert TmdbClient("token").find_by_tvdb(1) is None

    def test_an_http_error_raises_rather_than_reading_as_no_match(self, fake_http, fake_response):
        fake_http.queue("GET", fake_response(status=500))
        with pytest.raises(SafeHTTPError):
            TmdbClient("token").find_by_tvdb(1)

    def test_a_connection_failure_raises_rather_than_reading_as_no_match(self, fake_http):
        fake_http.raise_on("GET", requests.ConnectionError("down"))
        with pytest.raises(SafeHTTPError):
            TmdbClient("token").find_by_tvdb(1)


class TestOddShapes:
    @pytest.mark.parametrize(
        "odd",
        [float("nan"), float("inf"), pytest.param(10**400, id="huge"), "text", [None], {"a": 1}],
    )
    def test_a_card_and_a_detail_are_made_without_what_is_odd(self, odd):
        names = [
            "release_date",
            "poster_path",
            "vote_average",
            "genres",
            "credits",
            "created_by",
            "videos",
        ]
        payload = {"id": 5, **dict.fromkeys([*names, "episode_run_time"], odd), "runtime": [odd]}

        card = TmdbClient.shape_card(payload)
        detail = [TmdbClient.shape_detail(payload, media_type=m) for m in ("movie", "tv")]

        assert (card["tmdb_id"], card["year"], card["poster_url"], card["rating"]) == (
            5,
            None,
            None,
            None,
        )
        assert [(d["runtime"], d["cast_json"], d["trailer_key"]) for d in detail] == [
            (None, None, None)
        ] * 2


class TestCertificate:
    def test_movie_prefers_us_and_skips_blank(self):
        details = {
            "release_dates": {
                "results": [
                    {"iso_3166_1": "GB", "release_dates": [{"certification": "15"}]},
                    {
                        "iso_3166_1": "US",
                        "release_dates": [{"certification": ""}, {"certification": "PG-13"}],
                    },
                ]
            }
        }
        assert TmdbClient.certificate(details, "movie") == "PG-13"

    def test_movie_without_us_is_none(self):
        details = {
            "release_dates": {
                "results": [{"iso_3166_1": "GB", "release_dates": [{"certification": "15"}]}]
            }
        }
        assert TmdbClient.certificate(details, "movie") is None

    def test_tv_uses_us_content_rating(self):
        details = {
            "content_ratings": {
                "results": [
                    {"iso_3166_1": "DE", "rating": "12"},
                    {"iso_3166_1": "US", "rating": "TV-MA"},
                ]
            }
        }
        assert TmdbClient.certificate(details, "tv") == "TV-MA"

    def test_missing_data_is_none(self):
        assert TmdbClient.certificate({}, "movie") is None
        assert TmdbClient.certificate({}, "tv") is None


class TestShapeCard:
    def test_movie_payload(self):
        card = TmdbClient.shape_card(_movie_search_payload()["results"][0])
        assert card["tmdb_id"] == 438631
        assert card["year"] == 2021
        assert card["poster_url"] == "https://image.tmdb.org/t/p/w300/p.jpg"
        # vote_average 8.012 rounded to 1dp
        assert card["rating"] == 8.0
        assert card["description"] == "A noble family..."

    def test_tv_payload_uses_first_air_date(self):
        item = {
            "id": 5,
            "name": "X",
            "first_air_date": "2024-05-05",
            "overview": "O",
            "poster_path": None,
            "vote_average": 0,  # zero is a valid rating — must not be discarded
        }
        card = TmdbClient.shape_card(item)
        assert card["year"] == 2024
        assert card["poster_url"] is None
        assert card["rating"] == 0.0  # 0 is not None, so it is preserved

    def test_missing_fields_return_safe_defaults(self):
        card = TmdbClient.shape_card({"id": 1})
        assert card["year"] is None
        assert card["poster_url"] is None
        assert card["rating"] is None
        assert card["description"] == ""

    def test_malformed_year_is_none(self):
        # release_date may be an empty string or malformed — don't crash
        card = TmdbClient.shape_card({"id": 1, "release_date": ""})
        assert card["year"] is None

    def test_rating_rounded_to_1dp(self):
        card = TmdbClient.shape_card({"id": 1, "vote_average": 7.456})
        assert card["rating"] == 7.5

    def test_zero_vote_average_yields_zero_rating(self):
        """vote_average=0.0 is a valid (if unusual) score; must not be None."""
        card = TmdbClient.shape_card({"id": 1, "vote_average": 0.0})
        assert card["rating"] == 0.0

    def test_none_vote_average_yields_none_rating(self):
        card = TmdbClient.shape_card({"id": 1})
        assert card["rating"] is None

    def test_poster_path_without_leading_slash_is_rejected(self):
        card = TmdbClient.shape_card({"id": 1, "poster_path": "noslash.jpg"})
        assert card["poster_url"] is None

    def test_poster_path_with_leading_slash_builds_url(self):
        card = TmdbClient.shape_card({"id": 1, "poster_path": "/abc.jpg"})
        assert card["poster_url"] == "https://image.tmdb.org/t/p/w300/abc.jpg"


class TestShapeDetail:
    def test_movie_details(self):
        out = TmdbClient.shape_detail(_movie_details_payload(), media_type="movie")
        assert out["tagline"] == "Fear is the mind-killer."
        assert out["runtime"] == 155
        # genres serialised as JSON string — matches suggestions table format
        assert out["genres"] == '["Sci-Fi", "Adventure"]'
        assert out["director"] == "Denis Villeneuve"
        # Cast truncated to top 8 with name + character only
        import json

        cast = json.loads(out["cast_json"])
        assert len(cast) == 8
        assert cast[0] == {"name": "Actor 0", "character": "Role 0"}
        # First Trailer wins even though a Teaser appeared first
        assert out["trailer_key"] == "abc123"

    def test_tv_details_picks_first_runtime_and_creator(self):
        out = TmdbClient.shape_detail(_tv_details_payload(), media_type="tv")
        # episode_run_time is [42, 45] — first value used
        assert out["runtime"] == 42
        # First creator used for director field
        assert out["director"] == "Christian Linke"
        assert out["trailer_key"] == "vid123"

    def test_missing_tagline_yields_none(self):
        out = TmdbClient.shape_detail({"id": 1, "tagline": ""}, media_type="movie")
        assert out["tagline"] is None

    def test_no_runtime_for_tv_when_missing(self):
        out = TmdbClient.shape_detail({"id": 1, "episode_run_time": []}, media_type="tv")
        assert out["runtime"] is None

    def test_empty_genres_returns_none(self):
        out = TmdbClient.shape_detail({"id": 1, "genres": []}, media_type="movie")
        assert out["genres"] is None

    def test_missing_director_returns_none(self):
        out = TmdbClient.shape_detail(
            {"id": 1, "credits": {"crew": [{"job": "Writer", "name": "W"}]}},
            media_type="movie",
        )
        assert out["director"] is None

    def test_empty_cast_returns_none_cast_json(self):
        out = TmdbClient.shape_detail({"id": 1, "credits": {"cast": []}}, media_type="movie")
        assert out["cast_json"] is None

    def test_trailer_skips_non_youtube(self):
        out = TmdbClient.shape_detail(
            {
                "id": 1,
                "videos": {
                    "results": [
                        {"site": "Vimeo", "type": "Trailer", "key": "vim1"},
                        {"site": "YouTube", "type": "Teaser", "key": "teaser"},
                        {"site": "YouTube", "type": "Trailer", "key": "yt"},
                    ]
                },
            },
            media_type="movie",
        )
        assert out["trailer_key"] == "yt"

    def test_missing_trailer_yields_none(self):
        out = TmdbClient.shape_detail({"id": 1}, media_type="movie")
        assert out["trailer_key"] is None


def test_a_raising_multi_search_tells_no_match_from_a_failure(fake_http, fake_response):
    client = TmdbClient("token")
    fake_http.queue("GET", fake_response(json_data={"results": []}))
    assert client.search_multi_paged_or_raise("Nowhere") == []

    fake_http.queue("GET", fake_response(status=500))
    with pytest.raises(SafeHTTPError):
        client.search_multi_paged_or_raise("Nowhere")
    fake_http.raise_on("GET", requests.ConnectionError("down"))
    with pytest.raises(SafeHTTPError):
        client.search_multi_paged_or_raise("Nowhere")
    assert client.search_multi_paged("Nowhere") == []
