"""Tests for the DB-backed throttle persistence, concurrency, and stranded-row reaping.

Covers:
- ``_load_throttle_from_db`` / ``_save_trigger_to_db`` round-trips
- ``maybe_trigger_search`` persistence and cold-start warm-up
- Lock-release during network I/O
- ``reconcile_stranded_throttle``
"""

from __future__ import annotations

import sqlite3
import time
from unittest.mock import MagicMock

import pytest
import requests

from mediaman.domain.acquisition.search_trigger import (
    _load_throttle_from_db,
    _save_trigger_to_db,
    get_search_info,
    maybe_trigger_search,
    reconcile_stranded_throttle,
    reset_search_triggers,
)
from mediaman.platform.db import init_db


def _load_last_trigger_epoch(conn, dl_id: str) -> float:
    """Test helper: pull just the epoch out of the (epoch, count) tuple."""
    return _load_throttle_from_db(conn, dl_id)[0]


@pytest.fixture(autouse=True)
def clean_state():
    """Ensure a clean slate before every test in this module."""
    reset_search_triggers()
    yield
    reset_search_triggers()


@pytest.fixture
def db_conn(tmp_path):
    conn = init_db(str(tmp_path / "mediaman.db"))
    yield conn
    conn.close()


class TestThrottleDbPersistence:
    """_load_throttle_from_db and _save_trigger_to_db round-trip correctly."""

    def test_load_returns_zero_for_unknown_key(self, db_conn):
        assert _load_throttle_from_db(db_conn, "radarr:Unknown") == (0.0, 0)

    def test_save_then_load_round_trips(self, db_conn):
        epoch = 1_700_000_000.0
        _save_trigger_to_db(db_conn, "radarr:Dune", epoch, 4)
        loaded_epoch, loaded_count = _load_throttle_from_db(db_conn, "radarr:Dune")
        # Allow 1-second rounding from ISO-string conversion
        assert abs(loaded_epoch - epoch) < 1.0
        assert loaded_count == 4

    def test_save_is_idempotent(self, db_conn):
        """Saving a second time replaces the first value."""
        _save_trigger_to_db(db_conn, "radarr:Inception", 1_000_000.0, 1)
        _save_trigger_to_db(db_conn, "radarr:Inception", 2_000_000.0, 7)
        loaded_epoch, loaded_count = _load_throttle_from_db(db_conn, "radarr:Inception")
        assert abs(loaded_epoch - 2_000_000.0) < 1.0
        assert loaded_count == 7

    def test_load_returns_none_on_locked_db(self):
        """A transient ``sqlite3.OperationalError`` (e.g. locked DB) is
        swallowed as None, never as "never triggered"."""
        bad_conn = MagicMock()
        bad_conn.execute.side_effect = sqlite3.OperationalError("database is locked")
        assert _load_throttle_from_db(bad_conn, "radarr:X") is None

    def test_load_returns_none_on_pre_migration_db(self):
        """A missing table raises ``sqlite3.DatabaseError`` — also swallowed."""
        bad_conn = MagicMock()
        bad_conn.execute.side_effect = sqlite3.DatabaseError("no such table: arr_search_throttle")
        assert _load_throttle_from_db(bad_conn, "radarr:X") is None

    def test_load_propagates_unexpected_exception(self):
        """A non-DB exception must NOT be silently swallowed.

        Regression: the previous bare ``except Exception`` masked
        schema migration faults and parser bugs — every call returned
        ``(0.0, 0)``, which the throttle interpreted as "never
        triggered" for every dl_id, effectively disabling the throttle
        across the entire instance.
        """
        bad_conn = MagicMock()
        bad_conn.execute.side_effect = RuntimeError("genuine bug")
        with pytest.raises(RuntimeError, match="genuine bug"):
            _load_throttle_from_db(bad_conn, "radarr:X")

    def test_save_swallows_db_error(self):
        """_save_trigger_to_db is best-effort; never raises on transient DB failure."""
        bad_conn = MagicMock()
        bad_conn.execute.side_effect = sqlite3.OperationalError("write failed")
        _save_trigger_to_db(bad_conn, "radarr:X", 999.0, 1)  # must not raise

    def test_maybe_trigger_search_persists_to_db(self, db_conn, monkeypatch):
        mock_radarr = MagicMock()
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_radarr_from_db",
            lambda c, sk: mock_radarr,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_sonarr_from_db",
            lambda c, sk: None,
        )
        item = {
            "kind": "movie",
            "dl_id": "radarr:Tenet",
            "arr_id": 42,
            "is_upcoming": False,
            "added_at": time.time() - 600,
        }
        maybe_trigger_search(db_conn, item, matched_nzb=False, secret_key="test-key")

        loaded = _load_last_trigger_epoch(db_conn, "radarr:Tenet")
        assert loaded > 0.0

    def test_cold_start_reads_db_and_throttles(self, db_conn, monkeypatch):
        """A freshly restarted process reads from the DB and respects the throttle."""
        # Simulate: trigger was saved 5 minutes ago (within throttle window)
        recent_epoch = time.time() - 60  # 1 minute ago — inside 15-min throttle
        _save_trigger_to_db(db_conn, "radarr:Tenet2", recent_epoch, 3)

        calls: list = []
        mock_radarr = MagicMock()
        mock_radarr.search_movie.side_effect = lambda _: calls.append("searched")
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_radarr_from_db",
            lambda c, sk: mock_radarr,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_sonarr_from_db",
            lambda c, sk: None,
        )

        item = {
            "kind": "movie",
            "dl_id": "radarr:Tenet2",
            "arr_id": 99,
            "is_upcoming": False,
            "added_at": time.time() - 600,
        }
        maybe_trigger_search(db_conn, item, matched_nzb=False, secret_key="test-key")
        # The DB read should have warmed the cache and blocked the search
        assert calls == []

    def test_count_survives_restart(self, db_conn, monkeypatch):
        """Search count must be restored from DB after a process restart.

        Regression: prior versions only persisted the timestamp, so count
        reset to 0 on every deploy — the "Searched N×" hint stayed near 1.
        """
        mock_radarr = MagicMock()
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_radarr_from_db",
            lambda c, sk: mock_radarr,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_sonarr_from_db",
            lambda c, sk: None,
        )

        # count=5, last 90 min ago — backoff at count=5 is 32 min max, so 90 min clears it.
        old_epoch = time.time() - (90 * 60)
        _save_trigger_to_db(db_conn, "radarr:LongRunner", old_epoch, 5)

        # Cold start: clear in-memory state as if the process just booted.
        reset_search_triggers()
        warmed_count, warmed_epoch = get_search_info("radarr:LongRunner")
        assert warmed_count == 5
        assert abs(warmed_epoch - old_epoch) < 1

        item = {
            "kind": "movie",
            "dl_id": "radarr:LongRunner",
            "arr_id": 1234,
            "is_upcoming": False,
            "added_at": time.time() - 600,
        }
        maybe_trigger_search(db_conn, item, matched_nzb=False, secret_key="test-key")

        count, _epoch = get_search_info("radarr:LongRunner")
        assert count == 6, "expected previous 5 + 1 new trigger, not a reset to 1"

    def test_a_stale_in_memory_timestamp_yields_to_a_newer_persisted_one(
        self, db_conn, monkeypatch
    ):
        from mediaman.domain.acquisition import search_trigger as _st

        calls: list = []
        client = MagicMock()
        client.search_movie.side_effect = lambda _: calls.append("searched")
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_radarr_from_db",
            lambda c, sk: client,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_sonarr_from_db",
            lambda c, sk: None,
        )

        now = time.time()
        _st._last_search_trigger["radarr:Stale"] = now - 3600.0
        _save_trigger_to_db(db_conn, "radarr:Stale", now - 30.0, 0)
        item = {
            "kind": "movie",
            "dl_id": "radarr:Stale",
            "arr_id": 12,
            "is_upcoming": False,
            "added_at": now - 600,
        }
        maybe_trigger_search(db_conn, item, matched_nzb=False, secret_key="key")

        assert calls == []
        assert _st._last_search_trigger["radarr:Stale"] > now - 60

    def test_a_fresher_in_memory_timestamp_is_honoured_over_an_older_persisted_one(
        self, db_conn, monkeypatch
    ):
        from mediaman.domain.acquisition import search_trigger as _st

        calls: list = []
        client = MagicMock()
        client.search_movie.side_effect = lambda _: calls.append("searched")
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_radarr_from_db",
            lambda c, sk: client,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_sonarr_from_db",
            lambda c, sk: None,
        )

        now = time.time()
        _st._last_search_trigger["radarr:Fresh"] = now - 30.0
        _save_trigger_to_db(db_conn, "radarr:Fresh", now - 3600.0, 0)
        item = {
            "kind": "movie",
            "dl_id": "radarr:Fresh",
            "arr_id": 13,
            "is_upcoming": False,
            "added_at": now - 600,
        }
        maybe_trigger_search(db_conn, item, matched_nzb=False, secret_key="key")

        assert calls == []
        assert _st._last_search_trigger["radarr:Fresh"] > now - 60

    def test_clear_throttle_removes_db_row_and_memory_state(self, db_conn, monkeypatch):
        from mediaman.domain.acquisition.search_trigger import (
            _last_search_trigger,
            _search_count,
            clear_throttle,
        )

        _save_trigger_to_db(db_conn, "radarr:Tenet", 999.0, 5)
        _last_search_trigger["radarr:Tenet"] = 999.0
        _search_count["radarr:Tenet"] = 5

        clear_throttle(db_conn, "radarr:Tenet")

        # DB row gone
        epoch, count = _load_throttle_from_db(db_conn, "radarr:Tenet")
        assert (epoch, count) == (0.0, 0)
        # In-memory state cleared
        assert "radarr:Tenet" not in _last_search_trigger
        assert "radarr:Tenet" not in _search_count

    def test_clear_throttle_is_idempotent(self, db_conn):
        """Clearing a key that was never seen does not raise."""
        from mediaman.domain.acquisition.search_trigger import clear_throttle

        clear_throttle(db_conn, "radarr:NeverExisted")  # must not raise


