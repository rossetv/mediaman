"""Tests for mediaman.services.downloads.download_format._space."""

from __future__ import annotations

import json
import sqlite3

import pytest

from mediaman.services.downloads.download_format import _space, mark_space
from mediaman.services.eviction.disks import LibraryDisk

GB = 1 << 30


def _notice(conn: sqlite3.Connection, kind: str, title: str, *, need: int = 38 * GB) -> None:
    conn.execute(
        "INSERT INTO eviction_notices (disk_key, kind, detail, need_bytes, for_title, updated_at) "
        "VALUES ('/media/movies', ?, ?, ?, ?, '2026-12-12T09:00:00')",
        (kind, f"for:{title}", need, title),
    )
    conn.commit()


def _eviction(conn: sqlite3.Connection, title: str) -> None:
    conn.execute(
        "INSERT INTO audit_log (media_item_id, action, detail, created_at) "
        "VALUES ('x', 'evicted', ?, '2026-12-12T09:05:00')",
        (f"for:{title}",),
    )
    conn.commit()


def _mode(conn: sqlite3.Connection, mode: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value, encrypted, updated_at) "
        "VALUES ('eviction_mode', ?, 0, 'x')",
        (mode,),
    )
    conn.commit()


def _film(title: str = "Paper Lanterns", state: str = "downloading", **more: object) -> dict:
    return {
        "title": title,
        "media_type": "movie",
        "state": state,
        "state_label": "Downloading",
        "episodes": None,
        **more,
    }


def _show(season: int, title: str = "Brightwater") -> dict:
    episodes = [{"label": f"S0{season}E01", "season": season}]
    return _film(title, media_type="series", episodes=episodes)


def test_a_download_a_notice_waits_on_is_told_as_waiting_for_space_with_the_disk(
    conn: sqlite3.Connection,
) -> None:
    _notice(conn, "waiting", "Paper Lanterns")
    item = _film()
    mark_space(conn, [item])
    assert (item["state"], item["state_label"], item["space"]) == (
        "almost_ready",
        "Waiting for space",
        "waiting",
    )
    assert item["attention_hint"] == "Needs 38 GB on /media/movies. Nothing there is reclaimable."


def test_a_download_with_no_notice_is_left_as_it_is(conn: sqlite3.Connection) -> None:
    _notice(conn, "waiting", "Another Film")
    item = _film()
    mark_space(conn, [item])
    assert item["state"] == "downloading" and "space" not in item


def test_only_the_season_a_notice_names_waits(conn: sqlite3.Connection) -> None:
    _notice(conn, "waiting", "Brightwater · Season 2")
    first, second = _show(1), _show(2)
    mark_space(conn, [first, second])
    assert (first["state"], second["state"]) == ("downloading", "almost_ready")


def test_a_specials_notice_holds_the_season_0_download_alone(conn: sqlite3.Connection) -> None:
    _notice(conn, "waiting", "Brightwater · Specials")
    specials, first = _show(0), _show(1)
    mark_space(conn, [specials, first])
    assert (specials["state"], first["state"]) == ("almost_ready", "downloading")


def test_a_film_notice_does_not_hold_a_show_of_the_same_name(conn: sqlite3.Connection) -> None:
    _notice(conn, "waiting", "Dune")
    show, film = _show(1, "Dune"), _film("Dune")
    mark_space(conn, [show, film])
    assert (show["state"], film["state"]) == ("downloading", "almost_ready")


def test_making_room_counts_what_was_evicted_for_it(conn: sqlite3.Connection) -> None:
    _notice(conn, "making_room", "Brightwater · Season 2", need=51 * GB)
    _eviction(conn, "Brightwater · Season 2")
    _eviction(conn, "Brightwater · Season 2")
    item = _show(2)
    mark_space(conn, [item])
    assert (item["state_label"], item["space"]) == ("Making room", "making_room")
    assert item["attention_hint"] == "Evicted 2 titles from /media/movies, 51 GB to go"


@pytest.fixture
def movies_disk(monkeypatch) -> None:
    """One trusted library disk holding /media/movies."""
    disk = LibraryDisk("/media/movies", ("1",), ("/media/movies",), 1000 * GB, 10 * GB, True)
    monkeypatch.setattr(_space, "library_disks", lambda conn: [disk])


