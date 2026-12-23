"""A person has a file replaced as it is wrong: nothing about it speaks against the copy that is to
take its place, no other copy is fetched while one waits for them, and one that was held because of
the file goes in by itself."""

from __future__ import annotations

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import GrabRefused
from mediaman.domain.engine.importing.run import Result
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.live import reads
from tests.unit.domain.engine.test_dubbed_files import DANISH, _Dubs
from tests.unit.domain.engine.test_mixed_shows import _videos
from tests.unit.domain.engine.test_shows_of_one_name import ISO, RIGHT
from tests.unit.domain.engine.test_upgrade_allowance import _episode, _take, world  # noqa: F401

#: How a person has a file replaced: (state, why).
MARKS = [
    pytest.param(("asked", "dubbed"), id="its language"),
    pytest.param(("asked", "lacks"), id="another show's"),
    pytest.param(("again", "taken"), id="taken in doubt"),
]


@pytest.fixture
def show(conn, monkeypatch, tmp_path):
    w = _Dubs(conn, monkeypatch, tmp_path)
    w.show_is(original_language="en")
    w.add_newer()
    w.lengths(58, 90)
    yield w
    for runner in w.runners:
        runner.stop()


def _marked(show, mark, n=1) -> int:
    file = show.tagged(n)
    how, why = mark
    show.set(file, other_show_state=how, other_show_why=why)
    return file


def _comes(show, minutes, *, there, tracking="new", release=RIGHT, **parts):
    return show.download(
        release, f"{release}.mkv", minutes=minutes, there=there, tracking=tracking, **parts
    )


def _file_of(show, n=1):
    return store.get_episode(show.conn, show.eps[n - 1])["file_id"]


def _asked(show, tracking="new"):
    [grab] = show.conn.execute("SELECT * FROM engine_grabs WHERE tracking_id = ?", (tracking,))
    return reads.kept_copy(show.conn, grab)


@pytest.mark.parametrize("mark", MARKS)
def test_the_length_of_a_file_being_replaced_as_wrong_says_nothing_of_the_new_copy(show, mark):
    old = _marked(show, mark)
    assert _comes(show, 58, there=43)[0].result is Result.IMPORTED
    assert _file_of(show) != old
    # Only the one that was marked has gone.
    assert [w.split("|")[0] for w in _videos(show.folder(show.old))] == ["new video"]


def test_a_file_replaced_only_for_a_better_one_still_speaks_by_its_length(show):
    there = show.tagged(1, "Harbour.Lights.S01E01.720p.HDTV.x264-GRP", '["unknown"]')
    done, grab = _comes(show, 58, there=43, origin="upgrade")
    assert done.result is not Result.IMPORTED and "the file there 43" in grab["last_error"]
    assert _file_of(show) == there


@pytest.mark.parametrize("mark", MARKS)
def test_a_copy_cut_short_does_not_go_in_and_can_be_used_where_a_longer_wrong_file_is(show, mark):
    old = _marked(show, mark)
    done, _ = _comes(show, 30, there=58)
    assert done.result is not Result.IMPORTED and _file_of(show) == old
    asked = _asked(show)
    assert asked is not None and asked.videos == 1


@pytest.mark.parametrize("mark", [None, *MARKS])
def test_the_lengths_of_files_being_replaced_as_wrong_do_not_tell_how_long_the_show_runs(
    show, mark
):
    """Two files run as the other show's do, though their names say they are this one's."""
    for n, title in ((2, "The.Lamp.Returns"), (3, "The.South.Mole")):
        file = show.tagged(n, f"Harbour.Lights.S01E{n:02d}.{title}.1080p.WEB-GRP")
        if mark:
            show.set(file, other_show_state=mark[0], other_show_why=mark[1])
    show.conn.execute("UPDATE engine_episode_files SET length_seconds = 5400")
    show.conn.commit()
    [other] = namesakes.namesakes(show.conn, show.old)
    files = namesakes.files_of(show.conn, show.old)
    asked = (show.conn, files, [(1, 1)], other, 5400.0)
    assert namesakes.runs_so_itself(*asked, read=lambda _p: None) is (mark is None)


# --- A copy that waits for a person ----------------------------------------