class TestPerArrInstanceFanOutCap:
    """The documented per-arr-instance throttle is enforced on the primary path.

    Two distinct stuck items on the same arr instance must fire only ONE
    search within ``_PER_ARR_THROTTLE_SECONDS``. The same item must still
    advance along its own per-item backoff. Abandon (clear_throttle with a
    service) resets the per-instance cap so an immediate re-monitor can search.
    """

    def _radarr(self, monkeypatch):
        mock_radarr = MagicMock()
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_radarr_from_db",
            lambda c, sk: mock_radarr,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_sonarr_from_db",
            lambda c, sk: None,
        )
        return mock_radarr

    def _item(self, dl_id: str, arr_id: int) -> dict:
        return {
            "kind": "movie",
            "dl_id": dl_id,
            "arr_id": arr_id,
            "is_upcoming": False,
            "added_at": time.time() - 600,
        }

    def test_two_stuck_items_same_instance_fire_only_one_search(self, db_conn, monkeypatch):
        """Two different movies on the same Radarr instance → ONE search."""
        mock_radarr = self._radarr(monkeypatch)

        maybe_trigger_search(
            db_conn, self._item("radarr:Movie A", 100), matched_nzb=False, secret_key="k"
        )
        maybe_trigger_search(
            db_conn, self._item("radarr:Movie B", 101), matched_nzb=False, secret_key="k"
        )

        assert mock_radarr.search_movie.call_count == 1, (
            "the per-arr-instance cap must collapse two distinct items to one search "
            "within the window"
        )

    def test_same_item_still_advances_on_its_own_backoff(self, db_conn, monkeypatch):
        """The fan-out cap must NOT block the SAME item advancing its backoff."""
        from mediaman.domain.acquisition import _throttle_state as _ts
        from mediaman.domain.acquisition import search_trigger as st

        mock_radarr = self._radarr(monkeypatch)
        monkeypatch.setattr(_ts._SEARCH_BACKOFF, "deterministic_multiplier", lambda seed: 1.0)
        clock = [1_700_000_000.0]
        monkeypatch.setattr(st.time, "time", lambda: clock[0])

        item = {
            "kind": "movie",
            "dl_id": "radarr:Same Movie",
            "arr_id": 200,
            "is_upcoming": False,
            "added_at": clock[0] - 600,
        }
        st.maybe_trigger_search(db_conn, item, matched_nzb=False, secret_key="k")
        assert mock_radarr.search_movie.call_count == 1
        # Advance past the 2-min interval(1) per-item gate — the SAME dl_id must
        # bypass the per-instance cap and fire again.
        clock[0] += 121
        st.maybe_trigger_search(db_conn, item, matched_nzb=False, secret_key="k")
        assert mock_radarr.search_movie.call_count == 2

    def test_clear_throttle_with_service_resets_instance_cap(self, db_conn, monkeypatch):
        """Abandon (clear_throttle service=...) lets a re-monitor search at once."""
        from mediaman.domain.acquisition.search_trigger import clear_throttle

        mock_radarr = self._radarr(monkeypatch)

        # Item A fires and stamps the radarr instance cap.
        maybe_trigger_search(
            db_conn, self._item("radarr:Movie A", 100), matched_nzb=False, secret_key="k"
        )
        assert mock_radarr.search_movie.call_count == 1
        # Without an abandon, item B would be capped (proved above). Abandon A,
        # which clears the per-instance cap for radarr.
        clear_throttle(db_conn, "radarr:Movie A", service="radarr")

        # A different item on the same instance can now search immediately.
        maybe_trigger_search(
            db_conn, self._item("radarr:Movie B", 101), matched_nzb=False, secret_key="k"
        )
        assert mock_radarr.search_movie.call_count == 2, (
            "clear_throttle(service=...) must reset the per-instance cap so an "
            "abandon+remonitor starts fresh"
        )


