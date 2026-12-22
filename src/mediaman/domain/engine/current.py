"""The running download engine, as the rest of mediaman gets it."""

from __future__ import annotations

from mediaman.domain.engine.api import Engine, EngineUnavailable
from mediaman.domain.engine.gate import engine_mode

#: What a person is told while the engine is on but not running yet.
STARTING = "The download engine is starting. Try again in a minute."
#: What a person is told while ``MEDIAMAN_ENGINE`` is off or shadow.
DOWNLOADS_OFF = "Downloads are switched off on this server."

# The facade bootstrap.engine published, or None. Set only by publish().
_published: list[Engine | None] = [None]


def publish(facade: Engine | None) -> None:
    """Hold *facade* as the engine callers get; None withdraws it. For bootstrap.engine alone."""
    _published[0] = facade


def engine() -> Engine:
    """The running engine.

    Raises ``EngineUnavailable``: with ``DOWNLOADS_OFF`` unless the engine is on (shadow only
    records what it would do), and with ``STARTING`` while it is on and not running yet.
    """
    if engine_mode() != "on":
        raise EngineUnavailable(DOWNLOADS_OFF)
    facade = _published[0]
    if facade is None:
        raise EngineUnavailable(STARTING)
    return facade


def carry_over() -> None:
    """Have the running engine move over the rows kept by Sonarr and Radarr ids
    (``Engine.carry_over``); where it is off or not running yet, its next start does."""
    try:
        engine().carry_over()
    except EngineUnavailable:
        return
