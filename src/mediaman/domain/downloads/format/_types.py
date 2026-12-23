"""TypedDict definitions for the download format package."""

from __future__ import annotations

from typing import Any, NotRequired, TypedDict

#: Canonical state → user-visible label map. Single source of truth shared by
#: Jinja templates (via ``state_label`` field on the rendered item) and the
#: poll-loop JS (via the same field on the JSON response). Order matters
#: only as documentation; lookup is by key.
DOWNLOAD_STATE_LABELS: dict[str, str] = {
    "searching": "Looking for a copy",
    "queued": "Queued",
    # Read by viewers too, who are not told which program downloads.
    "paused": "On hold",
    "downloading": "Downloading",
    "almost_ready": "Almost ready",
    "needs_attention": "Needs attention",
    "ready": "Ready to watch",
    "upcoming": "",
}


def state_label(state: str) -> str:
    return DOWNLOAD_STATE_LABELS.get(state, state)


#: A title searched for this long offers to be abandoned.
ABANDON_BUTTON_VISIBLE_AFTER_SECONDS = 10 * 3600


class DownloadItem(TypedDict):
    id: str
    title: str
    media_type: str
    poster_url: str
    state: str
    state_label: str
    progress: int
    eta: str
    # The time left of one downloading, in whole minutes (0 under a minute); None when not known.
    minutes_left: int | None
    size_done: str
    size_total: str
    # rationale: ``episodes`` is a free-shape display dict with keys (label, title, state,
    # progress, is_pack_episode, season) that tests build in part.
    episodes: list[dict[str, Any]] | None
    episode_summary: str
    release_label: str
    has_pack: bool
    search_count: int
    last_search_ts: float
    added_at: float
    searching_since: float
    search_hint: str
    abandon_visible: bool
    stuck_seasons: list[dict[str, int]]
    kind: str
    label: str
    # Of one that needs attention, for an admin alone: what is wrong with it.
    attention: str
    # Of one that waits for room on its disk, for an admin alone: how much, and on which disk.
    attention_hint: str
    # Of one that is ready with episodes stopped: how many are, for people to read.
    ready_note: NotRequired[str]
    # Of one searched for whose find waits for an admin to say whether it is the title's: which
    # it is, and why.
    asks: NotRequired[str]
    # The same of a release found that room is made for only once an admin says that it is the
    # title's.
    offers: NotRequired[str]
    # What an admin can do about one that needs attention.
    stopped: NotRequired[str]
    # Of one searched for: whether a search of it runs, or a person waits for one.
    looking: NotRequired[bool]
    # Of one that waits for room on its disk, or has room made for it: "waiting" or "making_room".
    # It is told as importing.
    space: NotRequired[str]
    # Of one the engine holds for want of room: another copy of it may be asked for, or it stopped.
    held_for_room: NotRequired[bool]
    # Of one that is here and nobody can play: the ``note`` and ``badge`` its title's page gives.
    unplayable: NotRequired[dict[str, str]]
