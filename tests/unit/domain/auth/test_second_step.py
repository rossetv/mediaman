from __future__ import annotations

import base64
import contextlib
import sqlite3
import threading
from datetime import UTC

import pytest

from mediaman.domain.auth import second_step
from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.login_lockout import admin_unlock, login_ip_key, record_success
from mediaman.domain.auth.password_hash import change_password, create_user, delete_user
from mediaman.domain.auth.second_step import (
    begin_step,
    claim_passkey_step,
    codes_left,
    codes_to_save,
    confirm_two_step,
    end_step,
    make_codes,
    mark_saved,
    read_step,
    start_two_step,
    stop_two_step,
    totp_code,
    use_code,
    verify_code,
)
from mediaman.domain.auth.sign_in_policy import codes_saved, two_step_on
from mediaman.platform.crypto import reencrypt_settings
from mediaman.platform.db import init_db

KEY = "0123456789abcdef" * 4
NEW_KEY = "fedcba9876543210" * 4


@pytest.fixture
def conn(db_path):
    c = init_db(str(db_path))
    create_user(c, "bob", "pass", enforce_policy=False)
    yield c
    c.close()


def _app_code(secret: str, freezer, *, steps: int = 0) -> str:
    return totp_code(
        base64.b32decode(secret), int(freezer().replace(tzinfo=UTC).timestamp()) // 30 + steps
    )


def _turn_on(conn, freezer) -> tuple[str, tuple[str, ...]]:
    """Two-step on for bob; the clock is left one step past the code that confirmed it."""
    freezer.move_to("2026-03-01 12:00:00")
    secret, _ = start_two_step(conn, "bob", KEY)
    confirmed = confirm_two_step(conn, "bob", _app_code(secret, freezer), KEY)
    assert confirmed.ok
    freezer.tick(30)
    return secret, confirmed.codes


