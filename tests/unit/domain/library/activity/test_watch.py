"""How often Activity's history is read: a minute, and a step while the tab is open."""

from __future__ import annotations

import pytest

from mediaman.domain.library import activity
from mediaman.domain.library.activity import history

NOON = 1_700_000_000.0


@pytest.fixture(autouse=True)
def nobody_watching(monkeypatch):
    monkeypatch.setattr(activity, "_watched_until", 0.0)


def test_with_nobody_watching_the_history_is_read_once_a_minute():
    assert activity.sample_every(NOON) == 60


def test_the_tab_open_has_it_read_every_step_until_two_minutes_after_its_last_request():
    assert activity.watch(NOON) is True
    assert activity.sample_every(NOON + 119) == history.STEP
    assert activity.sample_every(NOON + 121) == history.IDLE_STEP


def test_a_request_while_watched_extends_the_time_and_is_not_a_new_watch():
    activity.watch(NOON)

    assert activity.watch(NOON + 100) is False
    assert activity.sample_every(NOON + 200) == history.STEP


def test_a_tab_that_comes_back_after_the_time_is_a_new_watch():
    activity.watch(NOON)

    assert activity.watch(NOON + 500) is True
