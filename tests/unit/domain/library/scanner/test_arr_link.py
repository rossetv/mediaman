"""The library sync's Radarr/Sonarr link step."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests

from mediaman.domain.library.scanner import runner
from mediaman.domain.library.scanner.arr_link import link_arr_ids
from mediaman.platform.db import init_db


@pytest.fixture
def conn(db_path):
    return init_db(str(db_path))


def _add(
    conn,
    key,
    media_type,
    *,
    path,
    tmdb=None,
    tvdb=None,
    season=None,
    radarr=None,
    sonarr=None,
    library=1,
):
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, season_number, plex_library_id, "
        "plex_rating_key, added_at, file_path, file_size_bytes, tmdb_id, tvdb_id, "
        "radarr_id, sonarr_id) VALUES (?, 't', ?, ?, ?, ?, '2020-01-01', ?, 0, ?, ?, ?, ?)",
        (key, media_type, season, library, key, path, tmdb, tvdb, radarr, sonarr),
    )
    conn.commit()


def _ids(conn, key):
    row = conn.execute("SELECT radarr_id, sonarr_id FROM media_items WHERE id=?", (key,)).fetchone()
    return row["radarr_id"], row["sonarr_id"]


def _radarr(movies):
    client = MagicMock()
    client.get_movies.return_value = movies
    return client


def _sonarr(series):
    client = MagicMock()
    client.get_series.return_value = series
    return client


def test_links_by_folder_and_by_unique_id_when_folder_differs(conn):
    _add(conn, "m1", "movie", path="/movies/Film (2020)/f.mkv", tmdb=5)
    _add(conn, "m2", "movie", path="/movies/Other Name/f.mkv", tmdb=6)
    _add(conn, "m3", "movie", path="/movies/None/f.mkv", tmdb=7)
    _add(conn, "s1", "tv", path="/tv/Show/Season 1", tvdb=9, season=1)
    _add(conn, "s2", "tv", path="/tv/Elsewhere/Season 2", tvdb=9, season=2)
    radarr = _radarr(
        [
            {"id": 11, "tmdbId": 5, "path": "/r/Film (2020)"},
            {"id": 12, "tmdbId": 6, "path": "/r/Different"},
        ]
    )
    sonarr = _sonarr([{"id": 21, "tvdbId": 9, "path": "/t/Show", "seasons": [{"seasonNumber": 1}]}])

    link_arr_ids(conn, radarr_client=radarr, sonarr_client=sonarr)

    assert _ids(conn, "m1") == (11, None)
    assert _ids(conn, "m2") == (12, None)
    assert _ids(conn, "m3") == (None, None)
    assert _ids(conn, "s1") == (None, 21)
    assert _ids(conn, "s2") == (None, 21)
    sonarr.get_episode_files.assert_not_called()


def test_an_id_shared_by_two_arr_entries_is_not_guessed(conn):
    _add(conn, "m1", "movie", path="/movies/Odd/f.mkv", tmdb=5)
    radarr = _radarr(
        [{"id": 1, "tmdbId": 5, "path": "/r/A"}, {"id": 2, "tmdbId": 5, "path": "/r/B"}]
    )

    link_arr_ids(conn, radarr_client=radarr, sonarr_client=None)

    assert _ids(conn, "m1") == (None, None)


def test_a_second_copy_sharing_the_id_is_not_linked_by_the_id(conn):
    _add(conn, "m1", "movie", path="/movies/Film (2020)/f.mkv", tmdb=5)
    _add(conn, "m4k", "movie", path="/movies-4k/Film (2020) 4K/f.mkv", tmdb=5, library=2)
    _add(conn, "s1", "tv", path="/tv/Show/Season 1", tvdb=9, season=1)
    _add(conn, "s4k", "tv", path="/tv-4k/Show 4K/Season 1", tvdb=9, season=1, library=2)
    radarr = _radarr([{"id": 11, "tmdbId": 5, "path": "/r/Film (2020)"}])
    sonarr = _sonarr([{"id": 21, "tvdbId": 9, "path": "/t/Show", "seasons": [{"seasonNumber": 1}]}])

    link_arr_ids(conn, radarr_client=radarr, sonarr_client=sonarr)

    assert _ids(conn, "m1") == (11, None)
    assert _ids(conn, "m4k") == (None, None)
    assert _ids(conn, "s1") == (None, 21)
    assert _ids(conn, "s4k") == (None, None)


def test_an_unreachable_service_keeps_its_stored_ids(conn):
    _add(conn, "m1", "movie", path="/movies/Film/f.mkv", tmdb=5, radarr=11)
    _add(conn, "s1", "tv", path="/tv/Show/Season 1", tvdb=9, season=1, sonarr=21)
    radarr = MagicMock()
    radarr.get_movies.side_effect = requests.ConnectionError("down")

    link_arr_ids(conn, radarr_client=radarr, sonarr_client=None)

    assert _ids(conn, "m1") == (11, None)
    assert _ids(conn, "s1") == (None, 21)


def test_a_title_the_arr_no_longer_lists_keeps_its_id(conn):
    _add(conn, "m1", "movie", path="/movies/Film/f.mkv", tmdb=5, radarr=11)

    link_arr_ids(conn, radarr_client=_radarr([]), sonarr_client=None)

    assert _ids(conn, "m1") == (11, None)


def test_library_sync_runs_the_link_step(conn, monkeypatch):
    seen = {}
    monkeypatch.setattr(runner, "_unmonitor_deleted", lambda c, k: None)
    monkeypatch.setattr(
        runner,
        "_build_plex_client",
        lambda c, k: runner.PlexClientBundle(MagicMock(), [], {}, {}, {}),
    )
    monkeypatch.setattr(runner, "_build_radarr", lambda c, k: "radarr")
    monkeypatch.setattr(runner, "_build_sonarr", lambda c, k: None)
    monkeypatch.setattr(
        "mediaman.domain.downloads.notifications.check_download_notifications",
        lambda c, k: None,
    )
    monkeypatch.setattr(
        "mediaman.domain.library.scanner.arr_link.link_arr_ids",
        lambda c, *, radarr_client, sonarr_client: seen.update(r=radarr_client, s=sonarr_client),
    )

    runner.run_library_sync(conn, "secret")

    assert seen == {"r": "radarr", "s": None}


def test_an_id_taken_before_the_sibling_copy_existed_is_cleared(conn):
    arr = [{"id": 11, "tmdbId": 5, "path": "/r/Film (2020)"}]
    _add(conn, "m4k", "movie", path="/movies4k/Film 2160p/f.mkv", tmdb=5, library=2)
    link_arr_ids(conn, radarr_client=_radarr(arr), sonarr_client=None)
    assert _ids(conn, "m4k") == (11, None)

    _add(conn, "m1080", "movie", path="/movies/Film (2020)/f.mkv", tmdb=5)
    link_arr_ids(conn, radarr_client=_radarr(arr), sonarr_client=None)

    assert _ids(conn, "m4k") == (None, None)
    assert _ids(conn, "m1080") == (11, None)


def test_a_film_plex_gives_no_tmdb_id_or_another_one_is_linked_by_its_folder(conn):
    _add(conn, "none", "movie", path="/movies/Obsession (2026)/f.mkv")
    _add(conn, "other", "movie", path="/movies/Talk to Me (2023)/f.mkv", tmdb=986259)
    radarr = _radarr(
        [
            {"id": 222, "tmdbId": 1339713, "path": "/r/Obsession (2026)"},
            {"id": 231, "tmdbId": 1008042, "path": "/r/Talk to Me (2023)"},
        ]
    )

    link_arr_ids(conn, radarr_client=radarr, sonarr_client=None)

    assert _ids(conn, "none") == (222, None)
    assert _ids(conn, "other") == (231, None)


def test_a_folder_named_alike_in_two_libraries_is_not_linked_by_its_name(conn):
    _add(conn, "hd", "movie", path="/movies/Obsession (2026)/f.mkv")
    _add(conn, "uhd", "movie", path="/movies-4k/Obsession (2026)/f.mkv", library=2)
    radarr = _radarr([{"id": 222, "tmdbId": 1339713, "path": "/r/Obsession (2026)"}])

    link_arr_ids(conn, radarr_client=radarr, sonarr_client=None)

    assert _ids(conn, "hd") == (None, None)
    assert _ids(conn, "uhd") == (None, None)


def test_a_folder_name_two_radarr_movies_share_links_neither(conn):
    _add(conn, "m", "movie", path="/movies/Film/f.mkv")
    radarr = _radarr(
        [{"id": 1, "tmdbId": 5, "path": "/a/Film"}, {"id": 2, "tmdbId": 6, "path": "/b/Film"}]
    )

    link_arr_ids(conn, radarr_client=radarr, sonarr_client=None)

    assert _ids(conn, "m") == (None, None)
