"""Tests for the delete-root allowlist checks."""

from __future__ import annotations

import os

import pytest

from mediaman.services.infra import DeletionRefused, delete_tracked_files


def _remove(path, allowed_roots):
    """Remove *path* as the deletion pass removes a tracked file."""
    return delete_tracked_files([{"path": str(path), "size": 0}], allowed_roots=allowed_roots)


@pytest.mark.parametrize("root", ["/Users", "/Volumes", "/System", "/System/Volumes/Data"])
def test_mac_home_and_drive_folders_are_refused_as_roots(root):
    with pytest.raises(DeletionRefused, match="system / mount-root"):
        _remove(f"{root}/somefile", [root])


@pytest.mark.parametrize("root", ["/usr", "/bin", "/private/tmp"])
def test_another_case_of_a_denied_folder_is_refused(root):
    other_case = root.upper()
    try:
        same_folder = os.path.samefile(root, other_case)
    except OSError:
        same_folder = False
    if not same_folder:
        pytest.skip(f"{other_case} is not {root} on this filesystem")
    with pytest.raises(DeletionRefused, match="system / mount-root"):
        _remove(f"{other_case}/somefile", [other_case])


def test_a_folder_under_a_denied_folder_is_accepted(tmp_path):
    target = tmp_path / "movie.mkv"
    target.write_text("x")

    _remove(str(target), [str(tmp_path)])

    assert not target.exists()


def test_denied_folders_are_not_restatted_on_each_validation(tmp_path, monkeypatch):
    from mediaman.services.infra.storage import _delete_roots

    _delete_roots._forbidden_identities.cache_clear()
    _delete_roots._is_forbidden_root(tmp_path)  # warms the cache

    stated: list[str] = []
    real_stat = os.stat
    monkeypatch.setattr(
        os, "stat", lambda p, *a, **k: (stated.append(str(p)), real_stat(p, *a, **k))[1]
    )

    _delete_roots._is_forbidden_root(tmp_path)

    assert stated == [str(tmp_path)]


@pytest.mark.parametrize("bad", ["", "media/movies", "/"])
def test_a_refused_root_names_the_variable_that_sets_the_roots(bad):
    with pytest.raises(DeletionRefused) as refused:
        _remove("/media/movies/film", [bad])
    assert "MEDIAMAN_DELETE_ROOTS" in str(refused.value)
    assert "setting" not in str(refused.value)


def test_a_symlinked_root_names_the_variable_that_sets_the_roots(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    with pytest.raises(DeletionRefused) as refused:
        _remove(str(tmp_path / "link" / "film"), [str(tmp_path / "link")])
    assert "MEDIAMAN_DELETE_ROOTS" in str(refused.value)
    assert "setting" not in str(refused.value)
