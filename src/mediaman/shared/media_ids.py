"""Helpers for the ids mediaman gives to downloads."""

from __future__ import annotations


def is_film_id(dl_id: str, title: str) -> bool:
    """Whether *dl_id* is a ``film_id`` of *title*."""
    number = dl_id.removeprefix(f"radarr:{title}#")
    return number != dl_id and number.isdecimal()


def film_tmdb_id(dl_id: str, title: str) -> int | None:
    """The TMDB id in a ``film_id`` of *title*, or None when *dl_id* is not one."""
    return int(dl_id.rpartition("#")[2]) if is_film_id(dl_id, title) else None
