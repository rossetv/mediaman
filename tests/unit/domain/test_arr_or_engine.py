"""The choice between the engine and the arr code: only mode "on" selects the engine."""

from __future__ import annotations

import pytest

from mediaman.domain import arr_or_engine
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable, TitleStatus
from mediaman.shared import title_states


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(current, "_published", [None])


@pytest.mark.parametrize("mode", [None, "off", "shadow", "bogus"])
def test_not_on_takes_the_arr_path_even_with_an_engine_published(monkeypatch, mode):
    if mode is None:
        monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    else:
        monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    current.publish(object())  # type: ignore[arg-type]
    assert arr_or_engine.engine_or_none() is None
    assert arr_or_engine.engine_on() is False


def test_on_gives_the_published_engine(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    engine = object()
    current.publish(engine)  # type: ignore[arg-type]
    assert arr_or_engine.engine_or_none() is engine


def test_on_without_an_engine_says_it_is_starting(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    with pytest.raises(EngineUnavailable, match="starting"):
        arr_or_engine.engine_or_none()


def test_title_states_match_the_engine_statuses():
    assert TitleStatus.IN_LIBRARY.value == title_states.ACTION_IN_LIBRARY
    assert TitleStatus.PARTIAL.value == title_states.ACTION_PARTIAL
    assert TitleStatus.DOWNLOADING.value == title_states.ACTION_DOWNLOADING
    assert TitleStatus.QUEUED.value == title_states.ACTION_QUEUED
    assert TitleStatus.NEEDS_ATTENTION.value == title_states.ACTION_NEEDS_ATTENTION
