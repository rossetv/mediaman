from __future__ import annotations

import base64
import hashlib
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.auth.oauth import store
from mediaman.domain.auth.password_hash import (
    change_password,
    create_user,
    reset_password,
    set_must_change_password,
)
from mediaman.domain.auth.session_store import destroy_all_sessions_for
from mediaman.platform.db import init_db

CALLBACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 50
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)

    def advance(self, **kw: float) -> None:
        self.now += timedelta(**kw)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(store, "_now", lambda: c.now)
    return c


@pytest.fixture
def conn(db_path):
    c = init_db(str(db_path))
    create_user(c, "alice", "correct-password-99", enforce_policy=False)
    yield c
    c.close()


@pytest.fixture
def uid(conn):
    return conn.execute("SELECT id FROM admin_users WHERE username='alice'").fetchone()["id"]


@pytest.fixture
def client_id(conn):
    return store.register_client(conn, {"redirect_uris": [CALLBACK], "client_name": "Claude"})


def _code(conn, uid, client_id, challenge=CHALLENGE, resource=None):
    store.open_window(conn, uid)
    return store.issue_code(
        conn,
        client_id=client_id,
        user_id=uid,
        display_name="Claude on iPhone",
        redirect_uri=CALLBACK,
        code_challenge=challenge,
        resource=resource,
    )


def _exchange(conn, code, client_id, verifier=VERIFIER, resource=None):
    return store.exchange_code(
        conn,
        code=code,
        client_id=client_id,
        redirect_uri=CALLBACK,
        code_verifier=verifier,
        resource=resource,
    )


@pytest.fixture
def pair(conn, uid, client_id):
    return _exchange(conn, _code(conn, uid, client_id), client_id)


def _refused(fn, *a, **kw):
    with pytest.raises(store.OAuthError) as e:
        fn(*a, **kw)
    return e.value.error


class TestRedirectAllowlist:
    @pytest.mark.parametrize(
        "uri",
        [
            "https://claude.ai/api/mcp/auth_callback",
            "https://claude.com/api/mcp/auth_callback",
            "http://127.0.0.1:8123/callback",
            "http://localhost/callback",
            "http://[::1]:9/callback",
        ],
    )
    def test_allowed(self, conn, uri):
        assert store.register_client(conn, {"redirect_uris": [uri]})

    @pytest.mark.parametrize(
        "uri",
        [
            "https://evil.example/api/mcp/auth_callback",
            "https://claude.ai/api/mcp/auth_callback/x",
            "http://claude.ai/api/mcp/auth_callback",
            "http://127.0.0.1:8123/other",
            "http://evil.example/callback",
            "https://127.0.0.1/callback",
            "http://127.0.0.1:8123/callback?x=1",
            "http://user@127.0.0.1/callback",
            "http://127.0.0.1:99999999/callback",
        ],
    )
    def test_refused(self, conn, uri):
        assert _refused(store.register_client, conn, {"redirect_uris": [uri]}) == (
            "invalid_redirect_uri"
        )

    def test_one_bad_uri_refuses_the_registration(self, conn):
        meta = {"redirect_uris": [CALLBACK, "https://evil.example/cb"]}
        assert _refused(store.register_client, conn, meta) == "invalid_redirect_uri"

    def test_no_secret_is_stored(self, conn):
        cid = store.register_client(conn, {"redirect_uris": [CALLBACK], "client_secret": "s3"})
        assert "s3" not in conn.execute("SELECT metadata FROM oauth_clients").fetchone()[0]
        assert store.get_client(conn, cid)["approved"] is False