def test_no_other_copy_is_looked_for_by_itself_while_one_waits_for_a_person(show):
    _marked(show, ("asked", "dubbed"))
    assert show.eps[0] in show.missing()
    show.lengths(58, 58)  # nothing tells the two shows apart
    _comes(show, 58, there=43, release="Harbour.Lights.S01E01.1080p.WEB-GRP")
    assert _asked(show) is not None
    assert show.next == [] and show.eps[0] not in show.missing()


def test_a_download_stopped_for_others_like_it_is_not_fetched_again_at_once(world):  # noqa: F811
    ctx, release = _episode(world, 1, 1, on_disk=False)
    ref = _take(world, (ctx, release))
    state.cancel_grab(
        world.conn, world.grab_row(ref)["id"], world.now.isoformat(), error=state.LIKE_ANOTHERS
    )
    for origin in ("backlog", "retry"):
        with pytest.raises(GrabRefused):
            _take(world, (ctx, release), origin=origin)
    _take(world, (ctx, release), origin="press")


# --- What counts as another show's ------------------------------------------


# --- A copy held before -------------------------------------------------------


def _held_by_length(show):
    """A right copy that came before a person had the file there replaced."""
    file = show.tagged(1)
    show.asked()
    show.set(file, other_show_state=None)
    done, grab = _comes(show, 58, there=43, origin="upgrade")
    assert done.result is not Result.IMPORTED and grab["state"] == "held"
    return file, grab


def _events(show):
    return [tuple(r) for r in show.conn.execute("SELECT kind, grab_id FROM engine_events")]


@pytest.mark.parametrize("mark", MARKS)
def test_a_copy_held_because_of_the_file_goes_in_once_that_is_to_be_replaced(show, mark):
    file, grab = _held_by_length(show)
    how, why = mark
    show.set(file, other_show_state=how, other_show_why=why)
    assert show.again().result is Result.IMPORTED
    assert _file_of(show) not in (None, file)
    assert state.get_grab(show.conn, grab["id"])["state"] == "imported"
    assert show.conn.execute("SELECT COUNT(*) FROM engine_grabs").fetchone()[0] == 1


def test_a_held_copy_that_still_cannot_go_in_stays_as_it_is_and_nothing_follows(show):
    file, grab = _held_by_length(show)
    blocked = show.conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0]
    events = _events(show)
    show.next.clear()
    # It is not marked: the file there speaks as before.
    assert show.again().result is Result.HELD
    now = state.get_grab(show.conn, grab["id"])
    assert (now["state"], now["last_error"]) == ("held", grab["last_error"])
    assert show.conn.execute("SELECT active FROM engine_grab_items").fetchone()[0] == 0
    assert _events(show) == events and show.next == [] and _file_of(show) == file
    assert show.conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == blocked
    assert (show.job / f"{RIGHT}.mkv").exists()


def test_a_held_copy_still_too_short_can_be_used_once_the_longer_file_is_to_be_replaced(show):
    file = show.tagged(1)
    done, _ = _comes(show, 30, there=58, origin="upgrade")
    assert done.result is not Result.IMPORTED and _asked(show) is None
    show.set(file, other_show_state="asked", other_show_why="dubbed")
    assert show.again().result is Result.HELD
    asked = _asked(show)
    assert asked is not None and asked.videos == 1 and _file_of(show) == file


def test_a_held_copy_waits_while_another_of_the_episode_is_on_its_way(show):
    file, grab = _held_by_length(show)
    show.set(file, other_show_state="asked", other_show_why="dubbed")
    state.begin_grab(
        show.conn, tracking_id="way", kind="tv", title_id=show.old, release_title="x",
        origin="backlog", now=ISO, guid="w", episode_ids=[show.eps[0]],
    )  # fmt: skip
    assert show.again().result is Result.HELD
    assert _file_of(show) == file and state.get_grab(show.conn, grab["id"])["state"] == "held"


def test_a_file_marked_for_its_language_was_no_reason_before_a_person_said_so(show):
    """Only asked about, the file is still the show's own, and its length tells."""
    show.tagged(1, DANISH)
    show.asked()
    assert _comes(show, 58, there=43)[0].result is not Result.IMPORTED