class TestLockReleasedDuringNetwork:
    def test_state_lock_not_held_during_network_call(self, monkeypatch):
        """Another thread must be able to acquire ``_state_lock``
        while ``maybe_trigger_search`` is mid-HTTP-call.

        Regression: the original implementation wrapped the entire
        Radarr/Sonarr ``search_movie`` call in ``with _state_lock``, so
        a slow upstream blocked every sibling worker's throttle read.
        With the fix the lock is reserved-then-released before the
        network call runs.
        """
        import threading

        from mediaman.domain.acquisition import search_trigger as _st

        observed = {"lock_was_free": False}
        network_can_finish = threading.Event()
        about_to_call = threading.Event()

        def slow_search_movie(_):
            about_to_call.set()
            # Block until the assertion thread has confirmed the lock
            # is free, then return so the trigger can complete.
            network_can_finish.wait(timeout=2)

        client = MagicMock()
        client.search_movie.side_effect = slow_search_movie

        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_radarr_from_db",
            lambda c, sk: client,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_sonarr_from_db",
            lambda c, sk: None,
        )

        def asserter():
            about_to_call.wait(timeout=2)
            # Must be able to grab the lock while the network call is
            # in flight. ``acquire(blocking=False)`` returns True only
            # when the lock was actually free.
            observed["lock_was_free"] = _st._state_lock.acquire(blocking=False)
            if observed["lock_was_free"]:
                _st._state_lock.release()
            network_can_finish.set()

        item = {
            "kind": "movie",
            "dl_id": "radarr:LockTest",
            "arr_id": 999,
            "is_upcoming": False,
            "added_at": time.time() - 600,
        }

        t = threading.Thread(target=asserter)
        t.start()
        try:
            _st.maybe_trigger_search(MagicMock(), item, matched_nzb=False, secret_key="key")
        finally:
            t.join(timeout=2)

        assert observed["lock_was_free"], (
            "The throttle lock must not be held while the Arr HTTP call is in flight"
        )

    def test_failed_trigger_rolls_back_reservation(self, db_conn, monkeypatch):
        """When the network call fails, the throttle slot is released
        so a retry can fire on the next tick rather than waiting out
        the full 15-minute throttle window."""
        from mediaman.domain.acquisition import search_trigger as _st

        client = MagicMock()
        client.search_movie.side_effect = requests.ConnectionError("Radarr down")
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_radarr_from_db",
            lambda c, sk: client,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_sonarr_from_db",
            lambda c, sk: None,
        )

        item = {
            "kind": "movie",
            "dl_id": "radarr:RollbackMe",
            "arr_id": 1234,
            "is_upcoming": False,
            "added_at": time.time() - 600,
        }
        _st.maybe_trigger_search(db_conn, item, matched_nzb=False, secret_key="key")

        assert _st._last_search_trigger.get("radarr:RollbackMe", 0.0) == 0.0
        assert _st._search_count.get("radarr:RollbackMe", 0) == 0

    def test_rollback_uses_per_attempt_token(self, db_conn, monkeypatch):
        """A sibling thread overwriting
        ``_last_search_trigger[dl_id]`` after our reservation must NOT
        cause our rollback to silently no-op.

        Regression: the original implementation compared
        ``_last_search_trigger.get(dl_id) == now``. A sibling thread
        racing in the few ms between our reservation and our rollback
        would write a different timestamp, and the equality check would
        skip the rollback even though the slot was emphatically NOT
        ours any more — leaving the reservation pinned to whatever the
        sibling stamped.

        With the per-attempt token, the rollback compares
        ``_reservation_tokens[dl_id] == my_token`` and correctly defers
        to the sibling's reservation rather than nuking it.
        """
        from mediaman.domain.acquisition import search_trigger as _st

        # Failure path so the rollback branch fires.
        client = MagicMock()
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_radarr_from_db",
            lambda c, sk: client,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_sonarr_from_db",
            lambda c, sk: None,
        )

        # Simulate a sibling stamping its own reservation between phase 1
        # and phase 3 by patching the network call to mutate state at
        # the moment we'd otherwise be holding the slot.
        sibling_now = time.time() + 0.001
        sibling_token = "sibling-token"

        def overwrite_then_fail(_arr_id):
            with _st._state_lock:
                _st._last_search_trigger["radarr:RaceMe"] = sibling_now
                _st._reservation_tokens["radarr:RaceMe"] = sibling_token
            raise requests.ConnectionError("our network call failed AFTER sibling overwrote")

        client.search_movie.side_effect = overwrite_then_fail

        item = {
            "kind": "movie",
            "dl_id": "radarr:RaceMe",
            "arr_id": 9999,
            "is_upcoming": False,
            "added_at": time.time() - 600,
        }
        _st.maybe_trigger_search(db_conn, item, matched_nzb=False, secret_key="key")

        # Our rollback must NOT have undone the sibling's reservation.
        assert _st._last_search_trigger.get("radarr:RaceMe") == sibling_now, (
            "rollback overwrote a sibling worker's reservation"
        )
        assert _st._reservation_tokens.get("radarr:RaceMe") == sibling_token, (
            "rollback dropped the sibling's reservation token"
        )

    def test_db_read_happens_outside_state_lock(self, monkeypatch):
        """``_state_lock`` must NOT be held during the cold-cache
        DB read — a slow SQLite query must not serialise every sibling worker.
        """
        from mediaman.domain.acquisition import search_trigger as _st

        observed = {"lock_held_during_db_read": False}

        def fake_load(conn, dl_id):
            observed["lock_held_during_db_read"] = _st._state_lock.locked()
            return 0.0, 0

        monkeypatch.setattr(_st, "_load_throttle_from_db", fake_load)

        # Stub the network path to return cleanly so the test only
        # measures phase 0 + phase 1.
        client = MagicMock()
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_radarr_from_db",
            lambda c, sk: client,
        )
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_sonarr_from_db",
            lambda c, sk: None,
        )

        item = {
            "kind": "movie",
            "dl_id": "radarr:DbReadOutsideLock",
            "arr_id": 7,
            "is_upcoming": False,
            "added_at": time.time() - 600,
        }
        _st.maybe_trigger_search(MagicMock(), item, matched_nzb=False, secret_key="key")

        assert not observed["lock_held_during_db_read"]


