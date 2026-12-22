"""The TV's request button while the download engine is on."""

# ruff: noqa: F811 - the fixtures shared from the arr tests are taken as arguments

from __future__ import annotations

from mediaman.domain import arr_or_engine
from mediaman.domain.engine.api import Release, TitleKey
from mediaman.domain.engine.fake import FakeEngine
from mediaman.shared.time import now_utc
from tests.unit.web.test_tv_app_routes import (  # noqa: F401 - fixtures
    _DUNE,
    amy,
    app,
    bob,
    clock,
    device_app,
    fresh_requests,
    home,
    lookups,
    person,
    plex,
    tv,
)

FILM = TitleKey("movie", _DUNE["tmdb_id"])


def test_a_film_the_engine_has_waiting_its_turn_is_already_downloading(tv, home, monkeypatch):
    fake = FakeEngine(now=now_utc())
    fake.know_movie(FILM.tmdb_id, "Dune", year=2021)
    fake.add_title(FILM)
    release = Release(
        key=FILM,
        guid="d1",
        indexer_id=1,
        indexer="Indexer A",
        name="Dune.2021.1080p.WEB-DL-d1",
        quality="WEBDL-1080p",
        size_bytes=4_000,
        age_days=2,
    )
    fake.offer(release)
    fake.grab(release)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(arr_or_engine, "_published", [fake])
    assert tv.post("app/request", _DUNE).json()["outcome"] == "already_downloading"
