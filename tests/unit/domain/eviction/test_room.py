"""What a library disk has Available for an import or a copy, read from the real disk readings."""

from __future__ import annotations

import json
import shutil
from collections import namedtuple
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.eviction import disks as disks_module
from mediaman.domain.eviction import room as _room
from tests.helpers.factories import insert_media_item

GB = 2**30
_Usage = namedtuple("_Usage", "total used free")


@pytest.fixture
def library(conn, tmp_path, monkeypatch):
    """A library folder holding one 10 GB film nobody watches, on a 1000 GB disk with 100 GB free."""
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    for reads in (disks_module._reads, disks_module._usage_reads):
        reads.reset()
    folder = tmp_path / "movies"
    folder.mkdir()
    (folder / "film.mkv").write_bytes(b"x")
    real = shutil.disk_usage
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda p: (
            _Usage(1000 * GB, 900 * GB, 100 * GB) if str(p).startswith(str(folder)) else real(p)
        ),
    )
    monkeypatch.setattr(_room, "plex_sessions", lambda *_: [])
    for key, value in (
        ("plex_libraries", ["1"]),
        ("disk_thresholds", {"1": {"path": str(folder), "threshold": 90}}),
        ("eviction_mode", "on"),
    ):
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, 'x')",
            (key, json.dumps(value)),
        )
    added = (datetime.now(UTC) - timedelta(days=400)).isoformat()
    insert_media_item(
        conn,
        id="film",
        plex_rating_key="film",
        title="film",
        added_at=added,
        file_path=str(folder / "film.mkv"),
        file_size_bytes=10 * GB,
    )
    conn.commit()
    yield str(folder)
    for reads in (disks_module._reads, disks_module._usage_reads):
        reads.reset()


def _mode(conn, mode):
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES ('eviction_mode', ?, 'x')",
        (json.dumps(mode),),
    )


def test_available_is_free_above_the_kept_amount_plus_what_would_be_made(conn, library):
    assert _room.available_on(conn, "k", [library + "/Some Film"]) == (100 - 20 + 10) * GB


def test_with_plex_unreadable_no_room_to_be_made_is_counted(conn, library, monkeypatch):
    def down(*_):
        raise OSError("plex is down")

    monkeypatch.setattr(_room, "plex_sessions", down)

    # The evictor removes nothing while Plex cannot say what plays: the caller reads free space.
    assert _room.available_on(conn, "k", [library]) is None


def test_a_service_path_mediaman_does_not_know_is_found_by_the_disk_it_reads_alike(conn, library):
    assert _room.available_on(conn, "k", ["/movies"]) is None
    got = _room.available_on(conn, "k", ["/movies"], reading=(1000 * GB, 100 * GB))
    assert got == (100 - 20 + 10) * GB


@pytest.mark.parametrize("mode", ["trial", "off"])
def test_when_eviction_is_not_on_the_caller_reads_the_whole_free_space(conn, library, mode):
    _mode(conn, mode)

    assert _room.available_on(conn, "k", [library]) is None
