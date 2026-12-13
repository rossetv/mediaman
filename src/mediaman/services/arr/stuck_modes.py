"""Why a Radarr or Sonarr queue record is stuck, read from what the service says of it.

Each record is given one mode, which says how mediaman resolves it: renamed in place where its
files want an extension, imported by hand where the service matched it by id alone, removed with
its release blocklisted and searched for again otherwise. One held by the service's own setup, or
by a hold that passes by itself, or by a download client the service cannot reach, is waited for,
as is one paused, which a person most often paused on purpose. One held for lack of space
waits too where the evictor makes room for it; elsewhere it is the setup's to mend.
"""

from __future__ import annotations

from datetime import timedelta

from mediaman.services.downloads.download_format._classify import (
    SETUP_PROBLEMS,
    is_passing_hold,
    not_the_release,
)

# Nothing is wrong, or nothing mediaman may do mends it: it is waited for.
HEALTHY = ""
WAITING = "waiting"
SETUP = "setup"
# Its files want an extension: obfuscated releases often come with none.
NO_FILES = "no_files"
SAMPLE = "sample"
# The service found its show or film through the grab alone, or not at all.
WRONG_MATCH = "wrong_match"
MULTI_SEASON = "multi_season"
# The service will not import it over the file the title has: it is no better.
NOT_UPGRADE = "not_upgrade"
FAILED = "failed"
STALLED = "stalled"
PAUSED = "paused"
OTHER = "other"

# Those mended by another copy, or in place first where they can be.
ACTIONABLE = frozenset(
    {NO_FILES, SAMPLE, WRONG_MATCH, MULTI_SEASON, NOT_UPGRADE, FAILED, STALLED, OTHER}
)

_HELD_BACK = frozenset({"importpending", "importblocked", "failedpending", "failed"})
_NO_FILES = ("no files found are eligible", "no video files")
_WRONG_MATCH = (
    "matched to series by id",
    "matched to movie by id",
    "matched by id",
    "unknown series",
    "unknown movie",
    "title mismatch",
)

# How long a copy is left stuck before the next one is looked for, by the copies tried before.
BACKOFF = (timedelta(hours=1), timedelta(hours=3), timedelta(hours=12))
DAILY = timedelta(days=1)
# A stalled download may yet go on: it is given longer before it is replaced.
UNFINISHED_FOR = timedelta(hours=6)


def wait_for(tries: int, mode: str = "") -> timedelta:
    """How long a stuck copy is left before it is replaced, after *tries* copies before it."""
    wait = BACKOFF[tries] if 0 <= tries < len(BACKOFF) else DAILY
    return max(wait, UNFINISHED_FOR) if mode == STALLED else wait


_NO_SPACE = "not enough free space"


def held_for_space(reason: str) -> bool:
    """Whether *reason* says the import waits for room and nothing else of the setup is wrong."""
    lower = reason.lower()
    return _NO_SPACE in lower and not any(p in lower for p in SETUP_PROBLEMS if p != _NO_SPACE)


def reason_mode(reason: str, *, room_made: bool = False) -> str:
    """The mode of a record held back for *reason*, as ``attention_reason`` gives it.

    With *room_made*, eviction is on, so one held for space alone waits for the room it makes.
    """
    lower = " ".join(reason.lower().split())
    if is_passing_hold(reason) or (room_made and held_for_space(reason)):
        return WAITING
    if "contains all episodes" in lower:
        return MULTI_SEASON
    if not_the_release(reason):
        return SETUP
    if any(words in lower for words in _NO_FILES):
        return NO_FILES
    if lower.strip(" .") == "sample" or "is a sample" in lower:
        return SAMPLE
    if any(words in lower for words in _WRONG_MATCH):
        return WRONG_MATCH
    # "Not an upgrade for existing movie file(s)", "Not a Custom Format upgrade for existing ...".
    if lower.startswith("not a") and "upgrade" in lower:
        return NOT_UPGRADE
    return OTHER


def classify(
    status: str, tracked_state: str, tracked_status: str, reason: str, *, room_made: bool = False
) -> str:
    """The mode of a queue record by its status, its trackedDownloadState and
    trackedDownloadStatus, and the *reason* the service gives; *room_made* as reason_mode."""
    lower, tracked = status.lower(), tracked_state.lower()
    warned = tracked_status.lower() in ("warning", "error")
    if lower == "downloadclientunavailable":
        return WAITING
    if warned and tracked in _HELD_BACK:
        mode = reason_mode(reason, room_made=room_made)
        if tracked in ("failed", "failedpending") and mode in (OTHER, NO_FILES):
            return FAILED
        return mode
    if warned and tracked == "downloading" and "stalled" in reason.lower():
        return STALLED
    if lower == "paused":
        return PAUSED
    return HEALTHY