class TestEviction:
    def test_a_client_just_registered_is_not_evicted_before_its_first_authorize(
        self, conn, monkeypatch
    ):
        monkeypatch.setattr(store, "UNAPPROVED_CLIENT_CAP", 2)
        ids = [store.register_client(conn, {"redirect_uris": [CALLBACK]}) for _ in range(2)]
        assert _refused(store.register_client, conn, {"redirect_uris": [CALLBACK]}) == (
            "temporarily_unavailable"
        )
        assert all(store.get_client(conn, cid) for cid in ids)

    def test_oldest_unapproved_is_evicted_at_the_cap_and_approved_is_kept(
        self, conn, uid, clock, monkeypatch
    ):
        monkeypatch.setattr(store, "UNAPPROVED_CLIENT_CAP", 3)
        approved = store.register_client(conn, {"redirect_uris": [CALLBACK]})
        _exchange(conn, _code(conn, uid, approved), approved)
        ids = []
        for _ in range(4):
            clock.advance(minutes=11)
            ids.append(store.register_client(conn, {"redirect_uris": [CALLBACK]}))
        assert store.get_client(conn, ids[0]) is None
        assert all(store.get_client(conn, i) for i in ids[1:])
        assert store.get_client(conn, approved)["approved"] is True

    def test_a_client_seen_in_the_last_ten_minutes_is_not_evicted(self, conn, clock, monkeypatch):
        monkeypatch.setattr(store, "UNAPPROVED_CLIENT_CAP", 3)
        ids = []
        for _ in range(3):
            clock.advance(minutes=11)
            ids.append(store.register_client(conn, {"redirect_uris": [CALLBACK]}))
        store.touch_client(conn, ids[0])  # the oldest is mid sign-in
        newest = store.register_client(conn, {"redirect_uris": [CALLBACK]})
        assert store.get_client(conn, ids[0]) is not None
        assert store.get_client(conn, ids[1]) is None
        assert store.get_client(conn, newest) is not None

    def test_registration_is_refused_when_every_client_is_mid_sign_in(
        self, conn, clock, monkeypatch
    ):
        monkeypatch.setattr(store, "UNAPPROVED_CLIENT_CAP", 2)
        ids = [store.register_client(conn, {"redirect_uris": [CALLBACK]}) for _ in range(2)]
        for cid in ids:
            store.touch_client(conn, cid)
        assert _refused(store.register_client, conn, {"redirect_uris": [CALLBACK]}) == (
            "temporarily_unavailable"
        )
        assert all(store.get_client(conn, cid) for cid in ids)
        assert conn.execute("SELECT COUNT(*) FROM oauth_clients").fetchone()[0] == 2
        clock.advance(minutes=11)
        assert store.register_client(conn, {"redirect_uris": [CALLBACK]})


class TestConnectionCap:
    def test_the_eleventh_connection_drops_the_users_oldest(self, conn, uid, client_id, clock):
        first = _exchange(conn, _code(conn, uid, client_id), client_id)
        for _ in range(9):
            clock.advance(seconds=1)
            _exchange(conn, _code(conn, uid, client_id), client_id)
        assert len(store.list_connections(conn, uid)) == 10
        assert store.connection_for_token(conn, first.access_token) is not None
        clock.advance(seconds=1)
        newest = _exchange(conn, _code(conn, uid, client_id), client_id)
        kept = store.list_connections(conn, uid)
        assert len(kept) == 10
        assert first.connection_public_id not in {c["public_id"] for c in kept}
        assert newest.connection_public_id in {c["public_id"] for c in kept}
        assert store.connection_for_token(conn, first.access_token) is None

    def test_another_users_connections_are_not_counted(self, conn, uid, client_id, clock):
        create_user(conn, "bob", "correct-password-99", enforce_policy=False)
        bob = conn.execute("SELECT id FROM admin_users WHERE username='bob'").fetchone()["id"]
        _exchange(conn, _code(conn, bob, client_id), client_id)
        for _ in range(11):
            clock.advance(seconds=1)
            _exchange(conn, _code(conn, uid, client_id), client_id)
        assert len(store.list_connections(conn, bob)) == 1


