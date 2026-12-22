"""A finished download that may be another show's is kept, and an admin says that it is this one's:
it is filed as such for good, and takes no good file's place unless they were told of that."""

from __future__ import annotations

from datetime import timedelta

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import (
    AlreadyImporting,
    Evicted,
    TakesAFilesPlace,
    UnknownDownload,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing.run import USED, Folder, Result
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.live import actions, reads
from tests.unit.domain.engine.test_shows_of_one_name import (
    ISO,
    NOW,
    RIGHT,
    RIGHT_SILENT,
    YEAR_AFTER,
    World,
)


class _Kept(World):
    def keep(self, release=YEAR_AFTER, *files, episodes=None, tracking="kept"):
        """A download of *release* that nothing but its name tells of, and what is asked of it."""
        names = files or (f"{release}.mkv",)
        done, _ = self.download(
            release, *names, minutes=45, there=45, episodes=episodes, tracking=tracking
        )
        assert done.folder is Folder.KEPT
        return self.asked(tracking)

    def asked(self, tracking="kept"):
        return reads.kept_copy(self.conn, self.grab(tracking))

    def grab(self, tracking="kept"):
        return self.conn.execute(
            "SELECT * FROM engine_grabs WHERE tracking_id = ?", (tracking,)
        ).fetchone()

    def use(self, ref="kept", *, replace=False):
        actions.use_kept(
            self.conn, "on", ref, replace=replace, now=NOW + timedelta(hours=1), client=None,
            mapper=PathMapper([]),
        )  # fmt: skip

    def file_of(self, n=0):
        return store.get_episode(self.conn, self.eps[n])["file_id"]


@pytest.fixture
def world(conn, monkeypatch, tmp_path):
    w = _Kept(conn, monkeypatch, tmp_path)
    w.add_newer()
    # Both shows run alike: a length tells nothing.
    w.lengths(45, 45)
    yield w
    for runner in w.runners:
        runner.stop()


def test_a_copy_an_admin_says_is_the_shows_is_filed_as_its_own_and_never_asked_about(world):
    kept = world.keep()
    assert (kept.file, kept.videos, kept.replaces) == (f"{YEAR_AFTER}.mkv", 1, False)
    assert "Harbour Lights (2024)" in kept.why

    world.use()
    assert world.grab()["last_error"] == USED and world.asked() is not None
    # What is on its way is not searched for beside it.
    assert world.eps[0] not in world.missing()

    assert world.again().result is Result.IMPORTED
    file = world.file_of()
    world.look(minutes=45)
    assert file is not None and world.state_of(file) is None
    assert namesakes.lines(world.conn) == []


def test_each_video_of_a_season_goes_to_the_episode_it_names(world):
    release = "Harbour.Lights.S01.2024.1080p.WEB-GRP"
    files = [f"Harbour.Lights.2024.S01E0{n}.1080p.WEB-GRP.mkv" for n in (1, 2)]
    kept = world.keep(release, *files, episodes=world.eps[:2])
    assert (kept.file, kept.videos) == (release, 2)
    world.use()
    assert world.again().result is Result.IMPORTED
    assert None not in (world.file_of(0), world.file_of(1)) and world.file_of(0) != world.file_of(1)


def test_a_good_file_goes_only_for_a_copy_said_to_replace_it(world):
    there = world.file(world.old, [world.eps[0]], RIGHT)
    assert world.keep().replaces
    with pytest.raises(TakesAFilesPlace):
        world.use()
    assert world.asked().replaces and world.file_of() == there

    world.use(replace=True)
    assert world.again().result is Result.IMPORTED
    assert world.file_of() != there and store.get_episode_file(world.conn, there) is None


def test_a_file_that_came_since_the_press_stays_and_the_question_is_put_again(world):
    asked = world.keep()
    world.use()
    there = world.file(world.old, [world.eps[0]], RIGHT)

    assert world.again().result is Result.HELD
    assert world.file_of() == there
    again = world.asked()
    assert (again.why, again.replaces) == (asked.why, True)
    grab = world.grab()
    assert (grab["used"], grab["picked"]) == (0, 0)


def test_a_copy_is_used_once_and_only_while_it_is_kept(world):
    world.keep()
    world.use()
    with pytest.raises(UnknownDownload):
        world.use()
    with pytest.raises(UnknownDownload):
        actions.remove_kept(world.conn, "on", "kept", now=NOW, client=None, mapper=PathMapper([]))
    world.again()
    with pytest.raises(UnknownDownload):
        world.use()


def _under_way(world, episodes, tracking="other"):
    return state.begin_grab(
        world.conn, tracking_id=tracking, kind="tv", title_id=world.old, release_title=RIGHT_SILENT,
        origin="backlog", now=ISO, episode_ids=episodes,
    )  # fmt: skip


def test_another_download_of_the_same_episode_is_stopped_and_one_of_more_goes_on(world):
    world.keep()
    single = _under_way(world, [world.eps[0]])
    world.use()
    assert state.get_grab(world.conn, single)["state"] == "cancelled"
    active = "SELECT active FROM engine_grab_items WHERE grab_id = ?"
    assert world.conn.execute(active, (world.grab()["id"],)).fetchone()[0] == 1

    (world.job / f"{YEAR_AFTER}.mkv").unlink()
    second = YEAR_AFTER.replace("S01E01", "S01E02")
    world.keep(second, tracking="second", episodes=[world.eps[1]])
    pack = _under_way(world, world.eps[1:3], "pack")
    world.use("second")
    assert state.get_grab(world.conn, pack)["state"] == "sending"


def test_nothing_is_used_while_another_copy_is_put_in_its_place_or_once_it_was_evicted(world):
    world.keep()
    other = _under_way(world, [world.eps[0]])
    for step in ("completed", "importing"):
        state.set_grab_state(world.conn, other, step, ISO)
    with pytest.raises(AlreadyImporting):
        world.use()
    state.set_grab_state(world.conn, other, "failed", ISO)
    world.conn.execute("UPDATE engine_seasons SET evicted_at = ?", (ISO,))
    world.conn.commit()
    with pytest.raises(Evicted):
        world.use()
    assert world.asked() is not None


def test_a_removed_copy_is_not_fetched_again_and_the_search_goes_on(world):
    world.keep()
    actions.remove_kept(world.conn, "on", "kept", now=NOW, client=None, mapper=PathMapper([]))
    assert world.grab()["state"] == "cancelled" and world.eps[0] in world.missing()
    # Known by its id, the very release is refused for what became of it alone.
    world.tags = {"tvdbid": 7901}
    kept_out = state.is_blocklisted(
        world.conn, "tv", YEAR_AFTER, guid=f"guid-{YEAR_AFTER}", title_id=world.old
    )
    assert kept_out and world.search(RIGHT) == [RIGHT]
