"""Whole journeys across several disks, the real parts running together over real files."""

from __future__ import annotations

import pytest

from tests.helpers.disks import World


@pytest.fixture
def world(conn, tmp_path, monkeypatch, fake_http, fake_response):
    made = World(conn, tmp_path, monkeypatch, fake_http, fake_response)
    yield made
    made.close()


def two_shared(world: World, *, films: int = 200, tv: int = 200) -> None:
    """Films were on "media" and TV on "archive"; both now serve every library."""
    world.mount("media", films, 500)
    world.mount("archive", tv, 100)
    world.as_it_was(films="media", tv="archive")
    world.share("media")
    world.share("archive")


def test_films_use_the_tv_disk_when_the_films_disk_is_full(world):
    two_shared(world)
    world.film("Old Harbour", "media")
    world.fill("media")

    world.ask_for_film("Night Ferry")
    world.arrive()

    assert world.disks_with("Night Ferry") == ["archive"]
    assert world.files("Old Harbour") and world.plays("Night Ferry")
    world.days(3)
    world.assert_settled()
