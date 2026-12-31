"""A library Plex keeps at another path than mediaman: what a scan stores of it, and what finds,
deletes and evicts its titles by it. Real files, the live engine's own tables and a Plex that
names every path its own way."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from mediaman.domain.engine import config_store, current
from mediaman.domain.engine.adopt_plex import adopt_from_plex
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import on_disk, places, plex_match, plex_paths, store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.eviction.config import EvictionConfig
from mediaman.domain.eviction.disks import LibraryDisk
from mediaman.domain.eviction.line import line_for
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.library.scanner import engine as engine_module
from mediaman.domain.library.scanner.deletions import DeletionExecutor
from mediaman.domain.library.scanner.engine import ScanEngine
from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction
from mediaman.shared.audit import log_audit
from mediaman.shared.time import now_iso
from mediaman.web.repository import kept
from mediaman.web.repository.season_requests import library_seasons, show_ids
from tests.helpers.factories import insert_settings
from tests.helpers.plex_library import PlexLibrary

ADDED = datetime(2024, 3, 1, 12, 0, tzinfo=UTC)
STAMP = ADDED.isoformat()
THEIRS = "/plexside"
NOBODY = PlayingNow(frozenset(), frozenset(), True)


def film(key: str, path: str, *, size=100, tmdb=None, added=ADDED) -> dict:
    """A film as Plex lists it."""
    return {
        "plex_rating_key": key, "title": key, "added_at": added, "updated_at": added,
        "file_path": path, "file_size_bytes": size, "poster_path": "", "year": 2020,
        "tmdb_id": tmdb, "tracked_files": [{"path": path, "size": size}],
    }  # fmt: skip


def season(key: str, folder: str, *, show="Salt Road", tmdb=None) -> dict:
    """The first season of a show as Plex lists it, with its one episode."""
    path = f"{folder}/one.mkv"
    return {
        "plex_rating_key": key, "title": show, "show_title": show, "season_number": 1,
        "show_rating_key": f"{key}-show", "added_at": ADDED, "updated_at": ADDED,
        "file_path": folder, "file_size_bytes": 100, "poster_path": "", "year": 2020,
        "episode_count": 1, "episodes": [{"key": f"{key}-1", "number": 1, "path": path}],
        "tmdb_id": tmdb, "tvdb_id": None, "is_anime": False,
        "tracked_files": [{"path": path, "size": 100}],
    }  # fmt: skip


class House:
    """mediaman's folders of the libraries 1 (films) and 2 (shows), on disk, and Plex's."""

    def __init__(self, conn, media: Path) -> None:
        self.conn, self.media = conn, media
        self.films, self.shows = media / "films", media / "shows"
        for folder in (self.films, self.shows):
            folder.mkdir(parents=True)
            (folder / "keep.txt").write_text("x")
        self.plex = PlexLibrary()
        self.listed: dict[str, list[dict]] = {}
        self.plex.get_movie_items.side_effect = lambda lib: self.listed.get(lib, [])
        self.plex.get_show_seasons.side_effect = lambda lib: self.listed.get(lib, [])
        self.film_root = store.add_root_folder(conn, "movie", str(self.films), STAMP)
        self.show_root = store.add_root_folder(conn, "tv", str(self.shows), STAMP)
        self.keeps_in("1", "movie", self.film_root)
        self.keeps_in("2", "tv", self.show_root)
        insert_settings(conn, plex_libraries='["1", "2", "3"]')
        self.plex_folders(**{"1": [f"{THEIRS}/films"], "2": [f"{THEIRS}/shows"]})

    def keeps_in(self, library: str, kind: str, root: int | None) -> None:
        config_store.set_library_settings(self.conn, library, kind=kind, root_folder_id=root)
        self.conn.commit()

    def plex_folders(self, **folders: list[str]) -> None:
        self.conn.execute("DELETE FROM settings WHERE key = 'setup_plex_locations'")
        insert_settings(self.conn, setup_plex_locations=json.dumps(folders))

    def write(self, path: Path, size=100) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return str(path)

    def run(self, run="sync_library") -> None:
        engine = ScanEngine(
            conn=self.conn,
            plex_client=self.plex,
            library_ids=["1", "2", "3"],
            library_types={"1": "movie", "2": "show", "3": "movie"},
            secret_key="0123456789abcdef" * 4,
        )
        getattr(engine, run)()

    def on_disk(self, *paths: str) -> None:
        """Have each file, by its path in mediaman's folder of the library, there."""
        for path in paths:
            self.write(self.media / path)

    def run_unread(self) -> None:
        """A sync that finds out where the files are, and then reads no title: what is stored
        is what was moved."""
        listed = self.plex.list_movie_keys
        self.plex.list_movie_keys = MagicMock(side_effect=engine_module.requests.ConnectionError)
        self.run()
        self.plex.list_movie_keys = listed

    def run_without_plex(self) -> None:
        """A sync that Plex does not answer: what is stored then is what was moved."""
        answers = self.plex.get_movie_items.side_effect
        self.plex.get_movie_items.side_effect = engine_module.requests.ConnectionError
        self.run()
        self.plex.get_movie_items.side_effect = answers

    def row(self, key: str) -> dict:
        return dict(self.conn.execute("SELECT * FROM media_items WHERE id = ?", (key,)).fetchone())

    def evict(self, key: str) -> str:
        """The deletion pass takes the title; what History says of it."""
        [last] = self.conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()
        action = schedule_eviction(self.conn, key, "for:Lantern Bay", now_iso())
        self.conn.commit()
        DeletionExecutor(conn=self.conn).execute(only={action})
        rows = self.conn.execute("SELECT action, detail FROM audit_log WHERE id > ?", (last,))
        return "\n".join(f"{r['action']}: {r['detail']}" for r in rows)


@pytest.fixture
def house(conn, tmp_path, monkeypatch):
    made = House(conn, tmp_path / "media")
    parts = RuntimeParts(
        connect=lambda: conn, runner=SimpleNamespace(waited_for=frozenset),
        grabber=None, watcher=None, client_for=lambda: None,
        mapper=PathMapper([]), slots={},
    )  # fmt: skip
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(made.media))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(current, "_published", [LiveEngine(parts)])
    monkeypatch.setattr(ScanEngine, "_run_post_scan_followups", lambda self: None)
    return made


def stored_before(house: House, *items: tuple[str, dict]) -> None:
    """Put each ``(library, item)`` in the library as it was stored while a scan kept Plex's own
    paths."""
    folders = house.conn.execute(
        "SELECT value FROM settings WHERE key = 'setup_plex_locations'"
    ).fetchone()[0]
    house.plex_folders()
    for library, item in items:
        house.listed.setdefault(library, []).append(item)
    house.run()
    house.plex_folders(**json.loads(folders))


# --- What a scan stores ------------------------------------------------------


