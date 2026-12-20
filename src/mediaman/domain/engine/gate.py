"""The engine's one activation gate.

Every engine scheduler job, thread, boot hook and route checks ``engine_mode()``
first, so on a default install the engine stays asleep. The gate is internal:
it is not a user setting and never appears in the settings UI.
"""

from __future__ import annotations

import logging
import os
from typing import Literal, cast

logger = logging.getLogger(__name__)

EngineMode = Literal["off", "shadow", "on"]

_MODES = ("off", "shadow", "on")


def engine_mode() -> EngineMode:
    """Return ``MEDIAMAN_ENGINE``: ``off`` (default), ``shadow`` or ``on``.

    ``shadow`` decides and runs admin tests without grabbing for real.
    An unknown value counts as ``off`` and logs a warning.
    """
    raw = os.environ.get("MEDIAMAN_ENGINE")
    if raw is None:
        return "off"
    if raw in _MODES:
        return cast(EngineMode, raw)
    logger.warning("MEDIAMAN_ENGINE=%r is not off, shadow or on; the engine stays off", raw)
    return "off"
