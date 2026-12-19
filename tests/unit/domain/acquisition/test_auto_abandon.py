"""Tests for the time-based abandon thresholds and gate."""

from __future__ import annotations

import time as _time_mod
from unittest.mock import MagicMock

import pytest

from mediaman.domain.downloads.abandon import AbandonResult

_DONE = AbandonResult(kind="movie")


def _season(number, *, missing, monitored=True):
    return {
        "seasonNumber": number,
        "monitored": monitored,
        "statistics": {"episodeCount": missing, "episodeFileCount": 0},
    }


def test_abandon_button_threshold_is_ten_hours():
    from mediaman.domain.acquisition.auto_abandon import _ABANDON_BUTTON_VISIBLE_AFTER_SECONDS

    assert _ABANDON_BUTTON_VISIBLE_AFTER_SECONDS == 10 * 3600


def test_auto_abandon_threshold_is_fourteen_days():
    from mediaman.domain.acquisition.auto_abandon import _AUTO_ABANDON_AFTER_SECONDS

    assert _AUTO_ABANDON_AFTER_SECONDS == 14 * 86_400


def test_auto_abandon_release_grace_is_thirty_days():
    from mediaman.domain.acquisition.auto_abandon import _AUTO_ABANDON_RELEASE_GRACE_SECONDS

    assert _AUTO_ABANDON_RELEASE_GRACE_SECONDS == 30 * 86_400