@pytest.mark.parametrize("run", ["sync_library", "run_scan"])
def test_a_scan_stores_where_mediaman_has_each_file(house, run):
    house.on_disk("films/Alpha/a.mkv", "shows/Salt Road/Season 1/one.mkv")
    house.listed = {
        "1": [film("a", f"{THEIRS}/films/Alpha/a.mkv")],
        "2": [season("s", f"{THEIRS}/shows/Salt Road/Season 1")],
    }

    house.run(run)

    folder = f"{house.shows}/Salt Road/Season 1"
    alpha, salt = house.row("a"), house.row("s")
    assert alpha["file_path"] == f"{house.films}/Alpha/a.mkv"
    assert json.loads(alpha["tracked_files"])[0]["path"] == f"{house.films}/Alpha/a.mkv"
    assert salt["file_path"] == folder
    assert json.loads(salt["tracked_files"])[0]["path"] == f"{folder}/one.mkv"
    assert json.loads(salt["episode_keys"])[0]["path"] == f"{folder}/one.mkv"


@pytest.mark.parametrize("run", ["sync_library", "run_scan"])
def test_a_title_whose_history_plex_does_not_give_is_noted_where_it_is_stored(house, run):
    house.on_disk("films/Alpha/a.mkv")
    house.listed = {"1": [film("a", f"{THEIRS}/films/Alpha/a.mkv")]}
    house.run(run)

    def fails(*_a, **_k):
        raise engine_module.requests.ConnectionError

    house.plex.get_watch_history.side_effect = fails
    house.run(run)

    [noted] = house.conn.execute(
        "SELECT value FROM eviction_meta WHERE key = 'history_unread'"
    ).fetchone()
    assert [f"{house.films}/Alpha/a.mkv", None] in json.loads(noted)


@pytest.mark.parametrize("other", ["alike", "its own way"])
def test_equal_paths_are_stored_as_plex_writes_them(house, other):
    """However Plex writes them, and whether or not it names another library's folder alike."""
    odd = f"{house.films}//Alpha/./a.mkv"
    shows = str(house.shows) if other == "alike" else f"{THEIRS}/shows"
    house.plex_folders(**{"1": [f"{house.films}/"], "2": [shows]})
    house.listed = {"1": [film("a", odd)]}

    house.run()

    alpha = house.row("a")
    assert alpha["file_path"] == odd
    assert alpha["tracked_files"] == json.dumps([{"path": odd, "size": 100}])


def test_a_library_plex_names_alike_is_not_read_whole_for_its_paths(house):
    house.plex_folders(**{"1": [str(house.films)], "2": [str(house.shows)]})
    house.listed = {"1": [film("a", f"{house.films}/Alpha/a.mkv")]}

    def read_whole_at():
        [marks] = house.conn.execute(
            "SELECT value FROM settings WHERE key = 'library_sync_marks'"
        ).fetchone()
        return json.loads(marks)["1"]["full_at"]

    house.run()
    before = read_whole_at()
    # As an install is that has synced, and never had its folders matched.
    house.conn.execute("DELETE FROM settings WHERE key = 'plex_folders_decided'")
    house.conn.commit()
    house.run()

    assert read_whole_at() == before


def test_what_reads_a_stored_path_takes_it_as_it_is(house):
    house.on_disk("shows/Harbour Lights/Season 1/one.mkv")
    house.listed = {"2": [season("s", f"{THEIRS}/shows/Harbour Lights/Season 1", tmdb=7002)]}
    show = store.add_series(
        house.conn, tmdb_id=7001, title="Harbour Lights", now=STAMP,
        root_folder_id=house.show_root, path="Harbour Lights",
    )  # fmt: skip
    episode = store.add_episode(house.conn, show, 1, 1)
    store.add_episode_file(house.conn, episode, "Season 1/one.mkv", STAMP)
    house.conn.commit()

    for _ in range(2):
        house.run()

    [found] = plex_match.mismatches(house.conn)
    assert list(found.files) == [f"{house.shows}/Harbour Lights/Season 1/one.mkv"]
    free = store.free_folder(
        house.conn, "tv", house.show_root, "Harbour Lights", year=1999, tmdb_id=5
    )
    assert free == "Harbour Lights (1999)"
    # The file Plex plays now is still named its way.
    house.conn.execute("PRAGMA foreign_keys = OFF")
    house.conn.execute("UPDATE engine_episode_files SET imported_from_grab_id = 1")
    assert plex_match.plays_another_title(
        house.conn, "s", f"{THEIRS}/shows/Harbour Lights/Season 1/one.mkv"
    )


# --- Paths both see alike, whatever root folder was chosen ----------------------


def _goes_as_plex_names_it(house: House, key: str, file: Path, folder: Path) -> None:
    """The title is stored at Plex's path, waits in the line of its disk, and its file goes."""
    row = house.row(key)
    assert json.loads(row["tracked_files"])[0]["path"] == str(file)
    [held] = _line(house, folder, str(row["plex_library_id"]))
    assert held.status == "reclaimable"
    said = house.evict(key)
    assert not file.exists(), said


def _line(house: House, folder: Path, library="1"):
    # A disk holds every library folder that is on it.
    within = {
        f for own in places.folders(house.conn).values() for f in own if f.startswith(f"{folder}/")
    }
    disk = LibraryDisk(str(folder), (library,), (str(folder), *within), 1000, 1, True)
    return line_for(
        house.conn, disk, playing=NOBODY, cfg=EvictionConfig("on", 20, 250, True, False),
        now=ADDED + timedelta(days=400),
    )  # fmt: skip


@pytest.mark.parametrize("which", ["parent", "child"])
def test_a_root_folder_above_or_inside_plexs_folder_maps_nothing(house, which):
    library = house.media / "tvx" / "library"
    root = library.parent if which == "parent" else library / "new"
    house.write(root / "keepme" / "x.mkv")
    file = Path(house.write(library / "Salt Road" / "S1" / "one.mkv"))
    house.keeps_in("2", "tv", store.add_root_folder(house.conn, "tv", str(root), STAMP))
    house.plex_folders(**{"2": [str(library)]})
    house.listed = {"2": [season("s", str(file.parent))]}
    house.run()

    _goes_as_plex_names_it(house, "s", file, library)


@pytest.mark.parametrize("shared", [True, False], ids=["another library's root", "its own"])
def test_a_root_folder_that_is_not_plexs_leaves_a_copy_there_alone(house, shared):
    """Plex and mediaman both see the library at its own folder; its root folder is another."""
    kids = house.media / "kids"
    file = Path(house.write(kids / "Alpha" / "a.mkv"))
    copy = Path(house.write(house.films / "Alpha" / "a.mkv"))
    if not shared:
        house.keeps_in("1", "movie", None)
    house.keeps_in("3", "movie", house.film_root)
    house.plex_folders(**{"1": [str(house.films)] if shared else [], "3": [str(kids)]})
    house.listed = {"3": [film("a", str(file))]}
    house.run()

    _goes_as_plex_names_it(house, "a", file, kids)
    assert copy.exists()


def test_a_folder_plex_names_by_a_link_to_the_root_folder_maps_nothing(house):
    link = house.media / "link"
    link.symlink_to(house.films)
    house.write(house.films / "Alpha" / "a.mkv")
    file = link / "Alpha" / "a.mkv"
    house.plex_folders(**{"1": [str(link)]})
    house.listed = {"1": [film("a", str(file))]}
    house.run()

    _goes_as_plex_names_it(house, "a", file, link)


