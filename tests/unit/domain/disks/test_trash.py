"""Plex's trash is emptied only where no title can be lost with it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mediaman.domain.disks import trash
from mediaman.domain.engine import state
from mediaman.domain.engine.library import store
from mediaman.domain.library.metadata.plex import PlexClient
from tests.helpers.fake_plex import SERVER, TOKEN, FakeMediaPlex

NOW = "2026-03-01T12:00:00+00:00"
EMPTIED = ("PUT", f"{SERVER}/library/sections/1/emptyTrash")
FILM = "Night Ferry (2019)"


@pytest.fixture
def plex(monkeypatch) -> FakeMediaPlex:
    return FakeMediaPlex().install(monkeypatch)


@pytest.fixture
def client(plex) -> PlexClient:
    return PlexClient(SERVER, TOKEN)


@pytest.fixture
def films(conn, plex, tmp_path) -> list[Path]:
    """The films folder of two shared disks, both in one Plex library."""
    folders = []
    for name in ("Media", "Archive"):
        folder = tmp_path / name / "films"
        folder.mkdir(parents=True)
        (folder / ".mediaman-root").write_text("x")
        root = store.add_root_folder(conn, "movie", str(folder), NOW)
        disk = conn.execute(
            "INSERT INTO engine_disks (name, path, shared, added_at) VALUES (?, ?, 1, ?)",
            (name, str(folder.parent), NOW),
        ).lastrowid
        conn.execute("UPDATE engine_root_folders SET disk_id = ? WHERE id = ?", (disk, root))
        folders.append(folder)
    conn.commit()
    plex.add_section("1", "movie", folders)
    return folders


def _emptied(plex) -> int:
    return plex.paths().count(EMPTIED)


def _film(folder: Path) -> Path:
    file = folder / FILM / f"{FILM}.mkv"
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(b"film")
    return file


def _scan_sent(conn, folder: Path, ago=timedelta(minutes=2)):
    conn.commit()
    scan = state.plan_scan(conn, "1", str(folder), NOW)
    state.claim_scan(conn, scan)
    state.set_scan_state(conn, scan, "sent", (datetime.now(UTC) - ago).isoformat())


def test_one_disk_leaves_plexs_setting_alone(conn, client, plex):
    trash.look(conn, client)

    assert plex.auto_empty is True and _emptied(plex) == 0


def test_shared_disks_turn_plexs_emptying_off_once(conn, client, plex, films):
    trash.look(conn, client)
    assert plex.auto_empty is False

    plex.auto_empty = True
    trash.look(conn, client)

    assert plex.auto_empty is True


def test_a_library_is_emptied_after_a_scan_mediaman_sent(conn, client, plex, films):
    trash.look(conn, client)
    _scan_sent(conn, films[0] / FILM)

    trash.look(conn, client)
    trash.look(conn, client)

    assert _emptied(plex) == 1


def _away(conn, films):
    films[1].rename(films[1].with_name("unplugged"))


def _failing(conn, films):
    conn.execute("UPDATE engine_disks SET bad_since = ? WHERE name = 'Archive'", (NOW,))


def _moving(conn, films):
    conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, asked_at)"
        " VALUES ('movie', 1, 1, 2, 'room', 'copied', ?)",
        (NOW,),
    )


def _scan_to_send(conn, films):
    conn.commit()
    state.plan_scan(conn, "1", str(films[0]), NOW)


def _scan_just_sent(conn, films):
    _scan_sent(conn, films[0], ago=timedelta(seconds=10))


@pytest.mark.parametrize("what", [_away, _failing, _moving, _scan_to_send, _scan_just_sent])
def test_nothing_is_emptied_while_a_disk_is_not_well_or_something_is_under_way(
    conn, client, plex, films, what
):
    trash.look(conn, client)
    trash.mark(conn, "1")
    what(conn, films)
    conn.commit()

    trash.look(conn, client)

    assert _emptied(plex) == 0


def test_nothing_is_emptied_while_plex_scans_the_library(conn, client, plex, films):
    trash.mark(conn, "1")
    plex.sections["1"].refreshing = True

    trash.look(conn, client)

    assert _emptied(plex) == 0


def test_a_moved_title_is_waited_for_until_plex_shows_its_new_file(conn, client, plex, films):
    media, archive = films
    _film(media)
    plex.scan("1")
    key = next(iter(plex.items))
    new = _film(archive)
    trash.expect(conn, "1", key, str(new))

    trash.look(conn, client)
    assert _emptied(plex) == 0

    plex.scan("1")
    trash.look(conn, client)
    assert _emptied(plex) == 1


def test_a_new_file_that_is_gone_again_is_not_waited_for(conn, client, plex, films):
    trash.expect(conn, "1", "999", str(films[1] / "no longer there.mkv"))

    trash.look(conn, client)

    assert _emptied(plex) == 1
