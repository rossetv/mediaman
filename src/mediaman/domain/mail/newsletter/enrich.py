"""Download state of the recommendation cards embedded in the newsletter."""

from __future__ import annotations

import sqlite3

from mediaman.domain.library import catalog

from ._types import NewsletterRecItem


def _annotate_rec_download_states(
    rec_items: list[NewsletterRecItem],
    conn: sqlite3.Connection,
    secret_key: str,
) -> None:
    """Annotate recommendation items in place with their download state (in_library, partial,
    downloading, needs_attention or queued); items without tmdb_id are skipped.
    """
    view = catalog.held_arr_view()
    for item in rec_items:
        tmdb_id = item.get("tmdb_id")
        if not tmdb_id:
            continue
        state, _pct = view.state(item.get("media_type") or "movie", tmdb_id)
        if state is not None:
            item["download_state"] = state
