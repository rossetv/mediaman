"""How long a TV's pictures may be kept, by its browser and by a shared cache on the way, and
what a picture that could not be had says."""

# The fixtures of test_tv and test_tv_device_app are imported, and named again as each test takes them.
# ruff: noqa: F811

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.responses import Response

from mediaman.domain.library.metadata.plex_watch import PlexUnavailable, PlexWatch
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.storage import disk_cache
from mediaman.web.routes import tv as tv_routes
from mediaman.web.routes.watch import image_api
from tests.unit.web.test_tv import clock, lookups, person, plex  # noqa: F401
from tests.unit.web.test_tv_device_app import (  # noqa: F401
    _img,
    _with_thumb,
    amy,
    app,
    bob,
    home,
    tv,
)


@pytest.fixture
def cache(monkeypatch, tmp_path):
    monkeypatch.setattr(disk_cache, "_root", disk_cache._root)
    disk_cache.init(tmp_path)


def _directives(resp) -> dict[str, str]:
    parts = (part.strip().partition("=") for part in resp.headers["Cache-Control"].split(","))
    return {name: value for name, _, value in parts}


def test_a_tvs_plex_picture_is_shared_for_a_day_at_most(tv, home, app, monkeypatch, cache):
    monkeypatch.setattr(PlexWatch, "fetch_image", lambda self, path: (b"jpeg", "image/jpeg"))
    monkeypatch.setattr(PlexWatch, "get_item", _with_thumb(PlexWatch.get_item))
    resp = tv.client.get(_img(tv, app, "plex", "101"))
    assert resp.status_code == 200
    kept = _directives(resp)
    assert "public" in kept and "private" not in kept
    assert (kept["max-age"], kept["s-maxage"]) == ("86400", "86400")


def test_a_tvs_tmdb_picture_is_kept_a_month_by_its_browser_and_a_day_on_the_way(
    tv, home, app, monkeypatch, cache
):
    monkeypatch.setattr(image_api, "_fetch_tmdb_image", lambda size, name: (b"jpeg", "image/jpeg"))
    resp = tv.client.get(_img(tv, app, "tmdb-w342", "abc.jpg"))
    assert resp.status_code == 200
    kept = _directives(resp)
    assert "public" in kept and "immutable" in kept
    assert (kept["max-age"], kept["s-maxage"]) == ("2592000", "86400")


def test_a_plex_picture_that_is_not_there_is_asked_for_again_within_a_minute(tv, home, app, cache):
    # A title just downloaded may have its pictures a moment later.
    for kind in ("plex", "plex-art"):
        resp = tv.client.get(_img(tv, app, kind, "999"))
        assert resp.status_code == 404
        assert _directives(resp) == {"public": "", "max-age": "30"}


def test_a_tmdb_picture_that_is_not_there_is_asked_for_again_only_after_some_minutes(
    tv, home, app, monkeypatch, cache
):
    def gone(size, name):
        raise SafeHTTPError(404, "", "image.tmdb.org/t/p")

    monkeypatch.setattr(image_api, "_fetch_tmdb_image", gone)
    resp = tv.client.get(_img(tv, app, "tmdb-w342", "abc.jpg"))
    assert resp.status_code == 404
    assert _directives(resp) == {"public": "", "max-age": "300"}


def test_a_tv_picture_plex_cannot_give_now_is_kept_nowhere_and_says_when_to_ask_again(
    tv, home, app, monkeypatch, cache
):
    def down(self, path):
        raise PlexUnavailable("down")

    monkeypatch.setattr(PlexWatch, "fetch_image", down)
    monkeypatch.setattr(PlexWatch, "get_item", _with_thumb(PlexWatch.get_item))
    resp = tv.client.get(_img(tv, app, "plex", "101"))
    assert resp.status_code == 503
    assert "no-store" in _directives(resp)
    assert int(resp.headers["Retry-After"]) >= 1


@pytest.mark.parametrize(
    ("asked", "served"),
    [
        ("", 1920),
        ("1920", 1920),
        ("1280", 1280),
        ("700", 1280),
        ("5000", 1920),
        ("0", 1920),
        ("x", 1920),
    ],
)
def test_a_tvs_backdrop_is_sized_to_the_width_asked_and_never_to_an_odd_one(
    tv, home, app, monkeypatch, cache, asked, served
):
    widths = []

    def art(config, rating_key, scope, width=1920, request=None):
        widths.append(width)
        return Response(b"jpeg", media_type="image/jpeg")

    monkeypatch.setattr(tv_routes, "_serve_art", art)
    monkeypatch.setattr(tv_routes, "is_poster_key_allowed", lambda *args: True)
    address = _img(tv, app, "plex-art", "101") + (f"&w={asked}" if asked else "")
    assert tv.client.get(address).status_code == 200
    assert widths == [served]


@pytest.mark.parametrize(("asked", "served"), [(None, 1920), ("1280", 1280), ("9999", 1920)])
def test_the_backdrop_of_what_plays_is_sized_to_the_width_asked(monkeypatch, asked, served):
    widths = []

    def art(config, rating_key, scope, width=1920, request=None):
        widths.append(width)
        return Response(b"jpeg", media_type="image/jpeg")

    class _Players:
        def art(self, play_id):
            return "amy", "101", False

    class _Request:
        app = SimpleNamespace(state=SimpleNamespace(config=None))

    monkeypatch.setattr(tv_routes, "_serve_art", art)
    monkeypatch.setattr(tv_routes, "get_players", lambda: _Players())
    assert tv_routes.device_art(_Request(), "p1", asked).status_code == 200  # type: ignore[arg-type]
    assert widths == [served]
