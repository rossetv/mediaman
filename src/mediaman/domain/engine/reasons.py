"""Why a download is held or failed, as a person reads it.

The store keeps the engine's own words, some of which it matches to try a held download again,
so they are turned into plain ones only where a person reads them. A reason not known here is
one already written for people, and is shown as it is.
"""

from __future__ import annotations

import errno
import re

from mediaman.domain.engine.api import NO_ROOM
from mediaman.domain.engine.state import LIKE_ANOTHERS, MAYBE_OTHER_SHOW, OTHER_SHOW

_BROKEN = "The file is broken or not a video"
_NO_ROOT = "No library folder is set for this title"
_UNFETCHED = "The download couldn’t be fetched from the indexer"

_WHOLE = {
    "the download holds no video to import": "The download has no video in it",
    "the download holds no readable video": _BROKEN,
    "no file's runtime could be read": "The file couldn’t be read. It may be broken or not a video",
    "the download's file was cut short as the disk was full": (
        "The file was cut short: NZBGet’s disk was full"
    ),
    "the download holds nothing to import": "The download has nothing to add to the library",
    "NZBGet did not unpack this download": "NZBGet didn’t unpack the download",
    "the title has no root folder to import into": _NO_ROOT,
    "no file of the download was planned": "No file in the download could be added",
    "the grab names no movie": "mediaman couldn’t tell which film the file is",
    "the download client no longer lists the download and its folder was not found": (
        "The download disappeared from NZBGet and its files weren’t found"
    ),
    "the download was removed from the download client before it was imported": (
        "The download was removed from NZBGet before it could be added"
    ),
    "the download finished with a warning": "NZBGet finished the download with a warning",
    "the client gave no folder for the download": "NZBGet didn’t say where it put the download",
    "the download client did not take it in time": "NZBGet didn’t accept the download in time",
    "the download client refused it": "NZBGet refused the download",
    "too many grabs wait for the download client": "Too many downloads are waiting for NZBGet",
    "the engine stopped before the download client took it": (
        "mediaman restarted before NZBGet got the download"
    ),
    "the title was evicted": "The title was removed from the library",
    LIKE_ANOTHERS: "Too many copies like it were, or may be, another show’s",
}

#: By how the reason starts.
_STARTS = (
    ("the download cannot be read", "mediaman can’t read the download’s folder"),
    ("the download is not at ", "The downloaded files aren’t where NZBGet said"),
    ("the download's folder is unusable", "mediaman can’t use the download’s folder"),
    ("no place in the library for ", "mediaman couldn’t tell where the file goes"),
    ("another file is already at ", "Another file is already where this one goes"),
    ("the folder for ", "The library folder couldn’t be made"),
    ("the placed file is gone", "The new file disappeared from the library"),
    ("the episodes of ", "mediaman couldn’t tell which episodes the file holds"),
    ("no_room: ", NO_ROOM),
    ("verify_failed: ", "The copy in the library didn’t match the download"),
    ("permission_denied: ", "mediaman isn’t allowed to write to the library folder"),
    ("target_exists: ", "Another file is already where this one goes"),
    ("source_vanished: ", "The downloaded file disappeared"),
    ("not_a_file: ", "What was downloaded isn’t a file"),
    ("target_folder_missing: ", "The library folder is missing"),
    ("io_error: ", "The disk reported an error"),
)

#: What NZBGet says went wrong, the most telling first.
_CLIENT = (
    (r"unpack PASSWORD", "The download is password protected"),
    (r"disk full|unpack SPACE", "The download disk is full"),
    (r"marked bad|deleted BAD", "The download was marked as bad"),
    (r"deleted DUPE", "NZBGet skipped it as a duplicate"),
    (r"deleted COPY", "NZBGet skipped it: it had downloaded the same file before"),
    (r"deleted GOOD", "NZBGet skipped it: it already has a good copy"),
    (r"deleted SCAN", "NZBGet couldn’t read the download’s file list"),
    (r"par FAILURE", "The download is broken and couldn’t be repaired"),
    (r"par [A-Z_]+", "The download is broken and wasn’t repaired"),
    (r"unpack [A-Z_]+", "The download is broken and couldn’t be unpacked"),
    (r"deleted HEALTH", "Too much of the download is missing from the server"),
    (r"health [A-Z]+", "Part of the download is missing from the server"),
    (r"move [A-Z_]+", "NZBGet couldn’t move the finished download"),
    (r"script [A-Z_]+", "NZBGet’s post-processing script failed"),
    (r"deleted [A-Z_]+", "NZBGet deleted the download"),
)
_CLIENT_PART = re.compile("|".join(pattern for pattern, _ in _CLIENT))
_GONE = ("the release is gone", "did not serve an NZB", "is not configured")
_NOT_HANDED_OVER = ("failed", "rate limited", "daily grab limit", "no time left", "redirected to")
#: An OSError as text carries the path and the file's name, so only its number is read.
_OS_ERROR = re.compile(r"\[Errno (\d+)\] ")
_OS_WORDS = {
    errno.ENOSPC: "The library disk is full",
    errno.EACCES: "mediaman isn’t allowed to write to the library folder",
    errno.EPERM: "mediaman isn’t allowed to write to the library folder",
    errno.EROFS: "The library disk is read-only",
    errno.ENOENT: "A file or folder the import needed disappeared",
}
#: An indexer's request that got no answer; reasons kept from before give it the status 0.
_UNANSWERED = re.compile(r"(?:HTTP 0|no answer) from the indexer(?: \([a-z ]+\))?")
_CLASS_NAME = re.compile(r"[A-Za-z_]*(?:Error|Exception|Timeout|Failed|Disconnected)")


def plain_reason(reason: str) -> str:
    """*reason*, as the store keeps it, in words for a person."""
    if words := _WHOLE.get(reason):
        return words
    for start, words in _STARTS:
        if reason.startswith(start):
            return words
    if found := _OS_ERROR.match(reason):
        return _OS_WORDS.get(int(found[1]), "The disk reported an error")
    if reason.startswith(OTHER_SHOW):
        return f"This is {reason.removeprefix(OTHER_SHOW)}"
    if reason.startswith(MAYBE_OTHER_SHOW):
        return f"This may be another title: {reason.removeprefix(MAYBE_OTHER_SHOW)}"
    if reason.startswith("the root folder ") and reason.endswith(" is not mounted"):
        folder = reason.removeprefix("the root folder ").removesuffix(" is not mounted")
        return f"The library folder {folder} isn’t connected"
    if reason.startswith("the root folder ") and reason.endswith(" cannot be marked as a library"):
        folder = reason.removeprefix("the root folder ")
        folder = folder.removesuffix(" cannot be marked as a library")
        return f"mediaman can’t write to the library folder {folder}"
    if reason.endswith(" was not imported"):
        return "One of the files couldn’t be added to the library"
    if all(_CLIENT_PART.fullmatch(part) for part in reason.split("; ")):
        return next(words for pattern, words in _CLIENT if re.search(pattern, reason))
    # What a fetch of the release itself ended with: the indexer's name and what it did.
    if any(part in reason for part in _GONE):
        return "The indexer no longer offers this release"
    if ": " in reason and any(part in reason for part in _NOT_HANDED_OVER):
        return _UNFETCHED
    if _CLASS_NAME.fullmatch(reason):
        return _UNFETCHED
    return _UNANSWERED.sub("its site did not answer", reason)
