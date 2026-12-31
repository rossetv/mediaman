"""Tests for the delete-root allowlist checks."""

from __future__ import annotations

import errno
import os

import pytest

from mediaman.platform.storage import DeletionRefused, delete_tracked_files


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
    from mediaman.platform.storage import _delete_roots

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


def _dead(monkeypatch, root, *calls):
    """Every one of *calls* at or under *root* answers as a disk that is gone does."""

    def failing(real):
        def call(path, *args, **kwargs):
            if str(path) == str(root) or str(path).startswith(f"{root}{os.sep}"):
                raise OSError(errno.EIO, "Input/output error")
            return real(path, *args, **kwargs)

        return call

    for name in calls:
        monkeypatch.setattr(os, name, failing(getattr(os, name)))


@pytest.fixture
def two_disks(tmp_path):
    films = [tmp_path / disk / "film.mkv" for disk in ("Garage", "Shoebox")]
    for film in films:
        film.parent.mkdir()
        film.write_text("x")
    return films


# A pulled disk may still answer from memory what it can no longer open.
@pytest.mark.parametrize("calls", [("lstat", "stat", "open"), ("open",), ("lstat",)])
def test_a_disk_that_cannot_be_read_grants_nothing_and_stops_no_other(
    two_disks, monkeypatch, calls
):
    dead, alive = two_disks
    roots = [str(dead.parent), str(alive.parent)]
    _dead(monkeypatch, dead.parent, *calls)

    _remove(alive, roots)
    with pytest.raises(DeletionRefused):
        _remove(dead, roots)

    monkeypatch.undo()
    assert not alive.exists() and dead.exists()


def test_with_no_root_that_can_be_read_nothing_is_deleted(two_disks, monkeypatch):
    dead, _ = two_disks
    _dead(monkeypatch, dead.parent, "lstat")

    with pytest.raises(DeletionRefused, match="MEDIAMAN_DELETE_ROOTS"):
        _remove(dead, [str(dead.parent)])

    monkeypatch.undo()
    assert dead.exists()


@pytest.mark.parametrize("other", ["/", "media/movies", "link", "a file"])
def test_a_refused_entry_beside_a_dead_disk_still_refuses_all(
    two_disks, tmp_path, monkeypatch, other
):
    dead, alive = two_disks
    (tmp_path / "link").symlink_to(alive.parent)
    bad = {"link": str(tmp_path / "link"), "a file": str(alive)}.get(other, other)
    _dead(monkeypatch, dead.parent, "lstat", "open")

    with pytest.raises(DeletionRefused):
        _remove(alive, [str(dead.parent), str(alive.parent), bad])

    assert alive.exists()
