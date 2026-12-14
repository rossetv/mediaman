"""The setup code: its form, what typing it allows, and how it is spent."""

from __future__ import annotations

import logging
import re

import pytest

from mediaman.services.setup import code

_HOME = "10.0.0.5"


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(code.time, "monotonic", lambda: now[0])
    return now


def test_a_code_is_eight_crockford_characters():
    made = {code.issue(8282) for _ in range(20)}
    assert all(re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{8}", c) for c in made)
    assert len(made) > 1


def test_the_code_is_printed_as_a_warning_with_its_dash(caplog):
    with caplog.at_level(logging.WARNING, logger="mediaman.services.setup.code"):
        made = code.issue(8282)
    assert f"{made[:4]}-{made[4:]}" in caplog.text
    assert "the port you published" in caplog.text
    assert ":8282" not in caplog.text


@pytest.mark.parametrize("dress", [str.lower, lambda c: f" {c[:4]} - {c[4:]} "])
def test_case_dashes_and_spaces_do_not_matter(dress):
    made = code.issue(8282)
    assert code.check(dress(made), _HOME) == "ok"


def test_o_reads_as_zero_and_i_or_l_as_one(monkeypatch):
    monkeypatch.setattr(code, "_new_code", lambda: "K7QM04X1")
    code.issue(8282)
    assert code.check("k7qm-o4xi", _HOME) == "ok"
    assert code.check("K7QMO4XL", _HOME) == "ok"


def test_a_wrong_code_is_refused():
    made = code.issue(8282)
    other = ("1" if made[0] != "1" else "2") + made[1:]
    assert code.check(other, _HOME) == "wrong"


def _addresses(count: int) -> list[str]:
    return [f"10.0.{n // 250}.{n % 250 + 1}" for n in range(count)]


def test_the_last_wrong_try_from_anywhere_spends_the_code_and_the_right_one_then_fails():
    made = code.issue(8282)
    results = [code.check("WRONG", a) for a in _addresses(code.MAX_WRONG)]
    assert results == ["wrong"] * (code.MAX_WRONG - 1) + ["spent"]
    assert code.check(made, _HOME) == "spent"


def test_a_home_network_of_devices_using_all_their_tries_does_not_spend_the_code():
    made = code.issue(8282)
    for address in _addresses(10):
        for _ in range(code.MAX_WRONG_PER_ADDRESS):
            assert code.check("WRONG", address) == "wrong"
    assert code.check(made, "10.0.9.9") == "ok"


def test_ipv6_addresses_in_one_slash_64_share_their_tries():
    made = code.issue(8282)
    for n in range(code.MAX_WRONG_PER_ADDRESS):
        assert code.check("WRONG", f"2001:db8:1:2::{n + 1:x}") == "wrong"
    assert code.check(made, "2001:db8:1:2:ffff::9") == "slow"
    assert code.check(made, "2001:db8:1:3::1") == "ok"


def test_tries_are_counted_per_address():
    made = code.issue(8282)
    for _ in range(code.MAX_WRONG_PER_ADDRESS):
        assert code.check("WRONG", _HOME) == "wrong"
    assert code.check(made, _HOME) == "slow"
    assert code.check(made, "10.0.0.6") == "ok"


def test_an_address_may_try_again_after_a_minute(clock):
    made = code.issue(8282)
    for _ in range(code.MAX_WRONG_PER_ADDRESS):
        code.check("WRONG", _HOME)
    clock[0] += 61
    assert code.check(made, _HOME) == "ok"


def test_a_spent_code_is_replaced_after_a_pause_and_printed_again(clock, caplog):
    made = code.issue(8282)
    for address in _addresses(code.MAX_WRONG):
        code.check("WRONG", address)
    clock[0] += code.RENEW_SECONDS - 1
    assert not code.is_live()
    clock[0] += 2
    with caplog.at_level(logging.WARNING, logger="mediaman.services.setup.code"):
        assert code.is_live()
    fresh = code._code
    assert fresh is not None and fresh != made
    assert f"{fresh[:4]}-{fresh[4:]}" in caplog.text
    assert code.check(made, "10.0.1.1") == "wrong"
    assert code.check(fresh, "10.0.1.1") == "ok"
    assert code.tries_left() == code.MAX_WRONG - 1


def test_a_killed_code_is_not_replaced(clock):
    code.issue(8282)
    for address in _addresses(code.MAX_WRONG):
        code.check("WRONG", address)
    code.kill()
    clock[0] += code.RENEW_SECONDS + 1
    assert not code.is_live()


def test_a_right_try_does_not_count_against_the_limit():
    made = code.issue(8282)
    for _ in range(code.MAX_WRONG + 2):
        assert code.check(made, _HOME) == "ok"
    assert code.tries_left() == code.MAX_WRONG


def test_a_killed_code_is_refused():
    made = code.issue(8282)
    code.kill()
    assert code.check(made, _HOME) == "spent"


def test_a_reminder_prints_at_most_once_a_minute(caplog, clock):
    now = clock
    made = code.issue(8282)
    shown = f"{made[:4]}-{made[4:]}"
    with caplog.at_level(logging.WARNING, logger="mediaman.services.setup.code"):
        caplog.clear()
        now[0] += 30
        code.remind()
        assert shown not in caplog.text
        now[0] += 31
        code.remind()
        assert caplog.text.count(shown) == 1


def test_no_reminder_once_the_code_is_dead(caplog, clock):
    now = clock
    code.issue(8282)
    code.kill()
    now[0] += 120
    with caplog.at_level(logging.WARNING, logger="mediaman.services.setup.code"):
        caplog.clear()
        code.remind()
    assert "setup code" not in caplog.text
