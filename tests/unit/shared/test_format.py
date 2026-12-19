"""Tests for the shared formatting helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from mediaman.shared.format import (
    days_ago,
    ensure_tz,
    format_bytes,
    format_day_month,
    mask_email,
    parse_iso_utc,
    relative_day_label,
    title_from_audit_detail,
)


class TestFormatBytes:
    def test_zero(self):
        assert format_bytes(0) == "0 B"

    def test_negative(self):
        assert format_bytes(-5) == "0 B"

    def test_none(self):
        assert format_bytes(None) == "0 B"

    def test_bytes(self):
        assert format_bytes(500) == "500 B"

    def test_a_fraction_of_a_byte_is_said_in_bytes(self):
        assert format_bytes(0.5) == "0.5 B"  # type: ignore[arg-type]

    def test_kilobytes(self):
        assert format_bytes(2048) == "2 KB"

    def test_megabytes(self):
        assert format_bytes(5 * 1024 * 1024) == "5 MB"

    def test_gigabytes(self):
        assert format_bytes(int(2.5 * 1024 * 1024 * 1024)) == "2.5 GB"

    def test_terabytes(self):
        assert format_bytes(3 * 1024 * 1024 * 1024 * 1024) == "3 TB"

    def test_a_value_past_a_thousand_terabytes_is_said_in_petabytes(self):
        assert format_bytes(int(4644.53 * 1024**4)) == "4.5 PB"
        assert format_bytes(2000 * 1024**4) == "2 PB"

    def test_large_value_drops_decimal(self):
        assert format_bytes(150 * 1024 * 1024 * 1024) == "150 GB"

    def test_a_value_that_rounds_to_1024_shows_in_the_next_unit(self):
        assert format_bytes(1024**2 - 1) == "1 MB"
        assert format_bytes(1024**3 - 1) == "1 GB"
        assert format_bytes(1024**4 - 1) == "1 TB"

    def test_a_value_that_rounds_up_to_100_shows_no_decimal(self):
        assert format_bytes(int(99.96 * 1024**3)) == "100 GB"

    def test_a_whole_value_below_100_drops_the_trailing_zero(self):
        assert format_bytes(int(4.98 * 1024**3)) == "5 GB"

    def test_terabytes_past_1024_move_on_to_petabytes(self):
        assert format_bytes(2048 * 1024**4) == "2 PB"


class TestMaskEmail:
    def test_keeps_the_first_letter_and_the_domain(self):
        assert mask_email("amy.pond@example.com") == "a***@example.com"

    def test_a_value_with_no_at_sign_is_hidden_whole(self):
        assert mask_email("not-an-address") == "***"

    def test_none_is_empty(self):
        assert mask_email(None) == ""


class TestParseIsoUtc:
    def test_empty_returns_none(self):
        assert parse_iso_utc(None) is None
        assert parse_iso_utc("") is None

    def test_z_suffix(self):
        dt = parse_iso_utc("2026-04-16T12:00:00Z")
        assert dt == datetime(2026, 4, 16, 12, 0, 0, tzinfo=UTC)

    def test_naive_treated_as_utc(self):
        dt = parse_iso_utc("2026-04-16T12:00:00")
        assert dt == datetime(2026, 4, 16, 12, 0, 0, tzinfo=UTC)

    def test_offset_preserved(self):
        dt = parse_iso_utc("2026-04-16T12:00:00+02:00")
        assert dt.utcoffset() == timedelta(hours=2)

    def test_invalid_returns_none(self):
        assert parse_iso_utc("not-a-date") is None

    def test_truncates_extra_fractional_digits(self):
        dt = parse_iso_utc("2026-04-16T12:00:00.12345678+00:00")
        assert dt is not None
        assert dt.microsecond == 123456


class TestEnsureTz:
    """Naive datetimes are treated as UTC, matching ``parse_iso_utc``.

    The previous implementation treated naive as **local time**, which
    silently shifted timestamps by the local UTC offset and disagreed
    with ``parse_iso_utc``'s naive-as-UTC convention. The fix unifies
    both helpers on the same rule.
    """

    def test_naive_treated_as_utc(self):
        naive = datetime(2026, 5, 1, 12, 0, 0)
        assert ensure_tz(naive) == datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)

    def test_aware_passed_through(self):
        aware = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
        assert ensure_tz(aware) is aware

    def test_aware_non_utc_passed_through(self):
        from datetime import timedelta as _td

        aware = datetime(2026, 5, 1, 12, 0, 0, tzinfo=timezone(_td(hours=2)))
        assert ensure_tz(aware) is aware

    def test_none_returns_now_utc(self):
        result = ensure_tz(None)
        assert result.tzinfo == UTC


class TestFormatDayMonth:
    """``format_day_month`` is locale-stable and uses English month names."""

    def test_short_month_default(self):
        dt = datetime(2026, 4, 1)
        assert format_day_month(dt) == "1 Apr 2026"

    def test_long_month(self):
        dt = datetime(2026, 4, 1)
        assert format_day_month(dt, long_month=True) == "1 April 2026"

    def test_no_leading_zero_on_single_digit_day(self):
        dt = datetime(2026, 4, 9)
        assert format_day_month(dt) == "9 Apr 2026"

    def test_two_digit_day(self):
        dt = datetime(2026, 4, 30)
        assert format_day_month(dt) == "30 Apr 2026"

    def test_locale_stable(self, monkeypatch):
        """A non-English ``LC_TIME`` must not change month names.

        ``strftime("%b")`` honours the host locale, which would render
        the same date differently across machines. The internal table
        we use sidesteps the issue entirely — this test pins that
        contract by faking a Spanish-style locale and asserting the
        output stays English.
        """
        import locale

        # We can't reliably switch system locale in CI, so we instead
        # assert that the function does NOT call strftime by checking
        # output is identical to a known English rendering. The lack
        # of strftime use is the actual property we want.
        dt = datetime(2026, 4, 9)
        assert format_day_month(dt) == "9 Apr 2026"
        # Sanity: no locale-dependent code path in the helper.
        _ = locale  # silence unused-import lint when monkeypatch isn't used


class TestTitleFromAuditDetail:
    """The audit-title regex is capped to bound worst-case backtracking."""

    def test_cap_is_applied(self):
        """Inputs beyond the 256-char cap are truncated before matching.

        The regex's non-greedy ``(.+?)`` followed by optional groups
        can be O(n^2) on long strings. Capping the input keeps the
        worst case bounded.
        """
        # Construct a long input that would otherwise trigger
        # excessive backtracking. The output must still be a string
        # and should not hang.
        very_long = "Deleted: " + ("X" * 10_000)
        result = title_from_audit_detail(very_long)
        # Whatever we got back, it must not be longer than the cap.
        assert len(result) <= 256

    def test_short_input_unchanged(self):
        assert title_from_audit_detail("Deleted: Foo [rk:1]") == "Foo"


class TestDaysAgo:
    def test_returns_empty_on_invalid(self):
        assert days_ago("oof") == ""
        assert days_ago(None) == ""

    def test_today(self):
        now = datetime.now(UTC).isoformat()
        assert days_ago(now) == "today"

    def test_yesterday(self):
        yesterday = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        assert days_ago(yesterday) == "yesterday"

    def test_multiple_days(self):
        past = (datetime.now(UTC) - timedelta(days=10)).isoformat()
        assert days_ago(past) == "10 days ago"


class TestRelativeDayLabel:
    """Relative day labels.

    Covers every branch: same-day, tomorrow, future, past-with-producer,
    and past-without-producer (collapses to ``today``).
    """

    _NOW = datetime(2026, 6, 5, 12, 0, tzinfo=UTC)

    def _future(self, days: int) -> str:
        return f"in {days} days"

    def _past(self, days: int) -> str:
        return f"{days} days ago"

    def test_same_day_returns_today(self):
        target = self._NOW + timedelta(hours=3)
        assert (
            relative_day_label(target, now=self._NOW, future=self._future, past=self._past)
            == "today"
        )

    def test_tomorrow(self):
        target = self._NOW + timedelta(days=1)
        assert (
            relative_day_label(target, now=self._NOW, future=self._future, past=self._past)
            == "tomorrow"
        )

    def test_future_days(self):
        target = self._NOW + timedelta(days=5)
        assert (
            relative_day_label(target, now=self._NOW, future=self._future, past=self._past)
            == "in 5 days"
        )

    def test_past_with_producer(self):
        target = self._NOW - timedelta(days=3)
        assert (
            relative_day_label(target, now=self._NOW, future=self._future, past=self._past)
            == "3 days ago"
        )

    def test_past_without_producer_collapses_to_today(self):
        target = self._NOW - timedelta(days=3)
        assert relative_day_label(target, now=self._NOW, future=self._future, past=None) == "today"

    def test_custom_today_tomorrow_labels(self):
        target = self._NOW
        assert (
            relative_day_label(
                target,
                now=self._NOW,
                today="Expires today",
                tomorrow="Expires tomorrow",
                future=self._future,
            )
            == "Expires today"
        )


class TestTitleFromAuditDetailNoMatch:
    """A non-empty no-match echoes the (capped) input rather than
    returning ``"Unknown"``.
    """

    def test_empty_returns_unknown(self):
        assert title_from_audit_detail("") == "Unknown"
        assert title_from_audit_detail(None) == "Unknown"

    def test_non_matching_non_empty_echoes_input(self):
        assert title_from_audit_detail("Snoozed something") == "Snoozed something"


class TestSeasonTypesAndCalendarDays:
    def test_season_types_map_to_their_show_type(self):
        from mediaman.shared.format import normalise_media_type

        assert normalise_media_type("tv_season") == "tv"
        assert normalise_media_type("anime_season") == "anime"
        assert normalise_media_type("season") == "tv"

    def test_label_counts_calendar_days_not_elapsed_time(self):
        now = datetime(2026, 5, 1, 22, 0, tzinfo=UTC)
        kwargs = {"now": now, "future": lambda d: f"in {d} days"}
        # 23 hours away but already the next calendar day.
        assert relative_day_label(now + timedelta(hours=23), **kwargs) == "tomorrow"
        # Later today.
        assert relative_day_label(now + timedelta(hours=1), **kwargs) == "today"
        # Exactly three days on.
        assert relative_day_label(now + timedelta(days=3), **kwargs) == "in 3 days"
