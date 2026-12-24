"""``MEDIAMAN_DELETE_ROOTS``: the folders mediaman may delete from."""

from __future__ import annotations

import logging

import pytest

from mediaman.platform.storage import (
    configured_delete_roots,
    path_safety,
    path_within_delete_roots,
)


@pytest.fixture(autouse=True)
def _nothing_said_yet(monkeypatch):
    monkeypatch.setattr(path_safety, "_said", False)


@pytest.fixture
def folders(tmp_path):
    films, shows = tmp_path / "films", tmp_path / "shows"
    films.mkdir()
    shows.mkdir()
    return str(films), str(shows)


def _may_delete(folder: str) -> bool:
    return path_within_delete_roots(f"{folder}/title.mkv", configured_delete_roots())


@pytest.mark.parametrize("value", [None, "", ":", "  "])
def test_an_empty_or_missing_value_allows_nothing(folders, monkeypatch, value):
    monkeypatch.delenv("MEDIAMAN_DELETE_ROOTS", raising=False)
    if value is not None:
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", value)

    assert configured_delete_roots() == []
    assert not _may_delete(folders[0])


def test_each_folder_between_colons_is_allowed_and_no_other(folders, tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", f" {folders[0]} : {folders[1]} :")

    assert configured_delete_roots() == list(folders)
    assert _may_delete(folders[0])
    assert _may_delete(folders[1])
    assert not _may_delete(str(tmp_path / "other"))


@pytest.mark.parametrize("bad", ["films", "/"])
def test_a_relative_folder_or_the_whole_disk_refuses_everything(folders, monkeypatch, bad):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", f"{folders[0]}:{bad}")

    assert not _may_delete(folders[0])


def test_a_comma_does_not_separate_folders(folders, monkeypatch):
    value = ",".join(folders)
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", value)

    assert configured_delete_roots() == [value]
    assert not _may_delete(folders[0])
    assert not _may_delete(folders[1])


def test_a_comma_is_logged_as_an_error_once(folders, monkeypatch, caplog):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", ",".join(folders))

    with caplog.at_level(logging.ERROR, logger="mediaman"):
        configured_delete_roots()
        configured_delete_roots()

    [message] = [r.getMessage() for r in caplog.records]
    assert "':'" in message and "','" in message


@pytest.mark.parametrize(("value", "level"), [(None, logging.INFO), (":", logging.ERROR)])
def test_that_nothing_may_be_deleted_is_said_once(monkeypatch, caplog, value, level):
    monkeypatch.delenv("MEDIAMAN_DELETE_ROOTS", raising=False)
    if value is not None:
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", value)

    with caplog.at_level(logging.INFO, logger="mediaman"):
        configured_delete_roots()
        configured_delete_roots()

    assert [r.levelno for r in caplog.records] == [level]
    assert "MEDIAMAN_DELETE_ROOTS" in caplog.records[0].getMessage()
