"""The phone remote's chapter pictures: of what plays on a TV, for its people alone."""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.templating import Jinja2Templates

from mediaman.app_factory import _TEMPLATE_DIR
from mediaman.services.infra import disk_cache
from mediaman.services.media_meta.plex_watch import PlexMedia, PlexWatch, sized_image_path
from mediaman.web.routes import tv as tv_routes
from mediaman.web.routes.watch import stream_api
from tests.unit.web.test_tv import (  # noqa: F401
    TOKEN,
    Tv,
    _play,
    amy,
    bob,
    clock,
    lookups,
    person,
    plex,
)

JPEG = b"\xff\xd8\xff\xe0chapter"
THUMBS = ("/library/media/7/chapterImages/1", "")


@pytest.fixture
def app(app_factory, conn, plex, lookups):  # noqa: F811
    for key, value in (
        ("plex_url", "http://plex-lan.example.test:32400"),
        ("plex_token", TOKEN),
        ("plex_libraries", '["1"]'),
    ):
        conn.execute(
            "INSERT INTO settings (key, value, encrypted, updated_at)"
            " VALUES (?, ?, 0, datetime('now'))",
            (key, value),
        )
    conn.commit()
    return app_factory(
        tv_routes.router,
        tv_routes.images,
        stream_api.router,
        conn=conn,
        state_extras={"templates": Jinja2Templates(directory=str(_TEMPLATE_DIR))},
    )


@pytest.fixture
def tv(app) -> Tv:
    return Tv(app)


@pytest.fixture
def home(tv, amy):  # noqa: F811
    return tv.pair(amy)


@pytest.fixture
def asked(monkeypatch, tmp_path) -> list[str]:
    """The Plex picture paths asked for, once what plays has chapter pictures."""
    monkeypatch.setattr(disk_cache, "_root", None)
    monkeypatch.setattr(disk_cache, "_failed", {})
    monkeypatch.setattr(disk_cache, "_inflight", {})
    disk_cache.init(tmp_path)
    paths: list[str] = []
    item_of = PlexWatch.get_item

    def with_chapters(self, rating_key, **kwargs):
        item = item_of(self, rating_key, **kwargs)
        media = PlexMedia(part_id="7", part_size="1000")
        return replace(item, chapter_thumbs=THUMBS, media=media)

    def fetch_image(self, path):
        paths.append(path)
        return JPEG, "image/jpeg"

    monkeypatch.setattr(PlexWatch, "get_item", with_chapters)
    monkeypatch.setattr(PlexWatch, "fetch_image", fetch_image)
    return paths


def _picture(person, tv_id, n, rating_key="101"):  # noqa: F811
    return person.get(f"/api/tvs/{tv_id}/chapter/{rating_key}/{n}.jpg")


def test_the_phone_gets_the_picture_of_a_chapter_of_what_plays_on_its_tv(tv, home, amy, asked):  # noqa: F811
    assert _play(amy, home).status_code == 200
    tv.poll()

    resp = _picture(amy, home, 0)

    assert (resp.status_code, resp.content, resp.headers["content-type"]) == (
        200,
        JPEG,
        "image/jpeg",
    )
    assert "private" in resp.headers["cache-control"]
    # Plex is asked for the chapter's own picture; its path and the token stay on the server.
    assert asked == [sized_image_path(THUMBS[0], 320)]
    headers = " ".join(resp.headers.values())
    assert TOKEN not in headers and "chapterImages" not in headers


def test_a_chapter_with_no_picture_is_not_found(tv, home, amy, asked):  # noqa: F811
    assert _play(amy, home).status_code == 200
    tv.poll()

    assert [_picture(amy, home, n).status_code for n in ("1", "9")] == [404, 404]


def test_a_title_that_does_not_play_on_the_tv_has_no_pictures_there(tv, home, amy, asked):  # noqa: F811
    assert _play(amy, home).status_code == 200
    tv.poll()

    assert _picture(amy, home, 0, rating_key="102").status_code == 404
    assert asked == []


def test_someone_the_tv_is_not_paired_with_gets_no_picture(tv, home, amy, bob, asked):  # noqa: F811
    assert _play(amy, home).status_code == 200
    tv.poll()

    assert _picture(bob, home, 0).status_code == 404
    assert asked == []


def test_a_tv_that_plays_nothing_has_no_chapter_pictures(tv, home, amy, asked):  # noqa: F811
    assert _picture(amy, home, 0).status_code == 404
    assert asked == []
