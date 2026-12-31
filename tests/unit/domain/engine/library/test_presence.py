"""A library whose disk is away is told from a new, empty one, wherever its mount point is left."""

from __future__ import annotations

import errno
import json
import os
import threading

import pytest

from mediaman.domain.engine import config_store
from mediaman.domain.engine.importing.run import mark_root
from mediaman.domain.engine.library import places, plex_paths, presence, store
from mediaman.platform.storage import disk_reads
from tests.helpers.factories import insert_media_item, insert_settings

ISO = "2026-03-01T12:00:00+00:00"


@pytest.fixture
def library(conn, tmp_path):
    """An empty library folder."""
    folder = tmp_path / "tv"
    folder.mkdir()
    store.add_root_folder(conn, "tv", str(folder), ISO)
    return folder


def _unplug(folder, *, incoming):
    """Leave the empty mount point, with what the download client makes again in it."""
    kept = folder.with_name("unplugged")
    folder.rename(kept)
    folder.mkdir()
    if incoming:
        (folder / ".mediaman-incoming" / "mm-tv").mkdir(parents=True)
    return kept


def _film(conn, library):
    """A file the engine records in the library."""
    [root] = store.list_root_folders(conn)
    series = store.add_series(conn, tmdb_id=1, title="Show", now=ISO, root_folder_id=root["id"])
    store.add_episode_file(conn, store.add_episode(conn, series, 1, 1), "e.mkv", ISO)
    (library / "Show").mkdir()


def _said(conn):
    return presence.said_of_choice(conn, [r["path"] for r in store.list_root_folders(conn)])


def test_a_new_empty_folder_is_used_as_soon_as_it_is_chosen(conn, library):
    presence.choose(conn, mark_root, [str(library)])

    assert (library / presence.MARKER).is_file()
    assert presence.away(conn) == []


def test_an_empty_folder_is_not_marked_by_a_start_or_a_regular_look(conn, library):
    """A mount point whose disk is away looks just like this."""
    presence.note_seen(conn, mark_root)
    presence.note_seen(conn, mark_root)
    presence.choose(conn, mark_root, [str(library.with_name("films"))])  # says nothing of this one

    assert not (library / presence.MARKER).exists()
    assert presence.away(conn) == [str(library)]


@pytest.mark.parametrize("left", ["the marker", "a bare mount point"])
def test_a_library_that_turns_empty_is_away_until_its_files_are_back(conn, library, left):
    _film(conn, library)
    presence.note_seen(conn, mark_root)
    disk = _unplug(library, incoming=False)
    if left == "the marker":
        mark_root(str(library))

    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == [str(library)]
    library.rename(library.with_name("mount-point"))
    disk.rename(library)
    assert presence.away(conn) == []


def test_a_library_whose_last_title_was_removed_is_still_there(conn, library):
    _film(conn, library)
    presence.note_seen(conn, mark_root)
    (library / "Show").rmdir()
    conn.execute("UPDATE engine_episodes SET file_id = NULL")

    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == []


def test_a_library_emptied_by_hand_is_used_again_once_it_is_chosen_again(conn, library):
    _film(conn, library)
    presence.note_seen(conn, mark_root)
    _unplug(library, incoming=False)

    presence.choose(conn, mark_root, [str(library)], [str(library)])
    presence.note_seen(conn, mark_root)
    assert presence.away(conn) == []

    # That word holds only until the folder holds something again.
    (library / "Show").mkdir()
    presence.note_seen(conn, mark_root)
    (library / "Show").rmdir()
    assert presence.away(conn) == [str(library)]


def test_a_folder_chosen_while_its_disk_was_away_is_away_when_the_disk_goes_again(conn, library):
    presence.choose(conn, mark_root, [str(library)])  # on the bare mount point
    mount_point = library.rename(library.with_name("mount-point"))
    (library / "Show").mkdir(parents=True)  # the disk comes back over it
    presence.note_seen(conn, mark_root)
    presence.note_seen(conn, mark_root)
    library.rename(library.with_name("disk"))
    mount_point.rename(library)  # and goes again, with nothing recorded of what it holds

    assert presence.away(conn) == [str(library)]


def test_an_empty_folder_plex_lists_titles_in_is_away_though_it_was_just_chosen(conn, library):
    insert_media_item(conn, id="t", file_path=f"{library}/Show/s01e01.mkv")
    presence.choose(conn, mark_root, [str(library)])
    assert presence.away(conn) == [str(library)]
    assert _said(conn) == [presence.AWAY.format(folder=library)]

    presence.choose(conn, mark_root, [str(library)], [str(library)])
    assert presence.away(conn) == []


