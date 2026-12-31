"""The states a title can show a person: what the page says about a movie or show."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

#: Item has every file present.
ACTION_IN_LIBRARY: Final = "in_library"
#: TV item has *some* episode files but not all aired episodes.
ACTION_PARTIAL: Final = "partial"
#: Item is currently being downloaded.
ACTION_DOWNLOADING: Final = "downloading"
#: Item is tracked but has no files and is not downloading.
ACTION_QUEUED: Final = "queued"
#: Item is in the queue, but will not come in without a person.
ACTION_NEEDS_ATTENTION: Final = "needs_attention"
#: Item is downloaded and held until there is room for it, which is on its way.
ACTION_WAITING_FOR_SPACE: Final = "waiting_for_space"

#: Why a file that is here does not play, in the words a card and an episode have room for.
UNPLAYED: Final = {
    "unlisted": "Not listed yet",
    "unset": "Plex isn’t set up",
    "away": "Can’t be played right now",
    "lost": "File can’t be found",
    "misfiled": "Filed as another show",
    # The disk has not answered, so nothing is said of the file.
    "unknown": "Can’t play yet",
}


def unplayed_words(why: str, kind: str) -> str:
    """``UNPLAYED``'s words for *why*, of a title of *kind* (``movie`` or ``tv``)."""
    return "Filed as another film" if (why, kind) == ("misfiled", "movie") else UNPLAYED[why]


#: The states of downloads, the most telling first: what really moves, then what needs a person,
#: then what only waits. A page has its own words for some of them, or none.
TELLING_ORDER: Final = (
    "downloading",
    "almost_ready",
    ACTION_NEEDS_ATTENTION,
    ACTION_WAITING_FOR_SPACE,
    "paused",
    ACTION_QUEUED,
    "searching",
    "asked",
    "stuck",
    "given_up",
    "coming",
    "ready",
)


def most_telling[S: str](states: Iterable[S]) -> S:
    """The one of *states* that tells of a title whose downloads are at them."""
    return min(states, key=TELLING_ORDER.index)
