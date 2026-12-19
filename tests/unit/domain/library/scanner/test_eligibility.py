"""Tests for mediaman.domain.library.scanner._eligibility.

Covers: is_inactive.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

# rationale: is_inactive is an internal scanner helper not re-exported via
# scanner/__init__.py; the watch-history threshold it applies is critical
# enough to test directly rather than only through its callers.
from mediaman.domain.library.scanner._eligibility import is_inactive


def _now():
    return datetime.now(UTC)


class TestCheckInactivity:
    def test_no_history_is_inactive(self):
        # Never watched — eligible.
        assert is_inactive([], inactivity_days=30) is True

    def test_recently_watched_is_not_inactive(self):
        history = [{"viewed_at": _now() - timedelta(days=2)}]
        assert is_inactive(history, inactivity_days=30) is False

    def test_stale_watch_is_inactive(self):
        history = [{"viewed_at": _now() - timedelta(days=60)}]
        assert is_inactive(history, inactivity_days=30) is True

    def test_uses_most_recent_watch_event(self):
        # Two events; only the recent one should matter.
        history = [
            {"viewed_at": _now() - timedelta(days=100)},
            {"viewed_at": _now() - timedelta(days=5)},  # recent
        ]
        assert is_inactive(history, inactivity_days=30) is False

    def test_entries_with_none_viewed_at_filtered(self):
        # One None entry is ignored; the non-None entry governs eligibility.
        history = [
            {"viewed_at": None},
            {"viewed_at": _now() - timedelta(days=5)},  # recent
        ]
        assert is_inactive(history, inactivity_days=30) is False

    def test_exactly_at_threshold_is_inactive(self):
        # days >= inactivity_days — boundary is inclusive.
        history = [{"viewed_at": _now() - timedelta(days=30, hours=1)}]
        assert is_inactive(history, inactivity_days=30) is True

    def test_all_none_viewed_at_does_not_raise(self):
        """A watch_history list whose every entry has
        ``viewed_at=None`` used to crash with ``ValueError`` from
        ``max([])``. The function must instead return False (treat as
        recently watched / fail safe).
        """
        history = [{"viewed_at": None}, {"viewed_at": None}]
        # Must not raise.
        result = is_inactive(history, inactivity_days=30)
        assert result is False