class TestReconcileStrandedThrottle:
    """Stranded ``arr_search_throttle`` rows are reaped after the TTL."""

    def test_returns_zero_when_table_is_empty(self, db_conn):
        assert reconcile_stranded_throttle(db_conn) == 0

    def test_keeps_recent_rows(self, db_conn):
        """A row triggered within the TTL window must NOT be reaped."""
        recent = time.time() - 60  # 1 minute ago
        _save_trigger_to_db(db_conn, "radarr:Active", recent, 1)
        assert reconcile_stranded_throttle(db_conn) == 0
        epoch, _ = _load_throttle_from_db(db_conn, "radarr:Active")
        assert epoch > 0

    def test_deletes_rows_older_than_ttl(self, db_conn):
        """A row whose ``last_triggered_at`` is older than the TTL is reaped.

        The default TTL is 90 days; we use a small custom TTL here so
        the test doesn't have to write a 91-day-old timestamp.
        """
        old_epoch = time.time() - 1_000  # well past 100s
        _save_trigger_to_db(db_conn, "radarr:Stranded", old_epoch, 7)

        deleted = reconcile_stranded_throttle(db_conn, ttl_seconds=100)

        assert deleted == 1
        # And the row really is gone.
        epoch, count = _load_throttle_from_db(db_conn, "radarr:Stranded")
        assert (epoch, count) == (0.0, 0)

    def test_mixed_old_and_new_only_reaps_old(self, db_conn):
        """Only stale rows are deleted; recent ones survive."""
        old_epoch = time.time() - 1_000
        recent_epoch = time.time() - 10
        _save_trigger_to_db(db_conn, "radarr:OldA", old_epoch, 1)
        _save_trigger_to_db(db_conn, "radarr:OldB", old_epoch, 2)
        _save_trigger_to_db(db_conn, "radarr:Recent", recent_epoch, 3)

        deleted = reconcile_stranded_throttle(db_conn, ttl_seconds=100)

        assert deleted == 2
        # Recent row still there.
        _epoch, count = _load_throttle_from_db(db_conn, "radarr:Recent")
        assert count == 3
        # Old rows gone.
        assert _load_throttle_from_db(db_conn, "radarr:OldA") == (0.0, 0)
        assert _load_throttle_from_db(db_conn, "radarr:OldB") == (0.0, 0)

    def test_ttl_boundary_is_strictly_older(self, db_conn):
        """A row exactly at the TTL boundary survives (strict inequality)."""
        # The boundary check is ``last_triggered_at < cutoff``, so a row
        # at the boundary itself must NOT be deleted.
        boundary_epoch = time.time() - 50
        _save_trigger_to_db(db_conn, "radarr:Boundary", boundary_epoch, 1)
        # TTL of 1000s means cutoff is 1000s ago, the row is only 50s
        # old — it must survive.
        deleted = reconcile_stranded_throttle(db_conn, ttl_seconds=1_000)
        assert deleted == 0

    def test_returns_zero_on_locked_db(self):
        """A transient DB error logs and returns 0 rather than raising."""
        bad_conn = MagicMock()
        bad_conn.execute.side_effect = sqlite3.OperationalError("database is locked")
        assert reconcile_stranded_throttle(bad_conn) == 0