def test_a_folder_under_libraries_and_paths_that_is_plexs_maps_nothing_while_it_is_out(house):
    kids = house.media / "kids"
    copy = Path(house.write(house.films / "Alpha" / "a.mkv"))
    insert_settings(house.conn, disk_thresholds=json.dumps({"3": {"path": str(kids)}}))
    house.keeps_in("3", "movie", house.film_root)
    house.plex_folders(**{"3": [str(kids)]})
    house.listed = {"3": [film("a", f"{kids}/Alpha/a.mkv")]}
    house.run()

    assert house.row("a")["file_path"] == f"{kids}/Alpha/a.mkv"
    _stays(house, "a", copy)


def test_a_folder_that_is_out_for_a_while_is_not_taken_for_the_root(house):
    kids = house.media / "kids"
    file = house.write(kids / "Alpha" / "a.mkv")
    copy = Path(house.write(house.films / "Alpha" / "a.mkv"))
    house.keeps_in("3", "movie", house.film_root)
    house.plex_folders(**{"3": [str(kids)]})
    house.listed = {"3": [film("a", file)]}
    house.run()

    kids.rename(house.media / "unplugged")
    house.plex_folders(**{"3": [str(kids)], "2": [f"{THEIRS}/shows"]})
    house.run()

    assert house.row("a")["file_path"] == file
    _stays(house, "a", copy)


def test_paths_are_not_mapped_onto_a_folder_that_has_none_of_the_files(house):
    """As on a start before the disks are there."""
    raw = [f"{THEIRS}/films/{n}/a.mkv" for n in "abc"]
    stored_before(house, *[("1", film(f"f{n}", path)) for n, path in enumerate(raw)])
    house.run()
    assert [house.row(f"f{n}")["file_path"] for n in range(3)] == raw

    for n in "ab":
        house.write(house.films / n / "a.mkv")
    house.run()
    assert house.row("f2")["file_path"] == f"{house.films}/c/a.mkv"


# Each layout: Plex's folders of the libraries 1 and 3, the root folder of each, and what is typed
# for each under Libraries & Paths, below one folder both Plex and mediaman see at the same path.
_ALIKE = {
    "a root folder each": (["films"], ["kids"], "films", "kids", "films", "kids"),
    "one root folder above both": (["m/films"], ["m/kids"], "m", "m", "m/films", "m/kids"),
    "one root folder above both, typed": (["m/films"], ["m/kids"], "m", "m", "m", "m"),
    "one inside the other": (["films"], ["films/kids"], "films", "films", "films", "films/kids"),
    "both in one folder": (["films"], ["films"], "films", "other", "films", "films"),
    "the mount above typed": (["films"], ["kids"], "films", "films", ".", "kids"),
    "the other's root folder": (["films"], ["kids"], "films", "films", "films", "kids"),
    "each other's root folder": (["films"], ["kids"], "kids", "films", "films", "kids"),
    "a root folder inside": (["films"], ["kids"], "films/new", "kids/new", "films", "kids"),
    "a link for a root folder": (["films"], ["kids"], "link", "kids", "films", "kids"),
    "Plex's folder is a link": (["link"], ["kids"], "films", "kids", "link", "kids"),
    "two folders in Plex": (["films", "more"], ["kids"], "films", "kids", "films", "kids"),
    "two in Plex, a root folder above": (["m/a", "m/b"], ["kids"], "m", "kids", "m", "kids"),
    "two in Plex, another root folder": (["m/a", "m/b"], ["kids"], "new", "kids", "m", "kids"),
    "no root folder": (["films"], ["kids"], None, None, "films", "kids"),
    "nothing typed": (["films"], ["kids"], "films", "films", None, None),
}


@pytest.mark.parametrize("layout", _ALIKE.values(), ids=_ALIKE.keys())
def test_where_both_see_the_files_alike_each_title_goes_from_where_plex_has_it(house, layout):
    first, third, root1, root3, typed1, typed3 = layout
    media = house.media
    (media / "films").mkdir(exist_ok=True)
    (media / "link").symlink_to(media / "films")
    house.conn.execute("UPDATE engine_library_settings SET root_folder_id = NULL")
    house.conn.execute("DELETE FROM engine_root_folders")
    roots = {}
    for folder in filter(None, (root1, root3)):
        if folder not in roots:
            (media / folder).mkdir(parents=True, exist_ok=True)
            at = str(media / folder)
            roots[folder] = store.add_root_folder(house.conn, "movie", at, STAMP)
    house.keeps_in("1", "movie", roots.get(root1))
    house.keeps_in("3", "movie", roots.get(root3))
    typed = {
        lib: {"path": os.path.normpath(media / folder), "threshold": 10}
        for lib, folder in (("1", typed1), ("3", typed3))
        if folder
    }
    insert_settings(house.conn, disk_thresholds=json.dumps(typed))
    house.plex_folders(
        **{"1": [str(media / f) for f in first], "3": [str(media / f) for f in third]}
    )
    files = {}
    for lib, folders in (("1", first), ("3", third)):
        for n, folder in enumerate(folders):
            files[f"{lib}-{n}"] = lib, media / folder / f"T{lib}{n}" / "x.mkv"
    for _, file in files.values():
        house.write(file)
    house.listed = {
        lib: [film(key, str(file)) for key, (own, file) in files.items() if own == lib]
        for lib in ("1", "3")
    }
    for run in ("sync_library", "run_scan", "sync_library"):
        house.run(run)

    for key, (lib, file) in files.items():
        assert json.loads(house.row(key)["tracked_files"])[0]["path"] == str(file)
        assert (key, "reclaimable") in [
            (c.media_item_id, c.status) for c in _line(house, media, lib)
        ]
    for key, (_, file) in files.items():
        others = [f for f in media.rglob("x.mkv") if f.exists() and not f.samefile(file)]
        said = house.evict(key)
        assert not file.exists(), said
        assert all(f.exists() for f in others)


# --- An install that stored Plex's paths ---------------------------------------


