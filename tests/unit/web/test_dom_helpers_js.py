"""The wording helpers every page shares (core/dom.js) and the plural of watch/core.js, run under node."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "dom_helpers_harness.js"


@cache
def _out():
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_length_of_time_reads_in_minutes_then_hours_and_minutes():
    assert _out()["minutes"] == ["0 min", "40 min", "1 h", "1 h 5 min", "2 h"]


def test_a_speed_drops_a_whole_number_s_point_zero_and_has_none_for_a_missing_figure():
    assert _out()["rate"] == [
        "—",
        "850\u00a0KB/s",
        "3\u00a0MB/s",
        "3\u00a0MB/s",
        "250\u00a0MB/s",
        "1.25\u00a0GB/s",
    ]


def test_a_title_leaving_says_when_in_the_words_the_card_badge_uses():
    out = _out()
    assert out["leaving"] == [
        "Leaving any day",
        "Leaving today",
        "Leaving in 1 day",
        "Leaving in 5 days",
    ]
    assert out["leavingShort"] == [
        "Leaving any day",
        "Leaving today",
        "1 day left",
        "5 days left",
    ]


def test_a_day_names_its_year_only_when_it_is_not_this_one():
    out = _out()
    assert out["day"] == ["3 Mar", "3 Mar 2025"]
    assert out["dayTime"] == "3 Mar, 10:05"


def test_a_moment_reads_as_today_a_weekday_or_its_day():
    assert _out()["lately"] == ["today, 09:30", "Monday, 09:30", "20 Nov", ""]


def test_a_count_that_is_missing_reads_as_none_rather_than_throwing():
    assert _out()["plural"] == ["0 titles", "1 title", "1,200 titles", "2 films"]
