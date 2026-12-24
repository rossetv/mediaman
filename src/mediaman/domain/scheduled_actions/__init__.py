"""What the ``scheduled_actions`` table's users share: how a chosen keep duration is stored."""

from __future__ import annotations

from mediaman.domain.scheduled_actions._types import KeepDecision, resolve_keep_decision

__all__ = [
    "KeepDecision",
    "resolve_keep_decision",
]
