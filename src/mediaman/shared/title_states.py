"""The states a title can show a person: what the page says about a movie or show."""

from __future__ import annotations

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
