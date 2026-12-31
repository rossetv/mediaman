"""Plex's trash is emptied only where no title can be lost with it."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediaman.domain.disks import trash
from mediaman.domain.engine import state
from mediaman.domain.engine.library import store
from mediaman.domain.library.metadata.plex import PlexClient
from tests.helpers.fake_plex import SERVER, TOKEN, FakeMediaPlex

NOW = "2026-03-01T12:00:00+00:00"
EMPTIED = ("PUT", f"{SERVER}/library/sections/1/emptyTrash")
FILM = "Night Ferry (2019)"


@pytest.fixture(autouse=True)
def _nothing_asked(monkeypatch):
    monkeypatch.setattr(trash, "_asked", {})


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


def _send_scans(conn, client) -> list[str]:
    """What the scanner does with each planned scan, two minutes ago."""
    planned = conn.execute(
        "SELECT id, folder FROM engine_plex_scans WHERE state = 'planned'"
    ).fetchall()
    for row in planned:
        state.claim_scan(conn, row["id"])
        client.scan("1", row["folder"])
        ago = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
        state.set_scan_state(conn, row["id"], "sent", ago)
    return [row["folder"] for row in planned]


def _moved_but_not_listed(conn, plex, films) -> str:
    """A film Plex has on the first disk, expected to show a copy on the second."""
    media, archive = films
    _film(media)
    plex.scan("1")
    key = next(iter(plex.items))
    trash.expect(conn, "1", key, str(_film(archive)))
    return key


def test_a_title_is_waited_for_until_plex_shows_its_new_file(conn, client, plex, films, caplog):
    key = _moved_but_not_listed(conn, plex, films)
    plex.answers["GET", f"{SERVER}/library/sections/1/refresh"] = (200, "")

    trash.look(conn, client)
    assert _send_scans(conn, client) == [str(films[1] / FILM)]
    trash.look(conn, client)

    assert _emptied(plex) == 0 and _send_scans(conn, client) == []
    del plex.answers["GET", f"{SERVER}/library/sections/1/refresh"]
    trash._asked["1", key] -= timedelta(days=1)
    trash.look(conn, client)
    assert _send_scans(conn, client) == [str(films[1] / FILM)]
    trash.look(conn, client)
    assert _emptied(plex) == 1
    assert len([r for r in caplog.records if "does not show" in r.message]) == 1


def test_a_title_plex_no_longer_has_is_not_waited_for(conn, client, plex, films):
    key = _moved_but_not_listed(conn, plex, films)
    del plex.items[key]

    trash.look(conn, client)

    assert _emptied(plex) == 1


def test_a_new_file_that_is_gone_again_is_not_waited_for(conn, client, plex, films):
    key = _moved_but_not_listed(conn, plex, films)
    trash.expect(conn, "1", key, str(films[1] / "no longer there.mkv"))

    trash.look(conn, client)

    assert _emptied(plex) == 1


def _given_a_second_title(conn, plex, films) -> str:
    """A film matched by hand, replaced by a new file on the other disk, which Plex made a
    title of its own."""
    media, archive = films
    old = _film(media)
    plex.scan("1")
    key = next(iter(plex.items))
    plex.items[key].by_hand, plex.items[key].view_offset = True, 99
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " added_at, file_path, file_size_bytes) VALUES (?, ?, 'movie', 1, ?, ?, ?, 4)",
        (key, FILM, key, NOW, str(old)),
    )
    new = _film(archive)
    old.unlink()
    plex.auto_empty = False
    plex.scan("1")
    trash.expect(conn, "1", key, str(new))
    return key


def test_a_second_title_is_joined_to_the_one_with_the_history(conn, client, plex, films):
    key = _given_a_second_title(conn, plex, films)

    trash.look(conn, client)

    assert _emptied(plex) == 1 and list(plex.items) == [key]
    assert plex.items[key].view_offset == 99
    assert [m.file for m in plex.items[key].media] == [str(films[1] / FILM / f"{FILM}.mkv")]


def test_two_episodes_of_one_new_file_are_not_joined_into_one(conn, tmp_path):
    new = _film(tmp_path)
    joined = []
    # Plex lists the file of both episodes under the second alone.
    plex = SimpleNamespace(
        items_of_file=lambda *_a, **_k: [("2", None)],
        files_of=lambda key: [
            SimpleNamespace(path=str(new) if key == "2" else "/old.mkv", there=True)
        ],
        join=lambda *keys: joined.append(keys),
    )

    trash._shown(conn, plex, "2", {"items": {"1": str(new), "2": str(new)}})

    assert joined == []


def test_trash_is_not_held_back_where_plex_will_not_join(conn, client, plex, films, monkeypatch):
    _given_a_second_title(conn, plex, films)
    monkeypatch.setattr(plex, "join", lambda original, new: None)

    trash.look(conn, client)

    assert _emptied(plex) == 1


def test_a_title_with_other_files_is_not_joined(conn, client, plex, films):
    key = _given_a_second_title(conn, plex, films)
    other = next(item for item_key, item in plex.items.items() if item_key != key)
    other.media.append(replace(other.media[0], id=1, file=str(films[0] / "Another.mkv")))

    trash.look(conn, client)

    assert _emptied(plex) == 1 and other.key in plex.items
