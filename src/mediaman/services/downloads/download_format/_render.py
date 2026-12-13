"""Rendering helpers: build_item, build_episode_summary, select_hero."""

from __future__ import annotations

from mediaman.services.downloads.download_format._classify import is_passing_hold
from mediaman.services.downloads.download_format._types import (
    WAITING_TO_IMPORT,
    DownloadItem,
    attention_hint,
    state_label,
)


def build_item(
    *,
    dl_id: str,
    title: str,
    media_type: str,
    poster_url: str,
    state: str,
    progress: int,
    eta: str,
    size_done: str,
    size_total: str,
    episodes: list[dict[str, object]] | None = None,
    episode_summary: str = "",
    release_label: str = "",
    has_pack: bool = False,
    search_count: int = 0,
    last_search_ts: float = 0.0,
    added_at: float = 0.0,
    searching_since: float = 0.0,
    search_hint: str = "",
    arr_link: str = "",
    arr_source: str = "",
    abandon_visible: bool = False,
    stuck_seasons: list[dict[str, int]] | None = None,
    arr_id: int = 0,
    kind: str = "",
    label: str = "",
    attention: str = "",
    retry_key: str = "",
    title_folder: str = "",
    attention_reasons: list[str] | None = None,
    minutes_left: int | None = None,
) -> DownloadItem:
    """Build a simplified download item for the API response.

    search_count and last_search_ts are set only for the searching state; added_at is
    the fallback before the first search (first 5 minutes, or after a restart).
    searching_since is when the current search began, 0 where that is not known.
    label is what to call it where its title does not tell it from another.
    attention is what Radarr or Sonarr says is wrong with one that needs attention.
    abandon_visible is a server-side threshold check so the frontend needs no logic.
    title_folder is the title's folder in Radarr or Sonarr, for the server alone.
    """
    if stuck_seasons is None:
        stuck_seasons = []
    item: DownloadItem = {
        "id": dl_id,
        "title": title,
        "media_type": media_type,
        "poster_url": poster_url,
        "state": state,
        "state_label": WAITING_TO_IMPORT
        if state == "almost_ready" and is_passing_hold(attention)
        else state_label(state),
        "progress": progress,
        "eta": eta,
        "minutes_left": minutes_left,
        "size_done": size_done,
        "size_total": size_total,
        "episodes": episodes,
        "episode_summary": episode_summary,
        "release_label": release_label,
        "has_pack": has_pack,
        "search_count": search_count,
        "last_search_ts": last_search_ts,
        "added_at": added_at,
        "searching_since": searching_since,
        "search_hint": search_hint,
        "arr_link": arr_link,
        "arr_source": arr_source,
        "abandon_visible": abandon_visible,
        "stuck_seasons": stuck_seasons,
        "arr_id": arr_id,
        "kind": kind,
        "label": label,
        "attention": attention if state == "needs_attention" else "",
        "attention_hint": attention_hint(arr_source, attention)
        if state == "needs_attention"
        else "",
    }
    if retry_key:
        item["retry_key"] = retry_key
    if title_folder:
        item["title_folder"] = title_folder
    if attention_reasons and state == "needs_attention":
        item["attention_reasons"] = attention_reasons
    return item


def build_episode_summary(episodes: list[dict[str, object]]) -> str:
    total = len(episodes)
    importing = sum(1 for e in episodes if e["state"] == "almost_ready")
    downloading = sum(1 for e in episodes if e["state"] == "downloading")
    queued = sum(1 for e in episodes if e["state"] == "queued")
    searching = sum(1 for e in episodes if e["state"] == "searching")
    held = sum(1 for e in episodes if e["state"] == "needs_attention")

    parts = []
    if importing:
        parts.append(f"{importing} episode{'s' if importing != 1 else ''} importing")
    if downloading:
        parts.append(f"{downloading} episode{'s' if downloading != 1 else ''} downloading")
    if queued:
        parts.append(f"{queued} queued")
    if searching:
        parts.append(f"{searching} searching")
    # Of all of them, the state pill beside it says as much.
    if held and held != total:
        parts.append(f"{held} need{'s' if held == 1 else ''} attention")
    return " · ".join(parts)


_HERO_STATE_PRIORITY: dict[str, int] = {
    "downloading": 0,
    "almost_ready": 1,
    "needs_attention": 2,
    "finding_copy": 3,
    "queued": 4,
    "searching": 5,
    "upcoming": 6,
}


# A download that is coming in: the top card stays on it while it is.
_ACTIVE = frozenset({"downloading", "almost_ready"})


def select_hero(
    items: list[dict[str, object]], kept: str = ""
) -> tuple[dict[str, object] | None, list[dict[str, object]]]:
    """Pick the hero item and return (hero, remaining_items).

    By state: downloading, almost_ready, needs_attention, finding_copy, queued, searching; within one, the oldest added
    first, then by title, so nothing moves while its state stands. The item of id *kept*, the
    last hero, stays the hero while it is downloading or almost ready.
    """
    if not items:
        return None, []

    def sort_key(item: dict[str, object]) -> tuple[int, float, str, str]:
        priority = _HERO_STATE_PRIORITY.get(str(item.get("state") or ""), 7)
        added_at = item.get("added_at")
        added = added_at if isinstance(added_at, int | float) else 0.0
        return (priority, added, str(item.get("title") or "").casefold(), str(item.get("id")))

    ranked = sorted(items, key=sort_key)
    stays = [i for i in ranked if kept and i.get("id") == kept and i.get("state") in _ACTIVE]
    hero = stays[0] if stays else ranked[0]
    return hero, [i for i in ranked if i is not hero]
