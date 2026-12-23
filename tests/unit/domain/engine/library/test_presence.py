"""A library whose disk is away is told from a new, empty one, wherever its mount point is left."""

from __future__ import annotations

import itertools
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
    assert presence.away(conn) == presence.waiting(conn) == [str(library)]

    (library / "Show").mkdir()
    assert presence.away(conn) == []


def test_a_folder_that_is_a_library_again_after_it_was_removed_may_be_new(conn, library):
    presence.say_connected(conn, str(library), mark_root)
    conn.execute("DELETE FROM engine_root_folders")
    presence.note_seen(conn, mark_root)
    (library / presence.MARKER).unlink()

    store.add_root_folder(conn, "tv", str(library), ISO)

    # The mark of a yes that is no longer kept: it is asked anew.
    assert presence.away(conn) == presence.waiting(conn) == [str(library)]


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


def test_an_empty_folder_with_titles_recorded_in_it_is_asked_about_and_warned(conn, library):
    insert_media_item(conn, id="t", file_path=f"{library}/Show/s01e01.mkv")
    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == presence.waiting(conn) == [str(library)]
    assert "Plex still lists 1 title in this folder" in presence.warning(conn, str(library))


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

    assert presence.away(conn) == presence.waiting(conn) == [str(library)]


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


def test_a_yes_whose_mark_cannot_be_written_is_not_taken(conn, library, monkeypatch):
    real = presence.os.open

    def refuse(path, *args, **kwargs):
        if str(path).endswith(presence.CONNECTED) and args[0] & presence.os.O_WRONLY:
            raise PermissionError(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(presence.os, "open", refuse)
    insert_media_item(conn, id="t", file_path=f"{library}/Show/s01e01.mkv")
    presence.note_seen(conn, mark_root)

    assert presence.say_connected(conn, str(library), mark_root) is False

    assert not (library / presence.CONNECTED).exists()
    assert presence.away(conn) == presence.waiting(conn) == [str(library)]
    told = presence.why_away(conn, str(library))
    assert told == presence.SAID_UNMARKED.format(folder=library)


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


# The rows of the table at the head of the module, of a folder that is there and can be read:
# (holds something, the yes's file, mediaman's marker, what Plex lists there) -> (away, asked).
# "*" stands for every value.
_THERE, _ASKED = (False, False), (True, True)
_RULES = [
    ((True, "*", "*", "*"), _THERE),
    ((False, "matches", True, "*"), _THERE),
    ((False, "matches", False, "*"), _ASKED),
    ((False, "another", "*", "*"), _ASKED),
    ((False, "none", "*", "some"), _ASKED),
    ((False, "none", "*", "may"), _ASKED),
    ((False, "none", True, "nothing"), _THERE),
    ((False, "none", False, "nothing"), _ASKED),
]
_AXES = ((True, False), ("matches", "another", "none"), (True, False), ("some", "may", "nothing"))


def _rows():
    for wanted, outcome in _RULES:
        axes = [axis if one == "*" else (one,) for one, axis in zip(wanted, _AXES, strict=True)]
        for row in itertools.product(*axes):
            yield row, outcome


def test_the_rules_have_one_row_for_every_state():
    assert sorted(map(str, (row for row, _ in _rows()))) == sorted(
        map(str, itertools.product(*_AXES))
    )


@pytest.mark.parametrize(
    ("row", "outcome"), list(_rows()), ids=["-".join(map(str, row)) for row, _ in _rows()]
)
def test_a_folder_is_away_and_asked_about_by_the_rules(conn, library, row, outcome):
    holds, yes, marker, titles = row
    [root] = store.list_root_folders(conn)
    config_store.set_library_settings(conn, "1", kind="tv", root_folder_id=root["id"])
    if yes != "none":
        (library / presence.CONNECTED).write_text("this-yes" if yes == "matches" else "other")
        conn.execute(
            "INSERT INTO engine_meta (key, value) VALUES (?, 'yes:this-yes')",
            (f"library_seen:{library}",),
        )
    if marker:
        (library / presence.MARKER).touch()
    if holds:
        (library / "Show").mkdir()
    if titles != "nothing":
        folder = library if titles == "some" else "/data/tv"
        insert_media_item(conn, id="p", plex_library_id=1, file_path=f"{folder}/Show/e.mkv")

    presence.note_seen(conn, mark_root)

    assert (str(library) in presence.away(conn), str(library) in presence.waiting(conn)) == outcome


@pytest.mark.parametrize("titles", [False, True], ids=["nothing-listed", "listed"])
def test_a_folder_the_engine_has_files_in_waits_for_its_disk_and_is_not_asked(
    conn, library, titles
):
    [root] = store.list_root_folders(conn)
    series = store.add_series(conn, tmdb_id=1, title="Show", now=ISO, root_folder_id=root["id"])
    store.add_episode_file(conn, store.add_episode(conn, series, 1, 1), "e.mkv", ISO)
    if titles:
        insert_media_item(conn, id="p", file_path=f"{library}/Show/e.mkv")

    presence.note_seen(conn, mark_root)

    assert (presence.away(conn), presence.waiting(conn)) == ([str(library)], [])
    assert "make a folder on it" in presence.why_away(conn, str(library))


def _disk_comes(folder, disk):
    """The disk *disk* is mounted on *folder*; what was there is returned."""
    mount_point = folder.rename(folder.with_name(f"mount-point-{disk.name}"))
    disk.rename(folder)
    return mount_point


def _disk_goes(folder, mount_point):
    disk = folder.rename(folder.with_name(f"disk-{mount_point.name}"))
    mount_point.rename(folder)
    return disk


def _lists(conn, folder):
    insert_media_item(conn, id="t", file_path=f"{folder}/Show/s01e01.mkv")


def test_a_wrong_yes_then_a_right_one_leaves_the_bare_mount_point_away(conn, library):
    presence.say_connected(conn, str(library), mark_root)  # wrong: the disk is away
    empty_disk = library.with_name("disk")
    empty_disk.mkdir()
    mount_point = _disk_comes(library, empty_disk)
    presence.note_seen(conn, mark_root)
    presence.say_connected(conn, str(library), mark_root)  # right: said of the disk
    _lists(conn, library)

    _disk_goes(library, mount_point)
    presence.note_seen(conn, mark_root)

    assert (presence.away(conn), presence.waiting(conn)) == ([str(library)], [str(library)])


def test_a_wrong_yes_does_not_count_though_the_disk_carries_an_earlier_yes(conn, library):
    presence.say_connected(conn, str(library), mark_root)  # an earlier yes, of the disk
    disk = library.rename(library.with_name("disk"))
    library.mkdir()
    presence.say_connected(conn, str(library), mark_root)  # wrong: of the bare mount point
    (disk / "Show").mkdir()
    mount_point = _disk_comes(library, disk)
    presence.note_seen(conn, mark_root)

    _disk_goes(library, mount_point)
    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == [str(library)]


def test_a_database_restored_to_an_earlier_yes_asks_again(conn, library):
    presence.say_connected(conn, str(library), mark_root)
    key = (f"library_seen:{library}",)
    [earlier] = conn.execute("SELECT value FROM engine_meta WHERE key = ?", key).fetchone()
    presence.say_connected(conn, str(library), mark_root)
    conn.execute("UPDATE engine_meta SET value = ? WHERE key = ?", (earlier, *key))

    assert (presence.away(conn), presence.waiting(conn)) == ([str(library)], [str(library)])


def test_a_yes_for_each_of_two_libraries_on_one_disk_stands(conn, library, tmp_path):
    films = tmp_path / "films"
    films.mkdir()
    store.add_root_folder(conn, "movie", str(films), ISO)
    for folder in (library, films):
        presence.say_connected(conn, str(folder), mark_root)

    presence.note_seen(conn, mark_root)

    assert (presence.away(conn), presence.waiting(conn)) == ([], [])


def test_a_library_emptied_after_something_showed_on_its_mount_point_is_asked_about(conn, library):
    presence.say_connected(conn, str(library), mark_root)  # of the disk, rightly
    disk = library.rename(library.with_name("disk"))
    (library / "stray").mkdir(parents=True)  # something appears on the mount point
    presence.note_seen(conn, mark_root)
    mount_point = _disk_comes(library, disk)
    (library / "Show").mkdir()
    presence.note_seen(conn, mark_root)

    (library / "Show").rmdir()  # its last title is deleted
    presence.note_seen(conn, mark_root)

    assert (presence.away(conn), presence.waiting(conn)) == ([str(library)], [str(library)])
    presence.say_connected(conn, str(library), mark_root)
    assert presence.away(conn) == []
    assert mount_point.is_dir()


@pytest.mark.parametrize(
    ("file", "titles", "away"),
    [(None, False, False), (None, True, True), ("", False, True), ("", True, True)],
    ids=["no-file", "no-file-listed", "empty-file", "empty-file-listed"],
)
def test_a_yes_kept_without_a_mark_counts_for_nothing(conn, library, file, titles, away):
    (library / presence.MARKER).touch()
    if file is not None:
        (library / presence.CONNECTED).write_text(file)
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, 'confirmed')",
        (f"library_seen:{library}",),
    )
    if titles:
        _lists(conn, library)

    presence.note_seen(conn, mark_root)

    expected = [str(library)] if away else []
    assert presence.away(conn) == presence.waiting(conn) == expected


