"""Tests for the codes TVs show to be paired."""

from __future__ import annotations

import contextlib
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from mediaman.domain.tv import codes
from mediaman.domain.tv.codes import CODE_SECONDS, Needed, PairingCodes

HOME = "192.0.2.7"


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(clock) -> PairingCodes:
    return PairingCodes(clock=clock)


def _claim(store, code):
    """Takes *code* with the number its TV shows."""
    if (asked := store.look(code)) is None:
        return None
    store.open_for(code)
    return store.claim(code, match=store.number_of(asked.token_hash))


def test_a_code_is_used_up_by_the_first_who_takes_it(store):
    code = store.issue("hash", None, HOME)
    assert store.look(code) is not None
    assert _claim(store, code) is not None
    assert _claim(store, code) is None
    store.end(code)
    assert _claim(store, code) is None
    assert store.seconds_left("hash") is None


def test_a_code_being_paired_is_nobody_elses_and_neither_runs_out_nor_gives_way(
    store, clock, monkeypatch
):
    monkeypatch.setattr(codes, "MAX_OPEN", 2)
    code = store.issue("hash", 7, HOME)
    _claim(store, code)
    assert store.look(code) is None
    store.issue("again", 7, HOME)
    for n in range(3):
        store.issue(f"a{n}", None, HOME)
    clock.now += CODE_SECONDS + 1
    assert store.seconds_left("hash") == 1
    store.release(code)
    assert store.seconds_left("hash") is None


def test_a_code_given_back_can_be_taken_again(store):
    code = store.issue("hash", None, HOME)
    _claim(store, code)
    store.release(code)
    assert _claim(store, code) is not None


def test_a_code_runs_out(store, clock):
    code = store.issue("hash", None, HOME)
    clock.now += CODE_SECONDS - 1
    assert store.seconds_left("hash") == 1
    clock.now += 1
    assert store.look(code) is None
    assert _claim(store, code) is None
    assert store.seconds_left("hash") is None


def test_a_new_code_for_a_paired_tv_ends_its_last_one(store):
    first, other = store.issue("a", 7, HOME), store.issue("b", None, HOME)
    second = store.issue("c", 7, HOME)
    assert store.look(first) is None
    assert store.look(other) is not None
    assert store.look(second) is not None


def test_whoever_asks_for_many_codes_ends_their_own_and_nobody_elses(store, monkeypatch):
    monkeypatch.setattr(codes, "MAX_OPEN", 5)
    mine = store.issue("mine", None, HOME)
    first = store.issue("a", None, "198.51.100.1")
    others = [store.issue(f"b{n}", None, f"203.{n}.0.1") for n in range(3)]
    theirs = [store.issue(f"c{n}", None, f"198.51.100.{n}") for n in range(2)]
    assert store.look(first) is None
    assert store.look(theirs[0]) is None, "its second, of a block that has the most"
    for code in (mine, *others, theirs[1]):
        assert store.look(code) is not None


@pytest.mark.parametrize(
    "line",
    [
        [f"2001:db8:7:{n:x}::1" for n in range(8)],
        [f"198.51.{n}.1" for n in range(8)],
        [f"::ffff:198.51.{n}.1" for n in range(8)],
    ],
    ids=["IPv6", "IPv4", "IPv4 in IPv6"],
)
def test_one_lines_many_blocks_end_their_own_codes_first(store, monkeypatch, line):
    monkeypatch.setattr(codes, "MAX_OPEN", 4)
    mine = store.issue("mine", None, HOME)
    other = store.issue("other", None, "2001:db8:8::1")
    theirs = [store.issue(f"c{n}", None, address) for n, address in enumerate(line)]
    for code in (mine, other, *theirs[-2:]):
        assert store.look(code) is not None
    assert [c for c in theirs if store.look(c) is not None] == theirs[-2:]