class TestExchange:
    def test_full_exchange_gives_a_working_token_and_approves_the_client(
        self, conn, uid, client_id, pair
    ):
        caller = store.connection_for_token(conn, pair.access_token)
        assert (caller.user_id, caller.username, caller.role) == (uid, "alice", "admin")
        assert store.get_client(conn, client_id)["approved"] is True
        assert [c["display_name"] for c in store.list_connections(conn, uid)] == [
            "Claude on iPhone"
        ]

    def test_only_hashes_are_stored(self, conn, pair):
        dump = repr(
            [
                tuple(r)
                for t in ("oauth_access_tokens", "mcp_connections", "oauth_codes")
                for r in conn.execute(f"SELECT * FROM {t}")
            ]
        )
        assert pair.access_token not in dump and pair.refresh_token not in dump

    def test_pkce_mismatch_is_refused_and_burns_the_code(self, conn, uid, client_id):
        code = _code(conn, uid, client_id)
        assert _refused(_exchange, conn, code, client_id, "w" * 50) == "invalid_grant"
        assert _refused(_exchange, conn, code, client_id) == "invalid_grant"
        assert store.list_connections(conn, uid) == []

    def test_code_used_twice_is_refused(self, conn, uid, client_id):
        code = _code(conn, uid, client_id)
        _exchange(conn, code, client_id)
        assert _refused(_exchange, conn, code, client_id) == "invalid_grant"
        assert len(store.list_connections(conn, uid)) == 1

    def test_wrong_redirect_or_client_is_refused(self, conn, uid, client_id):
        code = _code(conn, uid, client_id)
        err = _refused(
            store.exchange_code,
            conn,
            code=code,
            client_id=client_id,
            redirect_uri="https://claude.com/api/mcp/auth_callback",
            code_verifier=VERIFIER,
        )
        assert err == "invalid_grant"

    def test_expired_code_is_refused(self, conn, uid, client_id, clock):
        code = _code(conn, uid, client_id)
        clock.advance(minutes=6)
        assert _refused(_exchange, conn, code, client_id) == "invalid_grant"

    @pytest.mark.parametrize(
        "challenge", ["short", "a" * 42, "a" * 129, "é" * 43, "a" * 42 + "=", "a" * 43 + "\n"]
    )
    def test_a_malformed_challenge_is_refused_at_issue(self, conn, uid, client_id, challenge):
        assert _refused(_code, conn, uid, client_id, challenge) == "invalid_request"

    def test_non_ascii_verifier_is_a_plain_mismatch(self, conn, uid, client_id):
        code = _code(conn, uid, client_id)
        assert _refused(_exchange, conn, code, client_id, "é" * 50) == "invalid_grant"

    def test_a_client_that_was_deleted_is_refused(self, conn, uid, client_id):
        code = _code(conn, uid, client_id)
        conn.execute("DELETE FROM oauth_clients WHERE client_id = ?", (client_id,))
        conn.commit()
        assert _refused(_exchange, conn, code, client_id) == "invalid_client"
        assert store.list_connections(conn, uid) == []

    def test_user_who_must_change_password_is_refused(self, conn, uid, client_id):
        code = _code(conn, uid, client_id)
        conn.execute("UPDATE admin_users SET must_change_password=1 WHERE id=?", (uid,))
        conn.commit()
        assert _refused(_exchange, conn, code, client_id) == "invalid_grant"

    def test_demoted_user_reads_back_as_viewer_at_once(self, conn, uid, pair):
        conn.execute("UPDATE admin_users SET role='viewer' WHERE id=?", (uid,))
        conn.commit()
        assert store.connection_for_token(conn, pair.access_token).role == "viewer"

    def test_access_token_expires_after_an_hour(self, conn, pair, clock):
        clock.advance(minutes=59)
        assert store.connection_for_token(conn, pair.access_token)
        clock.advance(minutes=2)
        assert store.connection_for_token(conn, pair.access_token) is None