def test_what_was_kept_and_watched_under_plexs_paths_is_kept_under_mediamans(house):
    at = f"{THEIRS}/films"
    items = [
        ("kept", "Kept/k"),
        ("snoozed", "Snoozed/s"),
        ("marked", "Marked/m"),
        ("gone", "Gone/g"),
    ]
    items += [(f"f{n}", f"More/{n}") for n in range(6)]
    for _, name in items:
        house.write(house.films / f"{name}.mkv")
    stored_before(house, *[("1", film(key, f"{at}/{name}.mkv")) for key, name in items])
    conn, later = house.conn, (datetime.now(UTC) + timedelta(days=90)).isoformat()
    for key, action, until in (
        ("kept", "protected_forever", None),
        ("snoozed", "snoozed", later),
        ("marked", "scheduled_deletion", later),
        ("gone", "protected_forever", None),
    ):
        conn.execute(
            "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, execute_at)"
            " VALUES (?, ?, ?, ?)",
            (key, action, STAMP, until),
        )
    conn.execute("UPDATE media_items SET last_watched_at = ?", (STAMP,))
    conn.commit()
    # Plex dropped one before the update; its keep waits by the path it had then.
    house.listed["1"] = [f for f in house.listed["1"] if f["plex_rating_key"] != "gone"]
    folders = json.dumps({"1": [f"{at}"], "2": [f"{THEIRS}/shows"]})
    house.plex_folders()
    house.run()
    house.plex_folders(**json.loads(folders))
    first_listed = {k: house.row(k)["first_listed_at"] for k in ("snoozed", "marked", "f0")}
    before = conn.execute("SELECT COUNT(*) FROM media_items").fetchone()[0]

    # The first run after the update: Plex has new keys for the kept film and the dropped one.
    house.listed["1"] = [f for f in house.listed["1"] if f["plex_rating_key"] != "kept"]
    house.listed["1"] += [film("new", f"{at}/Kept/k.mkv"), film("back", f"{at}/Gone/g.mkv")]
    house.run()

    actions = {
        r["media_item_id"]: (r["action"], r["execute_at"])
        for r in conn.execute("SELECT * FROM scheduled_actions")
    }
    assert actions["new"] == actions["back"] == ("protected_forever", None)
    assert actions["snoozed"] == ("snoozed", later)
    assert actions["marked"] == ("scheduled_deletion", later)
    for key, listed in first_listed.items():
        assert house.row(key)["file_path"].startswith(str(house.films))
        assert house.row(key)["first_listed_at"] == listed
        assert house.row(key)["last_watched_at"] == STAMP
    assert house.row("new")["last_watched_at"] == STAMP
    assert conn.execute("SELECT COUNT(*) FROM media_items").fetchone()[0] == before + 1


def test_the_line_of_a_disk_holds_its_titles_in_the_order_they_were_watched(house):
    names = ("late", "early", "between")
    stored_before(house, *[("1", film(n, f"{THEIRS}/films/{n}/{n}.mkv")) for n in names])
    for days, name in enumerate(("early", "between", "late")):
        house.write(house.films / name / f"{name}.mkv")
        house.conn.execute(
            "UPDATE media_items SET last_watched_at = ? WHERE id = ?",
            ((ADDED + timedelta(days=days)).isoformat(), name),
        )
    house.conn.commit()

    house.run()

    assert [(c.media_item_id, c.status) for c in _line(house, house.films)] == [
        ("early", "reclaimable"), ("between", "reclaimable"), ("late", "reclaimable"),
    ]  # fmt: skip


# --- When Plex's own folders change ------------------------------------------------


def _keep(house: House, key: str) -> None:
    house.conn.execute(
        "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at)"
        " VALUES (?, 'protected_forever', ?)",
        (key, STAMP),
    )
    house.conn.execute("UPDATE media_items SET last_watched_at = ?", (STAMP,))
    house.conn.commit()


def _others(house: House, at: str) -> list[dict]:
    # Enough that a title that goes is not taken for a Plex that answered short.
    house.on_disk(*[f"films/More/{n}.mkv" for n in range(6)])
    return [film(f"f{n}", f"{at}/More/{n}.mkv") for n in range(6)]


@pytest.mark.parametrize("to", ["/newside/films", "mediaman's own"])
def test_a_keep_and_a_watch_outlive_plex_naming_the_folder_another_way(house, to):
    file = Path(house.write(house.films / "Kept" / "k.mkv"))
    old, new = f"{THEIRS}/films", str(house.films) if to == "mediaman's own" else to
    house.listed["1"] = [film("kept", f"{old}/Kept/k.mkv"), *_others(house, old)]
    house.run()
    _keep(house, "kept")

    # Plex lists it all afresh, under new keys, and with no ids to go by.
    house.plex_folders(**{"1": [new], "2": [f"{THEIRS}/shows"]})
    house.listed["1"] = [film("new", f"{new}/Kept/k.mkv"), *_others(house, new)]
    house.run()

    assert house.row("new")["file_path"] == str(file)
    assert house.row("new")["last_watched_at"] == STAMP
    assert "it is kept" in house.evict("new")
    assert file.exists()


def test_a_keep_waits_out_a_time_when_the_files_are_not_found(house):
    file = Path(house.write(house.films / "Kept" / "k.mkv"))
    old, new = f"{THEIRS}/films", "/newside/films"
    house.listed["1"] = [film("kept", f"{old}/Kept/k.mkv"), *_others(house, old)]
    house.run()
    _keep(house, "kept")
    away = house.films.rename(house.media / "unplugged")
    house.plex_folders(**{"1": [new]})
    house.listed["1"] = [film("new", f"{new}/Kept/k.mkv"), *_others_away(new)]
    house.run()
    house.run()
    assert "it is kept" in house.evict("new")

    away.rename(house.films)
    house.run()

    assert house.row("new")["file_path"] == str(file)
    assert "it is kept" in house.evict("new")


def _others_away(at: str) -> list[dict]:
    return [film(f"f{n}", f"{at}/More/{n}.mkv") for n in range(6)]


def test_a_keep_goes_with_its_library_when_two_swap_their_folders(house):
    kids = house.media / "kids"
    other_root = store.add_root_folder(house.conn, "movie", str(kids), STAMP)
    house.keeps_in("3", "movie", other_root)
    house.plex_folders(**{"1": ["/p/a"], "3": ["/p/b"]})
    names = ["Kept/k", *(f"M/{n}" for n in range(5))]
    house.on_disk(*[f"films/{n}.mkv" for n in names], "kids/Zed/z.mkv")
    house.listed = {
        "1": [film(n, f"/p/a/{n}.mkv") for n in names],
        "3": [film("z", "/p/b/Zed/z.mkv")],
    }
    house.run()
    _keep(house, "Kept/k")
    house.listed["1"] = house.listed["1"][1:]
    house.run()  # Plex drops the kept one: its keep is set aside

    # The disks change places, and so do the root folders.
    house.films.rename(house.media / "between")
    kids.rename(house.films)
    (house.media / "between").rename(kids)
    house.keeps_in("1", "movie", other_root)
    house.keeps_in("3", "movie", house.film_root)
    house.listed["1"].append(film("back", "/p/a/Kept/k.mkv"))
    house.run()

    assert house.row("back")["file_path"] == f"{kids}/Kept/k.mkv"
    assert ("back", "protected_forever") in [
        tuple(r) for r in house.conn.execute("SELECT media_item_id, action FROM scheduled_actions")
    ]


@pytest.mark.parametrize("ids", ["none", "another film's"])
def test_a_keep_set_aside_where_the_library_no_longer_is_goes_to_the_title_it_may_be_of(house, ids):
    """Given, it shows on the title, and a person can remove it for good."""
    file = Path(house.write(house.films / "Kept" / "k.mkv"))
    house.conn.execute(
        "INSERT INTO pruned_keeps (media_item_id, file_path, action, scheduled_at, token_used,"
        " plex_library_id, tmdb_id) VALUES ('old', '/gone/films/Kept/k.mkv', 'protected_forever',"
        " ?, 0, 1, ?)",
        (STAMP, None if ids == "none" else 6),
    )
    house.conn.commit()
    house.listed["1"] = [film("new", f"{THEIRS}/films/Kept/k.mkv", tmdb=5)]
    house.run()

    keep = kept.fetch_keep(house.conn, "new")
    assert (keep is not None) == (ids == "none")
    if keep is None:
        return
    assert "it is kept" in house.evict("new")
    kept.delete_protections(house.conn, "new")
    log_audit(house.conn, "new", "unprotected", "Protection removed by ann (1 keep)")
    house.conn.commit()
    house.run()
    assert kept.fetch_keep(house.conn, "new") is None
    house.evict("new")
    assert not file.exists()