def test_a_new_folder_is_not_away_for_titles_plex_lists_at_paths_nothing_places(conn, library):
    _plex_elsewhere(conn, library, listed=False)

    presence.choose(conn, mark_root, [str(library)])
    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == []


def test_a_folder_that_takes_no_writing_is_told_so_and_not_called_away(conn, library):
    library.chmod(0o555)
    try:
        presence.choose(conn, mark_root, [str(library)])
        assert list(library.iterdir()) == []
    finally:
        library.chmod(0o755)
    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == presence.unmarked(conn) == [str(library)]
    said = presence.UNMARKED.format(folder=library)
    assert presence.why_away(conn, str(library)) == said
    assert _said(conn) == [said]
    presence.choose(conn, mark_root, [str(library)])
    assert (presence.unmarked(conn), presence.away(conn)) == ([], [])


@pytest.mark.parametrize(
    ("holds", "said"),
    [
        ((False,), ["Your library folder is empty now. New titles go there."]),
        ((False, False), ["Your library folders are empty now. New titles go there."]),
        ((True, False), ["One of your library folders is empty now. New titles go there."]),
        ((True,), []),
    ],
)
def test_nothing_is_said_of_chosen_folders_but_that_some_are_empty(conn, library, holds, said):
    # tmp_path is on the database's own disk, which is nothing to tell of.
    films = library.with_name("films")
    films.mkdir()
    folders = [library, films][: len(holds)]
    if len(folders) > 1:
        store.add_root_folder(conn, "movie", str(films), ISO)
    for folder, has in zip(folders, holds, strict=True):
        if has:
            (folder / "Title").mkdir()
    presence.choose(conn, mark_root, [str(f) for f in folders])

    assert _said(conn) == said
    assert presence.away(conn) == []


def test_a_disk_that_came_back_over_a_chosen_mount_point_is_there_once_its_last_title_is_removed(
    conn, library
):
    presence.choose(conn, mark_root, [str(library)])  # on the bare mount point
    mount_point = library.rename(library.with_name("mount-point"))
    (library / "Film").mkdir(parents=True)  # the disk comes back over it
    presence.note_seen(conn, mark_root)
    (library / "Film").rmdir()
    presence.note_seen(conn, mark_root)
    assert presence.away(conn) == []

    library.rename(library.with_name("disk"))
    mount_point.rename(library)
    assert presence.away(conn) == [str(library)]


def _notes(conn, library, noted):
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, ?)", (f"library_seen:{library}", noted)
    )


@pytest.mark.parametrize("noted", ["empty", "unmarked"])
def test_a_folder_never_used_before_is_taken_when_it_is_named_and_no_other_is(conn, library, noted):
    _notes(conn, library, noted)
    films = library.with_name("films")
    films.mkdir()
    store.add_root_folder(conn, "movie", str(films), ISO)
    _notes(conn, films, noted)

    presence.choose(conn, mark_root, [str(library)])

    assert presence.away(conn) == [str(films)]
    assert not (films / presence.MARKER).exists()


def test_a_regular_look_between_the_save_and_the_choice_leaves_nothing_away(conn, library):
    presence.note_seen(conn, mark_root)

    presence.choose(conn, mark_root, [str(library)])

    assert presence.away(conn) == []


@pytest.mark.parametrize("silent", ["to a look", "to writing"])
def test_a_folder_chosen_while_its_disk_is_silent_is_said_to_be_waking(
    conn, library, monkeypatch, silent
):
    def no_answer(folder):
        raise TimeoutError

    if silent == "to a look":
        monkeypatch.setattr(presence, "look", no_answer)
    presence.choose(conn, no_answer, [str(library)])
    presence.note_seen(conn, mark_root)
    presence._looks.reset()

    assert _said(conn) == [presence.WAKING.format(folder=library)]