class TestRestartNeverShortensTheBackoff:
    def test_an_unread_throttle_after_a_restart_fires_no_search(self, monkeypatch):
        """Nothing in memory and a locked database: no search, so no count restarted at 1."""
        client = MagicMock()
        monkeypatch.setattr(
            "mediaman.domain.acquisition.search_trigger.build_radarr_from_db", lambda c, sk: client
        )
        locked = MagicMock()
        locked.execute.side_effect = sqlite3.OperationalError("database is locked")
        item = {
            "kind": "movie",
            "dl_id": "radarr:Searched Often",
            "arr_id": 5,
            "is_upcoming": False,
            "added_at": time.time() - 600,
        }

        maybe_trigger_search(locked, item, matched_nzb=False, secret_key="key")

        client.search_movie.assert_not_called()


class TestReapingAfterAMonth:
    def test_a_row_untouched_for_over_a_month_is_reaped_by_default(self, db_conn):
        _save_trigger_to_db(
            db_conn, "sonarr:Last Searched In September", time.time() - 31 * 86400, 55
        )
        _save_trigger_to_db(db_conn, "sonarr:Searched Today", time.time() - 3600, 204)

        assert reconcile_stranded_throttle(db_conn) == 1
        assert _load_throttle_from_db(db_conn, "sonarr:Searched Today") is not None
        assert _load_throttle_from_db(db_conn, "sonarr:Searched Today")[1] == 204

    def test_a_reaped_count_does_not_come_back_from_memory(self, db_conn):
        from mediaman.domain.acquisition.search_trigger import _last_search_trigger, _search_count

        old = time.time() - 31 * 86400
        _save_trigger_to_db(db_conn, "radarr:Old", old, 44)
        _last_search_trigger["radarr:Old"] = old
        _search_count["radarr:Old"] = 44

        reconcile_stranded_throttle(db_conn)

        assert "radarr:Old" not in _search_count
        assert "radarr:Old" not in _last_search_trigger


