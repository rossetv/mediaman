"""The taste states give amy's portrait data as each promises: a rewrite under way, one put off
with why and until when, and a portrait whose shares moved since the one she last looked over.
No browser: only the app's own answer."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from tests.e2e.watch import library as lib
from tests.e2e.watch.app import WatchApp

pytestmark = pytest.mark.e2e


def _portrait(app: WatchApp, state: str) -> dict[str, Any]:
    app.state(state)
    return app.get_json("/api/account/taste/portrait", who="amy")


def test_taste_updating_has_a_rewrite_amy_asked_for_under_way(watch_app: WatchApp) -> None:
    body = _portrait(watch_app, "taste_updating")

    assert (body["updating"], body["updating_by"], body["held"]) == (True, "person", None)
    assert body["portrait"]["made_by"] == "scan"


def test_taste_held_puts_the_rewrite_off_until_the_hour_since_amy_asked_is_up(
    watch_app: WatchApp,
) -> None:
    body = _portrait(watch_app, "taste_held")

    noted = datetime.fromisoformat(lib.NOW) - timedelta(minutes=20)
    assert (body["updating"], body["updating_by"]) == (False, None)
    assert body["held"] == {"reason": "wait", "next_at": (noted + timedelta(hours=1)).isoformat()}


def test_taste_moved_has_shares_that_moved_since_the_portrait_amy_last_saw(
    watch_app: WatchApp,
) -> None:
    body = _portrait(watch_app, "taste_moved")

    portrait = body["portrait"]
    assert body["seen_made_at"] != portrait["made_at"]
    assert portrait["made_by"] == "person"
    moved = {lane["key"]: (lane["was_share"], lane["new"]) for lane in portrait["lanes"]}
    assert moved == {
        "slow-burn-coastal-drama": (52, False),
        "gentle-period-comedy": (20, False),
        "clever-heists": (None, True),
    }
