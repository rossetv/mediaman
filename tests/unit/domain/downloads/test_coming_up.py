"""Coming up: what the engine's calendar expects out soon, one line a title, held a while."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from mediaman.domain.downloads import coming_up
from mediaman.domain.engine import current
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.fake import FakeEngine

TODAY = date(2026, 11, 30)


@pytest.fixture(autouse=True)
def _forget():
    coming_up.forget()
    yield
    coming_up.forget()


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    fake = FakeEngine(now=datetime(2026, 11, 30, 12, 0, tzinfo=UTC))
    monkeypatch.setattr(current, "_published", [fake])
    return fake


def _film(engine, tmdb_id, title, days):
    engine.know_movie(tmdb_id, title, year=2026, release_date=TODAY + timedelta(days=days))
    engine.add_title(TitleKey("movie", tmdb_id))


def _read(*, now=0.0, today=TODAY):
    return coming_up.soon(None, "k", today=today, clock=lambda: now)


def test_each_title_comes_once_at_its_soonest_and_in_date_order(engine):
    engine.know_show(
        7,
        "Saltmarsh",
        tvdb_id=70,
        seasons={1: [TODAY + timedelta(days=3), TODAY + timedelta(days=10)]},
    )
    engine.add_title(TitleKey("tv", 7))
    _film(engine, 9, "Orchard Road", 5)

    assert [(c.title, c.episode) for c in _read()] == [("Saltmarsh", 1), ("Orchard Road", None)]


def test_the_calendar_is_asked_once_while_held_and_again_after(engine, monkeypatch):
    asked = []
    real = engine.calendar
    monkeypatch.setattr(engine, "calendar", lambda *a: asked.append(1) or real(*a))

    _read(now=0)
    _read(now=coming_up.HOLD_S - 1)
    assert len(asked) == 1
    _read(now=coming_up.HOLD_S + 1)
    assert len(asked) == 2
    _read(now=coming_up.HOLD_S + 2, today=TODAY + timedelta(days=1))
    assert len(asked) == 3


def test_with_downloads_switched_off_nothing_is_coming(engine, monkeypatch):
    _film(engine, 9, "Orchard Road", 5)
    monkeypatch.setenv("MEDIAMAN_ENGINE", "off")

    assert _read() == []
