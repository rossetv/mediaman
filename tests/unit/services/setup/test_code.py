"""The setup code: its form, what typing it allows, and how it is spent."""

from __future__ import annotations

import logging
import re

import pytest

from mediaman.services.setup import code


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
    assert code.check(dress(made)) == "ok"


def test_o_reads_as_zero_and_i_or_l_as_one(monkeypatch):
    monkeypatch.setattr(code, "_new_code", lambda: "K7QM04X1")
    code.issue(8282)
    assert code.check("k7qm-o4xi") == "ok"
    assert code.check("K7QMO4XL") == "ok"


def test_a_wrong_code_is_refused():
    made = code.issue(8282)
    other = ("1" if made[0] != "1" else "2") + made[1:]
    assert code.check(other) == "wrong"


def test_the_tenth_wrong_try_spends_the_code_and_the_right_one_then_fails():
    made = code.issue(8282)
    results = [code.check("WRONG") for _ in range(code.MAX_WRONG)]
    assert results == ["wrong"] * (code.MAX_WRONG - 1) + ["spent"]
    assert code.check(made) == "spent"


def test_a_right_try_does_not_count_against_the_limit():
    made = code.issue(8282)
    for _ in range(code.MAX_WRONG + 2):
        assert code.check(made) == "ok"
    assert code.tries_left() == code.MAX_WRONG


def test_a_killed_code_is_refused():
    made = code.issue(8282)
    code.kill()
    assert code.check(made) == "spent"


def test_a_reminder_prints_at_most_once_a_minute(caplog, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(code.time, "monotonic", lambda: now[0])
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


def test_no_reminder_once_the_code_is_dead(caplog, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(code.time, "monotonic", lambda: now[0])
    code.issue(8282)
    code.kill()
    now[0] += 120
    with caplog.at_level(logging.WARNING, logger="mediaman.services.setup.code"):
        caplog.clear()
        code.remind()
    assert "setup code" not in caplog.text
