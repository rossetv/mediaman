"""Coming up: what Radarr's and Sonarr's calendars expect out soon, one line a title, held a while."""

from __future__ import annotations

from datetime import date

import pytest
import requests

from mediaman.services.downloads import coming_up

TODAY = date(2026, 11, 30)


class _Client:
    def __init__(self, records):
        self.records = records
        self.asked = 0

    def get_calendar(self, start: str, end: str):
        self.asked += 1
        if isinstance(self.records, Exception):
            raise self.records
        return self.records


def _film(title, tmdb, *, digital=None, physical=None, cinemas=None, has_file=False):
    return {
        "title": title,
        "tmdbId": tmdb,
        "hasFile": has_file,
        "digitalRelease": digital,
        "physicalRelease": physical,
        "inCinemas": cinemas,
        "images": [
            {"coverType": "poster", "remoteUrl": f"https://image.tmdb.org/t/p/original/{tmdb}.jpg"}
        ],
    }


def _episode(title, tmdb, season, number, aired, *, has_file=False):
    return {
        "seasonNumber": season,
        "episodeNumber": number,
        "airDateUtc": aired,
        "hasFile": has_file,
        "series": {
            "title": title,
            "tmdbId": tmdb,
            "images": [
                {"coverType": "poster", "remoteUrl": f"https://artworks.example/{tmdb}.jpg"}
            ],
        },
    }


@pytest.fixture(autouse=True)
def _forget():
    coming_up.forget()
    yield
    coming_up.forget()


def _read(radarr, sonarr, monkeypatch, *, now=0.0, today=TODAY):
    monkeypatch.setattr(coming_up, "build_radarr_from_db", lambda *_: radarr)
    monkeypatch.setattr(coming_up, "build_sonarr_from_db", lambda *_: sonarr)
    return coming_up.soon(None, "k", today=today, clock=lambda: now)


def test_each_title_comes_once_at_its_soonest_and_in_date_order(monkeypatch):
    sonarr = _Client(
        [
            _episode("Saltmarsh", 7, 2, 5, "2026-12-10T20:00:00Z"),
            _episode("Saltmarsh", 7, 2, 4, "2026-12-03T20:00:00Z"),
            _episode("Brightwater", 8, 1, 7, "2026-12-01T21:00:00Z"),
        ]
    )
    radarr = _Client([_film("Orchard Road", 9, digital="2026-12-04T00:00:00Z")])
    got = _read(radarr, sonarr, monkeypatch)
    assert [(c.title, c.season, c.episode, c.date) for c in got] == [
        ("Brightwater", 1, 7, "2026-12-01T21:00:00Z"),
        ("Saltmarsh", 2, 4, "2026-12-03T20:00:00Z"),
        ("Orchard Road", None, None, "2026-12-04"),
    ]


def test_a_film_comes_when_it_can_be_had_at_home_never_by_its_cinema_date(monkeypatch):
    radarr = _Client(
        [
            _film("In Cinemas Only", 1, cinemas="2026-12-02T00:00:00Z"),
            _film("Disc", 2, cinemas="2026-10-01T00:00:00Z", physical="2026-12-20T00:00:00Z"),
            _film(
                "Already Out", 3, digital="2026-11-01T00:00:00Z", physical="2026-12-08T00:00:00Z"
            ),
        ]
    )
    got = _read(radarr, None, monkeypatch)
    assert [(c.title, c.date) for c in got] == [
        ("Already Out", "2026-12-08"),
        ("Disc", "2026-12-20"),
    ]


def test_what_is_already_on_disk_is_not_coming(monkeypatch):
    radarr = _Client([_film("Have", 1, digital="2026-12-02T00:00:00Z", has_file=True)])
    sonarr = _Client([_episode("Got", 2, 1, 1, "2026-12-02T00:00:00Z", has_file=True)])
    assert _read(radarr, sonarr, monkeypatch) == []


def test_each_title_carries_its_service_s_poster(monkeypatch):
    radarr = _Client([_film("Orchard Road", 9, digital="2026-12-04T00:00:00Z")])
    sonarr = _Client([_episode("Saltmarsh", 7, 2, 4, "2026-12-03T20:00:00Z")])
    posters = {c.title: c.poster for c in _read(radarr, sonarr, monkeypatch)}
    assert posters == {
        "Orchard Road": "https://image.tmdb.org/t/p/original/9.jpg",
        "Saltmarsh": "https://artworks.example/7.jpg",
    }


def test_the_calendars_are_asked_once_while_held_and_again_after(monkeypatch):
    radarr = _Client([_film("Orchard Road", 9, digital="2026-12-04T00:00:00Z")])
    _read(radarr, None, monkeypatch, now=0)
    _read(radarr, None, monkeypatch, now=coming_up.HOLD_S - 1)
    assert radarr.asked == 1
    _read(radarr, None, monkeypatch, now=coming_up.HOLD_S + 1)
    assert radarr.asked == 2


def test_a_new_day_asks_again(monkeypatch):
    radarr = _Client([])
    _read(radarr, None, monkeypatch, now=0)
    _read(radarr, None, monkeypatch, now=1, today=date(2026, 12, 1))
    assert radarr.asked == 2


def test_one_service_down_keeps_the_other_and_is_asked_again_soon(monkeypatch):
    radarr = _Client(requests.ConnectionError("down"))
    sonarr = _Client([_episode("Saltmarsh", 7, 2, 4, "2026-12-03T20:00:00Z")])
    assert [c.title for c in _read(radarr, sonarr, monkeypatch)] == ["Saltmarsh"]
    _read(radarr, sonarr, monkeypatch, now=coming_up.RETRY_S + 1)
    assert radarr.asked == 2


def test_nothing_set_up_is_nothing_coming(monkeypatch):
    assert _read(None, None, monkeypatch) == []


def test_records_missing_their_ids_or_dates_are_left_out(monkeypatch):
    sonarr = _Client(
        [
            {"seasonNumber": 1, "episodeNumber": 1, "airDateUtc": "2026-12-03T20:00:00Z"},
            _episode("No date", 5, 1, 1, None),
            "junk",
        ]
    )
    radarr = _Client([_film("No id", None, digital="2026-12-04T00:00:00Z")])
    assert _read(radarr, sonarr, monkeypatch) == []
