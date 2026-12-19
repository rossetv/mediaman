"""Tests for mediaman.domain.acquisition.fetcher._sonarr."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
import requests

# rationale: make_arr_card, fetch_sonarr_queue, and _aggregate_pack_episodes
# are internal helpers not in __all__; _aggregate_pack_episodes in particular
# encapsulates a non-trivial pack-detection and size-dedup algorithm whose
# correctness cannot be observed through the public fetch_arr_queue surface.
from mediaman.domain.acquisition.fetcher._base import make_arr_card
from mediaman.domain.acquisition.fetcher._sonarr import (
    _aggregate_pack_episodes,
    fetch_sonarr_queue,
)


def _client(queue=None, series=None, episodes=None):
    c = MagicMock()
    c.get_queue.return_value = queue or []
    c.get_series.return_value = series or []
    c.get_episodes.return_value = episodes or []
    return c


def _series_payload(series_id=1, title="Breaking Bad", year=2008):
    return {"id": series_id, "title": title, "year": year, "images": []}


def _searching_series(**overrides):
    return {
        "id": 99,
        "title": "Andor",
        "year": 2022,
        "monitored": True,
        "statistics": {"episodeFileCount": 0},
        "images": [],
        "added": "2024-01-01T00:00:00Z",
        **overrides,
    }


def _queue_ep(
    series=None,
    ep_season=1,
    ep_num=1,
    ep_title="Pilot",
    size=500_000_000,
    sizeleft=0,
    status="completed",
    download_id="dl-001",
):
    return {
        "title": f"Breaking.Bad.S{ep_season:02d}E{ep_num:02d}",
        "series": series or _series_payload(),
        "episode": {"seasonNumber": ep_season, "episodeNumber": ep_num, "title": ep_title},
        "size": size,
        "sizeleft": sizeleft,
        "status": status,
        "downloadId": download_id,
    }


class TestMakeSonarrCard:
    def test_kind_is_series(self):
        card = make_arr_card("series", "Breaking Bad", source="Sonarr")
        assert card["kind"] == "series"

    def test_source_is_sonarr(self):
        card = make_arr_card("series", "Breaking Bad", source="Sonarr")
        assert card["source"] == "Sonarr"

    def test_dl_id_contains_title(self):
        card = make_arr_card("series", "Breaking Bad", source="Sonarr")
        assert "Breaking Bad" in card["dl_id"]

    def test_episodes_defaults_to_empty_list(self):
        card = make_arr_card("series", "Chernobyl", source="Sonarr")
        assert card["episodes"] == []

    def test_release_names_defaults_to_empty_list(self):
        card = make_arr_card("series", "Silo", source="Sonarr")
        assert card["release_names"] == []


class TestAggregatePackEpisodes:
    def _card_with_eps(self, eps):
        card = make_arr_card("series", "Test Show", source="Sonarr", episodes=eps)
        return card

    def test_individual_episodes_not_flagged_as_pack(self):
        eps = [
            {
                "label": "S01E01",
                "title": "Ep 1",
                "progress": 100,
                "size": 500_000_000,
                "sizeleft": 0,
                "download_id": "dl-001",
            },
            {
                "label": "S01E02",
                "title": "Ep 2",
                "progress": 100,
                "size": 600_000_000,
                "sizeleft": 0,
                "download_id": "dl-002",
            },
        ]
        card = self._card_with_eps(eps)
        _aggregate_pack_episodes(card, card_series_id=1)
        assert all(e["is_pack_episode"] is False for e in card["episodes"])
        assert card["size"] == 1_100_000_000
        assert card["episode_count"] == 2

    def test_pack_episodes_flagged_and_deduplicated(self):
        """Two episodes sharing a downloadId → both flagged pack; size counted once."""
        pack_ep = {
            "label": "S01E01",
            "title": "Ep 1",
            "progress": 100,
            "size": 2_000_000_000,
            "sizeleft": 0,
            "download_id": "pack-abc",
        }
        pack_ep2 = {
            "label": "S01E02",
            "title": "Ep 2",
            "progress": 100,
            "size": 2_000_000_000,
            "sizeleft": 0,
            "download_id": "pack-abc",
        }
        card = self._card_with_eps([pack_ep, pack_ep2])
        _aggregate_pack_episodes(card, card_series_id=1)
        assert all(e["is_pack_episode"] is True for e in card["episodes"])
        assert card["size"] == 2_000_000_000  # counted once

    def test_empty_download_id_distinct_keys(self):
        """Empty downloadIds are disambiguated by title+label so no double-counting."""
        eps = [
            {
                "label": "S01E01",
                "title": "Ep 1",
                "progress": 100,
                "size": 400_000_000,
                "sizeleft": 0,
                "download_id": "",
            },
            {
                "label": "S01E02",
                "title": "Ep 2",
                "progress": 100,
                "size": 500_000_000,
                "sizeleft": 0,
                "download_id": "",
            },
        ]
        card = self._card_with_eps(eps)
        _aggregate_pack_episodes(card, card_series_id=7)
        assert all(e["is_pack_episode"] is False for e in card["episodes"])
        assert card["size"] == 900_000_000

    def test_episodes_sorted_by_label(self):
        eps = [
            {
                "label": "S01E03",
                "title": "C",
                "progress": 0,
                "size": 0,
                "sizeleft": 0,
                "download_id": "x3",
            },
            {
                "label": "S01E01",
                "title": "A",
                "progress": 0,
                "size": 0,
                "sizeleft": 0,
                "download_id": "x1",
            },
        ]
        card = self._card_with_eps(eps)
        _aggregate_pack_episodes(card, card_series_id=1)
        assert [e["label"] for e in card["episodes"]] == ["S01E01", "S01E03"]


class TestFetchSonarrQueueItems:
    def test_single_episode_becomes_card(self):
        client = _client(queue=[_queue_ep()])
        cards = fetch_sonarr_queue(client)
        assert len(cards) == 1
        assert cards[0]["title"] == "Breaking Bad"
        assert cards[0]["kind"] == "series"

    def test_episodes_from_same_series_merged(self):
        """Two episodes of the same series → one card with two episodes."""
        sp = _series_payload()
        client = _client(
            queue=[
                _queue_ep(series=sp, ep_num=1, download_id="d1"),
                _queue_ep(series=sp, ep_num=2, download_id="d2"),
            ]
        )
        cards = fetch_sonarr_queue(client)
        assert len(cards) == 1
        assert cards[0]["episode_count"] == 2

    def test_bytes_left_of_a_show_never_count_an_episode_below_zero(self):
        sp = _series_payload()
        client = _client(
            queue=[
                _queue_ep(series=sp, ep_num=1, size=1_000, sizeleft=-300, download_id="d1"),
                _queue_ep(series=sp, ep_num=2, size=1_000, sizeleft=400, download_id="d2"),
            ]
        )
        card = fetch_sonarr_queue(client)[0]
        assert card["sizeleft"] == 400
        assert card["progress"] == 80

    def test_release_name_recorded(self):
        ep = _queue_ep()
        ep["title"] = "Breaking.Bad.S01E01.720p"
        client = _client(queue=[ep])
        cards = fetch_sonarr_queue(client)
        assert "Breaking.Bad.S01E01.720p" in cards[0]["release_names"]

    def test_empty_queue_returns_empty(self):
        client = _client(queue=[], series=[])
        assert fetch_sonarr_queue(client) == []


class TestFetchSonarrQueueSearching:
    def test_monitored_zero_files_appears(self):
        series = [
            {
                "id": 10,
                "title": "House of the Dragon",
                "year": 2022,
                "monitored": True,
                "statistics": {"episodeFileCount": 0},
                "images": [],
                "added": "2024-01-01T00:00:00Z",
                "titleSlug": "house-of-the-dragon",
            }
        ]
        client = _client(queue=[], series=series, episodes=[])
        cards = fetch_sonarr_queue(client)
        assert any(c["title"] == "House of the Dragon" for c in cards)

    def test_a_searching_show_carries_its_tmdb_id_for_its_poster(self):
        client = _client(series=[_searching_series(tmdbId=77)])
        (card,) = fetch_sonarr_queue(client)
        assert card["tmdb_id"] == 77

    def test_a_searching_show_carries_its_tvdb_id_for_its_requests(self):
        client = _client(series=[_searching_series(tvdbId=81)])
        (card,) = fetch_sonarr_queue(client)
        assert card["tvdb_id"] == 81

    def test_unmonitored_series_excluded(self):
        series = [
            {
                "id": 11,
                "title": "Cancelled Show",
                "year": 2019,
                "monitored": False,
                "statistics": {"episodeFileCount": 0},
                "images": [],
                "added": "2024-01-01T00:00:00Z",
            }
        ]
        client = _client(queue=[], series=series)
        cards = fetch_sonarr_queue(client)
        assert not any(c["title"] == "Cancelled Show" for c in cards)

    def test_series_with_files_excluded(self):
        series = [
            {
                "id": 12,
                "title": "Already Got It",
                "year": 2020,
                "monitored": True,
                "statistics": {"episodeFileCount": 5},
                "images": [],
                "added": "2024-01-01T00:00:00Z",
            }
        ]
        client = _client(queue=[], series=series)
        cards = fetch_sonarr_queue(client)
        assert not any(c["title"] == "Already Got It" for c in cards)

    def test_abandoned_show_is_not_listed(self):
        """Abandon leaves the series monitored with its seasons off and no files."""
        client = _client(
            series=[_searching_series(seasons=[{"seasonNumber": 1, "monitored": False}])]
        )
        assert fetch_sonarr_queue(client) == []

    def test_single_monitored_episode_in_an_unmonitored_season_is_listed(self):
        season = {
            "seasonNumber": 1,
            "monitored": False,
            "statistics": {"episodeCount": 1, "episodeFileCount": 0},
        }
        cards = fetch_sonarr_queue(_client(series=[_searching_series(seasons=[season])]))
        assert [c["title"] for c in cards] == ["Andor"]

    def test_a_season_with_an_episode_monitored_by_itself_can_be_abandoned(self):
        seasons = [
            {
                "seasonNumber": 1,
                "monitored": False,
                "statistics": {
                    "episodeCount": 1,
                    "episodeFileCount": 0,
                    "previousAiring": "2020-01-01T00:00:00Z",
                },
            },
            {"seasonNumber": 2, "monitored": True},
        ]
        (card,) = fetch_sonarr_queue(_client(series=[_searching_series(seasons=seasons)]))
        assert card["stuck_seasons"] == [
            {"number": 1, "missing_episodes": 1, "aired": True, "monitored": False},
            {"number": 2, "missing_episodes": 0, "aired": False, "monitored": True},
        ]

    def test_searching_show_names_every_monitored_season(self):
        """Without them the show has nothing Abandon can act on."""
        seasons = [
            {"seasonNumber": 0, "monitored": False},
            {
                "seasonNumber": 1,
                "monitored": True,
                "statistics": {"episodeCount": 8, "episodeFileCount": 0},
            },
            {"seasonNumber": 2, "monitored": True},
        ]
        (card,) = fetch_sonarr_queue(_client(series=[_searching_series(seasons=seasons)]))
        assert card["stuck_seasons"] == [
            {"number": 1, "missing_episodes": 8, "aired": False, "monitored": True},
            {"number": 2, "missing_episodes": 0, "aired": False, "monitored": True},
        ]

    def test_a_season_says_whether_any_of_it_has_aired(self):
        seasons = [
            {
                "seasonNumber": 1,
                "monitored": True,
                "statistics": {"episodeCount": 8, "previousAiring": "2020-01-01T00:00:00Z"},
            },
            {"seasonNumber": 2, "monitored": True},
            {"seasonNumber": 3, "monitored": True},
        ]
        episodes = [
            {"seasonNumber": 2, "airDateUtc": "2021-01-01T00:00:00Z"},
            {"seasonNumber": 3, "airDateUtc": "2099-01-01T00:00:00Z"},
            {"seasonNumber": 3},
        ]
        (card,) = fetch_sonarr_queue(
            _client(series=[_searching_series(seasons=seasons)], episodes=episodes)
        )
        assert [s["aired"] for s in card["stuck_seasons"]] == [True, True, False]

    _S2_NEXT = {"seasonNumber": 2, "airDateUtc": "2099-01-01T00:00:00Z"}

    def _card(self, monitored, episodes):
        seasons = [{"seasonNumber": n, "monitored": n in monitored} for n in (0, 1, 2)]
        (card,) = fetch_sonarr_queue(
            _client(series=[_searching_series(seasons=seasons)], episodes=episodes)
        )
        return card

    def test_show_whose_only_monitored_season_has_not_aired_is_upcoming(self):
        card = self._card(
            {2}, [{"seasonNumber": 1, "airDateUtc": "2015-01-01T00:00:00Z"}, self._S2_NEXT]
        )
        assert card["is_upcoming"] is True
        assert card["release_label"] == "Premieres 1 Jan 2099"
        assert card["released_at"] == 0.0

    @pytest.mark.parametrize("season_2", [[{"seasonNumber": 2}], []], ids=["undated", "unlisted"])
    def test_show_with_nothing_aired_to_fetch_is_not_searched_for(self, season_2):
        card = self._card(
            {2}, [{"seasonNumber": 1, "airDateUtc": "2015-01-01T00:00:00Z"}, *season_2]
        )
        assert (card["is_upcoming"], card["release_label"]) == (True, "Not yet aired")

    def test_show_whose_episodes_cannot_be_read_is_still_searching(self):
        client = _client(series=[_searching_series(status="continuing")])
        client.get_episodes.side_effect = requests.ConnectionError
        (card,) = fetch_sonarr_queue(client)
        assert card["is_upcoming"] is False

    def test_continuing_show_sonarr_lists_no_episode_of_is_still_searching(self):
        """Just added, Sonarr has yet to refresh it: it may have aired for years."""
        series = _searching_series(
            status="continuing", seasons=[{"seasonNumber": 1, "monitored": True}]
        )
        (card,) = fetch_sonarr_queue(_client(series=[series], episodes=[]))
        assert card["is_upcoming"] is False

    def test_monitored_season_whose_aired_episodes_are_unmonitored_has_aired(self):
        card = self._card(
            {2},
            [
                {"seasonNumber": 2, "monitored": False, "airDateUtc": "2015-01-01T00:00:00Z"},
                {"seasonNumber": 2, "monitored": True},
            ],
        )
        assert (card["is_upcoming"], card["release_label"]) == (False, "")

    def test_ended_show_with_an_undated_season_is_still_searching(self):
        series = _searching_series(status="ended", seasons=[{"seasonNumber": 2, "monitored": True}])
        (card,) = fetch_sonarr_queue(_client(series=[series], episodes=[{"seasonNumber": 2}]))
        assert card["is_upcoming"] is False

    def test_show_with_a_monitored_aired_season_is_searching(self):
        card = self._card(
            {1, 2}, [{"seasonNumber": 1, "airDateUtc": "2015-01-01T00:00:00Z"}, self._S2_NEXT]
        )
        assert card["is_upcoming"] is False

    def test_aired_episode_monitored_by_itself_is_being_searched(self):
        episode = {"seasonNumber": 1, "monitored": True, "airDateUtc": "2015-01-01T00:00:00Z"}
        assert self._card({2}, [episode, self._S2_NEXT])["is_upcoming"] is False

    @pytest.mark.parametrize("other", [0, 2])
    def test_release_date_leaves_out_specials_and_unmonitored_seasons(self, other):
        """A show searched for an old season is not fresh because something else aired since."""
        card = self._card(
            {0, 1},
            [
                {"seasonNumber": 1, "airDateUtc": "2015-01-01T00:00:00Z"},
                {"seasonNumber": other, "airDateUtc": "2020-01-01T00:00:00Z"},
            ],
        )
        assert card["released_at"] == datetime(2015, 1, 1, tzinfo=UTC).timestamp()

    def test_get_series_exception_does_not_crash(self):
        """Network error from get_series is swallowed; queue cards returned."""
        import requests

        client = MagicMock()
        client.get_queue.return_value = [_queue_ep()]
        client.get_series.side_effect = requests.RequestException("down")
        cards = fetch_sonarr_queue(client)
        assert any(c["title"] == "Breaking Bad" for c in cards)

    def test_get_series_safehttp_503_does_not_crash(self):
        """A 503 from Sonarr (raised as ``SafeHTTPError``) is caught.

        Regression: ``SafeHTTPClient`` raises
        ``SafeHTTPError`` (NOT a ``RequestException`` subclass) for
        non-2xx responses; the previous code dropped every already-
        collected card when get_series returned 503.
        """
        from mediaman.platform.http import SafeHTTPError

        client = MagicMock()
        client.get_queue.return_value = [_queue_ep()]
        client.get_series.side_effect = SafeHTTPError(503, "down", "/api/v3/series")
        cards = fetch_sonarr_queue(client)
        assert any(c["title"] == "Breaking Bad" for c in cards)

    def test_get_episodes_safehttp_503_recovers(self):
        """A 503 from get_episodes is caught; the searching card still appears.

        Regression: ``get_episodes``
        sits inside the still-searching loop and previously only caught
        ``RequestException`` — a 503 propagated to the outer handler and
        wiped the partial result.
        """
        from mediaman.platform.http import SafeHTTPError

        client = MagicMock()
        client.get_queue.return_value = []
        client.get_series.return_value = [
            {
                "id": 99,
                "title": "Andor",
                "year": 2022,
                "monitored": True,
                "statistics": {"episodeFileCount": 0},
                "images": [],
                "added": "2024-01-01T00:00:00Z",
            }
        ]
        client.get_episodes.side_effect = SafeHTTPError(503, "down", "/api/v3/episode")
        cards = fetch_sonarr_queue(client)
        assert any(c["title"] == "Andor" for c in cards)


class TestProgressClamp:
    def test_queue_progress_clamped_when_sizeleft_exceeds_size(self):
        """Queue rows with ``sizeleft > size`` clamp to 0, not negative."""
        ep = _queue_ep(size=1_000, sizeleft=1_500)
        client = _client(queue=[ep])
        cards = fetch_sonarr_queue(client)
        assert cards[0]["episodes"][0]["progress"] == 0

    def test_card_progress_clamped_when_aggregated_left_exceeds_size(self):
        """Aggregate progress also clamps to [0, 100]."""
        eps = [
            {
                "label": "S01E01",
                "title": "Ep 1",
                "progress": 0,
                "size": 1_000,
                "sizeleft": 2_000,  # nonsensical but observed in the wild
                "download_id": "x1",
            }
        ]
        card = make_arr_card("series", "Test", source="Sonarr", episodes=eps)
        _aggregate_pack_episodes(card, card_series_id=1)
        assert card["progress"] == 0


class TestClusterKeyTitleColon:
    def test_titles_with_colons_do_not_collide(self):
        """A title literally containing ``:`` must not collapse two
        distinct rows into one cluster.

        Regression: Old separator was ``:`` —
        a title like ``"Star Trek: Picard"`` could produce identical
        synthesised keys for two different rows, double-counting their
        pack totals. NUL (``\\x00``) cannot appear in Sonarr payload
        strings, so collisions become impossible.
        """
        # Both rows have empty download_id and the same series_id +
        # episode title; only their labels differ. Under the old
        # separator a title with ``:`` could mask the boundary and
        # collapse them to the same cluster key.
        eps = [
            {
                "label": "S01E01",
                "title": "Star Trek: Picard",
                "progress": 100,
                "size": 1_000_000,
                "sizeleft": 0,
                "download_id": "",
            },
            {
                "label": "S01E02",
                "title": "Star Trek: Picard",
                "progress": 100,
                "size": 1_000_000,
                "sizeleft": 0,
                "download_id": "",
            },
        ]
        card = make_arr_card("series", "Star Trek: Picard", source="Sonarr", episodes=eps)
        _aggregate_pack_episodes(card, card_series_id=42)
        # Distinct labels → distinct keys → not a pack, sizes summed.
        assert all(e["is_pack_episode"] is False for e in card["episodes"])
        assert card["size"] == 2_000_000


class TestSeasonNumberOnEntries:
    def test_season_number_populated_from_sonarr_payload(self):
        """Each ArrEpisodeEntry built from the queue carries season_number."""
        client = _client(
            queue=[
                {
                    "series": {"id": 7, "title": "One Piece", "year": 1999, "images": []},
                    "episode": {"seasonNumber": 21, "episodeNumber": 3, "title": "x"},
                    "size": 100,
                    "sizeleft": 50,
                    "status": "downloading",
                    "downloadId": "abc",
                    "title": "release.title",
                }
            ]
        )

        cards = fetch_sonarr_queue(client)

        assert len(cards) == 1
        episodes = cards[0].get("episodes") or []
        assert len(episodes) == 1
        assert episodes[0]["season_number"] == 21

    def test_season_number_defaults_to_zero_when_missing(self):
        """Missing seasonNumber in the payload yields season_number=0."""
        client = _client(
            queue=[
                {
                    "series": {"id": 8, "title": "Mystery Show", "year": 2020, "images": []},
                    "episode": {"episodeNumber": 1, "title": "Pilot"},
                    "size": 200,
                    "sizeleft": 0,
                    "status": "completed",
                    "downloadId": "xyz",
                    "title": "Mystery.Show.E01",
                }
            ]
        )

        cards = fetch_sonarr_queue(client)

        episodes = cards[0].get("episodes") or []
        assert len(episodes) == 1
        assert episodes[0]["season_number"] == 0


def test_the_shows_folder_in_sonarr_is_on_its_card():
    series = {**_series_payload(), "path": "/media/tv/Breaking Bad"}
    card = fetch_sonarr_queue(_client(queue=[_queue_ep(series=series)]))[0]
    assert card["title_folder"] == "/media/tv/Breaking Bad"
