"""Helpers that left the arr package stay importable from their old paths, as the same objects."""

from __future__ import annotations


def test_old_build_path_resolves_to_the_new_builders():
    from mediaman.domain.acquisition import build as old
    from mediaman.domain.downloads import build as nzb
    from mediaman.domain.library.metadata import build as plex

    assert old.build_plex_from_db is plex.build_plex_from_db
    assert old.build_nzbget_from_db is nzb.build_nzbget_from_db


def test_old_transport_path_resolves_to_the_shared_deadline():
    from mediaman.domain.acquisition import _transport as old
    from mediaman.shared import deadline

    for name in ("answer_within", "time_left", "_time_left", "_deadline", "_due"):
        assert getattr(old, name) is getattr(deadline, name)


def test_old_room_path_resolves_to_the_eviction_room():
    from mediaman.domain.acquisition import _room as old
    from mediaman.domain.eviction import room

    assert old.available_on is room.available_on
    assert old.plex_sessions is room.plex_sessions


def test_old_fetcher_base_path_resolves_to_the_shared_id_helper():
    from mediaman.domain.acquisition.fetcher import _base as old
    from mediaman.shared import media_ids

    assert old.is_film_id is media_ids.is_film_id