class TestMaybeAutoAbandon:
    """Time-based auto-abandon, gated by the auto_abandon_enabled setting."""

    def _movie_item(
        self,
        searching_since: float,
        dl_id: str = "radarr:Old",
        arr_id: int = 1,
        released_at: float | None = None,
    ) -> dict:
        # Default ``released_at`` to a year before ``searching_since`` so the
        # release-grace gate doesn't unintentionally short-circuit tests
        # that aren't exercising it.
        if released_at is None:
            released_at = searching_since - 365 * 86_400
        return {
            "kind": "movie",
            "dl_id": dl_id,
            "arr_id": arr_id,
            "searching_since": searching_since,
            "released_at": released_at,
            "is_upcoming": False,
        }

    def test_skips_when_setting_disabled(self, monkeypatch):
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: False,
        )
        called = []
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.abandon_movie",
            lambda *a, **kw: called.append(kw) or _DONE,
        )

        now = _time_mod.time()
        item = self._movie_item(searching_since=now - 30 * 86_400)  # 30 days
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)

        assert called == []

    def test_skips_when_under_threshold(self, monkeypatch):
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: True,
        )
        called = []
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.abandon_movie",
            lambda *a, **kw: called.append(kw) or _DONE,
        )

        now = _time_mod.time()
        # 13 days, 23 hours — under 14 d.
        item = self._movie_item(searching_since=now - (14 * 86_400 - 3600))
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)

        assert called == []

    def test_fires_movie_when_enabled_and_over_threshold(self, monkeypatch):
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: True,
        )
        # Capture the security_event detail so we know the new shape is right.
        captured_events = []
        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.security_event",
            lambda conn, **kw: captured_events.append(kw),
        )
        called = []
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.abandon_movie",
            lambda *a, **kw: called.append(kw) or _DONE,
        )

        now = _time_mod.time()
        item = self._movie_item(searching_since=now - 15 * 86_400, arr_id=42)
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)

        # Movie was abandoned with the right arr_id.
        assert called == [{"arr_id": 42, "dl_id": "radarr:Old"}]
        # Audit event was emitted with the new time-based detail shape.
        assert len(captured_events) == 1
        ev = captured_events[0]
        assert ev["event"] == "auto_abandon.fired"
        assert ev["actor"] == ""
        detail = ev["detail"]
        assert detail["kind"] == "movie"
        assert detail["service"] == "radarr"
        assert detail["arr_id"] == 42
        assert "searching_for_seconds" in detail
        # And the deprecated fields are gone.
        assert "multiplier" not in detail
        assert "search_count" not in detail
        assert "escalate_at" not in detail

    def test_skips_when_no_dl_id_or_arr_id(self, monkeypatch):
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: True,
        )
        called = []
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.abandon_movie",
            lambda *a, **kw: called.append(kw) or _DONE,
        )

        now = _time_mod.time()
        old_release = now - 365 * 86_400
        item = {
            "kind": "movie",
            "dl_id": "",
            "arr_id": 1,
            "searching_since": now - 15 * 86_400,
            "released_at": old_release,
        }
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)
        item = {
            "kind": "movie",
            "dl_id": "radarr:X",
            "arr_id": 0,
            "searching_since": now - 15 * 86_400,
            "released_at": old_release,
        }
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)
        assert called == []

    def test_skips_when_searching_since_is_zero(self, monkeypatch):
        """searching_since=0 must never trigger auto-abandon (missing timestamp, not ancient)."""
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: True,
        )
        called = []
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.abandon_movie",
            lambda *a, **kw: called.append(kw) or _DONE,
        )

        now = _time_mod.time()
        item = self._movie_item(searching_since=0.0)
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)

        assert called == []

    def test_fires_series_with_filtered_seasons(self, monkeypatch):
        """Series branch: specials filtered out; only positive seasons abandoned."""
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: True,
        )
        captured_events = []
        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.security_event",
            lambda conn, **kw: captured_events.append(kw),
        )
        called = []
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.abandon_seasons",
            lambda *a, **kw: called.append(kw) or _DONE,
        )

        now = _time_mod.time()
        item = {
            "kind": "series",
            "dl_id": "sonarr:Show",
            "arr_id": 7,
            "searching_since": now - 15 * 86_400,
            "released_at": now - 200 * 86_400,
            "is_upcoming": False,
            "episodes": [
                {"season_number": 0},  # specials, filtered
                {"season_number": 2},
                {"season_number": 2},
                {"season_number": 5},
            ],
        }
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)

        assert called == [{"series_id": 7, "season_numbers": [2, 5], "dl_id": "sonarr:Show"}]
        assert captured_events[0]["detail"]["seasons"] == [2, 5]

    def test_non_numeric_season_number_does_not_abort_abandon(self, monkeypatch):
        """A malformed (non-numeric) ``season_number`` is treated as 0 and
        filtered, not raised on — the valid seasons still abandon."""
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: True,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.security_event",
            lambda conn, **kw: None,
        )
        called = []
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.abandon_seasons",
            lambda *a, **kw: called.append(kw) or _DONE,
        )

        now = _time_mod.time()
        item = {
            "kind": "series",
            "dl_id": "sonarr:Show",
            "arr_id": 7,
            "searching_since": now - 15 * 86_400,
            "released_at": now - 200 * 86_400,
            "is_upcoming": False,
            "episodes": [
                {"season_number": "not-a-number"},  # malformed → treated as 0
                {"season_number": None},  # missing → treated as 0
                {"season_number": "3"},  # numeric string → parsed to 3
                {"season_number": 4},
            ],
        }
        # Must not raise ValueError.
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)
        assert called == [{"series_id": 7, "season_numbers": [3, 4], "dl_id": "sonarr:Show"}]

    def test_skips_upcoming_movie_even_when_added_long_ago(self, monkeypatch):
        """Coming-soon movies must never auto-abandon, even if added > 14 d ago.

        Regression: enabling auto-abandon was wiping monitored movies from
        the "Coming soon" list. Indexers correctly have no copies for
        unreleased movies, so the 14-day search threshold trips even
        though the movie isn't out yet.
        """
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: True,
        )
        called = []
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.abandon_movie",
            lambda *a, **kw: called.append(kw) or _DONE,
        )

        now = _time_mod.time()
        item = {
            "kind": "movie",
            "dl_id": "radarr:Avatar 3",
            "arr_id": 99,
            "searching_since": now - 60 * 86_400,
            # Future release date.
            "released_at": now + 90 * 86_400,
            "is_upcoming": True,
        }
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)

        assert called == []

    def test_skips_movie_released_within_thirty_days(self, monkeypatch):
        """Recently-released movies must not auto-abandon — copies may still be propagating."""
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: True,
        )
        called = []
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.abandon_movie",
            lambda *a, **kw: called.append(kw) or _DONE,
        )

        now = _time_mod.time()
        item = {
            "kind": "movie",
            "dl_id": "radarr:Fresh",
            "arr_id": 11,
            # Searching for ages, but the movie only came out 10 days ago.
            "searching_since": now - 60 * 86_400,
            "released_at": now - 10 * 86_400,
            "is_upcoming": False,
        }
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)

        assert called == []

    def test_skips_when_released_at_unknown(self, monkeypatch):
        """No release-date metadata → conservative skip; never abandon blindly."""
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: True,
        )
        called = []
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.abandon_movie",
            lambda *a, **kw: called.append(kw) or _DONE,
        )

        now = _time_mod.time()
        item = {
            "kind": "movie",
            "dl_id": "radarr:NoDate",
            "arr_id": 12,
            "searching_since": now - 60 * 86_400,
            # released_at omitted (or 0.0) → unknown release date.
            "is_upcoming": False,
        }
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)

        assert called == []

    def test_fires_movie_released_long_ago(self, monkeypatch):
        """Movie released > 30 d ago AND searching > 14 d → eligible to abandon."""
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: True,
        )
        called = []
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.abandon_movie",
            lambda *a, **kw: called.append(kw) or _DONE,
        )

        now = _time_mod.time()
        item = {
            "kind": "movie",
            "dl_id": "radarr:Stale",
            "arr_id": 13,
            "searching_since": now - 20 * 86_400,
            "released_at": now - 90 * 86_400,
            "is_upcoming": False,
        }
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)

        assert called == [{"arr_id": 13, "dl_id": "radarr:Stale"}]

    def test_skips_upcoming_series(self, monkeypatch):
        """Coming-soon series must not auto-abandon either."""
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: True,
        )
        called = []
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.abandon_seasons",
            lambda *a, **kw: called.append(kw) or _DONE,
        )

        now = _time_mod.time()
        item = {
            "kind": "series",
            "dl_id": "sonarr:Future Show",
            "arr_id": 88,
            "searching_since": now - 60 * 86_400,
            "released_at": 0.0,  # nothing aired yet
            "is_upcoming": True,
            "episodes": [{"season_number": 1}],
        }
        maybe_auto_abandon(MagicMock(), "secret", item=item, now=now)

        assert called == []

    def _still_searching_series(self, now: float) -> dict:
        # The shape the Sonarr fetcher builds for a monitored series with no
        # queue rows: an arr_id, but no episode entries to read seasons from.
        return {
            "kind": "series",
            "dl_id": "sonarr:Stuck Show",
            "arr_id": 42,
            "searching_since": now - 20 * 86_400,
            "released_at": now - 400 * 86_400,
            "is_upcoming": False,
            "episodes": [],
        }

    def _fake_sonarr(
        self,
        monkeypatch,
        seasons: list[dict],
        log: list,
        statistics: object = {"episodeFileCount": 0},
    ) -> MagicMock:
        client = MagicMock()
        series: dict = {"id": 42, "seasons": seasons}
        if statistics is not None:
            series["statistics"] = statistics
        client.get_series_by_id.return_value = series
        client.unmonitor_seasons.side_effect = lambda sid, sns: log.extend(
            ("unmonitor", sid, sn) for sn in sns
        )
        for target in (
            "mediaman.domain.acquisition.auto_abandon",
            "mediaman.domain.downloads.abandon",
        ):
            monkeypatch.setattr(f"{target}.build_sonarr_from_db", lambda conn, key: client)
        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: True,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.security_event",
            lambda conn, **kw: log.append(("audit", kw["detail"]["seasons"])),
        )
        monkeypatch.setattr(
            "mediaman.domain.downloads.abandon.clear_throttle", lambda *a, **kw: None
        )
        return client

    def test_still_searching_series_unmonitors_its_monitored_seasons(self, monkeypatch):
        """A stuck series with no queue rows is abandoned by its monitored
        seasons in Sonarr, specials and unmonitored seasons left alone, with
        the audit row written first."""
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        log: list = []
        client = self._fake_sonarr(
            monkeypatch,
            [
                _season(0, missing=2),
                _season(1, missing=8),
                _season(2, missing=1, monitored=False),
                _season(3, missing=1),
            ],
            log,
        )

        now = _time_mod.time()
        maybe_auto_abandon(MagicMock(), "secret", item=self._still_searching_series(now), now=now)

        assert log == [("audit", [1, 3]), ("unmonitor", 42, 1), ("unmonitor", 42, 3)]
        client.delete_series.assert_not_called()
        client.delete_episode_files.assert_not_called()

    def test_a_season_with_no_aired_episode_missing_is_left_monitored(self, monkeypatch):
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        log: list = []
        seasons = [
            _season(1, missing=8),
            _season(2, missing=0),
            {"seasonNumber": 3, "monitored": True},
            {"seasonNumber": 4, "monitored": True, "statistics": None},
        ]
        self._fake_sonarr(monkeypatch, seasons, log)

        now = _time_mod.time()
        maybe_auto_abandon(MagicMock(), "secret", item=self._still_searching_series(now), now=now)

        assert log == [("audit", [1]), ("unmonitor", 42, 1)]

    def test_a_show_with_no_aired_episode_missing_is_not_abandoned(self, monkeypatch):
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        log: list = []
        self._fake_sonarr(monkeypatch, [_season(0, missing=2), _season(1, missing=0)], log)

        now = _time_mod.time()
        maybe_auto_abandon(MagicMock(), "secret", item=self._still_searching_series(now), now=now)

        assert log == []

    @pytest.mark.parametrize(
        "statistics",
        [
            {"episodeFileCount": 3},
            None,
            {},
            {"episodeFileCount": "0"},
            {"episodeFileCount": True},
            {"episodeFileCount": None},
        ],
        ids=["has-files", "missing", "empty", "string", "bool", "null"],
    )
    def test_series_is_not_abandoned_unless_fresh_read_shows_zero_files(
        self, monkeypatch, statistics
    ):
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        log: list = []
        self._fake_sonarr(monkeypatch, [_season(1, missing=8)], log, statistics)

        now = _time_mod.time()
        maybe_auto_abandon(MagicMock(), "secret", item=self._still_searching_series(now), now=now)

        assert log == []

    def test_still_searching_series_with_only_specials_monitored_is_skipped(self, monkeypatch):
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon

        log: list = []
        self._fake_sonarr(monkeypatch, [_season(0, missing=2)], log)

        now = _time_mod.time()
        maybe_auto_abandon(MagicMock(), "secret", item=self._still_searching_series(now), now=now)

        assert log == []

    def test_still_searching_series_is_skipped_when_sonarr_cannot_be_read(self, monkeypatch):
        from mediaman.domain.acquisition.auto_abandon import maybe_auto_abandon
        from mediaman.domain.acquisition.base import ArrError

        log: list = []
        client = self._fake_sonarr(monkeypatch, [], log)
        client.get_series_by_id.side_effect = ArrError("down")

        now = _time_mod.time()
        maybe_auto_abandon(MagicMock(), "secret", item=self._still_searching_series(now), now=now)

        assert log == []