def test_a_disk_plex_lists_titles_on_is_told_of_as_away_and_still_takes_a_yes(conn, library):
    presence.say_connected(conn, str(library), mark_root)
    (library / "Show").mkdir()
    presence.note_seen(conn, mark_root)
    _lists(conn, library)
    _unplug(library, incoming=False)

    assert presence.why_away(conn, str(library)) == presence.AWAY.format(folder=library)
    assert presence.waiting(conn) == [str(library)]


def test_one_yes_serves_two_paths_that_are_one_directory(conn, library):
    linked = library.with_name("films")
    linked.symlink_to(library)
    store.add_root_folder(conn, "movie", str(linked), ISO)
    presence.note_seen(conn, mark_root)
    both = [str(library), str(linked)]
    assert presence.waiting(conn) == both

    presence.say_connected(conn, str(library), mark_root)

    assert (presence.away(conn), presence.waiting(conn)) == ([], [])
    presence.say_connected(conn, str(linked), mark_root)  # a page that still asked of the other
    assert (presence.away(conn), presence.waiting(conn)) == ([], [])


def test_one_yes_serves_two_libraries_in_one_folder(conn, library):
    [root] = store.list_root_folders(conn)
    for plex_library in ("1", "2"):
        config_store.set_library_settings(conn, plex_library, kind="tv", root_folder_id=root["id"])
    presence.note_seen(conn, mark_root)
    assert presence.waiting(conn) == [str(library)]

    presence.say_connected(conn, str(library), mark_root)

    assert (presence.away(conn), presence.waiting(conn)) == ([], [])


