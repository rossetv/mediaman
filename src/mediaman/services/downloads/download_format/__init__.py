"""download_format package — pure format, parse, and classification helpers.

All public symbols are re-exported from this ``__init__`` so imports such as
``from mediaman.services.downloads.download_format import build_item`` work.
"""

from __future__ import annotations

from mediaman.services.downloads.download_format._classify import (
    attention_reason,
    classify_movie_upcoming,
    classify_series_upcoming,
    compute_movie_released_at,
    compute_series_released_at,
    extract_poster_url,
    map_arr_status,
    map_episode_state,
    map_queue_state,
    map_state,
    next_movie_release,
    queue_attention,
    queue_attentions,
)
from mediaman.services.downloads.download_format._parsing import (
    eta_minutes,
    format_episode_label,
    format_eta,
    format_relative_time,
    looks_like_series_nzb,
    normalise_for_match,
    parse_clean_title,
)
from mediaman.services.downloads.download_format._render import (
    build_episode_summary,
    build_item,
    select_hero,
)
from mediaman.services.downloads.download_format._space import mark_space
from mediaman.services.downloads.download_format._types import DownloadItem

__all__ = [
    # Types
    "DownloadItem",
    "attention_reason",
    "build_episode_summary",
    # Rendering
    "build_item",
    "classify_movie_upcoming",
    "classify_series_upcoming",
    "compute_movie_released_at",
    "compute_series_released_at",
    # Classification
    "eta_minutes",
    "extract_poster_url",
    "format_episode_label",
    "format_eta",
    "format_relative_time",
    "looks_like_series_nzb",
    "map_arr_status",
    "map_episode_state",
    "map_queue_state",
    "map_state",
    "mark_space",
    "next_movie_release",
    "normalise_for_match",
    # Parsing
    "parse_clean_title",
    "queue_attention",
    "queue_attentions",
    "select_hero",
]
