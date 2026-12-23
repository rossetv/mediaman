"""A library whose disk is away is told from a new, empty one, wherever its mount point is left."""

from __future__ import annotations

import threading

import pytest

from mediaman.domain.engine import config_store
from mediaman.domain.engine.importing.run import mark_root
from mediaman.domain.engine.library import presence, store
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


def test_an_empty_library_a_person_says_is_connected_is_there_and_marked(conn, library):
    presence.note_seen(conn, mark_root)
    assert presence.waiting(conn) == [str(library)]

    assert presence.say_connected(conn, str(library), mark_root)

    assert (library / presence.MARKER).is_file()
    assert (presence.away(conn), presence.waiting(conn)) == ([], [])


def test_a_library_that_holds_something_is_marked_without_anyone_being_asked(conn, library):
    (library / "Show").mkdir()

    presence.note_seen(conn, mark_root)

    assert (library / presence.MARKER).is_file()
    assert (presence.away(conn), presence.waiting(conn)) == ([], [])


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
    assert presence.waiting(conn) == []  # a yes would not help: the titles are not there

    (library / "Show").mkdir()
    assert presence.away(conn) == []


def test_a_folder_that_is_a_library_again_after_it_was_removed_may_be_new(conn, library):
    presence.say_connected(conn, str(library), mark_root)
    conn.execute("DELETE FROM engine_root_folders")
    presence.note_seen(conn, mark_root)
    (library / presence.MARKER).unlink()

    store.add_root_folder(conn, "tv", str(library), ISO)

    assert presence.away(conn) == []


def test_a_library_that_cannot_be_read_is_away(conn, library, monkeypatch):
    def broken(folder):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(presence.os, "scandir", broken)

    assert presence.away(conn) == [str(library)]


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
    assert presence.waiting(conn) == []  # it waits for its disk, not for a yes
    assert presence.why_away(conn, str(library)) == presence.AWAY.format(folder=library)


def test_an_empty_folder_with_titles_recorded_in_it_waits_for_its_disk_not_a_yes(conn, library):
    insert_media_item(conn, id="t", file_path=f"{library}/Show/s01e01.mkv")
    presence.note_seen(conn, mark_root)

    assert presence.waiting(conn) == []


def test_a_question_once_open_stays_though_plex_records_titles_there(conn, library):
    presence.note_seen(conn, mark_root)
    insert_media_item(conn, id="t", file_path=f"{library}/Show/s01e01.mkv")
    presence.note_seen(conn, mark_root)

    assert presence.waiting(conn) == [str(library)]
    assert not (library / presence.MARKER).exists()


@pytest.mark.parametrize("noted", ["before", "by a yes"])
def test_a_folder_that_could_not_be_marked_still_waits_for_a_yes(conn, library, monkeypatch, noted):
    writable = [False]
    monkeypatch.setattr(presence.os, "access", lambda *_: writable[0])
    if noted == "before":  # what an earlier version noted where its own marking failed
        conn.execute(
            "INSERT INTO engine_meta (key, value) VALUES (?, 'unmarked')",
            (f"library_seen:{library}",),
        )
        said = presence.UNMARKED
    else:
        assert presence.say_connected(conn, str(library), lambda _: False) is False
        said = presence.SAID_UNMARKED

    presence.note_seen(conn, mark_root)  # it may be a bare mount point by now

    assert not (library / presence.MARKER).exists()
    assert (
        presence.waiting(conn) == presence.away(conn) == presence.unmarked(conn) == [str(library)]
    )
    assert presence.why_away(conn, str(library)) == said.format(folder=library)
    writable[0] = True
    if noted == "before":  # nobody was refused, so only the question is left
        assert presence.unmarked(conn) == []
        assert presence.why_away(conn, str(library)) == presence.EMPTY.format(folder=library)
    presence.say_connected(conn, str(library), mark_root)
    assert (presence.unmarked(conn), presence.away(conn)) == ([], [])


def test_a_disk_too_slow_to_mark_is_not_told_of_as_one_mediaman_cannot_write_to(conn, library):
    def slow(folder):
        raise TimeoutError

    assert presence.say_connected(conn, str(library), slow) is None

    assert presence.unmarked(conn) == []


def test_a_library_folder_that_was_never_there_is_away_until_it_is_made(conn, library):
    library.rmdir()
    presence.note_seen(conn, mark_root)
    assert presence.away(conn) == [str(library)]

    library.mkdir()
    (library / "Show").mkdir()
    presence.note_seen(conn, mark_root)
    assert presence.away(conn) == [] and (library / presence.MARKER).is_file()


def test_an_empty_folder_the_engine_finds_is_neither_marked_nor_taken_for_the_library(
    conn, library
):
    """A mount point whose disk is away looks just like this."""
    presence.note_seen(conn, mark_root)
    presence.note_seen(conn, mark_root)

    assert not (library / presence.MARKER).exists()
    assert presence.away(conn) == [str(library)]
    assert presence.why_away(conn, str(library)) == (
        f"The library folder {library} is empty, so nothing is downloaded for it. If its disk"
        " is connected, say so in Settings, Quality & Files, in the folder of its library."
    )


