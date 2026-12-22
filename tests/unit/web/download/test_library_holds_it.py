"""Downloads, the strip and the mailed page call a finished download ready only once the library
holds that very title: not a namesake, and of a show not before the library has read it since."""

from __future__ import annotations

from mediaman.domain.downloads import strip
from mediaman.domain.library.catalog import ArrView, LibraryIndex
from mediaman.web.routes.downloads_strip import _with_title, library_title


def _index_with_old_show() -> LibraryIndex:
    """A library holding the 1980 Harrow Lane, known to TMDB as 70."""
    return LibraryIndex.build([], [("700", "Harrow Lane", None)], ids={"show-700": (70, 1980)})


def test_a_remake_of_a_held_show_is_not_taken_for_it():
    index = _index_with_old_show()

    assert library_title(index, "tv", 71, "Harrow Lane") is None
    assert library_title(index, "tv", 70, "Harrow Lane") == "show-700"


def test_a_show_whose_tmdb_id_the_library_does_not_know_is_still_found_by_title():
    index = LibraryIndex.build([], [("700", "Harrow Lane", None)])

    assert library_title(index, "tv", 71, "Harrow Lane") == "show-700"


def test_the_strip_does_not_open_the_held_show_for_its_remake(monkeypatch):
    monkeypatch.setattr(
        "mediaman.web.routes.downloads_strip.title_art",
        lambda key: {"poster_url": "", "backdrop_url": ""},
    )
    remake = {"tmdbId": 71, "seasons": [{"seasonNumber": 1, "statistics": {}}]}
    arr = ArrView(
        {
            "radarr_movies": {},
            "radarr_queue_tmdb_ids": set(),
            "sonarr_series": {71: remake},
            "sonarr_queue_tmdb_ids": set(),
        }
    )
    monkeypatch.setattr(ArrView, "state", lambda self, kind, n: ("in_library", None))
    item = strip.StripItem(key="k", title="Harrow Lane", kind="show", state="ready", tmdb_id=71)

    shown = _with_title(item, _index_with_old_show(), arr, shown=False)

    assert (shown.ref, shown.href) == ("tmdb-tv-71", "/show/harrow-lane-tmdb71")


def test_a_film_radarr_dates_apart_from_the_library_namesake_is_not_opened_as_it(monkeypatch):
    monkeypatch.setattr(
        "mediaman.web.routes.downloads_strip.title_art",
        lambda key: {"poster_url": "", "backdrop_url": ""},
    )
    monkeypatch.setattr("mediaman.web.routes.downloads_strip._held", lambda kind, n: {})
    monkeypatch.setattr(ArrView, "state", lambda self, kind, n: ("in_library", None))
    arr = ArrView(
        {
            "radarr_movies": {5: {"tmdbId": 5, "year": 2021}},
            "radarr_queue_tmdb_ids": set(),
            "sonarr_series": {},
            "sonarr_queue_tmdb_ids": set(),
        }
    )
    index = LibraryIndex.build([("10", "Dune (1984)", None)], [])
    item = strip.StripItem(key="k", title="Dune", kind="movie", state="ready", tmdb_id=5)

    assert library_title(index, "movie", 5, "Dune", arr=arr) is None
    assert _with_title(item, index, arr, shown=False).ref == "tmdb-movie-5"


def test_a_film_the_library_holds_under_another_tmdb_id_is_not_opened_as_the_one_downloaded(
    monkeypatch,
):
    monkeypatch.setattr(
        "mediaman.web.routes.downloads_strip.title_art",
        lambda key: {"poster_url": "", "backdrop_url": ""},
    )
    monkeypatch.setattr("mediaman.web.routes.downloads_strip._held", lambda kind, n: {})
    monkeypatch.setattr(ArrView, "state", lambda self, kind, n: ("in_library", None))
    arr = ArrView(
        {
            "radarr_movies": {},
            "radarr_queue_tmdb_ids": set(),
            "sonarr_series": {},
            "sonarr_queue_tmdb_ids": set(),
        }
    )
    index = LibraryIndex.build([("10", "Dune", 7)], [])
    item = strip.StripItem(key="k", title="Dune", kind="movie", state="ready", tmdb_id=5)

    assert _with_title(item, index, arr, shown=False).ref == "tmdb-movie-5"


def _mailed_page_state(conn, monkeypatch, *, radarr_year: int) -> str | None:
    from mediaman.web.routes.download import confirm
    from mediaman.web.routes.download.confirm import _resolve_download_state

    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, updated_at)"
        " VALUES ('plex_libraries', '[1]', '2026-01-01')"
    )
    conn.commit()
    movie = {"id": 12, "tmdbId": 12, "title": "Hollow Tide", "year": radarr_year, "hasFile": True}
    monkeypatch.setattr(confirm, "read_download_state", lambda *a, **k: ("in_library", movie))
    item: dict[str, object] = {"title": "Hollow Tide", "season_number": None}
    _resolve_download_state(item, conn, 12, "k" * 64, "movie", None)
    return item["download_state"]  # type: ignore[return-value]
