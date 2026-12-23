"""Downloads held for a show that are another show's of its name: those it has already are cleared
together, each looked at again at the press, and one it lacks can go to it and never goes with the
rest."""

from __future__ import annotations

import os

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import UnknownDownload
from mediaman.domain.engine.importing.run import Folder
from mediaman.domain.engine.library import namesakes, store
from tests.unit.domain.engine.test_shows_of_one_name import ISO, World

NEWER = "Harbour Lights (2024)"
THEIRS = "Harbour.Lights.2024.S01E{:02d}.1080p.WEB-GRP"


class _Held(World):
    def hold(self, n, release=THEIRS, *files, tracking=None):
        """A download for the older show's episode *n* that nothing but its name tells of."""
        release = release.format(n)
        tracking = tracking or f"held-{n}"
        done, _ = self.download(
            release, *(files or (f"{release}.mkv",)), minutes=45, there=45,
            episodes=[self.eps[n - 1]], tracking=tracking,
        )  # fmt: skip
        assert done.folder is Folder.MAY_GO
        for file in self.job.iterdir():
            file.unlink()
        return tracking

    def theirs(self, *numbers, name="n{}.mkv", **marks):
        """The newer show's own files of its episodes."""
        for n in numbers:
            self.file(self.new, [self.new_eps[n - 1]], None, name=name.format(n))
            self.set("engine_episode_files", "relative_path", name.format(n), **marks)

    def set(self, table, by, value, **fields):
        if fields:
            changes = ", ".join(f"{k} = ?" for k in fields)
            self.conn.execute(
                f"UPDATE {table} SET {changes} WHERE {by} = ?", (*fields.values(), value)
            )
            self.conn.commit()

    def state_of_grab(self, ref):
        return self.conn.execute(
            "SELECT state FROM engine_grabs WHERE tracking_id = ?", (ref,)
        ).fetchone()[0]

    def file_of(self, series, n):
        episodes = self.new_eps if series == self.new else self.eps
        return store.get_episode(self.conn, episodes[n - 1])["file_id"]


@pytest.fixture
def world(conn, monkeypatch, tmp_path):
    w = _Held(conn, monkeypatch, tmp_path)
    w.add_newer()
    w.lengths(45, 45)  # both shows run alike: a length tells nothing
    w.set("engine_series", "id", w.new, monitored=1)
    yield w
    for runner in w.runners:
        runner.stop()


def test_only_copies_the_other_show_has_a_file_of_are_grouped_and_one_it_lacks_is_offered_it(world):
    world.theirs(1, 2)
    for n in (1, 2, 3):
        world.hold(n)
    assert world.kept() == {
        "held-1": (NEWER, True), "held-2": (NEWER, True), "held-3": (NEWER, False),
    }  # fmt: skip
    assert world.clear("held-1", "held-2", "held-3") == 2
    assert [world.state_of_grab(f"held-{n}") for n in (1, 2, 3)] == ["cancelled"] * 2 + ["held"]


@pytest.mark.parametrize("gone", ["file", "row", "asked about"])
def test_a_copy_whose_file_there_has_gone_since_it_was_shown_is_not_cleared(world, gone):
    world.theirs(1, 2)
    world.hold(1)
    world.hold(2)
    assert set(world.kept().values()) == {(NEWER, True)}
    if gone == "file":
        (world.folder(world.new) / "n1.mkv").unlink()
    elif gone == "row":
        world.set("engine_episodes", "id", world.new_eps[0], file_id=None)
    else:
        file = world.file_of(world.new, 1)
        world.set("engine_episode_files", "id", file, other_show_state=namesakes.UNSURE)
    # Only what is on the disk is seen at the press alone.
    assert world.kept()["held-1"][1] is (gone == "file")
    assert world.clear("held-1", "held-2") == 1
    assert (world.state_of_grab("held-1"), world.state_of_grab("held-2")) == ("held", "cancelled")


@pytest.mark.parametrize("left", [0, 3])
def test_a_copy_is_not_cleared_where_the_other_shows_file_was_cut_short(world, left):
    world.theirs(1, 2)
    for n in (1, 2):
        size = (world.folder(world.new) / f"n{n}.mkv").stat().st_size
        world.set("engine_episode_files", "relative_path", f"n{n}.mkv", size_bytes=size)
        world.hold(n)
    os.truncate(world.folder(world.new) / "n1.mkv", left)
    assert world.clear("held-1", "held-2") == 1
    assert (world.state_of_grab("held-1"), world.state_of_grab("held-2")) == ("held", "cancelled")


def test_a_copy_is_not_cleared_for_an_empty_file_whose_size_was_never_known(world):
    world.theirs(1)
    world.hold(1)
    os.truncate(world.folder(world.new) / "n1.mkv", 0)
    assert world.clear("held-1") == 0


def test_a_download_held_for_another_reason_since_it_was_looked_at_is_not_let_go(world):
    world.hold(1)
    [grab] = world.conn.execute("SELECT id FROM engine_grabs").fetchone()
    with pytest.raises(ValueError, match="no longer held"):
        state.set_grab_state(world.conn, grab, "cancelled", ISO, held_as="another reason")
    assert world.state_of_grab("held-1") == "held"


def test_a_whole_season_counts_only_where_the_other_show_has_all_of_it(world):
    release = "Harbour.Lights.2024.S01.1080p.WEB-GRP"
    world.theirs(1, 2, 3)
    world.hold(1, release, "Harbour.Lights.2024.S01E01.1080p.WEB-GRP.mkv", tracking="pack")
    # Nor does the other show, which has some of it, get the whole.
    assert world.kept() == {"pack": ("", False)}
    world.theirs(4)
    assert world.kept() == {"pack": (NEWER, True)}


def test_a_copy_whose_length_speaks_for_the_show_it_was_fetched_for_is_judged_alone(world):
    world.theirs(1)
    world.lengths(45, 90)
    world.hold(1)
    [why] = world.conn.execute("SELECT last_error FROM engine_grabs").fetchone()
    assert NEWER in why and "but" in why
    assert world.kept() == {"held-1": ("", False)}


def test_a_title_the_library_lacks_is_not_said_to_have_a_copy(world):
    world.hold(1)
    world.conn.execute("DELETE FROM engine_series WHERE id = ?", (world.new,))
    world.conn.commit()
    assert world.kept() == {"held-1": ("", False)}


@pytest.mark.parametrize("why", ["not wanted", "on its way", "evicted"])
def test_a_copy_is_offered_only_to_a_show_that_waits_for_it(world, why):
    world.hold(1)
    assert world.kept() == {"held-1": (NEWER, False)}
    if why == "not wanted":
        world.set("engine_episodes", "id", world.new_eps[0], monitored=0)
    elif why == "evicted":
        world.set("engine_seasons", "series_id", world.new, evicted_at=ISO)
    else:
        state.begin_grab(
            world.conn, tracking_id="way", kind="tv", title_id=world.new, release_title="x",
            origin="backlog", now=ISO, guid="g", episode_ids=[world.new_eps[0]],
        )  # fmt: skip
        world.conn.commit()
    assert world.kept() == {"held-1": ("", False)}
    with pytest.raises(UnknownDownload):
        world.give("held-1")
    [(title,)] = world.conn.execute("SELECT title_id FROM engine_grabs WHERE state = 'held'")
    assert title == world.old