def test_a_library_that_cannot_be_written_to_is_told_so_and_stays_there(conn, library):
    """A real folder without the right to write in it, through the choice and regular looks."""
    _film(conn, library)
    library.chmod(0o555)
    if presence.os.access(library, presence.os.W_OK):
        pytest.skip("root may write anywhere")
    try:
        presence.choose(conn, mark_root, [str(library)])
        [line] = _said(conn)
        assert "can’t write" in line and str(library) in line
        for _ in range(2):
            presence.note_seen(conn, mark_root)
            presence._looks.reset()  # a start knows nothing of earlier looks
            assert presence.unwritable(conn) == [str(library)]
            assert presence.away(conn) == []
    finally:
        library.chmod(0o755)

    presence.note_seen(conn, mark_root)
    assert presence.unwritable(conn) == []
    assert (library / presence.MARKER).is_file()


def test_a_mount_point_is_away_after_its_disk_was_chosen_again(conn, library):
    presence.choose(conn, mark_root, [str(library)])  # on the bare mount point
    mount_point = library.rename(library.with_name("mount-point"))
    library.mkdir()  # the disk comes back over it, and is emptied
    presence.note_seen(conn, mark_root)
    presence.choose(conn, mark_root, [str(library)], [str(library)])
    assert presence.away(conn) == []

    library.rename(library.with_name("disk"))
    mount_point.rename(library)
    assert presence.away(conn) == [str(library)]


def test_a_choice_marks_no_folder_it_did_not_name(conn, library):
    films = library.with_name("films")
    films.mkdir()
    store.add_root_folder(conn, "movie", str(films), ISO)

    presence.choose(conn, mark_root, [str(library)])

    assert (library / presence.MARKER).is_file() and not (films / presence.MARKER).exists()


def test_a_library_mediaman_may_not_open_is_told_of_as_that_until_it_may(conn, library):
    _film(conn, library)
    presence.note_seen(conn, mark_root)
    library.chmod(0)
    if presence.os.access(library, presence.os.R_OK):
        pytest.skip("root may read anywhere")
    try:
        presence.choose(conn, mark_root, [str(library)], [str(library)])
        presence.note_seen(conn, mark_root)
        assert presence.disconnected(conn) == [str(library)]  # so nothing in it is taken as gone
        for told in (_said(conn), [presence.why_away(conn, str(library))]):
            assert len(told) == 1 and "permissions" in told[0]
            assert "connected" not in told[0] and "waking" not in told[0]
    finally:
        library.chmod(0o755)
    assert (presence.away(conn), presence.unwritable(conn)) == ([], [])


def test_a_library_that_holds_something_is_marked(conn, library):
    (library / "Show").mkdir()

    presence.note_seen(conn, mark_root)

    assert (library / presence.MARKER).is_file()
    assert presence.away(conn) == []


@pytest.mark.parametrize("incoming", [False, True])
def test_an_emptied_library_is_away_without_its_marker_and_there_again_with_it(
    conn, library, incoming
):
    (library / "Show").mkdir()
    presence.note_seen(conn, mark_root)
    disk = _unplug(library, incoming=incoming)

    presence.note_seen(conn, mark_root)

    # The mount point left behind is not marked, or it would pass for the library from then on.
    assert not (library / presence.MARKER).exists()
    assert presence.away(conn) == [str(library)]
    library.rename(library.with_name("mount-point"))
    disk.rename(library)
    assert presence.away(conn) == []


def test_a_marker_on_a_mount_point_does_not_pass_for_a_library_with_titles(conn, library):
    insert_media_item(conn, id="t", file_path=f"{library}/Show/s01e01.mkv")
    (library / presence.MARKER).touch()
    assert presence.away(conn) == [str(library)]

    (library / "Show").mkdir()
    assert presence.away(conn) == []


def test_a_library_that_cannot_be_read_is_away(conn, library, monkeypatch):
    def broken(folder):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(presence.os, "scandir", broken)

    assert presence.away(conn) == [str(library)]


@pytest.mark.parametrize("code", [errno.EIO, errno.EBADF])
def test_a_library_whose_marker_cannot_be_read_from_its_disk_is_away(
    conn, library, monkeypatch, code
):
    (library / "Show").mkdir()
    mark_root(str(library))

    def pulled(*args):
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(places, "is_shared", lambda conn: True)
    monkeypatch.setattr(presence.os, "posix_fadvise", pulled, raising=False)

    assert presence.away(conn) == [str(library)]
    assert presence.disconnected(conn) == [str(library)]


