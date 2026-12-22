"""The poster of a title Plex has none of: Radarr/Sonarr's, or TMDB's with the engine on."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from mediaman.domain import arr_or_engine
from mediaman.domain.engine.fake import FakeEngine
from mediaman.platform.db import init_db
from mediaman.web.routes.poster import fetch
from tests.helpers.factories import insert_media_item

_CONFIG = SimpleNamespace(secret_key="0123456789abcdef" * 4)


class _Boom:
    def __getattr__(self, name: str):
        raise AssertionError(f"the engine was asked for {name}")


class _Tmdb:
    """TMDB as far as a poster needs it: a poster path per title, and a TMDB id per TVDB id."""

    def __init__(self, posters: dict[tuple[str, int], str], by_tvdb: dict[int, int] | None = None):
        self.posters = posters
        self.by_tvdb = by_tvdb or {}
        self.asked: list[tuple[str, int]] = []

    def details(self, kind: str, tmdb_id: int):
        self.asked.append((kind, tmdb_id))
        path = self.posters.get((kind, tmdb_id))
        return {"poster_path": path} if path else None

    def find_by_tvdb(self, tvdb_id: int):
        if tvdb_id < 0:
            raise requests.ConnectionError("TMDB down")
        return self.by_tvdb.get(tvdb_id)


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


@pytest.fixture(autouse=True)
def _gate(monkeypatch):
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    monkeypatch.setattr(arr_or_engine, "_published", [None])


@pytest.fixture
def arr():
    """Radarr and Sonarr, each with a poster of its own, and the picture fetch."""
    radarr = MagicMock()
    radarr.get_movie_by_id.return_value = {
        "images": [{"coverType": "poster", "remoteUrl": "https://image.tmdb.org/t/p/w342/arr.jpg"}]
    }
    http = MagicMock()
    http.get.return_value = MagicMock(content=b"picture", headers={"Content-Type": "image/jpeg"})
    with (
        patch.object(fetch, "build_radarr_from_db", return_value=radarr) as build_radarr,
        patch.object(fetch, "build_sonarr_from_db") as build_sonarr,
        patch.object(fetch, "_POSTER_HTTP", http),
        patch.object(fetch, "is_safe_outbound_url", return_value=True),
    ):
        yield SimpleNamespace(
            radarr=radarr, build_radarr=build_radarr, build_sonarr=build_sonarr, http=http
        )


def _tmdb(monkeypatch, tmdb: _Tmdb | None):
    monkeypatch.setattr(fetch.TmdbClient, "from_db", classmethod(lambda *_a, **_k: tmdb))


def _item(conn, *, kind="movie", tmdb=None, tvdb=None, radarr=None):
    insert_media_item(
        conn, id="r1", title="Paper Lanterns", media_type=kind, plex_rating_key="r1",
        file_path="/p", file_size_bytes=1, radarr_id=radarr,
    )  # fmt: skip
    conn.execute("UPDATE media_items SET tmdb_id = ?, tvdb_id = ? WHERE id = 'r1'", (tmdb, tvdb))
    conn.commit()


def _fetched_url(arr) -> str:
    return arr.http.get.call_args[0][0]


@pytest.mark.parametrize("mode", [None, "shadow"])
def test_off_and_shadow_take_the_poster_from_radarr_and_never_ask_tmdb(
    mode, conn, arr, monkeypatch
):
    if mode:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    monkeypatch.setattr(arr_or_engine, "_published", [_Boom()])

    def _no_tmdb(*_a, **_k):
        raise AssertionError("TMDB was asked")

    monkeypatch.setattr(fetch.TmdbClient, "from_db", classmethod(_no_tmdb))
    _item(conn, tmdb=501, radarr=7)

    content, _type, sized = fetch.fetch_arr_poster(conn, "r1", _CONFIG, width=300)

    assert (content, sized) == (b"picture", True)
    assert _fetched_url(arr).endswith("/w342/arr.jpg")


@pytest.mark.parametrize("running", [False, True])
def test_with_the_engine_on_the_poster_comes_from_tmdb_and_no_arr_is_built(
    running, conn, arr, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    if running:
        monkeypatch.setattr(
            arr_or_engine, "_published", [FakeEngine(now=datetime(2026, 3, 10, tzinfo=UTC))]
        )
    _tmdb(monkeypatch, _Tmdb({("movie", 501): "/lantern.jpg"}))
    _item(conn, tmdb=501, radarr=7)

    content, _type, sized = fetch.fetch_arr_poster(conn, "r1", _CONFIG, width=300)

    assert (content, sized) == (b"picture", True)
    assert _fetched_url(arr) == "https://image.tmdb.org/t/p/w342/lantern.jpg"
    arr.build_radarr.assert_not_called()
    arr.build_sonarr.assert_not_called()


def test_with_the_engine_on_a_show_with_only_a_tvdb_id_is_found_through_it(conn, arr, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    tmdb = _Tmdb({("tv", 601): "/salt.jpg"}, by_tvdb={9701: 601})
    _tmdb(monkeypatch, tmdb)
    _item(conn, kind="season", tvdb=9701)

    content, _type, _sized = fetch.fetch_arr_poster(conn, "r1", _CONFIG, width=300)

    assert content == b"picture"
    assert tmdb.asked == [("tv", 601)]
    assert _fetched_url(arr) == "https://image.tmdb.org/t/p/w342/salt.jpg"


@pytest.mark.parametrize(
    ("tmdb", "ids"),
    [
        (None, {"tmdb": 501}),  # no TMDB token saved
        (_Tmdb({}), {"tmdb": 501}),  # TMDB has no poster for it
        (_Tmdb({}), {}),  # nothing to ask TMDB with
        (_Tmdb({}), {"kind": "season", "tvdb": -1}),  # TMDB cannot be reached
    ],
)
def test_with_the_engine_on_a_title_tmdb_gives_no_poster_for_has_none(
    conn, arr, monkeypatch, tmdb, ids
):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    _tmdb(monkeypatch, tmdb)
    _item(conn, radarr=7, **ids)

    assert fetch.fetch_arr_poster(conn, "r1", _CONFIG) == (None, None, False)
    arr.http.get.assert_not_called()
