"""Unified Sonarr/Radarr client — shared HTTP helpers, state management, and search-trigger throttle.

Sub-packages: ``fetcher`` (queue fetch + card formatting), ``completion``
(download verification and recent-downloads logging), ``search_trigger``
(throttled search dispatch), ``build`` (client construction from DB settings).

Allowed dependencies: ``mediaman.platform.http``, ``mediaman.platform.crypto``,
``mediaman.platform.db``; the ``ArrError`` / ``ArrConfigError`` / ``ArrKindMismatch`` /
``ArrUpstreamError`` exceptions are re-exported here as the public error
surface.

Forbidden patterns: do not import from ``mediaman.web`` or ``mediaman.domain.library.scanner``
— this package is consumed by both and must sit below them in the dependency
graph.
"""

from __future__ import annotations

from mediaman.domain.acquisition._transport import (
    ArrConfigError,
    ArrError,
    ArrKindMismatch,
    ArrUpstreamError,
    answer_within,
    time_left,
)

__all__ = [
    "ArrConfigError",
    "ArrError",
    "ArrKindMismatch",
    "ArrUpstreamError",
    "answer_within",
    "time_left",
]