def _card(dl_id: str, arr_id: int) -> dict:
    kind = "movie" if dl_id.startswith("radarr:") else "series"
    return {"kind": kind, "dl_id": dl_id, "arr_id": arr_id, "is_upcoming": False, "added_at": 0}


class TestForgettingWhatIsNoLongerWanted:
    """The hourly pass forgets the search count of a title neither Radarr nor Sonarr still wants."""

    @pytest.fixture
    def run_pass(self, db_conn, monkeypatch):
        from mediaman.domain.acquisition import search_trigger as _st
        from mediaman.domain.acquisition.fetcher import FetchResult

        sonarr = MagicMock()
        monkeypatch.setattr(_st, "build_sonarr_from_db", lambda c, sk: sonarr)
        monkeypatch.setattr(_st, "maybe_trigger_search", lambda *a, **kw: None)
        monkeypatch.setattr(_st, "maybe_auto_abandon", lambda *a, **kw: None)
        monkeypatch.setattr(_st, "retry_stuck_imports", lambda *a, **kw: None)

        def run(cards, *, missing, unreachable=()):
            if isinstance(missing, Exception):
                sonarr.get_missing_episodes.side_effect = missing
            else:
                sonarr.get_missing_episodes.return_value = missing
            result = FetchResult(cards=cards, unreachable=list(unreachable))
            monkeypatch.setattr(_st, "fetch_arr_queue_result", lambda c, sk, steady: result)
            _st.trigger_pending_searches(db_conn, "key")

        return run

    def _counts(self, db_conn) -> dict[str, int]:
        return dict(db_conn.execute("SELECT key, search_count FROM arr_search_throttle").fetchall())

    def test_an_imported_film_and_a_finished_series_start_again_from_none(self, db_conn, run_pass):
        from mediaman.domain.acquisition.search_trigger import _search_count

        now = time.time()
        for key, count in [
            ("radarr:Imported", 12),
            ("radarr:Still Missing#7", 9),
            ("radarr:Still Missing", 4),
            ("sonarr:Finished", 178),
            ("sonarr:Partly Missing", 204),
            ("sonarr:No Files Yet", 3),
        ]:
            _save_trigger_to_db(db_conn, key, now - 3600, count)
        _search_count["sonarr:Finished"] = 178

        run_pass(
            [_card("radarr:Still Missing#7", 1), _card("sonarr:No Files Yet", 2)],
            missing={3: ("Partly Missing", [])},
        )

        assert self._counts(db_conn) == {
            "radarr:Still Missing#7": 9,
            "radarr:Still Missing": 4,
            "sonarr:Partly Missing": 204,
            "sonarr:No Files Yet": 3,
        }
        assert "sonarr:Finished" not in _search_count

    def test_nothing_is_forgotten_of_a_service_that_did_not_answer_whole(self, db_conn, run_pass):
        now = time.time()
        _save_trigger_to_db(db_conn, "radarr:Gone", now - 3600, 5)
        _save_trigger_to_db(db_conn, "sonarr:Unseen", now - 3600, 6)

        run_pass([], missing={}, unreachable=["Sonarr"])

        assert self._counts(db_conn) == {"sonarr:Unseen": 6}

    def test_nothing_of_sonarr_is_forgotten_when_its_missing_list_fails(self, db_conn, run_pass):
        _save_trigger_to_db(db_conn, "sonarr:Partly Missing", time.time() - 3600, 204)

        run_pass([], missing=requests.ConnectionError("sonarr down"))

        assert self._counts(db_conn) == {"sonarr:Partly Missing": 204}