def test_only_disks_that_share_the_libraries_are_read_past_the_cache(conn, disk, monkeypatch):
    asked = []
    monkeypatch.setattr(presence.os, "posix_fadvise", lambda *how: asked.append(how), raising=False)

    presence.away(conn)
    presence.note_seen(conn, mark_root)
    assert asked == []  # one disk, left to sleep

    conn.execute(
        "INSERT INTO engine_disks (name, path, shared, added_at) VALUES ('Flash', '/f', 1, ?)",
        (ISO,),
    )
    presence.away(conn)
    assert len(asked) == 2  # its two folders


def test_an_empty_folder_of_another_disk_with_a_recorded_file_is_away(conn, library, tmp_path):
    other = tmp_path / "garage"
    other.mkdir()
    mark_root(str(other))
    there = store.add_root_folder(conn, "tv", str(other), ISO)
    home = store.list_root_folders(conn)[0]["id"]
    (library / "Show").mkdir()
    series = store.add_series(
        conn, tmdb_id=1, title="Show", now=ISO, root_folder_id=home, path="Show"
    )
    episode = store.add_episode(conn, series, 1, 1)
    store.add_episode_file(conn, episode, "e.mkv", ISO, root_folder_id=there)

    assert presence.away(conn) == [str(other)]
    assert presence.files_away(conn) == {("episode", episode)}
    assert presence.titles_away(conn) == {("tv", series)}
    assert presence.library_away(conn, "tv", series) is None


def test_a_folder_that_is_always_slow_to_list_is_there_at_the_next_look(conn, library, monkeypatch):
    (library / "Show").mkdir()
    clock = [100.0]
    monkeypatch.setattr(disk_reads.time, "monotonic", lambda: clock[0])
    look = presence.look

    def slow(folder):
        found = look(folder)
        clock[0] += 3
        return found

    monkeypatch.setattr(presence, "look", slow)
    try:
        assert presence.away(conn) == [str(library)]
        for read in [t for t in threading.enumerate() if t.name == "disk-read"]:
            read.join(5)
        clock[0] += 60  # the ticker comes once a minute
        assert presence.away(conn) == []
    finally:
        presence._looks.reset()


def test_a_disk_is_told_of_as_away_only_once_it_has_been_silent_for_longer_than_a_waking_one(
    conn, library, monkeypatch
):
    monkeypatch.setattr(presence._looks, "read_all", lambda folders, read: dict.fromkeys(folders))
    now = [100.0]
    monkeypatch.setattr(presence.time, "monotonic", lambda: now[0])
    try:
        assert (presence.away(conn), presence.disconnected(conn)) == ([str(library)], [])
        now[0] += presence.SILENT_S
        assert presence.disconnected(conn) == [str(library)]
    finally:
        presence._silent.clear()


def test_a_disk_that_has_answered_the_engine_since_is_waited_for_anew_when_silent_again(
    conn, library, monkeypatch
):
    read_all, silent, now = presence._looks.read_all, [True], [100.0]
    monkeypatch.setattr(
        presence._looks,
        "read_all",
        lambda folders, read: dict.fromkeys(folders) if silent[0] else read_all(folders, read),
    )
    monkeypatch.setattr(presence.time, "monotonic", lambda: now[0])
    try:
        assert presence.disconnected(conn) == []
        silent[0] = False
        presence.note_seen(conn, mark_root)  # the engine's own look, with nothing else asking
        silent[0], now[0] = True, now[0] + 30 * 60
        assert presence.disconnected(conn) == []
    finally:
        presence._silent.clear()


def test_an_emptied_library_mediaman_could_not_mark_is_away(conn, library):
    (library / "Show").mkdir()
    presence.note_seen(conn, lambda _: False)
    _unplug(library, incoming=True)

    assert presence.away(conn) == [str(library)]


def test_a_library_the_engine_has_files_in_is_not_marked_as_new_when_it_is_found_empty(
    conn, library
):
    """At the first look, before anything was noted, with its disk away."""
    root = conn.execute("SELECT id FROM engine_root_folders").fetchone()[0]
    series = store.add_series(conn, tmdb_id=1, title="Show", now=ISO, root_folder_id=root)
    store.add_episode_file(conn, store.add_episode(conn, series, 1, 1), "e.mkv", ISO)

    presence.note_seen(conn, mark_root)

    assert not (library / presence.MARKER).exists()
    assert presence.away(conn) == [str(library)]
    assert presence.why_away(conn, str(library)) == presence.AWAY.format(folder=library)


