import logging

import pytest

from mediaman.domain.engine import gate
from mediaman.domain.engine.gate import engine_mode


def test_the_engine_is_off_when_the_variable_is_unset(monkeypatch):
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    assert engine_mode() == "off"


@pytest.mark.parametrize("value", ["off", "shadow", "on"])
def test_each_known_value_is_returned_as_is(monkeypatch, value):
    monkeypatch.setenv("MEDIAMAN_ENGINE", value)
    assert engine_mode() == value


@pytest.fixture(autouse=True)
def _fresh_warnings(monkeypatch):
    monkeypatch.setattr(gate, "_warned", set(), raising=False)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("ON", "on"), (" shadow ", "shadow"), ("Off", "off"), ("\tOn\n", "on")],
)
def test_the_value_is_trimmed_and_read_in_any_case(monkeypatch, caplog, value, expected):
    monkeypatch.setenv("MEDIAMAN_ENGINE", value)
    with caplog.at_level(logging.WARNING):
        assert engine_mode() == expected
    assert not caplog.records


@pytest.mark.parametrize("value", ["yes", "1", "onn"])
def test_an_unknown_value_means_off_and_warns_once(monkeypatch, caplog, value):
    monkeypatch.setenv("MEDIAMAN_ENGINE", value)
    with caplog.at_level(logging.WARNING):
        assert [engine_mode() for _ in range(4)] == ["off"] * 4
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_each_distinct_unknown_value_warns_once(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING):
        for value in ["yes", "no", "yes", "no"]:
            monkeypatch.setenv("MEDIAMAN_ENGINE", value)
            engine_mode()
    assert len(caplog.records) == 2


@pytest.mark.parametrize("value", ["", "  "])
def test_an_empty_value_counts_as_unset_without_a_warning(monkeypatch, caplog, value):
    monkeypatch.setenv("MEDIAMAN_ENGINE", value)
    with caplog.at_level(logging.WARNING):
        assert engine_mode() == "off"
    assert not caplog.records
