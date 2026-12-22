import pytest

from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineUnavailable


@pytest.fixture(autouse=True)
def _nothing_published(monkeypatch):
    monkeypatch.setattr(current, "_published", [None])


@pytest.mark.parametrize("mode", ["off", "shadow"])
def test_downloads_are_switched_off_unless_the_engine_is_on(monkeypatch, mode):
    monkeypatch.setenv("MEDIAMAN_ENGINE", mode)
    current.publish(object())  # type: ignore[arg-type]

    with pytest.raises(EngineUnavailable) as raised:
        current.engine()

    assert str(raised.value) == current.DOWNLOADS_OFF


def test_the_published_engine_is_given_while_on(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    facade = object()
    current.publish(facade)  # type: ignore[arg-type]

    assert current.engine() is facade


def test_on_and_not_yet_running_the_engine_is_starting(monkeypatch):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    current.publish(object())  # type: ignore[arg-type]
    current.publish(None)

    with pytest.raises(EngineUnavailable) as raised:
        current.engine()

    assert str(raised.value) == current.STARTING