def test_a_second_folder_in_plex_leaves_the_first_where_it_was(house):
    house.on_disk("films/A/a.mkv")
    house.plex_folders(**{"1": ["/p/cinema"]})
    house.listed["1"] = [film("a", "/p/cinema/A/a.mkv")]
    house.run()
    house.plex_folders(**{"1": ["/p/cinema", "/q/extra"]})
    house.listed["1"].append(film("b", "/q/extra/B/b.mkv"))
    house.run()

    assert house.row("a")["file_path"] == f"{house.films}/A/a.mkv"
    assert house.row("b")["file_path"] == "/q/extra/B/b.mkv"


def test_a_root_folder_for_new_titles_alone_leaves_the_old_ones_where_they_are(house):
    file = Path(house.write(house.films / "Alpha" / "a.mkv"))
    house.listed = {"1": [film("a", f"{THEIRS}/films/Alpha/a.mkv")]}
    house.run()
    new = house.media / "new films"
    new.mkdir()
    house.keeps_in("1", "movie", store.add_root_folder(house.conn, "movie", str(new), STAMP))
    house.run()

    assert house.row("a")["file_path"] == str(file)


def test_files_moved_into_the_root_folder_after_it_was_chosen_are_found_there(house):
    names = [f"T{n}" for n in range(4)]
    for name in names:
        house.write(house.films / name / "x.mkv")
    house.listed["1"] = [film(n, f"{THEIRS}/films/{n}/x.mkv") for n in names]
    house.run()
    new = house.media / "cinema"
    new.mkdir()
    house.keeps_in("1", "movie", store.add_root_folder(house.conn, "movie", str(new), STAMP))
    house.run()
    assert house.row("T0")["file_path"] == f"{house.films}/T0/x.mkv"

    for name in names:
        (house.films / name).rename(new / name)
    house.run()

    assert house.row("T0")["file_path"] == f"{new}/T0/x.mkv"
    house.evict("T0")
    assert not (new / "T0" / "x.mkv").exists()


# --- What finds a title by its path ----------------------------------------------


def test_a_title_with_no_ids_is_the_engines_by_its_folder(house):
    show = store.add_series(
        house.conn, tmdb_id=11, title="Salt Road", now=STAMP, root_folder_id=house.show_root,
        path="Salt Road (2020)",
    )  # fmt: skip
    store.add_episode(house.conn, show, 1, 1)
    house.conn.commit()
    house.on_disk("shows/Salt Road (2020)/S1/one.mkv")
    house.listed = {"2": [season("s", f"{THEIRS}/shows/Salt Road (2020)/S1", show="La Sal")]}
    house.run()

    found = current.engine().title_for("tv", path=house.row("s")["file_path"])

    assert found is not None and found.key.tmdb_id == 11
    # Plex has another name for it: its season is known by where it is.
    assert library_seasons(house.conn, show_ids(house.conn, 11, None, found, "Salt Road")) == {1}


def test_the_engines_date_of_a_file_is_found_though_plexs_folder_has_another_name(house):
    root = store.add_movie(
        house.conn, tmdb_id=5, title="Alpha", now=STAMP, root_folder_id=house.film_root,
        path="Alpha",
    )  # fmt: skip
    came = "2025-07-01T09:00:00+00:00"
    store.add_movie_file(house.conn, root, "a.mkv", came)
    house.conn.commit()
    house.on_disk("films/Alpha/a.mkv")
    house.plex_folders(**{"1": [f"{THEIRS}/cinema"]})
    house.listed = {"1": [film("a", f"{THEIRS}/cinema/Alpha/a.mkv")]}

    house.run()

    assert house.row("a")["added_at"] == came


# --- What may be deleted -----------------------------------------------------------


def test_a_title_is_deleted_where_mediaman_has_it(house):
    mine = Path(house.write(house.films / "Alpha" / "a.mkv"))
    house.listed = {"1": [film("a", f"{THEIRS}/films/Alpha/a.mkv")]}
    house.run()

    said = house.evict("a")

    assert not mine.exists(), said
    assert "evicted" in said


def _stays(house: House, key: str, *files: Path) -> str:
    said = house.evict(key)
    assert [f for f in files if not f.exists()] == [], said
    assert "refused" in said or "Not deleted" in said
    return said


def _with_one_replaced(house: House) -> Path:
    """Two films found in the films folder; since, another file has the place of the first."""
    file = Path(house.write(house.films / "Alpha" / "a.mkv"))
    house.on_disk("films/Beta/b.mkv")
    house.listed = {
        "1": [
            film(n[0].lower(), f"{THEIRS}/films/{n}/{n[0].lower()}.mkv") for n in ("Alpha", "Beta")
        ]
    }
    house.run()
    house.write(file, size=70)
    return file


def test_a_file_that_is_not_the_one_plex_lists_stays(house):
    other = _with_one_replaced(house)

    _stays(house, "a", other)


@pytest.mark.parametrize("size", [100, None], ids=["known", "not known"])
def test_a_file_is_held_to_its_size_once_its_folder_is_mapped_no_more(house, size):
    other = _with_one_replaced(house)
    if size is None:
        house.write(other)
        house.conn.execute(
            "UPDATE media_items SET tracked_files = json_replace(tracked_files, '$[0].size', NULL)"
        )
        house.conn.commit()
    house.plex_folders(**{"1": ["/p/one/films", "/p/two/films"]})
    house.run_without_plex()

    assert house.row("a")["file_path"] == str(other)
    _stays(house, "a", other)


@pytest.mark.parametrize("listed", [True, False], ids=["other files", "nothing"])
def test_a_folder_is_not_mapped_while_plexs_files_are_not_found_in_it(house, listed):
    """Nor remembered: whatever comes into it later is judged then."""
    raw = f"{THEIRS}/films/Alpha/a.mkv"
    house.listed = {"1": [film("a", raw)] if listed else []}
    house.run()
    other = Path(house.write(house.films / "Alpha" / "a.mkv", size=70))
    house.listed = {"1": [film("a", raw)]}
    house.run()

    assert house.row("a")["file_path"] == raw
    _stays(house, "a", other)


def test_a_folder_changed_since_the_scan_leaves_what_is_in_the_old_one_judged_as_before(house):
    old = _with_one_replaced(house)
    new = house.media / "cinema"
    mine = Path(house.write(new / "Alpha" / "a.mkv"))
    house.write(new / "Beta" / "b.mkv")
    house.keeps_in("1", "movie", store.add_root_folder(house.conn, "movie", str(new), STAMP))

    _stays(house, "a", old, mine)
    house.run()

    assert house.row("a")["file_path"] == str(mine)
    house.evict("a")
    assert old.exists() and not mine.exists()


