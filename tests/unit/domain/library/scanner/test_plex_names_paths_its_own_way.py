"""A library Plex keeps at another path than mediaman: what a scan stores of it, and what finds,
deletes and evicts its titles by it. Real files, the live engine's own tables and a Plex that
names every path its own way."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import config_store, current
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import plex_match, store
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
from mediaman.shared.time import now_iso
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
        mode="on", connect=lambda: conn, runner=SimpleNamespace(waited_for=frozenset),
        grabber=None, watcher=None, workers=None, client_for=lambda: None,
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
    # As an install is that has synced, and never had its paths mapped.
    house.conn.execute("DELETE FROM settings WHERE key LIKE 'stored_paths%'")
    house.conn.commit()
    house.run()

    assert read_whole_at() == before


@pytest.mark.parametrize(
    ("theirs", "mine"),
    [("/lib", "/lib/films"), ("/lib/films", "/lib")],
    ids=["mediaman's inside Plex's", "Plex's inside mediaman's"],
)
def test_a_path_is_mapped_once_where_one_folder_is_inside_the_other(house, theirs, mine):
    root = store.add_root_folder(house.conn, "tv", mine, STAMP)
    house.keeps_in("2", "tv", root)
    house.plex_folders(**{"2": [theirs]})
    house.listed = {"2": [season("s", f"{theirs}/Harbour Lights/Season 1", tmdb=7002)]}
    show = store.add_series(
        house.conn, tmdb_id=7001, title="Harbour Lights", now=STAMP, root_folder_id=root,
        path="Harbour Lights",
    )  # fmt: skip
    episode = store.add_episode(house.conn, show, 1, 1)
    store.add_episode_file(house.conn, episode, "Season 1/one.mkv", STAMP)
    house.conn.commit()

    for _ in range(3):
        house.run()

    assert house.row("s")["file_path"] == f"{mine}/Harbour Lights/Season 1"
    # Those that read a stored path take it as it is.
    [found] = plex_match.mismatches(house.conn)
    assert list(found.files) == [f"{mine}/Harbour Lights/Season 1/one.mkv"]
    free = store.free_folder(house.conn, "tv", root, "Harbour Lights", year=1999, tmdb_id=5)
    assert free == "Harbour Lights (1999)"
    # The file Plex plays now is still named its way.
    house.conn.execute("PRAGMA foreign_keys = OFF")
    house.conn.execute("UPDATE engine_episode_files SET imported_from_grab_id = 1")
    assert plex_match.plays_another_title(
        house.conn, "s", f"{theirs}/Harbour Lights/Season 1/one.mkv"
    )


# --- An install that stored Plex's paths ---------------------------------------


def test_what_was_kept_and_watched_under_plexs_paths_is_kept_under_mediamans(house):
    at = f"{THEIRS}/films"
    stored_before(
        house,
        ("1", film("kept", f"{at}/Kept/k.mkv")),
        ("1", film("snoozed", f"{at}/Snoozed/s.mkv")),
        ("1", film("marked", f"{at}/Marked/m.mkv")),
        ("1", film("gone", f"{at}/Gone/g.mkv")),
        *[("1", film(f"f{n}", f"{at}/More/{n}.mkv")) for n in range(6)],
    )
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
    stored_before(
        house,
        *[("1", film(n, f"{THEIRS}/films/{n}/{n}.mkv", added=ADDED)) for n in names],
    )
    for days, name in enumerate(("early", "between", "late")):
        house.write(house.films / name / f"{name}.mkv")
        house.conn.execute(
            "UPDATE media_items SET last_watched_at = ? WHERE id = ?",
            ((ADDED + timedelta(days=days)).isoformat(), name),
        )
    house.conn.commit()

    house.run()

    disk = LibraryDisk(str(house.films), ("1",), (str(house.films),), 1000, 1, True)
    line = line_for(
        house.conn, disk, playing=NOBODY, cfg=EvictionConfig("on", 20, 250, True, False),
        now=ADDED + timedelta(days=400),
    )  # fmt: skip
    assert [(c.media_item_id, c.status) for c in line] == [
        ("early", "reclaimable"), ("between", "reclaimable"), ("late", "reclaimable"),
    ]  # fmt: skip


# --- What finds a title by its path ----------------------------------------------


def test_a_title_with_no_ids_is_the_engines_by_its_folder(house):
    show = store.add_series(
        house.conn, tmdb_id=11, title="Salt Road", now=STAMP, root_folder_id=house.show_root,
        path="Salt Road (2020)",
    )  # fmt: skip
    store.add_episode(house.conn, show, 1, 1)
    house.conn.commit()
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


def test_a_file_that_is_not_the_one_plex_lists_stays(house):
    # The folder chosen for the library is another one, with a file of the same name.
    other = Path(house.write(house.films / "Alpha" / "a.mkv", size=70))
    house.listed = {"1": [film("a", f"{THEIRS}/films/Alpha/a.mkv", size=100)]}
    house.run()

    _stays(house, "a", other)


def test_a_folder_changed_since_the_scan_leaves_what_is_in_the_old_one_judged_as_before(house):
    old = Path(house.write(house.films / "Alpha" / "a.mkv", size=70))
    house.listed = {"1": [film("a", f"{THEIRS}/films/Alpha/a.mkv", size=100)]}
    house.run()
    new = house.media / "cinema"
    mine = Path(house.write(new / "Alpha" / "a.mkv"))
    house.keeps_in("1", "movie", store.add_root_folder(house.conn, "movie", str(new), STAMP))

    _stays(house, "a", old, mine)
    house.run()

    assert house.row("a")["file_path"] == str(mine)
    house.evict("a")
    assert old.exists() and not mine.exists()


def test_of_two_libraries_in_one_folder_the_one_that_gets_its_own_is_found_there(house):
    house.keeps_in("3", "movie", house.film_root)
    house.plex_folders(**{"1": [f"{THEIRS}/films"], "3": [f"{THEIRS}/attic"]})
    house.listed = {
        "1": [film("a", f"{THEIRS}/films/Alpha/a.mkv")],
        "3": [film("b", f"{THEIRS}/attic/Beta/b.mkv")],
    }
    house.run()
    new = house.media / "attic"
    new.mkdir()
    house.keeps_in("3", "movie", store.add_root_folder(house.conn, "movie", str(new), STAMP))
    answers = house.plex.get_movie_items.side_effect
    house.plex.get_movie_items.side_effect = engine_module.requests.ConnectionError
    house.run()

    # Until Plex says where each is, neither is taken for being in the other's folder.
    assert house.row("a")["file_path"] == f"{house.films}/Alpha/a.mkv"

    house.plex.get_movie_items.side_effect = answers
    house.run()
    assert house.row("a")["file_path"] == f"{house.films}/Alpha/a.mkv"
    assert house.row("b")["file_path"] == f"{new}/Beta/b.mkv"


def test_a_library_whose_folder_was_taken_from_it_points_at_nothing_of_mediamans(house):
    mine = Path(house.write(house.films / "Alpha" / "a.mkv"))
    raw = f"{THEIRS}/films/Alpha/a.mkv"
    house.listed = {"1": [film("a", raw)]}
    house.run()
    house.keeps_in("1", "movie", None)
    house.run()

    assert house.row("a")["file_path"] == raw
    _stays(house, "a", mine)


@pytest.mark.parametrize(
    "folders",
    [[f"{THEIRS}/one/films", f"{THEIRS}/two/films"], [r"D:\films"]],
    ids=["two of one name", "a Windows one"],
)
def test_a_library_whose_folder_cannot_be_told_keeps_plexs_paths(house, folders):
    mine = Path(house.write(house.films / "Alpha" / "a.mkv"))
    house.plex_folders(**{"1": folders})
    raw = f"{folders[0]}/Alpha/a.mkv"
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

    assert "also holds media that is not due" in _stays(house, "a", mine)


def test_folders_that_swap_names_are_each_taken_for_its_own(house):
    house.plex_folders(**{"1": [str(house.shows)], "2": [str(house.films)]})
    film_file = Path(house.write(house.films / "Same" / "one.mkv"))
    show_file = Path(house.write(house.shows / "Same" / "one.mkv"))
    house.listed = {
        "1": [film("a", f"{house.shows}/Same/one.mkv")],
        "2": [season("s", f"{house.films}/Same")],
    }
    for _ in range(2):
        house.run()

    assert house.row("a")["file_path"] == str(film_file)
    assert house.row("s")["file_path"] == str(show_file.parent)
    house.evict("a")
    assert show_file.exists() and not film_file.exists()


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
