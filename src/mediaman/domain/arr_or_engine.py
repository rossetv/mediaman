"""Which side answers while Radarr and Sonarr are replaced: the engine when ``MEDIAMAN_ENGINE``
is on, the arr code otherwise. Temporary: deleted with the arr code.

Off and shadow keep every caller on the arr path, exactly as before the engine. On, a caller
uses the engine, and while it is not running yet (starting, or it failed to start) answers that
the engine is starting: it never falls back to Radarr or Sonarr then.
"""

from __future__ import annotations

from mediaman.domain.engine.api import Engine, EngineUnavailable
from mediaman.domain.engine.gate import engine_mode

#: What a person is told while the engine is on but not running yet.
STARTING = "The download engine is starting. Try again in a minute."

# The facade bootstrap.engine published, or None. Set only by publish().
_published: list[Engine | None] = [None]


def publish(engine: Engine | None) -> None:
    """Hold *engine* as the one callers get; None withdraws it. For bootstrap.engine alone."""
    _published[0] = engine


def engine_on() -> bool:
    """Whether the engine, not the arr code, is in charge (``MEDIAMAN_ENGINE=on``)."""
    return engine_mode() == "on"


def engine_or_none() -> Engine | None:
    """None: take the arr path, as before. The engine: take the engine path. Raises
    ``EngineUnavailable`` (with ``STARTING``) when it is on and not running."""
    if not engine_on():
        return None
    engine = _published[0]
    if engine is None:
        raise EngineUnavailable(STARTING)
    return engine
