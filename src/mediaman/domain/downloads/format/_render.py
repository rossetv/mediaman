"""Rendering helpers: build_item, select_hero."""

from __future__ import annotations

from mediaman.domain.downloads.format._types import DownloadItem, state_label


def build_item(
    *,
    dl_id: str,
    title: str,
    media_type: str,
    poster_url: str,
    state: str,
    progress: int,
    size_total: str,
    episodes: list[dict[str, object]] | None = None,
    search_count: int = 0,
    added_at: float = 0.0,
    searching_since: float = 0.0,
    search_hint: str = "",
    abandon_visible: bool = False,
    stuck_seasons: list[dict[str, int]] | None = None,
    kind: str = "",
    label: str = "",
    attention: str = "",
    minutes_left: int | None = None,
) -> DownloadItem:
    """Build a simplified download item for the API response.

    search_count is set only for the searching state; added_at is the fallback before
    the first search (first 5 minutes, or after a restart).
    searching_since is when the current search began, 0 where that is not known.
    label is what to call it where its title does not tell it from another.
    abandon_visible is a server-side threshold check so the frontend needs no logic.
    """
    if stuck_seasons is None:
        stuck_seasons = []
    item: DownloadItem = {
        "id": dl_id,
        "title": title,
        "media_type": media_type,
        "poster_url": poster_url,
        "state": state,
        "state_label": state_label(state),
        "progress": progress,
        "minutes_left": minutes_left,
        "size_total": size_total,
        "episodes": episodes,
        "search_count": search_count,
        "added_at": added_at,
        "searching_since": searching_since,
        "search_hint": search_hint,
        "abandon_visible": abandon_visible,
        "stuck_seasons": stuck_seasons,
        "kind": kind,
        "label": label,
        "attention": attention if state == "needs_attention" else "",
        "attention_hint": "",
    }
    return item


_HERO_STATE_PRIORITY: dict[str, int] = {
    "downloading": 0,
    "almost_ready": 1,
    "needs_attention": 2,
    "queued": 3,
    "searching": 4,
    "upcoming": 5,
}


# A download that is coming in: the top card stays on it while it is.
_ACTIVE = frozenset({"downloading", "almost_ready"})


def select_hero(
    items: list[dict[str, object]], kept: str = ""
) -> tuple[dict[str, object] | None, list[dict[str, object]]]:
    """Pick the hero item and return (hero, remaining_items).

    By state: downloading, almost_ready, needs_attention, queued, searching; within one, the
    oldest added first, then by title, so nothing moves while its state stands. The item of id *kept*, the
    last hero, stays the hero while it is downloading or almost ready.
    """
    if not items:
        return None, []

    def sort_key(item: dict[str, object]) -> tuple[int, float, str, str]:
        priority = _HERO_STATE_PRIORITY.get(str(item.get("state") or ""), 6)
        added_at = item.get("added_at")
        added = added_at if isinstance(added_at, int | float) else 0.0
        return (priority, added, str(item.get("title") or "").casefold(), str(item.get("id")))

    ranked = sorted(items, key=sort_key)
    stays = [i for i in ranked if kept and i.get("id") == kept and i.get("state") in _ACTIVE]
    hero = stays[0] if stays else ranked[0]
    return hero, [i for i in ranked if i is not hero]