class TestRefresh:
    def test_rotation_issues_a_new_pair_and_the_old_one_still_works_in_grace(
        self, conn, client_id, pair, clock
    ):
        second = store.refresh(conn, refresh_token=pair.refresh_token, client_id=client_id)
        assert second.refresh_token != pair.refresh_token
        clock.advance(seconds=30)
        again = store.refresh(conn, refresh_token=pair.refresh_token, client_id=client_id)
        assert again.refresh_token == second.refresh_token
        assert store.connection_for_token(conn, again.access_token)
        # the current token is still the one that rotates on
        third = store.refresh(conn, refresh_token=second.refresh_token, client_id=client_id)
        assert third.refresh_token not in (second.refresh_token, pair.refresh_token)

    def test_replay_after_the_grace_revokes_the_connection(self, conn, uid, client_id, pair, clock):
        second = store.refresh(conn, refresh_token=pair.refresh_token, client_id=client_id)
        clock.advance(seconds=61)
        assert (
            _refused(store.refresh, conn, refresh_token=pair.refresh_token, client_id=client_id)
            == "invalid_grant"
        )
        assert store.list_connections(conn, uid) == []
        assert store.connection_for_token(conn, second.access_token) is None

    def test_unknown_token_wrong_client_and_must_change_are_refused(
        self, conn, uid, client_id, pair
    ):
        assert _refused(store.refresh, conn, refresh_token="nope", client_id=client_id)
        assert _refused(store.refresh, conn, refresh_token=pair.refresh_token, client_id="other")
        conn.execute("UPDATE admin_users SET must_change_password=1 WHERE id=?", (uid,))
        conn.commit()
        assert _refused(store.refresh, conn, refresh_token=pair.refresh_token, client_id=client_id)

    def test_replaying_any_spent_token_revokes_the_connection(
        self, conn, uid, client_id, pair, clock
    ):
        t1 = store.refresh(conn, refresh_token=pair.refresh_token, client_id=client_id)
        clock.advance(minutes=5)
        t2 = store.refresh(conn, refresh_token=t1.refresh_token, client_id=client_id)
        clock.advance(minutes=5)
        assert (
            _refused(store.refresh, conn, refresh_token=pair.refresh_token, client_id=client_id)
            == "invalid_grant"
        )
        assert store.list_connections(conn, uid) == []
        assert store.connection_for_token(conn, t2.access_token) is None

    def test_a_second_rotation_inside_the_grace_keeps_the_newest_token_answering(
        self, conn, uid, client_id, pair, clock
    ):
        t1 = store.refresh(conn, refresh_token=pair.refresh_token, client_id=client_id)
        clock.advance(seconds=10)
        t2 = store.refresh(conn, refresh_token=t1.refresh_token, client_id=client_id)
        clock.advance(seconds=10)
        again = store.refresh(conn, refresh_token=t1.refresh_token, client_id=client_id)
        assert again.refresh_token == t2.refresh_token
        assert len(store.list_connections(conn, uid)) == 1

    def test_grace_is_not_unsealed_after_it_ends_even_if_the_sweep_has_not_run(
        self, conn, uid, client_id, pair, clock
    ):
        store.refresh(conn, refresh_token=pair.refresh_token, client_id=client_id)
        clock.advance(seconds=61)
        assert _refused(store.refresh, conn, refresh_token=pair.refresh_token, client_id=client_id)
        assert store.list_connections(conn, uid) == []

    def test_resource_must_match_the_one_granted(self, conn, uid, client_id):
        code = _code(conn, uid, client_id, resource="https://mm.example/mcp")
        assert (
            _refused(_exchange, conn, code, client_id, resource="https://other.example/mcp")
            == "invalid_grant"
        )
        code = _code(conn, uid, client_id, resource="https://mm.example/mcp")
        got = _exchange(conn, code, client_id, resource="https://mm.example/mcp")
        assert _refused(
            store.refresh,
            conn,
            refresh_token=got.refresh_token,
            client_id=client_id,
            resource="https://other.example/mcp",
        )
        ok = store.refresh(
            conn,
            refresh_token=got.refresh_token,
            client_id=client_id,
            resource="https://mm.example/mcp",
        )
        assert ok.refresh_token != got.refresh_token

    def test_refresh_token_expires_after_thirty_days(self, conn, client_id, pair, clock):
        clock.advance(days=31)
        assert _refused(store.refresh, conn, refresh_token=pair.refresh_token, client_id=client_id)