def test_homes_behind_a_listener_of_both_kinds_are_not_taken_for_one_line(store, monkeypatch):
    monkeypatch.setattr(codes, "MAX_OPEN", 3)
    mine = store.issue("mine", None, f"::ffff:{HOME}")
    for n in range(4):
        store.issue(f"c{n}", None, f"::ffff:198.51.100.{n}")
    assert store.look(mine) is not None


def test_within_a_line_the_block_with_the_most_open_gives_way(store, monkeypatch):
    monkeypatch.setattr(codes, "MAX_OPEN", 4)
    neighbour = store.issue("n", None, "2001:db8:7:1::1")
    many = [store.issue(f"c{n}", None, f"2001:db8:7:2::{n}") for n in range(3)]
    store.issue("new", None, "2001:db8:7:2::9")
    assert store.look(neighbour) is not None
    assert store.look(many[0]) is None


def test_with_every_place_taken_by_as_many_addresses_a_new_code_is_still_given(store, monkeypatch):
    monkeypatch.setattr(codes, "MAX_OPEN", 3)
    first, *rest = [store.issue(f"a{n}", None, f"203.{n}.0.1") for n in range(3)]
    new = store.issue("new", None, HOME)
    assert store.look(first) is None
    for code in (*rest, new):
        assert store.look(code) is not None


def test_the_code_itself_is_not_kept(store):
    code = store.issue("hash", None, HOME)
    assert code not in repr(vars(store))


def test_a_dropped_code_no_longer_pairs_and_others_stay(store):
    code = store.issue("hash", 4, HOME)
    other = store.issue("other", None, HOME)
    store.drop("hash")
    assert store.look(code) is None
    assert store.seconds_left("hash") is None
    assert store.look(other) is not None


def test_a_code_being_paired_is_not_dropped_under_the_person_entering_it(store):
    code = store.issue("hash", 4, HOME)
    assert _claim(store, code) is not None
    store.drop("hash")
    assert store.seconds_left("hash") is not None


def test_a_code_dropped_while_being_paired_ends_if_that_pairing_fails(store):
    code = store.issue("hash", 4, HOME)
    _claim(store, code)
    store.drop("hash")
    store.release(code)
    assert store.look(code) is None and store.seconds_left("hash") is None


def test_a_released_code_its_tv_still_shows_pairs_again(store):
    code = store.issue("hash", 4, HOME)
    _claim(store, code)
    store.release(code)
    assert store.look(code) is not None


def test_a_code_has_one_number_from_10_to_99_without_which_nobody_takes_it(store):
    code = store.issue("hash", None, HOME)
    assert store.number_of("hash") is None
    assert store.open_for(code) == Needed(int(CODE_SECONDS))
    number = store.number_of("hash")
    assert 10 <= int(number) <= 99
    assert store.claim(code, match=None) == Needed(int(CODE_SECONDS))
    assert store.number_of("hash") == number


def test_why_a_code_ended_is_kept_only_as_long_as_it_would_have_lived(store, clock):
    store.stop(store.issue("hash", None, HOME))
    assert store.why_ended("hash") == "stopped"
    clock.now += CODE_SECONDS
    assert store.why_ended("hash") is None


def test_a_wrong_and_a_right_number_at_once_get_one_try_between_them(store, monkeypatch):
    code = store.issue("hash", None, HOME)
    store.open_for(code)
    number = store.number_of("hash")
    both = threading.Barrier(2)
    compare = secrets.compare_digest

    def meet(a, b):
        # Lets two comparisons overlap, should the store allow two.
        with contextlib.suppress(threading.BrokenBarrierError):
            both.wait(timeout=0.2)
        return compare(a, b)

    monkeypatch.setattr(codes.secrets, "compare_digest", meet)
    with ThreadPoolExecutor(2) as pool:
        got = list(pool.map(lambda match: store.claim(code, match=match), [number, "x"]))
    assert len([answer for answer in got if answer is not None]) == 1
