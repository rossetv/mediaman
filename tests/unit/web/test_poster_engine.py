"""The poster of a title Plex has none of, from TMDB."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from mediaman.platform.db import init_db
from mediaman.web.routes.poster import fetch
from tests.helpers.factories import insert_media_item

_CONFIG = SimpleNamespace(secret_key="0123456789abcdef" * 4)


class _Tmdb:
    """TMDB as far as a poster needs it: a poster path per title, and a TMDB id per TVDB id."""

    def __init__(self, posters: dict[tuple[str, int], str], by_tvdb: dict[int, int] | None = None):
        self.posters = posters
        self.by_tvdb = by_tvdb or {}
        self.asked: list[tuple[str, int]] = []

    def poster_path(self, kind: str, tmdb_id: int):
        self.asked.append((kind, tmdb_id))
        return self.posters.get((kind, tmdb_id))

    def find_by_tvdb(self, tvdb_id: int):
        if tvdb_id < 0:
            raise requests.ConnectionError("TMDB down")
        return self.by_tvdb.get(tvdb_id)


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


@pytest.fixture
def http():
    """The picture fetch."""
    fake = MagicMock()
    fake.get.return_value = MagicMock(content=b"picture", headers={"Content-Type": "image/jpeg"})
    with (
        patch.object(fetch, "_POSTER_HTTP", fake),
        patch.object(fetch, "is_safe_outbound_url", return_value=True),
    ):
        yield fake


def _tmdb(monkeypatch, tmdb: _Tmdb | None):
    monkeypatch.setattr(fetch.TmdbClient, "from_db", classmethod(lambda *_a, **_k: tmdb))


def _item(conn, *, kind="movie", tmdb=None, tvdb=None):
    insert_media_item(
        conn, id="r1", title="Paper Lanterns", media_type=kind, plex_rating_key="r1",
        file_path="/p", file_size_bytes=1,
    )  # fmt: skip
    conn.execute("UPDATE media_items SET tmdb_id = ?, tvdb_id = ? WHERE id = 'r1'", (tmdb, tvdb))
    conn.commit()


def _fetched_url(http) -> str:
    return http.get.call_args[0][0]


def test_the_poster_comes_from_tmdb_at_the_width_asked(conn, http, monkeypatch):
    _tmdb(monkeypatch, _Tmdb({("movie", 501): "/lantern.jpg"}))
    _item(conn, tmdb=501)

    content, _type, sized = fetch.fetch_tmdb_poster(conn, "r1", _CONFIG, width=300)

    assert (content, sized) == (b"picture", True)
    assert _fetched_url(http) == "https://image.tmdb.org/t/p/w342/lantern.jpg"


def test_a_show_with_only_a_tvdb_id_is_found_through_it(conn, http, monkeypatch):
    tmdb = _Tmdb({("tv", 601): "/salt.jpg"}, by_tvdb={9701: 601})
    _tmdb(monkeypatch, tmdb)
    _item(conn, kind="season", tvdb=9701)

    content, _type, _sized = fetch.fetch_tmdb_poster(conn, "r1", _CONFIG, width=300)

    assert content == b"picture"
    assert tmdb.asked == [("tv", 601)]
    assert _fetched_url(http) == "https://image.tmdb.org/t/p/w342/salt.jpg"


def test_a_show_without_a_row_of_its_own_is_found_through_its_seasons(conn, http, monkeypatch):
    _tmdb(monkeypatch, _Tmdb({("tv", 601): "/salt.jpg"}))
    for number, tmdb_id in ((1, None), (2, 601)):
        insert_media_item(
            conn, id=f"s{number}", title="Salt Harbour", media_type="season",
            plex_rating_key=f"s{number}", show_rating_key="70", season_number=number,
            file_path=f"/p{number}", file_size_bytes=1,
        )  # fmt: skip
        conn.execute("UPDATE media_items SET tmdb_id = ? WHERE id = ?", (tmdb_id, f"s{number}"))
    conn.commit()

    content, _type, _sized = fetch.fetch_tmdb_poster(conn, "70", _CONFIG, width=300)

    assert content == b"picture"
    assert _fetched_url(http) == "https://image.tmdb.org/t/p/w342/salt.jpg"


@pytest.mark.parametrize(
    ("tmdb", "ids"),
    [
        (None, {"tmdb": 501}),  # no TMDB token saved
        (_Tmdb({}), {"tmdb": 501}),  # TMDB has no poster for it
        (_Tmdb({}), {}),  # nothing to ask TMDB with
        (_Tmdb({}), {"kind": "season", "tvdb": -1}),  # TMDB cannot be reached
    ],
)
def test_a_title_tmdb_gives_no_poster_for_has_none(conn, http, monkeypatch, tmdb, ids):
    _tmdb(monkeypatch, tmdb)
    _item(conn, **ids)

    assert fetch.fetch_tmdb_poster(conn, "r1", _CONFIG) == (None, None, False)
    http.get.assert_not_called()