def test_two_libraries_plex_keeps_apart_are_not_put_in_one_folder(house):
    """Of two files of one name, one would be taken for the other."""
    mine = Path(house.write(house.films / "Alpha" / "a.mkv"))
    house.keeps_in("3", "movie", house.film_root)
    house.plex_folders(**{"1": [f"{THEIRS}/films"], "3": [f"{THEIRS}/attic"]})
    raw = {"a": f"{THEIRS}/films/Alpha/a.mkv", "b": f"{THEIRS}/attic/Alpha/a.mkv"}
    house.listed = {"1": [film("a", raw["a"])], "3": [film("b", raw["b"])]}
    house.run()

    assert {key: house.row(key)["file_path"] for key in raw} == raw
    _stays(house, "a", mine)

    # Once each has a folder, each is found in its own.
    new = house.media / "attic"
    house.write(new / "Alpha" / "a.mkv")
    house.keeps_in("3", "movie", store.add_root_folder(house.conn, "movie", str(new), STAMP))
    house.run()

    assert house.row("a")["file_path"] == str(mine)
    assert house.row("b")["file_path"] == f"{new}/Alpha/a.mkv"


def test_a_second_library_given_the_folder_takes_nothing_from_the_first(house):
    house.on_disk("films/Alpha/a.mkv")
    house.listed = {
        "1": [film("a", f"{THEIRS}/films/Alpha/a.mkv")],
        "3": [film("b", f"{THEIRS}/attic/Alpha/a.mkv")],
    }
    house.run()
    house.keeps_in("3", "movie", house.film_root)
    house.plex_folders(**{"1": [f"{THEIRS}/films"], "3": [f"{THEIRS}/attic"]})
    house.run()

    assert house.row("a")["file_path"] == f"{house.films}/Alpha/a.mkv"
    assert house.row("b")["file_path"] == f"{THEIRS}/attic/Alpha/a.mkv"


def test_while_a_disk_does_not_answer_nothing_is_decided(house, monkeypatch):
    raw = f"{THEIRS}/films/Alpha/a.mkv"
    house.on_disk("films/Alpha/a.mkv")
    house.listed = {"1": [film("a", raw)]}

    asked = []

    def hangs(folders, *_a):
        asked.append(set(folders))
        return {}

    with monkeypatch.context() as hung:
        hung.setattr(on_disk, "look_at_all", hangs)
        house.run()
    # All its folders were looked at in one go, for one wait.
    assert asked == [{f"{THEIRS}/films", str(house.films)}]
    assert house.row("a")["file_path"] == raw

    house.run()
    assert house.row("a")["file_path"] == f"{house.films}/Alpha/a.mkv"


def test_what_is_mapped_already_is_not_taken_for_a_path_of_plexs(house):
    """The folder a library is mapped onto is, by name, the one Plex keeps another in."""
    house.on_disk("films/One/one.mkv", "extra/Two/two.mkv")
    house.plex_folders(**{"1": [str(house.shows)], "2": [str(house.films)]})
    house.listed = {"1": [film("a", f"{house.shows}/One/one.mkv")]}
    house.run()

    extra = store.add_root_folder(house.conn, "movie", str(house.media / "extra"), STAMP)
    house.keeps_in("3", "movie", extra)
    house.plex_folders(
        **{"1": [str(house.shows)], "2": [str(house.films)], "3": [f"{THEIRS}/extra"]}
    )
    house.listed["3"] = [film("b", f"{THEIRS}/extra/Two/two.mkv")]
    house.run_unread()

    assert house.row("a")["file_path"] == f"{house.films}/One/one.mkv"


def test_a_small_folder_late_in_plexs_listing_is_found(house):
    many = [film(f"o{n}", f"/p/old/A{n}/a.mkv") for n in range(1100)]
    house.on_disk("films/Late/l.mkv")
    house.plex_folders(**{"1": ["/p/old", "/p/films"]})
    house.listed = {"1": [*many, film("late", "/p/films/Late/l.mkv")]}
    house.run()

    assert house.row("late")["file_path"] == f"{house.films}/Late/l.mkv"


def test_a_folder_with_few_of_the_files_is_not_the_librarys(house):
    raw = [f"{THEIRS}/films/T{n}/x.mkv" for n in range(4)]
    copy = Path(house.write(house.films / "T0" / "x.mkv"))
    house.listed = {"1": [film(f"t{n}", path) for n, path in enumerate(raw)]}
    house.run()

    assert [house.row(f"t{n}")["file_path"] for n in range(4)] == raw
    _stays(house, "t0", copy)


def test_a_folder_the_files_have_left_is_said_to_have_none_once_another_is_typed(house):
    house.on_disk("films/Alpha/a.mkv")
    house.listed = {"1": [film("a", f"{THEIRS}/films/Alpha/a.mkv")]}
    house.run()
    away = house.films.rename(house.media / "cinema")
    insert_settings(house.conn, disk_thresholds=json.dumps({"1": {"path": str(away)}}))
    house.run()
    assert plex_paths.decided(house.conn)["1"].lost

    away.rename(house.films)
    house.run()
    assert not plex_paths.decided(house.conn)["1"].lost
    assert house.row("a")["file_path"] == f"{house.films}/Alpha/a.mkv"


def test_the_record_of_a_delete_cut_short_goes_with_its_files(house):
    raw, mine = f"{THEIRS}/films/Alpha/a.mkv", f"{house.films}/Alpha/a.mkv"
    house.listed = {"1": [film("a", raw)]}
    house.run()
    house.conn.execute(
        "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, removed_files)"
        " VALUES ('a', 'scheduled_deletion', ?, ?)",
        (STAMP, json.dumps({"paths": [raw], "bytes": 5, "sizes": {raw: 5}, "left": []})),
    )
    house.conn.execute(
        "INSERT INTO delete_intents (media_item_id, target_id, started_at, files)"
        " VALUES ('a', 'movie:1:', ?, ?)",
        (STAMP, json.dumps({raw: {"size": 5}})),
    )
    house.conn.commit()
    house.on_disk("films/Alpha/a.mkv")
    house.run_unread()

    [removed] = house.conn.execute("SELECT removed_files FROM scheduled_actions").fetchone()
    [files] = house.conn.execute("SELECT files FROM delete_intents").fetchone()
    assert json.loads(removed) == {"paths": [mine], "bytes": 5, "sizes": {mine: 5}, "left": []}
    assert json.loads(files) == {mine: {"size": 5}}


def test_a_title_left_in_the_old_root_folder_stays_there(house):
    left = house.write(house.films / "Left" / "l.mkv")
    house.on_disk("films/a/a.mkv", "films/b/a.mkv")
    items = [film(n, f"{THEIRS}/films/{n}/a.mkv") for n in ("a", "b")]
    house.listed = {"1": [*items, film("left", f"{THEIRS}/films/Left/l.mkv")]}
    house.run()
    new = house.media / "cinema"
    for n in ("a", "b"):
        house.write(new / n / "a.mkv")
    house.keeps_in("1", "movie", store.add_root_folder(house.conn, "movie", str(new), STAMP))
    house.run_unread()

    assert house.row("a")["file_path"] == f"{new}/a/a.mkv"
    assert house.row("left")["file_path"] == left