def test_a_library_folder_that_was_never_there_is_away_until_it_is_made(conn, library):
    library.rmdir()
    presence.note_seen(conn, mark_root)
    assert presence.away(conn) == [str(library)]

    library.mkdir()
    (library / "Show").mkdir()
    presence.note_seen(conn, mark_root)
    assert presence.away(conn) == [] and (library / presence.MARKER).is_file()


def test_a_download_clients_hidden_folder_does_not_make_an_empty_one_the_library(conn, library):
    (library / ".mediaman-incoming").mkdir()

    presence.note_seen(conn, mark_root)

    assert not (library / presence.MARKER).exists()
    assert presence.away(conn) == [str(library)]


def _plex_elsewhere(conn, library, *, listed=True):
    """A title Plex lists in *library*, which it sees as /data/tv; *listed*: mediaman knows that."""
    [root] = store.list_root_folders(conn)
    config_store.set_library_settings(conn, "1", kind="tv", root_folder_id=root["id"])
    if listed:
        insert_settings(conn, setup_plex_locations='{"1": ["/data/tv"]}')
    insert_media_item(conn, id="p", plex_library_id=1, file_path="/data/tv/Show/s01e01.mkv")


@pytest.mark.parametrize("listed", [True, False], ids=["mapped", "cannot-tell"])
@pytest.mark.parametrize("marker", [True, False], ids=["marked", "bare"])
def test_a_disk_is_away_though_plex_names_its_titles_at_paths_of_its_own(
    conn, library, marker, listed
):
    (library / "Show").mkdir()
    _plex_elsewhere(conn, library, listed=listed)
    presence.note_seen(conn, mark_root)

    _unplug(library, incoming=False)
    if marker:
        (library / presence.MARKER).touch()  # left on the mount point
    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == [str(library)]


def test_titles_of_another_library_that_cannot_be_placed_keep_no_folder_away(conn, library):
    [root] = store.list_root_folders(conn)
    config_store.set_library_settings(conn, "1", kind="tv", root_folder_id=root["id"])
    insert_media_item(conn, id="h", plex_library_id=2, file_path="/data/home/a.mkv")
    other = library.with_name("films")
    other.mkdir()
    config_store.set_library_settings(
        conn,
        "2",
        kind="movie",
        root_folder_id=store.add_root_folder(conn, "movie", str(other), ISO),
    )
    (library / "Show").mkdir()
    presence.note_seen(conn, mark_root)
    (library / "Show").rmdir()

    assert str(library) not in presence.away(conn)


def test_the_files_of_mediamans_own_are_not_something_a_folder_holds(library):
    (library / presence.MARKER).touch()

    assert not presence.look(str(library)).holds


def _chosen_while_shut(conn, library):
    """A library whose recorded file is gone, chosen while it took no writing, then mended."""
    _film(conn, library)
    (library / "Show").rmdir()
    library.chmod(0o555)
    try:
        if os.access(library, os.W_OK):
            pytest.skip("root may write anywhere")
        presence.choose(conn, mark_root, [str(library)])
    finally:
        library.chmod(0o755)


def test_a_mended_folder_whose_recorded_files_are_gone_is_away_and_not_unwritable(conn, library):
    _chosen_while_shut(conn, library)
    presence.note_seen(conn, mark_root)

    assert presence.unwritable(conn) == []
    assert presence.away(conn) == [str(library)]
    assert presence.why_away(conn, str(library)) == presence.AWAY.format(folder=library)
    assert not (library / presence.MARKER).exists()


def test_a_disk_back_with_its_files_is_not_unwritable_before_the_next_look(conn, library):
    _chosen_while_shut(conn, library)
    (library / "Show").mkdir()

    assert presence.unwritable(conn) == presence.away(conn) == []


def test_choosing_a_mended_folder_again_once_is_enough(conn, library):
    _chosen_while_shut(conn, library)

    presence.choose(conn, mark_root, [str(library)], [str(library)])

    assert presence.away(conn) == presence.unwritable(conn) == []