def _finish_disk_reads():
    for read in [t for t in threading.enumerate() if t.name == "disk-read"]:
        read.join(5)


def test_a_yes_to_a_disk_slow_to_wake_holds_once_it_is_taken(conn, library, monkeypatch):
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.05)
    monkeypatch.setattr(disk_reads, "_LATE_FRESH_SECONDS", 0.0)
    looks_wake, writes_wake = threading.Event(), threading.Event()
    look = presence.look

    def slow_look(folder):
        looks_wake.wait(5)
        return look(folder)

    def slow_mark(folder):
        writes_wake.wait(5)
        return mark_root(folder)

    monkeypatch.setattr(presence, "look", slow_look)
    assert presence.waiting(conn) == []  # the disk has not answered
    looks_wake.set()
    _finish_disk_reads()  # what it saw of the empty folder is in, late
    assert presence.say_connected(conn, str(library), slow_mark) is None
    writes_wake.set()
    _finish_disk_reads()

    assert presence.say_connected(conn, str(library), slow_mark) is True

    _finish_disk_reads()
    assert (presence.away(conn), presence.waiting(conn)) == ([], [])


def test_a_yes_that_cannot_be_read_back_is_not_taken(conn, library, monkeypatch):
    monkeypatch.setattr(presence, "_read_yes", lambda _folder: "not what was written")
    presence.note_seen(conn, mark_root)

    assert presence.say_connected(conn, str(library), mark_root) is False