def test_a_download_clients_hidden_folder_does_not_make_an_empty_one_the_library(conn, library):
    (library / ".mediaman-incoming").mkdir()

    presence.note_seen(conn, mark_root)

    assert not (library / presence.MARKER).exists()
    assert presence.away(conn) == [str(library)]


def test_a_yes_counts_though_plex_records_titles_under_the_folder(conn, library):
    presence.note_seen(conn, mark_root)  # the question is opened
    insert_media_item(conn, id="t", file_path=f"{library}/Show/s01e01.mkv")

    presence.say_connected(conn, str(library), mark_root)
    presence.note_seen(conn, mark_root)  # the engine's next look keeps the yes

    assert presence.away(conn) == []
    _unplug(library, incoming=False)  # the disk goes: its mount point has no marker
    assert presence.away(conn) == [str(library)]


def test_whether_a_folder_takes_writing_is_asked_beside_the_caller(conn, library, monkeypatch):
    """So that a disk that hangs holds nobody."""

    def access(*_args):
        assert threading.current_thread() is not threading.main_thread()
        return False

    monkeypatch.setattr(presence.os, "access", access)
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, 'unmarked')", (f"library_seen:{library}",)
    )

    assert presence.unmarked(conn) == [str(library)]


def test_the_question_warns_where_plex_still_lists_titles_in_the_folder(conn, library):
    assert presence.warning(conn, str(library)) == ""
    for n, more in enumerate(({"show_rating_key": "7"}, {"show_rating_key": "7"}, {})):
        insert_media_item(conn, id=f"t{n}", file_path=f"{library}/Title {n}/file.mkv", **more)

    assert presence.warning(conn, str(library)) == (  # two seasons of one show are one title
        "Plex still lists 2 titles in this folder, so its disk may not be connected. Only say yes"
        " if it really is empty now."
    )


def test_a_yes_stands_when_the_only_title_put_into_the_folder_goes_again(conn, library):
    presence.note_seen(conn, mark_root)
    insert_media_item(conn, id="t", file_path=f"{library}/Show/s01e01.mkv")  # Plex still lists it
    presence.say_connected(conn, str(library), mark_root)
    (library / "Film").mkdir()
    presence.note_seen(conn, mark_root)

    (library / "Film").rmdir()
    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == []
    _unplug(library, incoming=False)
    assert presence.away(conn) == [str(library)]


def test_a_yes_given_on_a_bare_mount_point_ends_once_the_disk_is_back(conn, library):
    presence.note_seen(conn, mark_root)
    presence.say_connected(conn, str(library), mark_root)  # the disk is away: a wrong yes
    insert_media_item(conn, id="t", file_path=f"{library}/Show/s01e01.mkv")

    mount_point = library.rename(library.with_name("mount-point"))
    (library / "Show").mkdir(parents=True)  # the disk comes back over it
    presence.note_seen(conn, mark_root)
    library.rename(library.with_name("disk"))
    mount_point.rename(library)  # and goes again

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

    assert (presence.away(conn), presence.waiting(conn)) == ([str(library)], [])


@pytest.mark.parametrize(
    ("listed", "said"),
    [
        (True, "Plex still lists 1 title in this folder"),
        (False, "mediaman can’t place in a folder"),
    ],
    ids=["mapped", "cannot-tell"],
)
def test_the_question_of_a_folder_never_used_warns_of_titles_plex_names_elsewhere(
    conn, library, listed, said
):
    _plex_elsewhere(conn, library, listed=listed)

    assert presence.waiting(conn) == [str(library)]
    assert said in presence.warning(conn, str(library))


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


def test_a_bare_mount_point_said_connected_by_mistake_stays_away_once_the_disk_was_seen(
    conn, library
):
    presence.note_seen(conn, mark_root)
    presence.say_connected(conn, str(library), mark_root)  # the disk is away: a wrong yes
    mount_point = library.rename(library.with_name("mount-point"))
    (library / "Show").mkdir(parents=True)  # the disk comes back over it
    presence.note_seen(conn, mark_root)
    library.rename(library.with_name("disk"))
    mount_point.rename(library)  # and goes again, with nothing recorded of what it holds

    presence.note_seen(conn, mark_root)
    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == [str(library)]


def test_a_yes_is_as_before_where_its_own_file_cannot_be_written(conn, library, monkeypatch):
    real = presence.os.open

    def refuse(path, *args, **kwargs):
        if str(path).endswith(presence.CONNECTED):
            raise PermissionError(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(presence.os, "open", refuse)
    presence.note_seen(conn, mark_root)

    assert presence.say_connected(conn, str(library), mark_root)

    assert not (library / presence.CONNECTED).exists()
    (library / "Show").mkdir()
    presence.note_seen(conn, mark_root)
    (library / "Show").rmdir()
    assert presence.away(conn) == []


def test_a_read_only_folder_takes_neither_file(conn, library):
    presence.note_seen(conn, mark_root)
    library.chmod(0o555)
    try:
        assert presence.say_connected(conn, str(library), mark_root) is False
        assert list(library.iterdir()) == []
    finally:
        library.chmod(0o755)


def test_the_files_of_mediamans_own_are_not_something_a_folder_holds(library):
    (library / presence.MARKER).touch()
    (library / presence.CONNECTED).touch()

    assert not presence.look(str(library)).holds
