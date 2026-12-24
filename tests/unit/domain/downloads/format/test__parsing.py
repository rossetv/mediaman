"""Tests for mediaman.domain.downloads.format._parsing."""

from __future__ import annotations

from mediaman.domain.downloads.format import (
    format_relative_time,
    normalise_for_match,
)


class TestNormaliseForMatch:
    def test_lowercases_title(self):
        assert normalise_for_match("DUNE") == "dune"

    def test_punctuation_replaced_by_space(self):
        assert normalise_for_match("married at first sight (AU)") == "married at first sight au"

    def test_multiple_separators_collapsed(self):
        assert normalise_for_match("The  Wire") == "the wire"

    def test_empty_string_returns_empty(self):
        assert normalise_for_match("") == ""

    def test_strips_leading_trailing_spaces(self):
        result = normalise_for_match("  Dune  ")
        assert result == "dune"


class TestFormatRelativeTime:
    def test_zero_timestamp_returns_empty(self):
        assert format_relative_time(0, now=1_000) == ""

    def test_negative_timestamp_returns_empty(self):
        assert format_relative_time(-1, now=1_000) == ""

    def test_just_now_for_recent(self):
        now = 1_000_000
        assert format_relative_time(now - 30, now) == "just now"

    def test_minutes_ago(self):
        now = 1_000_000
        assert format_relative_time(now - 600, now) == "10m ago"

    def test_hours_ago(self):
        now = 1_000_000
        assert format_relative_time(now - 7200, now) == "2h ago"

    def test_days_ago(self):
        now = 1_000_000
        assert format_relative_time(now - 86400, now) == "1d ago"