@pytest.mark.parametrize(
    ("seconds", "code"),
    [
        (59, "287082"),
        (1111111109, "081804"),
        (1111111111, "050471"),
        (1234567890, "005924"),
        (2000000000, "279037"),
        (20000000000, "353130"),
    ],
)
def test_the_rfc_6238_vectors(seconds, code):
    assert totp_code(b"12345678901234567890", seconds // 30) == code


class TestTwoStep:
    def test_is_on_only_once_a_code_is_right(self, conn, freezer):
        secret, uri = start_two_step(conn, "bob", KEY)
        assert secret in uri
        right = {_app_code(secret, freezer, steps=step) for step in (-1, 0, 1)}
        wrong = next(f"{n:06d}" for n in range(4) if f"{n:06d}" not in right)

        assert not confirm_two_step(conn, "bob", wrong, KEY).ok
        assert not two_step_on(conn, "bob")
        assert not verify_code(conn, "bob", _app_code(secret, freezer), KEY).ok

        confirmed = confirm_two_step(conn, "bob", _app_code(secret, freezer), KEY)

        assert confirmed.ok and len(set(confirmed.codes)) == 8
        assert two_step_on(conn, "bob")
        assert codes_left(conn, "bob") == 8
        # Starting again must not replace the secret the app holds.
        assert start_two_step(conn, "bob", KEY) is None

    def test_a_code_works_once_and_ends_the_ones_before_it(self, conn, freezer):
        secret, _ = _turn_on(conn, freezer)
        code = _app_code(secret, freezer)

        assert verify_code(conn, "bob", f"{code[:3]} {code[3:]}", KEY).ok
        assert not verify_code(conn, "bob", code, KEY).ok
        assert not verify_code(conn, "bob", _app_code(secret, freezer, steps=-1), KEY).ok
        assert verify_code(conn, "bob", _app_code(secret, freezer, steps=1), KEY).ok

    def test_takes_one_step_either_side_and_no_more(self, conn, freezer):
        secret, _ = _turn_on(conn, freezer)
        freezer.tick(300)

        assert not verify_code(conn, "bob", _app_code(secret, freezer, steps=-2), KEY).ok
        assert not verify_code(conn, "bob", _app_code(secret, freezer, steps=2), KEY).ok
        assert verify_code(conn, "bob", _app_code(secret, freezer, steps=-1), KEY).ok

    def test_off_removes_the_secret_and_the_codes(self, conn, freezer):
        secret, codes = _turn_on(conn, freezer)

        assert stop_two_step(conn, "bob")

        assert not two_step_on(conn, "bob")
        assert not verify_code(conn, "bob", _app_code(secret, freezer), KEY).ok
        assert not use_code(conn, "bob", codes[0]).ok

    def test_off_leaves_the_codes_of_an_account_without_two_step(self, conn):
        codes = make_codes(conn, "bob", KEY).codes

        assert not stop_two_step(conn, "bob")
        assert use_code(conn, "bob", codes[0]).ok

    def test_the_app_still_works_after_the_key_is_rotated(self, conn, freezer):
        secret, _ = _turn_on(conn, freezer)

        reencrypt_settings(conn, NEW_KEY, KEY)

        assert verify_code(conn, "bob", _app_code(secret, freezer), NEW_KEY).ok

    def test_another_key_leaves_the_recovery_codes_working(self, conn, freezer):
        secret, codes = _turn_on(conn, freezer)

        # More tries than would lock: a secret that cannot be read is not the person's mistake.
        for _ in range(6):
            assert not verify_code(conn, "bob", _app_code(secret, freezer), NEW_KEY).ok

        assert use_code(conn, "bob", codes[0]).ok


class TestRecoveryCodes:
    def test_a_code_works_once_however_it_is_typed(self, conn):
        codes = make_codes(conn, "bob", KEY).codes
        typed = f"  {codes[0].lower().replace('-', ' ')} "

        assert use_code(conn, "bob", typed).ok
        assert not use_code(conn, "bob", codes[0]).ok
        assert use_code(conn, "bob", codes[1].replace("-", "")).ok
        assert codes_left(conn, "bob") == 6

    def test_two_uses_at_once_give_one_success(self, db_path, conn, monkeypatch):
        code = make_codes(conn, "bob", KEY).codes[0]
        # Without the in-process turn, so that only the statement stands between the two.
        monkeypatch.setattr(
            second_step, "one_attempt_at_a_time", lambda _key: contextlib.nullcontext()
        )
        meet = threading.Barrier(2)
        results: list[bool] = []

        def wait_for_the_other(statement: str) -> None:
            if "recovery_codes" in statement:
                with contextlib.suppress(threading.BrokenBarrierError):
                    meet.wait(timeout=1)

        def use() -> None:
            own = sqlite3.connect(str(db_path), timeout=10)
            own.row_factory = sqlite3.Row
            own.set_trace_callback(wait_for_the_other)
            try:
                results.append(use_code(own, "bob", code).ok)
            finally:
                own.close()

        threads = [threading.Thread(target=use) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert sorted(results) == [False, True]

    def test_a_new_set_ends_the_old_and_is_not_yet_saved(self, conn):
        first = make_codes(conn, "bob", KEY)
        old = first.codes
        assert mark_saved(conn, "bob", first.id)
        assert codes_saved(conn, "bob")

        new = make_codes(conn, "bob", KEY).codes

        assert not codes_saved(conn, "bob")
        assert not use_code(conn, "bob", old[0]).ok
        assert use_code(conn, "bob", new[0]).ok

    def test_no_code_is_stored_as_it_is_shown(self, conn):
        codes = make_codes(conn, "bob", KEY).codes

        stored = "\n".join(conn.iterdump())

        assert "codes_shown" in stored
        assert not any(code in stored or code.replace("-", "") in stored for code in codes)


def _codes_kept(conn) -> bool:
    row = conn.execute("SELECT codes_shown FROM sign_in_security").fetchone()
    return row is not None and row["codes_shown"] is not None


class TestCodesStillToSave:
    def test_the_same_set_is_shown_until_it_is_saved_and_its_codes_work(self, conn):
        first, made = codes_to_save(conn, "bob", KEY)
        assert made and len(first.codes) == 8

        assert codes_to_save(conn, "bob", KEY) == (first, False)
        assert mark_saved(conn, "bob", first.id)

        assert codes_to_save(conn, "bob", KEY) is None
        assert not _codes_kept(conn)
        assert use_code(conn, "bob", first.codes[0]).ok

    def test_a_set_made_in_security_is_the_one_shown_later(self, conn):
        codes_to_save(conn, "bob", KEY)
        newest = make_codes(conn, "bob", KEY)

        assert codes_to_save(conn, "bob", KEY) == (newest, False)

    def test_a_used_code_ends_the_showing_of_its_set(self, conn):
        first = make_codes(conn, "bob", KEY)
        assert use_code(conn, "bob", first.codes[0]).ok
        assert not _codes_kept(conn)

        second, made = codes_to_save(conn, "bob", KEY)

        assert made and second.id != first.id
        assert codes_left(conn, "bob") == 8

    def test_a_wrong_code_leaves_the_set_as_it_is(self, conn):
        first = make_codes(conn, "bob", KEY)

        assert not use_code(conn, "bob", "2222-2222").ok

        assert codes_to_save(conn, "bob", KEY) == (first, False)

    def test_another_key_means_a_new_set(self, conn, caplog):
        first = make_codes(conn, "bob", KEY)

        second, made = codes_to_save(conn, "bob", NEW_KEY)

        assert made and second.id != first.id
        assert use_code(conn, "bob", second.codes[0]).ok
        assert not any(code in caplog.text for code in first.codes + second.codes)

    def test_a_rotated_key_shows_the_same_set(self, conn):
        first = make_codes(conn, "bob", KEY)

        reencrypt_settings(conn, NEW_KEY, KEY)

        assert codes_to_save(conn, "bob", NEW_KEY) == (first, False)

    def test_an_older_set_is_not_taken_as_the_new_one_saved(self, conn):
        old = make_codes(conn, "bob", KEY)
        new = make_codes(conn, "bob", KEY)

        assert not mark_saved(conn, "bob", old.id)

        assert not codes_saved(conn, "bob")
        assert codes_to_save(conn, "bob", KEY) == (new, False)

    def test_two_step_shows_its_set_again_and_drops_it_when_turned_off(self, conn, freezer):
        _, codes = _turn_on(conn, freezer)
        kept, made = codes_to_save(conn, "bob", KEY)
        assert (kept.codes, made) == (codes, False)

        assert stop_two_step(conn, "bob")

        assert not _codes_kept(conn)

    def test_a_removed_account_takes_its_set_with_it(self, conn):
        create_user(conn, "amy", "pass", enforce_policy=False)
        make_codes(conn, "bob", KEY)
        bob = conn.execute("SELECT id FROM admin_users WHERE username = 'bob'").fetchone()["id"]

        assert delete_user(conn, bob, current_username="amy")

        assert conn.execute("SELECT COUNT(*) FROM sign_in_security").fetchone()[0] == 0

    @pytest.mark.parametrize("saved", [False, True])
    def test_a_set_another_tab_got_first_is_never_replaced(self, conn, monkeypatch, saved):
        real = second_step._new_codes
        others = []

        def the_other_tab_is_first(*args):
            monkeypatch.setattr(second_step, "_new_codes", real)
            others.append(make_codes(conn, "bob", KEY))
            if saved:
                mark_saved(conn, "bob", others[0].id)
            return real(*args)

        monkeypatch.setattr(second_step, "_new_codes", the_other_tab_is_first)

        answer = codes_to_save(conn, "bob", KEY)

        assert answer == (None if saved else (others[0], False))
        assert use_code(conn, "bob", others[0].codes[0]).ok


class TestWrongCodesAreLimited:
    def test_five_wrong_block_and_a_right_password_does_not_clear_that(self, conn, freezer):
        freezer.move_to("2026-03-01 12:00:00")
        secret, codes = _turn_on(conn, freezer)
        for _ in range(4):
            assert use_code(conn, "bob", "AAAA-AAAA").locked_minutes is None
        assert use_code(conn, "bob", "AAAA-AAAA").locked_minutes == 15

        # What a right password clears.
        record_success(conn, login_ip_key("bob", "203.0.113.5"))

        refused = use_code(conn, "bob", codes[0])
        assert not refused.ok and refused.locked_minutes == 15
        assert not verify_code(conn, "bob", _app_code(secret, freezer), KEY).ok
        assert codes_left(conn, "bob") == 8

        admin_unlock(conn, "bob")
        conn.commit()
        assert use_code(conn, "bob", codes[0]).ok

    def test_wrong_app_codes_count_too_and_a_right_code_ends_the_streak(self, conn, freezer):
        secret, codes = _turn_on(conn, freezer)
        for _ in range(4):
            verify_code(conn, "bob", "wrong!", KEY)
        assert verify_code(conn, "bob", _app_code(secret, freezer), KEY).ok

        for _ in range(4):
            verify_code(conn, "bob", "wrong!", KEY)
        assert use_code(conn, "bob", codes[0]).ok


class TestSteps:
    def test_holds_what_the_sign_in_asked_and_ends_once(self, conn):
        token = begin_step(conn, "bob", "code", remember=True, next_path="/library")

        assert read_step(conn, token) == ("bob", "code", True, "/library")
        assert end_step(conn, token)
        assert not end_step(conn, token)
        assert read_step(conn, token) is None

    def test_is_over_after_ten_minutes(self, conn, freezer):
        token = begin_step(conn, "bob", "code", remember=False, next_path="")
        freezer.tick(599)
        assert read_step(conn, token) is not None

        freezer.tick(2)

        assert read_step(conn, token) is None
        assert not end_step(conn, token)

    def test_a_passkey_step_is_claimed_by_its_own_person_only(self, conn):
        create_user(conn, "amy", "pass", enforce_policy=False)
        token = begin_step(conn, "bob", "passkey", remember=True, next_path="/library")

        assert claim_passkey_step(conn, hash_token(token), "amy") is None
        assert claim_passkey_step(conn, hash_token(token), "bob") == (True, "/library")
        assert claim_passkey_step(conn, hash_token(token), "bob") is None

    def test_a_changed_password_ends_it(self, conn):
        token = begin_step(conn, "bob", "code", remember=False, next_path="")

        change_password(conn, "bob", "pass", "another-pass", enforce_policy=False)

        assert read_step(conn, token) is None