def test_a_library_whose_folder_was_taken_from_it_keeps_its_titles_until_another_is_found_there(
    house,
):
    mine = Path(house.write(house.films / "Alpha" / "a.mkv"))
    raw = f"{THEIRS}/films/Alpha/a.mkv"
    house.listed = {"1": [film("a", raw)]}
    house.run()
    house.keeps_in("1", "movie", None)
    house.run()
    assert house.row("a")["file_path"] == str(mine)

    house.on_disk("films/Beta/b.mkv")
    house.keeps_in("3", "movie", house.film_root)
    house.plex_folders(**{"1": [f"{THEIRS}/films"], "3": [f"{THEIRS}/attic"]})
    house.listed["3"] = [film("b", f"{THEIRS}/attic/Beta/b.mkv")]
    house.run()

    assert house.row("a")["file_path"] == raw
    _stays(house, "a", mine)


def test_of_two_folders_of_one_name_the_one_whose_files_are_there_is_the_librarys(house):
    mine = Path(house.write(house.films / "Alpha" / "a.mkv"))
    one, two = f"{THEIRS}/one/films", f"{THEIRS}/two/films"
    house.plex_folders(**{"1": [one, two]})
    house.listed = {"1": [film("a", f"{two}/Alpha/a.mkv"), film("b", f"{one}/Beta/b.mkv")]}
    house.run()

    assert house.row("a")["file_path"] == str(mine)
    assert house.row("b")["file_path"] == f"{one}/Beta/b.mkv"


@pytest.mark.parametrize(
    ("theirs", "mine"), [("lib", "lib/films"), ("lib/films", "lib")], ids=["inside", "around"]
)
def test_a_library_that_cannot_be_placed_is_not_called_reclaimable(house, theirs, mine):
    folder = house.media / mine
    file = Path(house.write(folder / "Alpha" / "a.mkv"))
    house.keeps_in("1", "movie", store.add_root_folder(house.conn, "movie", str(folder), STAMP))
    house.plex_folders(**{"1": [str(house.media / theirs)]})
    house.listed = {"1": [film("a", f"{house.media / theirs}/Alpha/a.mkv")]}
    house.run()

    # Its folders may be deleted from; it is the file that is not where Plex says.
    assert [c.status for c in _line(house, house.media / "lib")] == ["unreadable"]
    _stays(house, "a", file)


def test_a_library_plex_keeps_in_a_windows_folder_is_left_as_plex_names_it(house):
    mine = Path(house.write(house.films / "Alpha" / "a.mkv"))
    raw = r"D:\films/Alpha/a.mkv"
    house.plex_folders(**{"1": [r"D:\films"]})
    house.listed = {"1": [film("a", raw)]}
    house.run()

    assert house.row("a")["file_path"] == raw
    _stays(house, "a", mine)


def test_two_libraries_plex_keeps_in_one_folder_and_mediaman_in_two_are_not_placed(house):
    other = house.media / "films4k"
    files = [Path(house.write(f / "Alpha" / "a.mkv")) for f in (house.films, other)]
    house.keeps_in("3", "movie", store.add_root_folder(house.conn, "movie", str(other), STAMP))
    house.plex_folders(**{"1": [f"{THEIRS}/films"], "3": [f"{THEIRS}/films"]})
    raw = f"{THEIRS}/films/Alpha/a.mkv"
    house.listed = {"1": [film("a", raw)], "3": [film("b", raw)]}
    house.run()

    assert [house.row(k)["file_path"] for k in ("a", "b")] == [raw, raw]
    _stays(house, "a", *files)


def test_a_file_two_libraries_list_is_one_file_though_only_one_has_a_folder(house):
    mine = Path(house.write(house.films / "Alpha" / "a.mkv"))
    raw = f"{THEIRS}/films/Alpha/a.mkv"
    house.listed = {"1": [film("a", raw)], "3": [film("b", raw)]}
    house.run()

    assert "another title uses" in _stays(house, "a", mine)


def _crossed(house: House) -> tuple[Path, Path]:
    """Two libraries whose folders Plex names the other way round, each with a film of one name,
    of its own size."""
    four = house.media / "films4k"
    house.keeps_in("3", "movie", store.add_root_folder(house.conn, "movie", str(four), STAMP))
    house.plex_folders(**{"1": [str(four)], "3": [str(house.films)]})
    small = Path(house.write(house.films / "Alpha" / "a.mkv", size=70))
    big = Path(house.write(four / "Alpha" / "a.mkv", size=100))
    house.listed = {
        "1": [film("small", f"{four}/Alpha/a.mkv", size=70)],
        "3": [film("big", f"{house.films}/Alpha/a.mkv", size=100)],
    }
    return small, big


def test_folders_that_swap_names_are_each_taken_for_its_own(house):
    small, big = _crossed(house)
    for _ in range(2):
        house.run()

    assert house.row("small")["file_path"] == str(small)
    assert house.row("big")["file_path"] == str(big)
    house.evict("small")
    assert big.exists() and not small.exists()


@pytest.mark.parametrize("rooted", [True, False], ids=["its own root folder", "no root folder"])
@pytest.mark.parametrize("run", ["sync_library", "run_scan"])
def test_a_library_is_never_mapped_by_anothers_folders(house, rooted, run):
    """Plex keeps it inside a folder that mediaman has elsewhere, and both see it alike."""
    data = house.media / "data"
    file = Path(house.write(data / "kids" / "Kid" / "k.mkv"))
    root = store.add_root_folder(house.conn, "movie", str(data / "kids"), STAMP)
    house.keeps_in("3", "movie", root if rooted else None)
    house.plex_folders(**{"1": [str(data)], "3": [str(data / "kids")]})
    house.on_disk("films/Alpha/a.mkv")
    house.listed = {
        "1": [film("a", f"{data}/Alpha/a.mkv")],
        "3": [film("k", str(file))],
    }
    for _ in range(2):
        house.run(run)

    assert house.row("a")["file_path"] == f"{house.films}/Alpha/a.mkv"
    _goes_as_plex_names_it(house, "k", file, data / "kids")


@pytest.mark.parametrize("way", ["equal", "unequal"])
@pytest.mark.parametrize("folders", ["a folder a season", "one folder"])
def test_a_kept_show_is_kept_after_its_library_moved_in_two_steps(house, way, folders):
    """Plex has the new folder first, and new keys with it; mediaman's root folder comes later."""
    new = house.media / "new shows"
    old_at, new_at = (str(house.shows), str(new)) if way == "equal" else ("/p/old", "/p/new")
    sub = "/S1" if folders == "a folder a season" else ""
    names = ["Kept", *(f"O{n}" for n in range(6))]
    house.on_disk(*[f"shows/{n}{sub}/one.mkv" for n in names])
    house.plex_folders(**{"2": [old_at]})
    house.listed["2"] = [season(f"old {n}", f"{old_at}/{n}{sub}", show=n) for n in names]
    house.run()
    house.conn.execute(
        "INSERT INTO kept_shows (show_rating_key, show_title, action, created_at)"
        " VALUES ('old Kept-show', 'Kept', 'protected_forever', ?)",
        (STAMP,),
    )
    house.conn.commit()
    house.shows.rename(new)
    house.plex_folders(**{"2": [new_at]})
    house.listed["2"] = [season(f"new {n}", f"{new_at}/{n}{sub}", show=n) for n in names]
    house.run()
    house.run()
    house.keeps_in("2", "tv", store.add_root_folder(house.conn, "tv", str(new), STAMP))
    house.run()

    assert house.row("new Kept")["file_path"] == f"{new}/Kept{sub}"
    assert "it is kept" in house.evict("new Kept")
    kept_shows = [r[0] for r in house.conn.execute("SELECT show_rating_key FROM kept_shows")]
    assert sorted(kept_shows) == ["new Kept-show", "old Kept-show"]


