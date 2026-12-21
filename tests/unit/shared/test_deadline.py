"""The time budget a request gives its outbound calls."""

from __future__ import annotations

from mediaman.shared import deadline


def test_no_time_is_set_outside_answer_within():
    assert deadline.time_left() is None
    assert deadline._time_left() == float("inf")


def test_an_inner_budget_cannot_outlast_the_outer_one():
    with deadline.answer_within(1.0), deadline.answer_within(100.0):
        left = deadline.time_left()
    assert left is not None and left <= 1.0


def test_the_default_budget_is_page_seconds(monkeypatch):
    monkeypatch.setattr(deadline, "PAGE_SECONDS", 2.0)
    with deadline.answer_within():
        left = deadline.time_left()
    assert left is not None and 0 < left <= 2.0
    assert deadline.time_left() is None


def test_an_expired_budget_leaves_no_time():
    with deadline.answer_within(0.0):
        assert deadline.time_left() == 0.0
