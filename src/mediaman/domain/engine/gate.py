"""The engine's one activation gate.

Every engine scheduler job, thread, boot hook and route checks ``engine_mode()``
first. The engine is on unless ``MEDIAMAN_ENGINE`` says otherwise. The gate is not a
user setting and never appears in the settings UI.
"""

from __future__ import annotations

import logging
import os
from typing import Literal, cast

logger = logging.getLogger(__name__)

EngineMode = Literal["off", "shadow", "on"]

_MODES = ("off", "shadow", "on")


_warned: set[str] = set()


def engine_mode() -> EngineMode:
    """Return ``MEDIAMAN_ENGINE``: ``on`` (default), ``shadow`` or ``off``.

    ``off`` switches downloads off; ``shadow`` decides and runs admin tests without
    grabbing for real. The value is trimmed and read in any case; empty counts as
    unset. An unknown value, as of one mistyping ``off``, counts as ``off`` and logs a
    warning once per distinct value.
    """
    raw = os.environ.get("MEDIAMAN_ENGINE")
    value = (raw or "").strip().lower()
    if not value:
        return "on"
    if value in _MODES:
        return cast(EngineMode, value)
    if value not in _warned:
        _warned.add(value)
        logger.warning("MEDIAMAN_ENGINE=%r is not off, shadow or on; the engine stays off", raw)
    return "off"
