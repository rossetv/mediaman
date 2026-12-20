import logging

import pytest

from mediaman.domain.engine.gate import engine_mode


def test_the_engine_is_off_when_the_variable_is_unset(monkeypatch):
    monkeypatch.delenv("MEDIAMAN_ENGINE", raising=False)
    assert engine_mode() == "off"


@pytest.mark.parametrize("value", ["off", "shadow", "on"])
def test_each_known_value_is_returned_as_is(monkeypatch, value):
    monkeypatch.setenv("MEDIAMAN_ENGINE", value)
    assert engine_mode() == value


@pytest.mark.parametrize("value", ["ON", "yes", "1", ""])
def test_an_unknown_value_means_off_and_warns_once(monkeypatch, caplog, value):
    monkeypatch.setenv("MEDIAMAN_ENGINE", value)
    with caplog.at_level(logging.WARNING):
        assert engine_mode() == "off"
    if value:
        assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
