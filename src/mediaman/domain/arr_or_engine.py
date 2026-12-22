"""Which side answers while Radarr and Sonarr are replaced: the engine when ``MEDIAMAN_ENGINE``
is on, the arr code otherwise. Temporary: deleted with the arr code.

Off and shadow keep every caller on the arr path, exactly as before the engine. On, a caller
uses the engine, and while it is not running yet (starting, or it failed to start) answers that
the engine is starting: it never falls back to Radarr or Sonarr then.
"""

from __future__ import annotations

from mediaman.domain.engine import current
from mediaman.domain.engine.api import Engine
from mediaman.domain.engine.current import STARTING as STARTING
from mediaman.domain.engine.gate import engine_mode


def engine_on() -> bool:
    """Whether the engine, not the arr code, is in charge (``MEDIAMAN_ENGINE=on``)."""
    return engine_mode() == "on"


def engine_or_none() -> Engine | None:
    """None: take the arr path, as before. The engine: take the engine path. Raises
    ``EngineUnavailable`` (with ``STARTING``) when it is on and not running."""
    return current.engine() if engine_on() else None
