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
    "paused": "Paused in NZBGet",
    "downloading": "Downloading",
    "almost_ready": "Almost ready",
    "needs_attention": "Needs attention",
    "finding_copy": "Finding another copy",
    "ready": "Ready to watch",
    "upcoming": "",
}


def state_label(state: str) -> str:
    return DOWNLOAD_STATE_LABELS.get(state, state)


WAITING_TO_IMPORT = "Waiting to import"

#: A title searched for this long offers to be abandoned.
ABANDON_BUTTON_VISIBLE_AFTER_SECONDS = 10 * 3600


# What NZBGet's own pause of everything it holds is told as, in place of one download's pause.
QUEUE_PAUSED = "NZBGet is paused"

# What an admin does about a fault of the service's own setup, by the words that name it.
_SETUP_FIXES = (
    (
        ("remote path mapping", "not a valid local path", "path does not exist"),
        "Check the remote path mapping in {source}: Settings → Download Clients",
    ),
    (
        ("permission", "access to the path", "not accessible"),
        "Give {source} access to the download folder",
    ),
    (("root folder missing",), "Add the root folder back in {source}: Settings → Media Management"),
    (("not enough free space",), "Free up disk space; {source} imports it by itself then"),
    (
        (
            "can't reach the download client",
            "can’t reach the download client",
            "download client is unavailable",
        ),
        "Check the download client in {source}: Settings → Download Clients",
    ),
)


def attention_hint(source: str, reason: str = "") -> str:
    """Where and how an admin deals with a download that needs attention."""
    lower = reason.lower()
    if "contains all episodes" in lower:
        return f"Import it by hand in {source or 'Sonarr'}: Activity → Queue → Manual Import"
    for words, fix in _SETUP_FIXES:
        if any(w in lower for w in words):
            return fix.format(source=source or "Radarr or Sonarr")
    return f"Fix it in {source or 'Radarr or Sonarr'}: Activity → Queue"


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
    # rationale: ``episodes`` is a free-shape display dict built by
    # ``build_episode_dicts`` with keys (label, title, state, progress,
    # is_pack_episode) whose presence and value types vary per row (e.g.
    # ``is_pack_episode`` is optional, ``progress`` is ``int | float``).
    # A TypedDict here would either be ``total=False`` (no tighter than
    # the current shape) or fail every test that builds a partial entry.
    episodes: list[dict[str, Any]] | None
    episode_summary: str
    release_label: str
    has_pack: bool
    search_count: int
    last_search_ts: float
    added_at: float
    searching_since: float
    search_hint: str
    arr_link: str
    arr_source: str
    abandon_visible: bool
    stuck_seasons: list[dict[str, int]]
    arr_id: int
    kind: str
    label: str
    # Of one that needs attention, for an admin alone: what Radarr or Sonarr says is wrong,
    # and where to deal with it.
    attention: str
    attention_hint: str
    # Of one that needs attention, on the status poll alone: whether mediaman will look for
    # another copy unasked.
    retrying: NotRequired[bool]
    # What mediaman is doing about it, in a few words; "" when it leaves it for an admin.
    fixing: NotRequired[str]
    # That mediaman stopped replacing it, as the same fault kept coming back; "" while it tries.
    stopped: NotRequired[str]
    # Of one paused in NZBGet: NZBGet's ids of its downloads that an admin may resume.
    paused_ids: NotRequired[list[int]]
    # How the retry bookkeeping keys it, where it is one of Radarr's or Sonarr's, for the server
    # alone: the season's number is left off a show's.
    retry_key: NotRequired[str]
    # The title's own folder in Radarr or Sonarr, where its imports land, for the server alone:
    # whether room is made for one held for space is told by it.
    title_folder: NotRequired[str]
    # Of a show that needs attention, what each of its stuck episodes says is wrong, for the
    # server alone.
    attention_reasons: NotRequired[list[str]]
    # Of one that waits for room on its disk, or has room made for it: "waiting" or "making_room".
    # It is told as importing, and an admin's attention_hint says how much room, and where.
    space: NotRequired[str]
    # Of a show Sonarr has as not monitored, which it will not download by itself.
    unmonitored: NotRequired[bool]