@pytest.fixture
def disk(conn, tmp_path):
    """A shared disk with a folder for films and one for shows, a file recorded in each."""
    at = tmp_path / "disks" / "Archive"
    for name, kind in (("films", "movie"), ("shows", "tv")):
        (at / name).mkdir(parents=True)
        store.add_root_folder(conn, kind, str(at / name), ISO)
    conn.execute(
        "INSERT INTO engine_disks (name, path, shared, added_at) VALUES ('Archive', ?, 1, ?)",
        (str(at), ISO),
    )
    conn.execute("UPDATE engine_root_folders SET disk_id = (SELECT id FROM engine_disks)")
    roots = {r["path"]: r["id"] for r in store.list_root_folders(conn)}
    film = store.add_movie(
        conn, tmdb_id=2, title="Film", now=ISO, root_folder_id=roots[str(at / "films")]
    )
    store.add_movie_file(conn, film, "f.mkv", ISO)
    series = store.add_series(
        conn, tmdb_id=1, title="Show", now=ISO, root_folder_id=roots[str(at / "shows")]
    )
    episode = store.add_episode(conn, series, 1, 1)
    store.add_episode_file(conn, episode, "e.mkv", ISO)
    for name in ("films", "shows"):
        (at / name / "Title").mkdir()
    presence.note_seen(conn, mark_root)
    return at


@pytest.mark.parametrize("marker", ["kept", "deleted"])
def test_a_folder_emptied_on_a_shared_disk_is_used_as_it_is(conn, disk, marker):
    (disk / "films" / "Title").rmdir()
    if marker == "deleted":
        (disk / "films" / presence.MARKER).unlink()
    assert presence.away(conn) == [str(disk / "films")]

    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == []
    assert (disk / "films" / presence.MARKER).is_file()


def test_a_shared_disk_that_is_pulled_is_away_with_every_folder(conn, disk):
    disk.rename(disk.with_name("unplugged"))
    for name in ("films", "shows"):
        (disk / name / ".mediaman-incoming").mkdir(parents=True)

    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == [str(disk / "films"), str(disk / "shows")]
    assert not (disk / "films" / presence.MARKER).exists()


def test_an_emptied_folder_of_a_disk_that_is_not_shared_waits_for_a_person(conn, disk):
    conn.execute("UPDATE engine_disks SET shared = 0")
    (disk / "films" / "Title").rmdir()

    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == [str(disk / "films")]


def test_a_person_is_not_sent_to_say_so_about_a_folder_of_a_shared_disk(conn, disk):
    said = presence.why_away(conn, str(disk / "films"))

    assert "disk is back" in said and "Settings" not in said


STATES = pytest.mark.parametrize(
    "state", ["away_since = NULL", "away_since = 'then'", "state = 'gone', shared = 0"]
)
_THERE, _AWAY = [], ["films", "shows"]


@pytest.mark.parametrize(
    ("films", "shows", "away"),
    [
        ("own", "own", _THERE),
        ("own", None, _THERE),
        (None, "other", _AWAY),
        (None, None, _AWAY),
        ("other", "other", _AWAY),
        ("unreadable", "other", _THERE),
    ],
)
@STATES
def test_a_disk_is_told_by_the_words_of_its_folders(conn, disk, films, shows, away, state):
    noted = "SELECT * FROM engine_meta WHERE key LIKE 'library_seen:%' ORDER BY key"
    before = [tuple(row) for row in conn.execute(noted)]
    conn.execute(f"UPDATE engine_disks SET {state}")
    for name, word in (("films", films), ("shows", shows)):
        marker = disk / name / presence.MARKER
        if word is None:
            marker.unlink()
        elif word == "unreadable":
            marker.write_text("")
        elif word == "other":
            marker.write_text(f"another {name}")
    left = {f: f.read_bytes() for f in disk.rglob(presence.MARKER)}

    assert presence.away(conn) == [str(disk / name) for name in away]
    [(disk_id,)] = conn.execute("SELECT id FROM engine_disks")
    assert presence.is_replaced(conn, disk_id) is bool(away)
    presence.note_seen(conn, mark_root)

    if away:
        assert [tuple(row) for row in conn.execute(noted)] == before
        assert {f: f.read_bytes() for f in disk.rglob(presence.MARKER)} == left


@pytest.mark.parametrize("answer", ["there", "another size", "none", "no answer"])
@STATES
def test_a_disk_without_its_words_is_told_by_its_files(conn, disk, monkeypatch, answer, state):
    conn.execute(f"UPDATE engine_disks SET {state}")
    file = disk / "shows" / "e.mkv"
    conn.execute("UPDATE engine_series SET path = '.'")
    conn.execute("UPDATE engine_episode_files SET size_bytes = 4")
    file.write_bytes(b"four" if answer != "another size" else b"longer")
    if answer == "none":
        file.unlink()
    for name in ("films", "shows"):
        (disk / name / presence.MARKER).write_text("another")
    if answer == "no answer":
        monkeypatch.setattr(presence._file_reads, "read", lambda *_: None)
    folders = [str(disk / "films"), str(disk / "shows")]
    [(disk_id,)] = conn.execute("SELECT id FROM engine_disks")
    word = presence.mark_of(conn, folders[0])

    assert presence.away(conn) == ([] if answer == "there" else folders)
    assert presence.disconnected(conn) == (folders if answer in ("another size", "none") else [])
    assert presence.is_replaced(conn, disk_id) is (answer in ("another size", "none"))
    presence.note_seen(conn, mark_root)

    assert presence.mark_of(conn, folders[0]) == ("another" if answer == "there" else word)


