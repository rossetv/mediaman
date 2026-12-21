"""Deleting a profile and removing a root folder are refused while something uses them."""

from __future__ import annotations

import pytest

from mediaman.domain.engine import config_store as cs
from mediaman.domain.engine.library import store

NOW = "2026-01-01T12:00:00+00:00"
LADDER = {"sd": 1, "hd": 2, "uhd": 3}


def _profile(conn):
    return cs.add_profile(
        conn, name="Std", kind="tv", min_quality="sd", cutoff_quality="hd", max_quality="uhd",
        rank=LADDER.get,
    )  # fmt: skip


def test_an_unused_profile_is_deleted(conn):
    pid = _profile(conn)
    cs.delete_profile(conn, pid)
    assert cs.get_profile(conn, pid) is None


def test_a_missing_profile_is_a_key_error(conn):
    with pytest.raises(KeyError):
        cs.delete_profile(conn, 99)


def test_a_profile_a_library_uses_is_kept(conn):
    pid = _profile(conn)
    cs.set_library_settings(conn, "1", kind="tv", profile_id=pid)
    with pytest.raises(cs.ProfileInUse):
        cs.delete_profile(conn, pid)
    assert cs.get_profile(conn, pid) is not None


def test_a_profile_a_title_uses_is_kept(conn):
    pid = _profile(conn)
    store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW, profile_id=pid)
    with pytest.raises(cs.ProfileInUse):
        cs.delete_profile(conn, pid)


def test_an_unused_root_folder_is_removed(conn):
    root = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    store.remove_root_folder(conn, root)
    assert store.list_root_folders(conn) == []


def test_a_root_folder_a_library_uses_is_kept(conn):
    root = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    cs.set_library_settings(conn, "1", kind="tv", root_folder_id=root)
    with pytest.raises(store.RootFolderInUse):
        store.remove_root_folder(conn, root)
    assert len(store.list_root_folders(conn)) == 1


def test_a_root_folder_a_title_uses_is_kept(conn):
    root = store.add_root_folder(conn, "tv", "/media/tv", NOW)
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    store.set_title_path(conn, "series", series, root, "Example Show")
    with pytest.raises(store.RootFolderInUse):
        store.remove_root_folder(conn, root)


def test_a_missing_root_folder_is_a_lookup_error(conn):
    with pytest.raises(LookupError):
        store.remove_root_folder(conn, 99)