_HELD = {
    "state": "needs_attention",
    "attention": "Not enough free space on the disk",
    "title_folder": "/media/movies/Dune (2021)",
}


def test_one_held_for_space_waits_only_while_eviction_is_on(
    conn: sqlite3.Connection, movies_disk: None
) -> None:
    held = dict(_HELD)
    off = {"title": "Dune", **held}
    _mode(conn, "trial")
    mark_space(conn, [off])
    assert off["state"] == "needs_attention"
    _mode(conn, "on")
    on = {"title": "Dune", **held}
    mark_space(conn, [on])
    assert (on["state"], on["space"], on["attention_hint"], on["attention"]) == (
        "almost_ready",
        "waiting",
        "",
        "",
    )


def test_a_fault_that_is_not_the_space_stays_a_fault_with_eviction_on(
    conn: sqlite3.Connection,
) -> None:
    _mode(conn, "on")
    item = {"title": "Dune", "state": "needs_attention", "attention": "Permission denied"}
    mark_space(conn, [item])
    assert item["state"] == "needs_attention"


def test_a_download_that_is_ready_is_not_told_as_waiting(conn: sqlite3.Connection) -> None:
    _notice(conn, "waiting", "Paper Lanterns")
    item = _film(state="ready")
    mark_space(conn, [item])
    assert item["state"] == "ready"


def test_making_room_with_nothing_left_to_free_says_only_what_went(
    conn: sqlite3.Connection,
) -> None:
    _notice(conn, "making_room", "Brightwater · Season 2", need=0)
    _eviction(conn, "Brightwater · Season 2")
    item = _show(2)
    mark_space(conn, [item])
    assert item["attention_hint"] == "Evicted 1 title from /media/movies"


def test_a_waiting_download_is_told_how_much_its_disk_can_still_free(
    conn: sqlite3.Connection,
) -> None:
    _notice(conn, "waiting", "Paper Lanterns")
    conn.execute("UPDATE eviction_notices SET reclaimable_bytes = ?", (12 * GB,))
    conn.commit()
    item = _film()
    mark_space(conn, [item])
    assert item["attention_hint"] == "Needs 38 GB on /media/movies; 12 GB there is reclaimable."


def test_every_download_a_disk_holds_waits_not_only_the_one_its_notice_names(
    conn: sqlite3.Connection,
) -> None:
    _notice(conn, "making_room", "Paper Lanterns")
    held = [
        {"title": "Brightwater · Season 2", "kind": "waiting", "need": 90 * GB},
        {"title": "Iron Petal", "kind": "limit", "need": 300 * GB},
    ]
    conn.execute("UPDATE eviction_notices SET held = ?", (json.dumps(held),))
    conn.commit()
    film, show, limited = _film(), _show(2), _film("Iron Petal")
    mark_space(conn, [film, show, limited])
    assert [i["state_label"] for i in (film, show, limited)] == [
        "Making room",
        "Waiting for space",
        "Waiting for space",
    ]
    assert show["attention_hint"] == "Needs 90 GB on /media/movies. Nothing there is reclaimable."
    assert limited["attention_hint"] == (
        "Needs 300 GB on /media/movies. Today’s limit there is reached."
    )


def test_a_brand_new_film_held_for_space_on_a_library_disk_waits_and_its_folder_is_not_sent(
    conn: sqlite3.Connection, movies_disk: None
) -> None:
    _mode(conn, "on")
    item = {"title": "Dune", "media_type": "movie", **_HELD}
    mark_space(conn, [item])
    assert item["state_label"] == "Waiting for space"
    assert "title_folder" not in item


@pytest.mark.parametrize(
    "folder", ["/downloads/Dune (2021)", ""], ids=["not_a_library_disk", "folder_unknown"]
)
def test_one_held_for_space_where_no_room_is_made_stays_a_fault(
    conn: sqlite3.Connection, movies_disk: None, folder: str
) -> None:
    _mode(conn, "on")
    item = {"title": "Dune", **_HELD, "title_folder": folder}
    mark_space(conn, [item])
    assert item["state"] == "needs_attention"