def _second_path(conn, library):
    """A second library folder that is the same directory as *library*."""
    linked = library.with_name("films")
    linked.symlink_to(library)
    store.add_root_folder(conn, "movie", str(linked), ISO)
    return linked


def test_the_mark_of_a_copied_folder_is_no_yes_for_the_copy(conn, library):
    presence.say_connected(conn, str(library), mark_root)
    copy = library.with_name("films")
    copy.mkdir()
    store.add_root_folder(conn, "movie", str(copy), ISO)
    for name in (presence.MARKER, presence.CONNECTED):
        (copy / name).write_bytes((library / name).read_bytes())

    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == presence.waiting(conn) == [str(copy)]


def test_a_wrong_yes_by_another_path_of_the_folder_does_not_outlive_the_disks_return(conn, library):
    linked = _second_path(conn, library)
    presence.say_connected(conn, str(library), mark_root)  # rightly, of the disk
    disk = library.rename(library.with_name("disk"))
    library.mkdir()
    with pytest.raises(presence.SaidElsewhere):  # the disk is away: told so, and not taken
        presence.say_connected(conn, str(linked), mark_root)
    mount_point = _disk_comes(library, disk)
    presence.note_seen(conn, mark_root)

    _disk_goes(library, mount_point)
    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == [str(library), str(linked)]


def test_a_right_yes_ends_a_wrong_one_given_by_another_path_before_it(conn, library):
    linked = _second_path(conn, library)
    presence.say_connected(conn, str(linked), mark_root)  # wrongly: the disk is away
    empty_disk = library.with_name("disk")
    empty_disk.mkdir()
    mount_point = _disk_comes(library, empty_disk)
    presence.note_seen(conn, mark_root)
    with pytest.raises(presence.SaidElsewhere):
        presence.say_connected(conn, str(library), mark_root)
    assert presence.say_connected(conn, str(library), mark_root)  # said once more
    presence.note_seen(conn, mark_root)
    assert (presence.away(conn), presence.waiting(conn)) == ([], [])

    _disk_goes(library, mount_point)
    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == [str(library), str(linked)]


def test_a_wrong_yes_given_while_two_paths_were_apart_ends_as_they_meet_again(conn, library):
    """Two mounts of one source: with it away, each path is a mount point of its own."""
    linked = _second_path(conn, library)
    presence.say_connected(conn, str(library), mark_root)  # rightly, of the disk
    disk = library.rename(library.with_name("disk"))
    library.mkdir()
    apart = library.with_name("other-mount-point")
    apart.mkdir()
    linked.unlink()
    linked.symlink_to(apart)
    presence.say_connected(conn, str(linked), mark_root)  # wrongly
    mount_point = _disk_comes(library, disk)
    linked.unlink()
    linked.symlink_to(library)
    presence.note_seen(conn, mark_root)

    _disk_goes(library, mount_point)
    linked.unlink()
    linked.symlink_to(apart)
    presence.note_seen(conn, mark_root)

    assert presence.away(conn) == [str(library), str(linked)]


def test_another_librarys_disk_that_hangs_holds_up_no_yes(conn, library, monkeypatch):
    hung = library.with_name("films")
    hung.mkdir()
    store.add_root_folder(conn, "movie", str(hung), ISO)
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, 'yes:of-its-disk')",
        (f"library_seen:{hung}",),
    )
    awake, stat = threading.Event(), presence.os.stat

    def stat_but_the_hung(path, *args, **kwargs):
        if str(path) == str(hung):
            awake.wait(5)
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(presence.os, "stat", stat_but_the_hung)
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.5)

    try:
        assert presence.say_connected(conn, str(library), mark_root) is True
    finally:
        awake.set()
        _finish_disk_reads()
