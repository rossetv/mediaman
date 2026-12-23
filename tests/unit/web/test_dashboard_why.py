"""What the panel says of a show none of which can go."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mediaman.web.routes.dashboard import _lists


@pytest.mark.parametrize(
    ("seasons", "why"),
    [
        ([("unreadable", "dates_unread"), ("outside_folders", None)], "outside_folders"),
        ([("unreadable", "dates_unread"), ("unreadable", "hardlinked")], "hardlinked"),
        (
            [("unreadable", "dates_unread"), ("not_reclaimable", "later_season_stays")],
            "dates_unread",
        ),
    ],
)
def test_unread_dates_are_said_only_where_no_season_has_another_cause(seasons, why):
    members = [SimpleNamespace(status=status, reason=reason) for status, reason in seasons]

    assert _lists._why(members) == why