class TestShouldAutoAbandon:
    """The guard cascade ``maybe_auto_abandon`` runs before it abandons.

    ``_should_auto_abandon`` returns a parsed ``_AbandonDecision`` only
    when every guard passes, or ``None`` to signal "skip". These tests
    pin that contract directly, independently of the abandon branches.
    """

    def _enabled(self, monkeypatch, enabled: bool = True) -> None:
        monkeypatch.setattr(
            "mediaman.domain.acquisition.auto_abandon.get_bool_setting",
            lambda conn, key, default=False: enabled,
        )

    def test_returns_none_when_setting_disabled(self, monkeypatch):
        from mediaman.domain.acquisition.auto_abandon import _should_auto_abandon

        self._enabled(monkeypatch, enabled=False)
        now = _time_mod.time()
        item = {
            "kind": "movie",
            "dl_id": "radarr:X",
            "arr_id": 1,
            "searching_since": now - 30 * 86_400,
            "released_at": now - 365 * 86_400,
            "is_upcoming": False,
        }
        assert _should_auto_abandon(MagicMock(), item, now) is None

    def test_returns_decision_with_parsed_inputs_when_all_guards_pass(self, monkeypatch):
        from mediaman.domain.acquisition.auto_abandon import _should_auto_abandon

        self._enabled(monkeypatch)
        now = _time_mod.time()
        item = {
            "kind": "movie",
            "dl_id": "radarr:Stale",
            "arr_id": 77,
            "searching_since": now - 20 * 86_400,
            "released_at": now - 90 * 86_400,
            "is_upcoming": False,
        }
        decision = _should_auto_abandon(MagicMock(), item, now)
        assert decision is not None
        assert decision.dl_id == "radarr:Stale"
        assert decision.arr_id == 77
        # searching_for_seconds is int(now - searching_since) — ~20 days.
        assert decision.searching_for_seconds == 20 * 86_400

    def test_returns_none_when_searching_since_zero(self, monkeypatch):
        from mediaman.domain.acquisition.auto_abandon import _should_auto_abandon

        self._enabled(monkeypatch)
        now = _time_mod.time()
        item = {
            "kind": "movie",
            "dl_id": "radarr:X",
            "arr_id": 1,
            "searching_since": 0.0,
            "released_at": now - 365 * 86_400,
            "is_upcoming": False,
        }
        assert _should_auto_abandon(MagicMock(), item, now) is None

    def test_returns_none_when_dl_id_or_arr_id_missing(self, monkeypatch):
        from mediaman.domain.acquisition.auto_abandon import _should_auto_abandon

        self._enabled(monkeypatch)
        now = _time_mod.time()
        base = {
            "kind": "movie",
            "searching_since": now - 20 * 86_400,
            "released_at": now - 90 * 86_400,
            "is_upcoming": False,
        }
        assert _should_auto_abandon(MagicMock(), {**base, "dl_id": "", "arr_id": 1}, now) is None
        assert (
            _should_auto_abandon(MagicMock(), {**base, "dl_id": "radarr:X", "arr_id": 0}, now)
            is None
        )