def test_the_files_of_a_disk_with_its_words_are_not_looked_for(conn, disk, monkeypatch):
    conn.execute("UPDATE engine_episode_files SET size_bytes = 4")
    (disk / "films" / presence.MARKER).unlink()
    monkeypatch.setattr(presence, "_newest_files", lambda *_: pytest.fail("looked for files"))

    assert presence.away(conn) == []


def test_a_forgotten_folder_takes_its_word_along_unless_another_folder_has_it(conn, disk):
    films, shows = str(disk / "films"), str(disk / "shows")
    own = presence.mark_of(conn, films)
    presence.forget(conn, [films])
    assert not presence.is_known(conn, own)

    shared = presence.mark_of(conn, shows)
    (disk / "films" / presence.MARKER).write_text(shared)
    presence.note_seen(conn, mark_root)
    presence.forget(conn, [films])
    assert presence.is_known(conn, shared)


def test_naming_an_empty_folder_of_another_disk_does_not_have_the_old_one_back(conn, disk):
    shows = disk / "shows"
    (disk / "films" / presence.MARKER).write_text("another")
    (shows / presence.MARKER).unlink()
    (shows / "Title").rmdir()
    conn.execute("UPDATE engine_disks SET away_since = 'then'")
    conn.execute("UPDATE engine_meta SET value = 'empty' WHERE key = ?", (f"library_seen:{shows}",))

    presence.choose(conn, mark_root, [str(shows)])

    assert not (shows / presence.MARKER).exists()
    assert presence.away(conn) == [str(disk / "films"), str(shows)]


@pytest.mark.parametrize(
    "why", ["keeps its own library", "no word known", "one that does not answer"]
)
def test_a_disk_without_its_words_is_there_where_nothing_says_it_is_another(
    conn, disk, monkeypatch, why
):
    for name in ("films", "shows"):
        (disk / name / presence.MARKER).unlink()
    conn.execute("UPDATE engine_disks SET away_since = 'then'")
    if why == "keeps its own library":
        conn.execute("UPDATE engine_disks SET shared = 0")
    if why == "no word known":
        conn.execute("UPDATE engine_meta SET value = '1' WHERE key LIKE 'library_seen:%'")
    if why == "one that does not answer":
        monkeypatch.setattr(
            presence._looks, "read_all", lambda folders, _read: dict.fromkeys(folders)
        )
        assert presence.away(conn) and not presence.is_replaced(conn, 1)
        return

    assert presence.away(conn) == []
    presence.note_seen(conn, mark_root)
    assert (disk / "films" / presence.MARKER).is_file()


def test_a_title_plex_names_in_another_known_folder_is_still_recorded_where_it_is_mapped(
    conn, tmp_path
):
    flash, media = tmp_path / "flash" / "films", tmp_path / "media" / "films"
    for library, folder in (("1", flash), ("2", media)):
        folder.mkdir(parents=True)
        root = store.add_root_folder(conn, "movie", str(folder), ISO)
        config_store.set_library_settings(conn, library, kind="movie", root_folder_id=root)
    insert_settings(conn, setup_plex_locations=json.dumps({"1": [str(media)], "2": [str(media)]}))
    for library in ("1", "2"):
        insert_media_item(
            conn,
            id=library,
            title=f"Film {library}",
            plex_library_id=int(library),
            file_path=f"{media}/Film {library}",
        )

    assert plex_paths.recorded(conn, str(flash)) == (1, 0)
    assert plex_paths.recorded(conn, str(media)) == (2, 0)


def test_a_folder_that_is_no_library_folder_any_more_is_not_told_of_as_away(conn, library):
    gone = str(library.with_name("films"))
    library.rmdir()

    assert presence.disconnected(conn, [str(library), gone]) == [str(library)]
