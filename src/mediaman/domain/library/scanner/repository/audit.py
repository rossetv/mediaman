"""The shape of an audit_log row, and the actions a filter's name stands for."""

from __future__ import annotations

from dataclasses import dataclass

# Action names that target a show row rather than a media_items row.
# Pinning the JOIN to specific action names keeps a hypothetical Plex
# rating-key collision from surfacing a movie title against a show-action row.
SHOW_ACTIONS: tuple[str, ...] = ("kept_show", "removed_show_keep")

# Maps UI filter labels to the set of DB action names they match.
# ``kept``, ``unkept`` and ``delete_failed`` each expand to multi-action IN
# clauses so the synthetic UI label matches every DB action it stands for.
_FILTER_MAP: dict[str, tuple[str, ...]] = {
    "kept": ("protected", "protected_forever", "kept", "kept_show", "snoozed"),
    "unkept": ("unprotected", "unkept", "removed_show_keep"),
    "scheduled": ("scheduled_deletion",),
    "delete_failed": ("delete_failed", "delete_failed_permanent"),
}


@dataclass(frozen=True, slots=True)
class AuditRow:
    """One audit-log row joined with its media/show title columns."""

    id: int
    media_item_id: str
    action: str
    detail: str | None
    space_reclaimed_bytes: int | None
    created_at: str
    mi_title: str | None
    plex_rating_key: str | None
    ks_title: str | None
    actor: str | None = None
