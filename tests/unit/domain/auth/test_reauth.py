from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.auth.password_hash import create_user
from mediaman.domain.auth.reauth import (
    REAUTH_LOCKOUT_PREFIX,
    cleanup_expired_reauth,
    grant_recent_reauth,
    has_recent_reauth,
    reauth_seconds_left,
    reauth_window_seconds,
    revoke_all_reauth_for,
    revoke_reauth,
    revoke_reauth_by_hash,
    verify_reauth_password,
)
from mediaman.domain.auth.session_store import _hash_token
from mediaman.platform.db import init_db


@pytest.fixture
def conn(db_path):
    c = init_db(str(db_path))
    create_user(c, "alice", "correct-password-99", enforce_policy=False)
    yield c
    c.close()


class TestReauthWindow:
    def test_default_is_five_minutes(self, monkeypatch):
        monkeypatch.delenv("MEDIAMAN_REAUTH_WINDOW_SECONDS", raising=False)
        assert reauth_window_seconds() == 300

    def test_env_override_within_bounds(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_REAUTH_WINDOW_SECONDS", "120")
        assert reauth_window_seconds() == 120

    def test_too_low_clamps_up(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_REAUTH_WINDOW_SECONDS", "5")
        assert reauth_window_seconds() == 30

    def test_too_high_clamps_down(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_REAUTH_WINDOW_SECONDS", "100000")
        assert reauth_window_seconds() == 3600

    def test_garbage_falls_back(self, monkeypatch):
        monkeypatch.setenv("MEDIAMAN_REAUTH_WINDOW_SECONDS", "not-a-number")
        assert reauth_window_seconds() == 300


class TestGrantHasRevoke:
    def test_no_token_returns_false(self, conn):
        assert has_recent_reauth(conn, None, "alice") is False
        assert has_recent_reauth(conn, "", "alice") is False

    def test_grant_then_has(self, conn):
        token = "a" * 64
        grant_recent_reauth(conn, token, "alice")
        assert has_recent_reauth(conn, token, "alice") is True

    def test_has_for_wrong_username_false(self, conn):
        """A reauth granted to alice does not satisfy a check for bob."""
        token = "a" * 64
        grant_recent_reauth(conn, token, "alice")
        assert has_recent_reauth(conn, token, "bob") is False

    def test_revoke_clears(self, conn):
        token = "a" * 64
        grant_recent_reauth(conn, token, "alice")
        revoke_reauth(conn, token)
        assert has_recent_reauth(conn, token, "alice") is False

    def test_grant_uses_token_hash_not_token(self, conn):
        """The DB stores the SHA-256 hash, never the plaintext token."""
        token = "a" * 64
        grant_recent_reauth(conn, token, "alice")
        rows = conn.execute("SELECT session_token_hash FROM reauth_tickets").fetchall()
        assert len(rows) == 1
        assert rows[0]["session_token_hash"] == _hash_token(token)
        # And critically — the plaintext is nowhere in the table.
        assert rows[0]["session_token_hash"] != token

    def test_re_grant_extends_window(self, conn, monkeypatch):
        """Re-granting before expiry slides the window forward."""
        from datetime import UTC, datetime, timedelta

        from mediaman.domain.auth import reauth as _reauth

        tick = [datetime(2000, 1, 1, tzinfo=UTC)]

        def _fake_now():
            return tick[0]

        monkeypatch.setattr(_reauth, "_now", _fake_now)

        token = "a" * 64
        grant_recent_reauth(conn, token, "alice", window_seconds=60)
        first = conn.execute("SELECT expires_at FROM reauth_tickets").fetchone()["expires_at"]
        tick[0] = tick[0] + timedelta(seconds=1)  # advance the fake clock by 1 s
        grant_recent_reauth(conn, token, "alice", window_seconds=300)
        second = conn.execute("SELECT expires_at FROM reauth_tickets").fetchone()["expires_at"]
        assert second > first

    def test_expired_ticket_not_recent(self, conn):
        token = "a" * 64
        grant_recent_reauth(conn, token, "alice", window_seconds=60)
        # Back-date both timestamps beyond the window.
        old = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        conn.execute(
            "UPDATE reauth_tickets SET granted_at = ?, expires_at = ? WHERE session_token_hash = ?",
            (old, old, _hash_token(token)),
        )
        conn.commit()
        assert has_recent_reauth(conn, token, "alice") is False

    def test_per_call_max_age_clamps_below_stored_window(self, conn):
        """Caller can demand a stricter window than the stored expiry."""
        token = "a" * 64
        grant_recent_reauth(conn, token, "alice", window_seconds=300)
        # Force the granted_at to be 200 s ago — within the stored 300 s
        # window but above any stricter caller-supplied limit.
        old = (datetime.now(UTC) - timedelta(seconds=200)).isoformat()
        future = (datetime.now(UTC) + timedelta(seconds=100)).isoformat()
        conn.execute(
            "UPDATE reauth_tickets SET granted_at = ?, expires_at = ? WHERE session_token_hash = ?",
            (old, future, _hash_token(token)),
        )
        conn.commit()
        # Default (300 s) — passes.
        assert has_recent_reauth(conn, token, "alice") is True
        # Stricter window — fails.
        assert has_recent_reauth(conn, token, "alice", max_age_seconds=60) is False

    def test_revoke_all_for_user(self, conn):
        for i in range(3):
            grant_recent_reauth(conn, f"{i}" * 64, "alice")
        # And one for bob — should be untouched.
        create_user(conn, "bob", "bob-pass-1234", enforce_policy=False)
        grant_recent_reauth(conn, "f" * 64, "bob")

        deleted = revoke_all_reauth_for(conn, "alice")
        assert deleted == 3
        # Bob's ticket survives.
        bob_count = conn.execute(
            "SELECT COUNT(*) AS n FROM reauth_tickets WHERE username = 'bob'"
        ).fetchone()["n"]
        assert bob_count == 1


class TestRevokeReauthByHash:
    """Session-destruction sites only have a token hash on hand."""

    def test_revoke_by_hash_deletes_matching_ticket(self, conn):
        token = "ses-tok-h4-1"
        grant_recent_reauth(conn, token, "alice")
        assert has_recent_reauth(conn, token, "alice") is True

        revoke_reauth_by_hash(conn, _hash_token(token))
        assert has_recent_reauth(conn, token, "alice") is False

    def test_revoke_by_hash_is_idempotent(self, conn):
        revoke_reauth_by_hash(conn, _hash_token("never-existed"))
        revoke_reauth_by_hash(conn, _hash_token("never-existed"))
        # Should not raise.

    def test_revoke_by_hash_does_not_touch_other_tickets(self, conn):
        grant_recent_reauth(conn, "tok-keep", "alice")
        grant_recent_reauth(conn, "tok-drop", "alice")

        revoke_reauth_by_hash(conn, _hash_token("tok-drop"))

        assert has_recent_reauth(conn, "tok-keep", "alice") is True
        assert has_recent_reauth(conn, "tok-drop", "alice") is False

    def test_revoke_by_hash_with_empty_hash_is_a_noop(self, conn):
        grant_recent_reauth(conn, "tok-keep", "alice")
        revoke_reauth_by_hash(conn, "")
        assert has_recent_reauth(conn, "tok-keep", "alice") is True


class TestCleanupExpiredReauth:
    """A periodic sweep stops dead tickets piling up."""

    def test_sweeps_only_past_expiry(self, conn):
        future = (datetime.now(UTC) + timedelta(seconds=300)).isoformat()
        past = (datetime.now(UTC) - timedelta(seconds=10)).isoformat()
        now_iso = datetime.now(UTC).isoformat()

        # Two tickets, one fresh, one expired.
        conn.execute(
            "INSERT INTO reauth_tickets (session_token_hash, username, granted_at, expires_at) "
            "VALUES (?, 'alice', ?, ?)",
            ("hash-fresh", now_iso, future),
        )
        conn.execute(
            "INSERT INTO reauth_tickets (session_token_hash, username, granted_at, expires_at) "
            "VALUES (?, 'alice', ?, ?)",
            ("hash-expired", now_iso, past),
        )
        conn.commit()

        deleted = cleanup_expired_reauth(conn)
        assert deleted == 1

        remaining = {
            row["session_token_hash"]
            for row in conn.execute("SELECT session_token_hash FROM reauth_tickets")
        }
        assert remaining == {"hash-fresh"}


class TestVerifyReauthPassword:
    def test_correct_password_returns_true(self, conn):
        assert verify_reauth_password(conn, "alice", "correct-password-99") is True

    def test_wrong_password_returns_false(self, conn):
        assert verify_reauth_password(conn, "alice", "wrong") is False

    def test_failure_records_in_reauth_namespace_only(self, conn):
        """Failed reauth attempts must not bump the plain-login counter.

        Otherwise an attacker with a session cookie could lock the
        legitimate user out of the login flow without ever knowing
        the password.
        """
        for _ in range(3):
            verify_reauth_password(conn, "alice", "wrong")

        # Plain-login counter is untouched.
        plain = conn.execute(
            "SELECT failure_count FROM login_failures WHERE username = ?",
            ("alice",),
        ).fetchone()
        assert plain is None

        # Reauth-namespace counter is at 3.
        ns_row = conn.execute(
            "SELECT failure_count FROM login_failures WHERE username = ?",
            (f"{REAUTH_LOCKOUT_PREFIX}alice",),
        ).fetchone()
        assert ns_row["failure_count"] == 3

    def test_five_wrong_attempts_lock_reauth_namespace(self, conn):
        """5+ failed reauth attempts trip the standard lockout window."""
        for _ in range(5):
            assert verify_reauth_password(conn, "alice", "wrong") is False

        # The reauth namespace is now locked. Even the correct password
        # is refused while the lock is active.
        assert verify_reauth_password(conn, "alice", "correct-password-99") is False

    def test_the_right_password_as_the_fifth_try_is_accepted_and_leaves_no_lock(self, conn):
        for _ in range(4):
            assert verify_reauth_password(conn, "alice", "wrong") is False
        for _ in range(2):
            assert verify_reauth_password(conn, "alice", "correct-password-99") is True

    def test_locked_log_line_cannot_be_split_by_a_newline_in_the_name(self, conn, caplog):
        name = "bob\r\nWARNING forged"
        for _ in range(5):
            verify_reauth_password(conn, name, "wrong")
        caplog.clear()
        with caplog.at_level("WARNING"):
            verify_reauth_password(conn, name, "wrong")
        msg = next(r.getMessage() for r in caplog.records if "reauth_locked" in r.getMessage())
        assert "\n" not in msg
        assert "\r" not in msg

    def test_success_clears_namespace_counter(self, conn):
        for _ in range(3):
            verify_reauth_password(conn, "alice", "wrong")
        assert verify_reauth_password(conn, "alice", "correct-password-99") is True
        ns_row = conn.execute(
            "SELECT * FROM login_failures WHERE username = ?",
            (f"{REAUTH_LOCKOUT_PREFIX}alice",),
        ).fetchone()
        assert ns_row is None

    def test_login_lock_does_not_block_reauth(self, conn):
        from mediaman.domain.auth.password_hash import authenticate

        for _ in range(5):
            authenticate(conn, "alice", "wrong", client_ip="203.0.113.7")

        assert verify_reauth_password(conn, "alice", "correct-password-99") is True

    def test_failure_does_not_add_to_login_lock(self, conn):
        from mediaman.domain.auth.password_hash import authenticate

        for _ in range(5):
            authenticate(conn, "alice", "wrong", client_ip="203.0.113.7")

        verify_reauth_password(conn, "alice", "wrong")

        from mediaman.domain.auth.login_lockout import login_ip_key

        plain = conn.execute(
            "SELECT failure_count FROM login_failures WHERE username = ?",
            (login_ip_key("alice", "203.0.113.7"),),
        ).fetchone()
        assert plain["failure_count"] == 5


class TestMaxAgeClamp:
    def test_negative_max_age_is_clamped_to_zero(self, conn, freezer):
        """A negative ``max_age_seconds`` is clamped to 0 (strictest),
        NOT treated as an unbounded/garbage window.

        With the clock frozen the ticket's age is exactly 0, so a window
        clamped to 0 still accepts it — proving the clamp lands at 0 rather
        than rejecting outright or wrapping to a huge value.
        """
        token = "a" * 64
        grant_recent_reauth(conn, token, "alice")
        # Same frozen instant → age 0 → accepted at the clamped-to-0 window.
        assert has_recent_reauth(conn, token, "alice", max_age_seconds=-9999) is True

    def test_negative_max_age_rejects_an_aged_ticket(self, conn, freezer):
        """A negative window clamped to 0 rejects any ticket with non-zero
        age."""
        token = "b" * 64
        grant_recent_reauth(conn, token, "alice")
        freezer.tick(timedelta(seconds=1))
        assert has_recent_reauth(conn, token, "alice", max_age_seconds=-1) is False


class TestUsernameReuseCannotInheritTicket:
    """A reauth ticket is bound to ``session_token_hash`` + the
    (reusable) username string, not an immutable user id. The guarantee
    that a *reused* username cannot inherit a prior user's ticket rests on
    every user-deletion / session-purge path revoking the tickets by
    username. These tests pin that revoke-on-delete contract.
    """

    def test_delete_user_revokes_reauth_tickets(self, conn):
        """``delete_user`` must revoke the deleted user's reauth tickets so
        a later same-name user cannot redeem a stale ticket."""
        from mediaman.domain.auth.password_hash import delete_user

        # alice already exists (fixture); add a second admin so the
        # last-admin guard does not block deleting alice.
        create_user(conn, "carol", "carol-pass-1234", enforce_policy=False)
        token = "c" * 64
        grant_recent_reauth(conn, token, "alice")
        assert has_recent_reauth(conn, token, "alice") is True

        alice_id = conn.execute(
            "SELECT id FROM admin_users WHERE username = ?", ("alice",)
        ).fetchone()["id"]
        assert delete_user(conn, alice_id, "carol") is True

        # The ticket row is gone — a recreated "alice" cannot inherit it.
        assert has_recent_reauth(conn, token, "alice") is False
        leftover = conn.execute(
            "SELECT COUNT(*) AS n FROM reauth_tickets WHERE username = ?",
            ("alice",),
        ).fetchone()["n"]
        assert leftover == 0

    def test_recreated_username_does_not_inherit_prior_ticket(self, conn):
        """End-to-end: grant → delete alice → recreate alice → the old
        ticket must NOT validate for the new user."""
        from mediaman.domain.auth.password_hash import delete_user

        create_user(conn, "carol", "carol-pass-1234", enforce_policy=False)
        token = "d" * 64
        grant_recent_reauth(conn, token, "alice")

        alice_id = conn.execute(
            "SELECT id FROM admin_users WHERE username = ?", ("alice",)
        ).fetchone()["id"]
        assert delete_user(conn, alice_id, "carol") is True

        # Recreate a brand-new "alice".
        create_user(conn, "alice", "fresh-pass-5678", enforce_policy=False)
        # The stale ticket must not carry over to the new identity.
        assert has_recent_reauth(conn, token, "alice") is False

    def test_destroy_all_sessions_for_revokes_reauth_tickets(self, conn):
        """``destroy_all_sessions_for`` (forced password change / admin
        purge) must also revoke the username's reauth tickets."""
        from mediaman.domain.auth.session_store import destroy_all_sessions_for

        token = "e" * 64
        grant_recent_reauth(conn, token, "alice")
        assert has_recent_reauth(conn, token, "alice") is True

        destroy_all_sessions_for(conn, "alice")
        assert has_recent_reauth(conn, token, "alice") is False


class TestFailedGrantLeavesNothingOpen:
    def test_a_failed_grant_leaves_no_transaction_open(self, conn):
        with pytest.raises(UnicodeEncodeError):
            grant_recent_reauth(conn, "tok", "\ud800")
        assert not conn.in_transaction


def _refuse_ticket_deletes(conn):
    conn.execute(
        "CREATE TRIGGER no_ticket_delete BEFORE DELETE ON reauth_tickets "
        "BEGIN SELECT RAISE(ABORT, 'refused'); END"
    )


def _tickets_seen_elsewhere(db_path) -> set[str]:
    other = sqlite3.connect(str(db_path))
    try:
        return {r[0] for r in other.execute("SELECT session_token_hash FROM reauth_tickets")}
    finally:
        other.close()


def _grant_two(conn) -> None:
    grant_recent_reauth(conn, "tok-a", "alice")
    grant_recent_reauth(conn, "tok-b", "alice")


class TestRevokesCommitAndRollBack:
    def test_a_failed_revoke_by_hash_leaves_the_connection_free(self, conn):
        _grant_two(conn)
        _refuse_ticket_deletes(conn)

        with pytest.raises(sqlite3.IntegrityError):
            revoke_reauth_by_hash(conn, _hash_token("tok-a"))

        assert not conn.in_transaction

    def test_a_revoke_by_hash_is_committed_for_other_connections(self, conn, db_path):
        _grant_two(conn)

        revoke_reauth_by_hash(conn, _hash_token("tok-a"))

        assert _tickets_seen_elsewhere(db_path) == {_hash_token("tok-b")}

    def test_a_failed_expiry_sweep_leaves_the_connection_free(self, conn):
        _grant_two(conn)
        _refuse_ticket_deletes(conn)

        with pytest.raises(sqlite3.IntegrityError):
            cleanup_expired_reauth(conn, "9999-01-01T00:00:00+00:00")

        assert not conn.in_transaction

    def test_an_expiry_sweep_is_committed_for_other_connections(self, conn, db_path):
        _grant_two(conn)

        assert cleanup_expired_reauth(conn, "9999-01-01T00:00:00+00:00") == 2

        assert _tickets_seen_elsewhere(db_path) == set()

    def test_a_failed_revoke_of_all_a_users_tickets_leaves_the_connection_free(self, conn):
        _grant_two(conn)
        _refuse_ticket_deletes(conn)

        with pytest.raises(sqlite3.IntegrityError):
            revoke_all_reauth_for(conn, "alice")

        assert not conn.in_transaction

    def test_revoking_all_a_users_tickets_is_committed_for_other_connections(self, conn, db_path):
        _grant_two(conn)

        assert revoke_all_reauth_for(conn, "alice") == 2

        assert _tickets_seen_elsewhere(db_path) == set()


class TestGrantedWindow:
    def test_a_long_grant_still_holds_past_the_default_window(self, conn, freezer, monkeypatch):
        monkeypatch.delenv("MEDIAMAN_REAUTH_WINDOW_SECONDS", raising=False)
        token = "c" * 64
        grant_recent_reauth(conn, token, "alice", window_seconds=1800)
        freezer.tick(timedelta(seconds=1700))
        assert has_recent_reauth(conn, token, "alice") is True
        assert 0 < reauth_seconds_left(conn, token, "alice") <= 100

    def test_a_long_grant_ends_when_its_window_does(self, conn, freezer, monkeypatch):
        monkeypatch.delenv("MEDIAMAN_REAUTH_WINDOW_SECONDS", raising=False)
        token = "d" * 64
        grant_recent_reauth(conn, token, "alice", window_seconds=1800)
        freezer.tick(timedelta(seconds=1801))
        assert has_recent_reauth(conn, token, "alice") is False

    def test_a_default_grant_still_ends_at_five_minutes(self, conn, freezer, monkeypatch):
        monkeypatch.delenv("MEDIAMAN_REAUTH_WINDOW_SECONDS", raising=False)
        token = "e" * 64
        grant_recent_reauth(conn, token, "alice")
        freezer.tick(timedelta(seconds=299))
        assert has_recent_reauth(conn, token, "alice") is True
        freezer.tick(timedelta(seconds=2))
        assert has_recent_reauth(conn, token, "alice") is False

    def test_a_grant_longer_than_the_maximum_is_cut_to_it(self, conn, freezer, monkeypatch):
        monkeypatch.delenv("MEDIAMAN_REAUTH_WINDOW_SECONDS", raising=False)
        token = "f" * 64
        grant_recent_reauth(conn, token, "alice", window_seconds=86_400)
        freezer.tick(timedelta(seconds=1801))
        assert has_recent_reauth(conn, token, "alice") is False

    def test_a_stored_expiry_past_the_maximum_is_not_honoured(self, conn, freezer, monkeypatch):
        monkeypatch.delenv("MEDIAMAN_REAUTH_WINDOW_SECONDS", raising=False)
        token = "g" * 64
        grant_recent_reauth(conn, token, "alice")
        far = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        conn.execute("UPDATE reauth_tickets SET expires_at = ?", (far,))
        conn.commit()
        freezer.tick(timedelta(seconds=1801))
        assert has_recent_reauth(conn, token, "alice") is False

    def test_a_per_call_limit_still_cuts_a_long_grant(self, conn, freezer):
        token = "h" * 64
        grant_recent_reauth(conn, token, "alice", window_seconds=1800)
        freezer.tick(timedelta(seconds=120))
        assert has_recent_reauth(conn, token, "alice", max_age_seconds=60) is False


_DAY = 24 * 60 * 60
_METHODS = ("password", "passkey", "setup")


def _address(conn, url: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at)"
        " VALUES ('base_url', ?, 0, '2026-01-01')",
        (url,),
    )
    conn.commit()


def _passkey(conn) -> None:
    conn.execute(
        "INSERT INTO passkeys (public_id, user_id, credential_id, public_key, rp_id, name,"
        " created_at) SELECT 'p', id, x'01', x'00', 'media.example.com', 'iPhone', '2026-01-01'"
        " FROM admin_users WHERE username = 'alice'"
    )
    conn.commit()


def _role(conn, role: str) -> None:
    conn.execute("UPDATE admin_users SET role = ? WHERE username = 'alice'", (role,))
    conn.commit()


class TestProofByMethod:
    """What counts is the method `proof_needed` asks for, for as long as that method counts."""

    @pytest.fixture(autouse=True)
    def _default_window(self, monkeypatch):
        monkeypatch.delenv("MEDIAMAN_REAUTH_WINDOW_SECONDS", raising=False)

    @pytest.mark.parametrize(
        ("role", "site", "passkey", "counts"),
        [
            ("admin", True, True, {"passkey"}),
            ("viewer", True, True, {"password", "passkey"}),
            ("admin", False, True, {"password", "setup"}),
            ("viewer", True, False, {"password", "setup"}),
            ("admin", True, False, {"setup", "passkey"}),
        ],
        ids=["passkey", "either", "password_no_site", "password_viewer", "make"],
    )
    def test_only_the_methods_asked_for_count(self, conn, role, site, passkey, counts):
        _role(conn, role)
        if site:
            _address(conn, "https://media.example.com")
        if passkey:
            _passkey(conn)
        for method in _METHODS:
            grant_recent_reauth(conn, method, "alice", method=method)

        assert {m for m in _METHODS if has_recent_reauth(conn, m, "alice")} == counts

    def test_an_admin_s_passkey_counts_for_a_day(self, conn, freezer):
        _address(conn, "https://media.example.com")
        _passkey(conn)
        grant_recent_reauth(conn, "t", "alice", method="passkey")

        freezer.tick(timedelta(seconds=_DAY - 60))
        assert has_recent_reauth(conn, "t", "alice") is True
        assert reauth_seconds_left(conn, "t", "alice") == 60
        freezer.tick(timedelta(seconds=120))
        assert has_recent_reauth(conn, "t", "alice") is False
        assert reauth_seconds_left(conn, "t", "alice") == 0

    def test_a_viewer_s_passkey_counts_for_five_minutes(self, conn, freezer):
        _role(conn, "viewer")
        _address(conn, "https://media.example.com")
        _passkey(conn)
        grant_recent_reauth(conn, "t", "alice", method="passkey")

        assert reauth_seconds_left(conn, "t", "alice") == 300
        freezer.tick(timedelta(seconds=301))
        assert has_recent_reauth(conn, "t", "alice") is False

    @pytest.mark.parametrize(("method", "counts"), [("passkey", True), ("password", False)])
    def test_only_a_passkey_already_given_can_put_the_address_right(
        self, conn, freezer, method, counts
    ):
        _address(conn, "https://media.example.com")
        _passkey(conn)
        grant_recent_reauth(conn, "t", "alice", method=method)
        _address(conn, "https://wrong.example.com")

        assert has_recent_reauth(conn, "t", "alice") is counts
        freezer.tick(timedelta(seconds=_DAY + 60))
        assert has_recent_reauth(conn, "t", "alice") is False

    def test_a_viewer_s_password_is_worth_nothing_once_they_are_an_admin_with_a_passkey(self, conn):
        _role(conn, "viewer")
        _address(conn, "https://media.example.com")
        _passkey(conn)
        grant_recent_reauth(conn, "t", "alice")
        assert has_recent_reauth(conn, "t", "alice") is True

        _role(conn, "admin")
        assert has_recent_reauth(conn, "t", "alice") is False

    def test_another_sign_in_of_the_same_person_has_no_ticket(self, conn):
        _address(conn, "https://media.example.com")
        _passkey(conn)
        grant_recent_reauth(conn, "one", "alice", method="passkey")

        assert has_recent_reauth(conn, "two", "alice") is False
