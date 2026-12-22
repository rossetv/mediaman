"""Two shows of one name are on every night, and their releases say only the night: what is known of
the other show is looked up by that night, never by the number the episode has in this one."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from pathlib import Path

import pytest

from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing.run import Folder, Result
from mediaman.domain.engine.library import namesakes, store
from tests.unit.domain.engine.test_shows_of_one_name import World

FIRST = date(2026, 6, 22)
#: The night asked about: the third episode of this show, and the eighth of the other.
NIGHT = date(2026, 6, 24)
OURS, THEIRS = 3, 8
#: The other show runs an hour around that night, and else as long as this one.
LONG_THAT_NIGHT = {7: 60, 8: 60, 9: 60}
LONG_AT_OUR_NUMBER = {2: 60, 3: 60, 4: 60}


def _name(night: date = NIGHT, rest: str = "", quality: str = "1080p") -> str:
    return f"Evening.Pier.{night:%Y.%m.%d}.{rest + '.' if rest else ''}{quality}.WEB-DL.H.264-GRP"


class _Nightly(World):
    def nightly(self, title, tmdb_id, year, first, *, titles, lengths=None, sure=True):
        series, episodes = self.show(title, tmdb_id, year, 20, (), "")
        for n in range((date(2026, 6, 30) - first).days):
            night = str(first + timedelta(days=n))
            episodes.append(
                store.add_episode(
                    self.conn, series, 1, n + 1, title=titles.get(n + 1), air_date_utc=night,
                    aired_on=night if sure else None,
                    runtime_minutes=(lengths or {}).get(n + 1, 20),
                )
            )  # fmt: skip
        return series, episodes

    def add_ours(self, titles: Mapping[int, str] | None = None):
        self.old, self.eps = self.nightly("Evening Pier", 911, 2010, FIRST, titles=titles or {})
        self.unit = Unit("tv", self.old, 1)

    def add_other(self, lengths, *, titles: Mapping[int, str] | None = None, sure=True):
        self.new, self.new_eps = self.nightly(
            "Evening Pier (2024)", 912, 2024, FIRST - timedelta(days=5), titles=titles or {},
            lengths=lengths, sure=sure,
        )  # fmt: skip
        self.conn.execute("UPDATE engine_series SET monitored = 0 WHERE id = ?", (self.new,))
        namesakes.link(self.conn)
        self.conn.commit()

    def tonight(self, release, *files, minutes=20):
        episode = self.eps[OURS - 1]
        done, _ = self.download(release, *files, minutes=minutes, episodes=[episode])
        return done, store.get_episode(self.conn, episode)["file_id"]


@pytest.fixture
def world(conn, monkeypatch, tmp_path):
    w = _Nightly(conn, monkeypatch, tmp_path)
    yield w
    for runner in w.runners:
        runner.stop()


@pytest.mark.parametrize(
    ("lengths", "taken"), [(LONG_THAT_NIGHT, True), (LONG_AT_OUR_NUMBER, False)]
)
def test_a_file_is_put_at_risk_only_where_the_length_of_the_others_night_would_show(
    world, lengths, taken
):
    world.add_ours()
    world.add_other(lengths)
    world.file(world.old, [world.eps[OURS - 1]], None, quality="WEBDL-720p")
    assert world.search(_name(), reason="cutoff") == ([_name()] if taken else [])


@pytest.mark.parametrize(("guest", "taken"), [("Ada.Example", True), ("Bob.Someone", False)])
def test_a_night_is_told_by_the_guest_each_show_had(world, guest, taken):
    world.add_ours({OURS: "Ada Example"})
    world.add_other({}, titles={THEIRS: "Bob Someone", OURS: "Ada Example"})
    name = _name(rest=guest)
    assert world.search(name) == ([name] if taken else [])


@pytest.mark.parametrize(("lengths", "found"), [(LONG_THAT_NIGHT, True), ({}, False)])
def test_a_video_as_long_as_the_others_was_that_night_is_not_taken(world, lengths, found):
    world.add_ours()
    world.add_other(lengths)
    done, file = world.tonight(_name(), "a.mkv", minutes=60 if found else 20)
    if found:
        assert (done.folder, file) == (Folder.MAY_GO, None)
    else:
        # Nothing tells the two apart: it is there, and a person is asked.
        assert done.result is Result.IMPORTED
        assert world.state_of(file) == namesakes.TAKEN


@pytest.mark.parametrize(
    ("has", "sure", "state"),
    [
        (THEIRS, True, namesakes.REPLACE),
        (OURS, True, namesakes.LACKS),
        # The day may be one off, and so may the episode it would go for.
        (THEIRS, False, namesakes.LACKS),
    ],
)
def test_a_file_goes_only_where_the_other_show_has_its_own_of_that_very_night(
    world, has, sure, state
):
    world.add_ours()
    world.add_other(LONG_THAT_NIGHT, sure=sure)
    world.file(world.new, [world.new_eps[has - 1]], None, name="own.mkv")
    file = world.file(world.old, [world.eps[OURS - 1]], _name())
    world.look(minutes=60)
    assert world.state_of(file) == state

    if state == namesakes.REPLACE:
        row = store.get_episode_file(world.conn, file)
        path = Path(world.folder(world.old), "old.mkv")
        at = {(1, OURS)}
        spared = [namesakes.spared(world.conn, row, at, path, upgrades=False, asked=False)]
        Path(world.folder(world.new), "own.mkv").unlink()
        spared += [namesakes.spared(world.conn, row, at, path, upgrades=False, asked=False)]
        assert spared == [None, "it is the only copy the other show has"]


def _off_that_night(world):
    """The other show was not on that night, and what it showed the night before may be posted
    under it."""
    world.conn.execute("DELETE FROM engine_episodes WHERE id = ?", (world.new_eps[THEIRS - 1],))
    world.conn.commit()


@pytest.mark.parametrize("guest", ["", "Bob.Someone"])
def test_a_night_of_the_others_posted_a_day_late_takes_no_good_files_place(world, guest):
    world.add_ours({OURS: "Ada Example"})
    world.add_other({}, titles={THEIRS - 1: "Bob Someone"})
    _off_that_night(world)
    there = world.file(world.old, [world.eps[OURS - 1]], None, quality="WEBDL-720p")
    late = _name(rest=guest)
    assert world.search(late, reason="cutoff") == []
    done, file = world.tonight(late, "a.mkv")
    assert (done.folder, file) == (Folder.KEPT, there)


def test_a_night_of_the_others_posted_a_day_late_is_not_filed_where_its_length_tells(world):
    world.add_ours()
    world.add_other(LONG_THAT_NIGHT)
    _off_that_night(world)
    _, file = world.tonight(_name(), "a.mkv", minutes=60)
    assert file is None


@pytest.mark.parametrize("sure", [True, False])
def test_a_night_the_other_show_was_not_on_is_no_reason_to_replace_a_file(world, sure):
    world.add_ours()
    world.add_other(LONG_THAT_NIGHT, sure=sure)
    _off_that_night(world)
    before = world.new_eps[THEIRS - 2]
    world.file(world.new, [before], None, name="own.mkv")
    file = world.file(world.old, [world.eps[OURS - 1]], _name())
    world.look(minutes=60)
    assert world.state_of(file) == namesakes.LACKS
    assert world.search(_name(rest="Ada.Example"), reason="backlog") == []


@pytest.mark.parametrize(
    ("titles", "release", "inside", "taken"),
    [
        ({}, _name(), _name(), True),
        ({}, _name(), _name(NIGHT + timedelta(days=2)), False),
        ({}, _name(), _name().replace("Evening.Pier", "Morning.Quay"), False),
        # A guest who had another night alone is one of tonight's two.
        (
            {OURS: "Ada Example, Bob Someone", 7: "Bob Someone"},
            _name(rest="Bob.Someone"), _name(rest="Bob.Someone"), True,
        ),
        (
            {OURS: "Ada Example", 7: "Bob Someone"},
            _name(), _name(rest="Bob.Someone"), False,
        ),
        # The search has judged the very same words, and would fetch such a release again.
        (
            {OURS: "Ada Example", 7: "Bob Someone"},
            _name(rest="Bob.Someone"), _name(rest="Bob.Someone", quality="720p"), True,
        ),
        (
            {OURS: "Ada Example", 7: "Bob Someone"},
            _name(rest="Cleo.Other"), _name(rest="Bob.Someone"), False,
        ),
    ],
    ids=[
        "same-night", "another-night", "another-show", "one-of-two-guests", "another-guest",
        "as-its-release", "not-as-its-release",
    ],
)  # fmt: skip
def test_what_is_inside_a_release_of_a_night_has_to_be_that_night(
    world, titles, release, inside, taken
):
    world.add_ours(titles)
    done, file = world.tonight(release, f"{inside}.mkv")
    assert (done.result is Result.IMPORTED, file is not None) == (taken, taken)
