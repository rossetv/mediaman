"""TypedDict shapes shared across the newsletter submodules."""

from __future__ import annotations

from typing import NotRequired, TypedDict


class EvictedNewsletterItem(TypedDict):
    """A title evicted in the last week; tmdb_id is None when the eviction recorded none."""

    title: str
    kind: str
    poster_url: str
    evicted_on: str
    media_type: str
    tmdb_id: int | None
    audit_id: int
    season_number: int | None
    # Added by the per-recipient render loop
    redownload_url: NotRequired[str]


class NewTitleItem(TypedDict):
    """A title that arrived in the library this week."""

    title: str
    media_type: str
    poster_url: str
    watch_url: str


class ComingItem(TypedDict):
    """A title not out yet that Radarr or Sonarr will download when it is."""

    title: str
    line: str
    when: str
    poster_url: str


class NewsletterRecItem(TypedDict):
    """A recommendation card; download_state is injected later by
    _annotate_rec_download_states. id is None on a person's own pick, which no link may name.
    """

    id: int | None
    title: str
    media_type: str
    category: str
    description: str | None
    reason: str | None
    poster_url: str | None
    tmdb_id: int | None
    rating: float | None
    rt_rating: str | None
    # Added by enrich stage
    download_state: NotRequired[str | None]
    # Added by per-recipient render loop
    download_url: NotRequired[str]


class StorageLine(TypedDict):
    """The mail's one storage line and its bar: sizes as words, parts as (name, percent, colour, class)."""

    free: str
    reclaimable: str
    total: str
    rword: str
    note: list[str]
    parts: list[tuple[str, float, str, str]]
