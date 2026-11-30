"""A title asked for whose download Radarr or Sonarr will not import stays on the Asked row,
with its download saying it needs attention."""

# ruff: noqa: F811

from __future__ import annotations

from tests.unit.web.watch.test_watch_asked_api import (  # noqa: F401 - fixtures
    _ask,
    _body,
    _fresh,
    _waited,
    aoife,
    client_of,
    radarr,
    sonarr,
)

_BLOCKED = {
    "size": 100,
    "sizeleft": 0,
    "status": "completed",
    "trackedDownloadState": "importBlocked",
    "trackedDownloadStatus": "warning",
}


def test_a_film_whose_download_will_not_import_stays_on_the_row(aoife, conn, radarr):
    radarr.movies = [_waited(24, "Held Up", isAvailable=True)]
    radarr.queue = [{**_BLOCKED, "movie": {"tmdbId": 24}}]
    _ask(conn, "Held Up", 24)

    (item,) = _body(aoife)["items"]

    assert (item["state"], item["download_state"]) == ("downloading", "needs_attention")


def test_a_season_whose_download_will_not_import_stays_on_the_row(aoife, conn, sonarr):
    sonarr.series = [
        {
            "tmdbId": 70,
            "tvdbId": 77,
            "title": "Coast",
            "monitored": True,
            "seasons": [
                {
                    "seasonNumber": 1,
                    "monitored": True,
                    "statistics": {"episodeCount": 2, "previousAiring": "2020-01-01T00:00:00Z"},
                }
            ],
        }
    ]
    sonarr.queue = [{**_BLOCKED, "series": {"tmdbId": 70}, "seasonNumber": 1}]
    _ask(conn, "Coast", tvdb_id=77, season_number=1)

    (item,) = _body(aoife)["items"]

    assert (item["state"], item["download_state"]) == ("downloading", "needs_attention")