def _bare_code(conn, uid, client_id):
    return store.issue_code(
        conn,
        client_id=client_id,
        user_id=uid,
        display_name="Claude",
        redirect_uri=CALLBACK,
        code_challenge=CHALLENGE,
    )


def _codes(conn):
    return conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0]


@pytest.fixture
def bob(conn):
    create_user(conn, "bob", "correct-password-99", enforce_policy=False)
    return conn.execute("SELECT id FROM admin_users WHERE username='bob'").fetchone()["id"]


class TestWindow:
    def test_no_window_issues_no_code(self, conn, uid, client_id):
        assert _refused(_bare_code, conn, uid, client_id) == "window_closed"
        assert _codes(conn) == 0

    def test_a_window_that_is_over_issues_no_code(self, conn, uid, client_id, clock):
        store.open_window(conn, uid)
        clock.advance(minutes=10)
        assert not store.window_state(conn, uid).open
        assert _refused(_bare_code, conn, uid, client_id) == "window_closed"

    def test_one_window_gives_one_code(self, conn, uid, client_id):
        store.open_window(conn, uid)
        _bare_code(conn, uid, client_id)
        assert _refused(_bare_code, conn, uid, client_id) == "window_closed"
        assert _codes(conn) == 1

    def test_two_allows_at_once_issue_one_code(self, conn, uid, client_id, db_path):
        store.open_window(conn, uid)
        barrier = threading.Barrier(2)

        def allow(_):
            other = sqlite3.connect(db_path, timeout=10)
            other.row_factory = sqlite3.Row
            try:
                barrier.wait()
                return bool(_bare_code(other, uid, client_id))
            except store.OAuthError:
                return False
            finally:
                other.close()

        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(allow, range(2))) == [False, True]
        assert _codes(conn) == 1

    def test_another_persons_window_issues_no_code(self, conn, uid, bob, client_id):
        store.open_window(conn, bob)
        assert _refused(_bare_code, conn, uid, client_id) == "window_closed"
        assert store.window_state(conn, bob).open

    def test_the_window_says_when_it_ends_and_what_it_connected(self, conn, uid, client_id, clock):
        assert store.window_state(conn, uid) == store.Window(
            open=False, ends_at=None, now=clock.now.isoformat(), connected=None
        )
        store.open_window(conn, uid)
        ends_at = (clock.now + timedelta(minutes=10)).isoformat()
        assert store.window_state(conn, uid) == store.Window(
            open=True, ends_at=ends_at, now=clock.now.isoformat(), connected=None
        )
        code = _bare_code(conn, uid, client_id)
        assert not store.window_state(conn, uid).open
        pair = _exchange(conn, code, client_id)
        assert store.window_state(conn, uid).connected == pair.connection_public_id

    def test_a_window_started_again_does_not_claim_an_earlier_approval(self, conn, uid, client_id):
        code = _code(conn, uid, client_id)
        store.open_window(conn, uid)
        _exchange(conn, code, client_id)
        state = store.window_state(conn, uid)
        assert state.open and state.connected is None

    def test_stopping_drops_the_uncollected_approval_and_nothing_else(
        self, conn, uid, bob, client_id, pair
    ):
        code = _code(conn, uid, client_id)
        theirs = _code(conn, bob, client_id)
        store.stop_window(conn, uid)
        assert _refused(_exchange, conn, code, client_id) == "invalid_grant"
        assert store.window_state(conn, uid).ends_at is None
        assert store.connection_for_token(conn, pair.access_token)
        assert _exchange(conn, theirs, client_id).access_token

    def test_stopping_still_names_a_connection_already_made(self, conn, uid, client_id):
        made = _exchange(conn, _code(conn, uid, client_id), client_id)
        store.stop_window(conn, uid)
        assert store.window_state(conn, uid).connected == made.connection_public_id
        assert store.connection_for_token(conn, made.access_token)

    @pytest.mark.parametrize("stopped_after", [None, 1, 70], ids=["ran-out", "stopped", "late"])
    def test_ten_minutes_are_just_over_for_an_hour_after_they_end(
        self, conn, uid, clock, stopped_after
    ):
        store.open_window(conn, uid)
        if stopped_after is not None:
            clock.advance(minutes=stopped_after)
            store.stop_window(conn, uid)
        # Stop ends them there and then; pressing it after they ran out moves nothing.
        ended = min(stopped_after or 10, 10)
        clock.now += timedelta(minutes=ended + 59 - (stopped_after or 0))
        assert store.window_just_over(conn, uid)
        clock.advance(minutes=2)
        assert not store.window_just_over(conn, uid)

    def test_an_existing_connection_refreshes_with_no_window(
        self, conn, uid, client_id, pair, clock
    ):
        store.stop_window(conn, uid)
        clock.advance(days=20)
        again = store.refresh(conn, refresh_token=pair.refresh_token, client_id=client_id)
        assert store.connection_for_token(conn, again.access_token)


