"""format package — pure format and parsing helpers.

All public symbols are re-exported from this ``__init__`` so imports such as
``from mediaman.domain.downloads.format import build_item`` work.
"""

from __future__ import annotations

from mediaman.domain.downloads.format._parsing import (
    format_relative_time,
    normalise_for_match,
    parse_clean_title,
)
from mediaman.domain.downloads.format._render import (
    build_episode_summary,
    build_item,
    select_hero,
)
from mediaman.domain.downloads.format._types import DownloadItem

__all__ = [
    # Types
    "DownloadItem",
    "build_episode_summary",
    # Rendering
    "build_item",
    "format_relative_time",
    "normalise_for_match",
    # Parsing
    "parse_clean_title",
    "select_hero",
]
