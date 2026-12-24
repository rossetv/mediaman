"""Tests for the download card builder and the choice of the card to lead with."""

from __future__ import annotations

from mediaman.domain.downloads.format import (
    build_item,
    select_hero,
)


class TestBuildItem:
    def test_movie_item_shape(self):
        """A movie item has the expected fields."""
        item = build_item(
            dl_id="engine:Dune",
            title="Dune: Part Two",
            media_type="movie",
            poster_url="https://example.com/poster.jpg",
            state="downloading",
            progress=67,
            size_total="6.3 GB",
        )
        assert item["id"] == "engine:Dune"
        assert item["title"] == "Dune: Part Two"
        assert item["media_type"] == "movie"
        assert item["state"] == "downloading"
        assert item["progress"] == 67
        assert item["episodes"] is None

    def test_series_item_has_episodes(self):
        """A series item includes the episodes list."""
        episodes = [
            {"label": "S03E01", "title": "Pilot", "state": "ready", "progress": 100},
            {"label": "S03E02", "title": "Two", "state": "downloading", "progress": 45},
        ]
        item = build_item(
            dl_id="engine:Severance",
            title="Severance",
            media_type="series",
            poster_url="",
            state="downloading",
            progress=72,
            size_total="4.7 GB",
            episodes=episodes,
        )
        assert item["media_type"] == "series"
        assert len(item["episodes"]) == 2
        assert item["episodes"][0]["state"] == "ready"


class TestHeroSelection:
    def test_single_item_is_hero(self):
        items = [
            build_item(
                dl_id="r:A",
                title="A",
                media_type="movie",
                poster_url="",
                state="downloading",
                progress=50,
                size_total="",
            )
        ]
        hero, rest = select_hero(items)
        assert hero["id"] == "r:A"
        assert rest == []

    def test_a_downloading_item_is_hero_by_its_title(self):
        """An actively downloading item wins, by its title rather than how far along it is."""
        items = [
            build_item(
                dl_id="r:A",
                title="A",
                media_type="movie",
                poster_url="",
                state="searching",
                progress=0,
                size_total="",
            ),
            build_item(
                dl_id="r:B",
                title="B",
                media_type="movie",
                poster_url="",
                state="downloading",
                progress=30,
                size_total="",
            ),
            build_item(
                dl_id="r:C",
                title="C",
                media_type="movie",
                poster_url="",
                state="downloading",
                progress=80,
                size_total="",
            ),
        ]
        hero, rest = select_hero(items)
        assert hero["id"] == "r:B"
        assert len(rest) == 2

    def test_no_downloading_picks_first(self):
        """When all items are searching, the first item is the hero."""
        items = [
            build_item(
                dl_id="r:A",
                title="A",
                media_type="movie",
                poster_url="",
                state="searching",
                progress=0,
                size_total="",
            ),
            build_item(
                dl_id="r:B",
                title="B",
                media_type="movie",
                poster_url="",
                state="searching",
                progress=0,
                size_total="",
            ),
        ]
        hero, rest = select_hero(items)
        assert hero["id"] == "r:A"
        assert len(rest) == 1

    def test_empty_queue_returns_none(self):
        hero, rest = select_hero([])
        assert hero is None
        assert rest == []