class TestRevocation:
    def test_revoke_connection_only_for_its_owner(self, conn, uid, pair):
        create_user(conn, "bob", "correct-password-99", enforce_policy=False)
        bob = conn.execute("SELECT id FROM admin_users WHERE username='bob'").fetchone()["id"]
        assert store.revoke_connection(conn, bob, pair.connection_public_id) is False
        assert store.connection_for_token(conn, pair.access_token)
        assert store.revoke_connection(conn, uid, pair.connection_public_id) is True
        assert store.connection_for_token(conn, pair.access_token) is None

    def test_revoke_all_does_not_commit(self, conn, uid, client_id, pair):
        code = _code(conn, uid, client_id)
        conn.execute("BEGIN")
        store.revoke_all_for_user(conn, uid)
        conn.rollback()
        assert store.connection_for_token(conn, pair.access_token)
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes WHERE used=0").fetchone()[0] == 1
        assert _exchange(conn, code, client_id).access_token

    def test_a_direct_password_hash_update_ends_connections_codes_and_tokens(
        self, conn, uid, client_id, pair
    ):
        _code(conn, uid, client_id)
        conn.execute("UPDATE admin_users SET password_hash = 'x' WHERE id = ?", (uid,))
        for table in ("mcp_connections", "oauth_access_tokens", "oauth_codes"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0

    def test_password_change_removes_connections_codes_and_tokens(self, conn, uid, client_id, pair):
        _code(conn, uid, client_id)
        assert change_password(
            conn, "alice", "correct-password-99", "another-password-77", enforce_policy=False
        )
        assert store.connection_for_token(conn, pair.access_token) is None
        assert store.list_connections(conn, uid) == []
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0

    def test_the_weak_password_flag_ends_connections_codes_and_tokens(
        self, conn, uid, client_id, pair
    ):
        cid, conf = TestConfirmations()._put(conn, uid, pair)
        _code(conn, uid, client_id)
        set_must_change_password(conn, "alice", True)
        assert store.connection_for_token(conn, pair.access_token) is None
        for table in ("mcp_connections", "oauth_access_tokens", "oauth_codes", "mcp_confirmations"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table

    def test_clearing_the_flag_ends_nothing(self, conn, uid, pair):
        set_must_change_password(conn, "alice", False)
        assert store.connection_for_token(conn, pair.access_token)

    def test_a_token_is_dead_while_the_flag_is_set_even_without_the_trigger(self, conn, uid, pair):
        conn.execute("DROP TRIGGER mcp_end_with_password")
        conn.execute("UPDATE admin_users SET must_change_password=1 WHERE id=?", (uid,))
        conn.commit()
        assert store.connection_for_token(conn, pair.access_token) is None

    def test_deleting_the_user_removes_connections_and_tokens(self, conn, uid, pair):
        conn.execute("DELETE FROM admin_users WHERE id=?", (uid,))
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM mcp_connections").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM oauth_access_tokens").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM mcp_spent_refresh").fetchone()[0] == 0

    def test_revoke_all_clears_confirmations(self, conn, uid, pair):
        TestConfirmations()._put(conn, uid, pair)
        assert conn.execute("SELECT COUNT(*) FROM mcp_confirmations").fetchone()[0] == 1
        with conn:
            store.revoke_all_for_user(conn, uid)
        assert conn.execute("SELECT COUNT(*) FROM mcp_confirmations").fetchone()[0] == 0

    def test_admin_reset_removes_connections(self, conn, uid, pair):
        assert reset_password(conn, "alice", "another-password-77", audit_actor="root")
        assert store.list_connections(conn, uid) == []

    def test_sign_out_everywhere_removes_connections(self, conn, uid, pair):
        destroy_all_sessions_for(conn, "alice")
        assert store.list_connections(conn, uid) == []

    def test_other_users_connections_survive(self, conn, uid, client_id, pair):
        create_user(conn, "bob", "correct-password-99", enforce_policy=False)
        bob = conn.execute("SELECT id FROM admin_users WHERE username='bob'").fetchone()["id"]
        other = _exchange(conn, _code(conn, bob, client_id), client_id)
        destroy_all_sessions_for(conn, "alice")
        assert store.connection_for_token(conn, other.access_token)


class TestTouchAndReauth:
    def test_touch_updates_at_most_once_a_minute(self, conn, uid, pair, clock):
        cid = store.connection_for_token(conn, pair.access_token).connection_id
        store.touch(conn, cid)
        first = store.list_connections(conn, uid)[0]["last_used_at"]
        clock.advance(seconds=30)
        store.touch(conn, cid)
        assert store.list_connections(conn, uid)[0]["last_used_at"] == first
        clock.advance(seconds=31)
        store.touch(conn, cid)
        assert store.list_connections(conn, uid)[0]["last_used_at"] != first


class TestConfirmations:
    def _put(self, conn, uid, pair):
        cid = store.connection_for_token(conn, pair.access_token).connection_id
        code = store.confirmation_put(
            conn, connection_id=cid, user_id=uid, action="delete", payload={"ids": [1]}, digest="d"
        )
        return cid, code

    def test_take_returns_the_payload_once(self, conn, uid, pair):
        cid, code = self._put(conn, uid, pair)
        args = {"code": code, "connection_id": cid, "user_id": uid, "action": "delete"}
        got = store.confirmation_take(conn, **args)
        assert (got.payload, got.digest) == ({"ids": [1]}, "d")
        assert store.confirmation_take(conn, **args) is None

    def test_peek_does_not_consume(self, conn, uid, pair):
        cid, code = self._put(conn, uid, pair)
        args = {"code": code, "connection_id": cid, "user_id": uid, "action": "delete"}
        assert store.confirmation_peek(conn, **args)
        assert store.confirmation_peek(conn, **args)
        assert store.confirmation_take(conn, **args)

    def test_wrong_action_user_connection_or_expiry_refused(self, conn, uid, pair, clock):
        cid, code = self._put(conn, uid, pair)
        base = {"code": code, "connection_id": cid, "user_id": uid, "action": "delete"}
        for change in ({"action": "cancel"}, {"user_id": uid + 1}, {"connection_id": cid + 1}):
            assert store.confirmation_take(conn, **{**base, **change}) is None
        clock.advance(minutes=6)
        assert store.confirmation_take(conn, **base) is None


class TestSweep:
    def test_an_unapproved_client_is_purged_a_day_after_it_was_last_seen_not_registered(
        self, conn, clock
    ):
        cid = store.register_client(conn, {"redirect_uris": [CALLBACK]})
        clock.advance(hours=20)
        store.touch_client(conn, cid)
        clock.advance(hours=20)
        store.sweep(conn)
        assert store.get_client(conn, cid) is not None
        clock.advance(hours=5)
        store.sweep(conn)
        assert store.get_client(conn, cid) is None

    def test_sweep_removes_expired_rows_and_stale_unapproved_clients_only(
        self, conn, uid, client_id, pair, clock
    ):
        fresh_code = _code(conn, uid, client_id)
        cid, conf = TestConfirmations()._put(conn, uid, pair)
        stale = store.register_client(conn, {"redirect_uris": [CALLBACK]})
        clock.advance(minutes=10)
        young = store.register_client(conn, {"redirect_uris": [CALLBACK]})
        assert store.sweep(conn) > 0
        assert conn.execute("SELECT COUNT(*) FROM oauth_codes").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM oauth_access_tokens").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM mcp_confirmations").fetchone()[0] == 0
        clock.advance(hours=1)  # the access token is now spent too
        clock.advance(hours=24)
        store.sweep(conn)
        assert store.get_client(conn, stale) is None
        assert store.get_client(conn, young) is None
        assert store.get_client(conn, client_id)["approved"] is True
        assert _refused(_exchange, conn, fresh_code, client_id) == "invalid_grant"
        assert (
            store.confirmation_take(
                conn, code=conf, connection_id=cid, user_id=uid, action="delete"
            )
            is None
        )

    def test_sweep_drops_an_idle_approved_client_but_not_one_in_use(
        self, conn, uid, client_id, pair, clock
    ):
        idle = store.register_client(conn, {"redirect_uris": [CALLBACK]})
        _exchange(conn, _code(conn, uid, idle), idle)
        store.revoke_connection(conn, uid, store.list_connections(conn, uid)[0]["public_id"])
        clock.advance(days=29)
        store.refresh(conn, refresh_token=pair.refresh_token, client_id=client_id)
        store.sweep(conn)
        assert store.get_client(conn, idle)
        clock.advance(days=2)
        store.sweep(conn)
        assert store.get_client(conn, idle) is None
        assert store.get_client(conn, client_id)

    def test_sweep_keeps_a_long_approved_client_whose_connection_just_ended(
        self, conn, uid, client_id, pair, clock
    ):
        refresh_token = pair.refresh_token
        for _ in range(3):  # in daily-ish use for 60 days
            clock.advance(days=20)
            refresh_token = store.refresh(
                conn, refresh_token=refresh_token, client_id=client_id
            ).refresh_token
        clock.advance(minutes=1)
        store.revoke_all_for_user(conn, uid)
        store.sweep(conn)
        assert store.get_client(conn, client_id)
        clock.advance(days=31)
        store.sweep(conn)
        assert store.get_client(conn, client_id) is None

    def test_a_code_exchange_counts_as_the_clients_use_for_the_sweep(
        self, conn, uid, client_id, clock
    ):
        _exchange(conn, _code(conn, uid, client_id), client_id)
        clock.advance(days=60)
        _exchange(conn, _code(conn, uid, client_id), client_id)
        clock.advance(days=1)
        store.revoke_all_for_user(conn, uid)
        store.sweep(conn)
        assert store.get_client(conn, client_id)

    def test_sweep_keeps_an_idle_approved_client_that_has_an_unexpired_code(
        self, conn, uid, client_id, pair, clock
    ):
        store.revoke_all_for_user(conn, uid)
        clock.advance(days=40)
        _code(conn, uid, client_id)
        store.sweep(conn)
        assert store.get_client(conn, client_id)

    def test_sweep_clears_the_grace_blob_once_the_grace_is_over(self, conn, client_id, pair, clock):
        store.refresh(conn, refresh_token=pair.refresh_token, client_id=client_id)
        store.sweep(conn)
        assert conn.execute("SELECT grace_blob FROM mcp_connections").fetchone()[0] is not None
        clock.advance(seconds=61)
        store.sweep(conn)
        assert conn.execute("SELECT grace_blob FROM mcp_connections").fetchone()[0] is None
        assert conn.execute("SELECT prev_refresh_hash FROM mcp_connections").fetchone()[0]

    def test_sweep_drops_spent_refresh_hashes_with_their_connection(
        self, conn, client_id, pair, clock
    ):
        store.refresh(conn, refresh_token=pair.refresh_token, client_id=client_id)
        clock.advance(days=31)
        store.sweep(conn)
        assert conn.execute("SELECT COUNT(*) FROM mcp_spent_refresh").fetchone()[0] == 0