def test_titles_are_brought_in_through_a_link_to_the_root_folder(house):
    link = house.media / "link"
    link.symlink_to(house.films)
    house.on_disk("films/Alpha/a.mkv")
    house.plex_folders(**{"1": [str(link)]})
    house.listed["1"] = [film("a", f"{link}/Alpha/a.mkv", tmdb=5)]
    house.run()
    house.plex.get_libraries.return_value = [
        {"id": "1", "type": "movie", "title": "Films", "folders": [str(link)]}
    ]

    adopt_from_plex(
        house.conn, house.plex, None, now=STAMP,
        from_plex=plex_paths.path_mapper(house.conn), names={"1": "Films"},
    )  # fmt: skip

    brought = house.conn.execute("SELECT title, path FROM engine_movies").fetchall()
    assert [tuple(row) for row in brought] == [("a", "Alpha")]


@pytest.mark.parametrize("why", ["Plex does not say", "the root folder has none of them"])
def test_a_path_that_names_another_librarys_file_takes_none_of_another_size(house, why):
    small, big = _crossed(house)
    if why.startswith("Plex"):
        house.plex.some_files = MagicMock(side_effect=ValueError)
    else:
        other = house.media / "other"
        other.mkdir()
        root = store.add_root_folder(house.conn, "movie", str(other), STAMP)
        house.keeps_in("1", "movie", root)
    house.run()

    _stays(house, "small", small, big)


def test_a_path_that_climbs_out_is_stored_as_it_is_and_refused(house):
    mine = Path(house.write(house.films / "Alpha" / "a.mkv"))
    raw = f"{THEIRS}/films/Beta/../Alpha/a.mkv"
    house.listed = {"1": [film("a", raw)]}
    house.run()

    assert house.row("a")["file_path"] == raw
    _stays(house, "a", mine)


def test_a_link_out_of_the_folder_is_refused(house, tmp_path):
    outside = Path(house.write(tmp_path / "private" / "a.mkv"))
    (house.films / "Alpha").symlink_to(outside.parent)
    house.listed = {"1": [film("a", f"{THEIRS}/films/Alpha/a.mkv")]}
    house.run()

    assert house.row("a")["file_path"] == f"{house.films}/Alpha/a.mkv"
    _stays(house, "a", outside)


# --- A library on several disks ----------------------------------------------


def _second_disk(house: House, *, plex_path: str | None = None) -> Path:
    """Give library 1 a films folder on a second disk, as Plex keeps it too."""
    folder = house.media.parent / "flash" / "films"
    folder.mkdir(parents=True)
    (folder / "keep.txt").write_text("x")
    root = store.add_root_folder(house.conn, "movie", str(folder), STAMP)
    house.conn.execute(
        "INSERT INTO engine_disks (id, name, path, shared, added_at) VALUES (7, 'Flash', ?, 1, ?)",
        (str(folder.parent), STAMP),
    )
    house.conn.execute(
        "UPDATE engine_root_folders SET disk_id = 7, plex_library_id = '1', plex_path = ?"
        " WHERE id = ?",
        (plex_path, root),
    )
    house.conn.commit()
    house.plex_folders(**{"1": [f"{THEIRS}/films", "/elsewhere/films"]})
    return folder


@pytest.mark.parametrize("told", [None, "/elsewhere/films"])
def test_each_disk_folder_is_mapped_by_itself(house, told):
    flash = _second_disk(house, plex_path=told)
    house.on_disk("films/One/One.mkv")
    house.write(flash / "Two" / "Two.mkv")
    house.listed["1"] = [
        film("one", f"{THEIRS}/films/One/One.mkv"),
        film("two", "/elsewhere/films/Two/Two.mkv"),
    ]

    house.run()

    assert house.row("one")["file_path"] == str(house.films / "One" / "One.mkv")
    assert house.row("two")["file_path"] == str(flash / "Two" / "Two.mkv")

    # A disk that leaves takes its own folder with it, and nothing is moved onto another.
    house.plex_folders(**{"1": [f"{THEIRS}/films"]})
    house.run_without_plex()
    assert house.row("two")["file_path"] == str(flash / "Two" / "Two.mkv")


def _two_versions(house: House, flash: Path) -> tuple[Path, Path]:
    here, there = house.films / "One" / "One.mkv", flash / "One" / "One.mkv"
    house.write(here)
    house.write(there, size=200)
    item = film("one", str(here))
    item["tracked_files"].append({"path": str(there), "size": 200})
    item["versions"] = [[{"path": str(here), "size": 100}], [{"path": str(there), "size": 200}]]
    house.listed["1"] = [item]
    house.plex_folders(**{"1": [str(house.films), str(flash)]})
    return here, there


def test_a_title_is_listed_by_the_copy_on_the_disk_that_is_there(house):
    flash = _second_disk(house)
    here, there = _two_versions(house, flash)
    house.run()
    assert house.row("one")["file_path"] == str(here)

    house.films.rename(house.media / "unplugged")
    house.run("run_scan")

    row = house.row("one")
    assert (row["file_path"], row["file_size_bytes"]) == (str(there), 200)
    assert json.loads(row["tracked_files"]) == [{"path": str(there), "size": 200}]


def test_a_title_with_two_copies_is_listed_by_the_engines_current_file(house):
    flash = _second_disk(house)
    here, there = _two_versions(house, flash)
    [root] = house.conn.execute(
        "SELECT id FROM engine_root_folders WHERE path = ?", (str(flash),)
    ).fetchone()
    movie = store.add_movie(
        house.conn, tmdb_id=5, title="One", now=STAMP, year=2020,
        root_folder_id=root, path="One",
    )  # fmt: skip
    store.add_movie_file(house.conn, movie, "One.mkv", STAMP)

    house.run()

    row = house.row("one")
    assert row["file_path"] == str(there)
    assert {f["path"] for f in json.loads(row["tracked_files"])} == {str(here), str(there)}


def test_a_deleted_film_on_a_second_disk_is_not_listed_again(house):
    flash = _second_disk(house)
    (house.films / "One").mkdir()
    gone = str(flash / "Two" / "Two.mkv")
    log_audit(house.conn, "old", "deleted", "Deleted", actor="admin")
    house.conn.commit()
    house.listed["1"] = [film("old", gone, added=ADDED)]
    house.plex_folders(**{"1": [str(house.films), str(flash)]})

    house.run()

    assert not house.conn.execute("SELECT 1 FROM media_items WHERE id = 'old'").fetchone()
