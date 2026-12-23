"""A show that holds many files of another show of its name: all of it is looked at before a person
is asked, once; the files that are surely the other show's go to it with nothing fetched and
nothing lost, whatever breaks on the way; and they can be brought back."""

from __future__ import annotations

import errno
import json
import os
import random
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import EngineUnavailable
from mediaman.domain.engine.decide.whose import Show, Told
from mediaman.domain.engine.importing import mover as mover_module
from mediaman.domain.engine.importing.cleanup import MIN_TEMP_AGE
from mediaman.domain.engine.importing.mover import Mover
from mediaman.domain.engine.importing.run import Importer
from mediaman.domain.engine.importing.transfer import Failed, Failure
from mediaman.domain.engine.library import mixed, moves, namesakes, store, wanted
from mediaman.shared.time import now_utc
from tests.helpers.factories import insert_media_item
from tests.unit.domain.engine.test_shows_of_one_name import ISO, NEW_S1, OLD_S1, World

NEWER = "Harbour Lights (2024)"
NOBODY = SimpleNamespace(readable=True, media_ids=frozenset(), show_keys=frozenset())


class Home(World):
    """The older show, some of whose files are the newer one's. A video holds whose it is."""

    def __init__(self, conn, monkeypatch, tmp_path) -> None:
        super().__init__(conn, monkeypatch, tmp_path)
        # As the disk dates what is written to it.
        self.now = now_utc()
        self.scans: list[str] = []
        self.playing = NOBODY
        self.added: list[int] = []
        self.can_add = True
        monkeypatch.setattr(namesakes, "_REST_S", 0)

    def video(self, whose: str, n: int, *, release="", season=1, name=None) -> int:
        """A file under the older show's episode *n* of what is the *whose* show's."""
        [episode] = [
            e["id"]
            for e in store.list_episodes(self.conn, self.old)
            if (e["season_number"], e["episode_number"]) == (season, n)
        ]
        title = OLD_S1[(n - 1) % 4]
        path = f"Season {season}/{name or f'Harbour Lights - S{season:02d}E{n:02d} - {title} WEBDL-1080p'}.mkv"
        folder = self.folder(self.old) / f"Season {season}"
        folder.mkdir(parents=True, exist_ok=True)
        (self.folder(self.old) / path).write_bytes(f"{whose}|{season}|{n}|".encode() * 9)
        return store.add_episode_file(
            self.conn, [episode], path, ISO, quality_name="WEBDL-1080p", release_title=release,
            size_bytes=len(f"{whose}|{season}|{n}|") * 9,
        )  # fmt: skip

    def runs(self, path: Path) -> float | None:
        whose = path.read_bytes().split(b"|")[0].decode()
        return {"new": 55 * 60.0, "old": 23 * 60.0, "odd": 38 * 60.0}.get(whose)

    def look_over(self):
        return namesakes.look_over(self.conn, read=self.runs)

    def outside(self, episodes=NEW_S1):
        """The newer show is known of, and not in the library."""
        told = {(1, n): Told(t, "2024-02-22", 55) for n, t in enumerate(episodes, 1)}
        show = Show("Harbour Lights", 2024, 55, told, tmdb_id=902)
        namesakes.learn(self.conn, self.old, [namesakes.as_kept(show, ended=True)], ISO)
        self.conn.commit()

    def question(self) -> mixed.Mixed:
        [line] = moves.questions(self.conn)
        return mixed.look(self.conn, line)

    def add_show(self, conn, tmdb_id, beside):
        if not self.can_add:
            raise EngineUnavailable("no answer")
        assert (tmdb_id, beside) == (902, self.old)
        self.added.append(tmdb_id)
        self.add_newer()

    def mover(self, **parts) -> Mover:
        self.now += timedelta(minutes=2)
        return Mover(
            lambda: self.conn,
            add_show=self.add_show,
            playing=lambda _conn: self.playing,
            request_scan=self.scans.append,
            clock=lambda: self.now.isoformat(),
            **parts,
        )

    def start(self) -> int:
        moves.begin(self.conn, self.question(), ISO)
        return moves.listed(self.conn)[-1].row["id"]

    def shown(self) -> moves.Move:
        return moves.listed(self.conn)[-1]

    def on_record(self, series) -> dict[tuple[int, int], str]:
        """What the file on record of each episode of the show holds."""
        found = {}
        for e in store.list_episodes(self.conn, series):
            if e["file_id"] is not None:
                row = store.get_episode_file(self.conn, e["file_id"])
                assert row["series_id"] == series
                path = self.folder(series) / row["relative_path"]
                found[e["season_number"], e["episode_number"]] = path.read_text().split("|")[0]
        return found


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    return Home(conn, monkeypatch, tmp_path)


def _videos(root: Path) -> list[str]:
    """What every video under *root* holds, each as often as it is there."""
    return sorted(p.read_text()[:9] for p in root.rglob("*.mkv"))


# --- Looking at the whole show before asking --------------------------------


def _long_show(home, count):
    for n in range(5, count + 1):
        store.add_episode(home.conn, home.old, 1, n, title=f"Tide {n}", air_date_utc="2005-03-01")
    home.outside([*NEW_S1, *(f"Wave {n}" for n in range(5, count + 1))])
    return [home.video("new" if n % 2 else "old", n) for n in range(1, count + 1)]


def test_once_a_file_is_anothers_the_whole_show_is_read_before_a_person_is_asked(home):
    count = 2 * namesakes.READS_PER_LOOK + 7
    files = _long_show(home, count)
    # As an earlier look left it: a few files known, a question already open.
    home.conn.execute(
        "UPDATE engine_episode_files SET other_show = ?, other_show_state = 'outside',"
        " length_seconds = 3300 WHERE id = ?",
        (NEWER, files[0]),
    )
    home.conn.commit()
    assert namesakes.being_read(home.conn, home.old)
    assert mixed.progress(home.conn, home.old) == (1, count)
    assert namesakes.problems(home.conn) == []

    home.look_over()
    assert not namesakes.being_read(home.conn, home.old)
    asked = home.question()
    assert (asked.count(mixed.THEIRS), asked.count(mixed.OURS)) == (count // 2 + 1, count // 2)
    assert len(namesakes.problems(home.conn)) == 1


def test_a_look_stopped_half_way_through_a_show_asks_nothing_yet(home):
    files = _long_show(home, namesakes.READS_PER_LOOK + 9)
    read = []

    def runs(path):
        read.append(path)
        return home.runs(path)

    namesakes.look_over(home.conn, read=runs, should_stop=lambda: len(read) > len(files) - 3)
    assert namesakes.being_read(home.conn, home.old)
    home.look_over()
    assert home.question().count(mixed.THEIRS) == len(files) // 2 + 1


def test_a_file_that_cannot_be_read_holds_up_no_question_and_is_said(home):
    home.outside()
    home.video("new", 1)
    home.video("unreadable", 2)
    home.look_over()
    [season] = home.question().seasons
    assert season.files == {mixed.THEIRS: 1, mixed.UNTOLD: 1}
    assert season.why == {mixed.NOT_READ: 1}


def test_a_question_tells_by_season_whose_the_files_are_and_what_cannot_be_told(home):
    home.add_newer()
    for n in (1, 2, 3):
        store.add_episode(home.conn, home.old, 2, n, title=f"Tide {n}", air_date_utc="2006-01-01")
        store.add_episode(home.conn, home.new, 2, n, title=f"Wave {n}", air_date_utc="2025-01-01")
    store.add_episode(home.conn, home.old, 3, 1, title="Ebb", air_date_utc="2007-01-01")
    home.video("old", 1)
    home.video("new", 2)
    home.video("odd", 3)
    home.video("old", 4, release="Harbour.Lights.S01E04.2024.1080p.WEB-GRP")
    for n in (1, 2, 3):
        home.video("new", n, season=2)
    # The other show has no third season.
    home.video("odd", 1, season=3)
    home.look_over()
    asked = home.question()
    assert [(s.number, dict(s.files)) for s in asked.seasons] == [
        (1, {mixed.OURS: 1, mixed.THEIRS: 1, mixed.UNTOLD: 2}),
        (2, {mixed.THEIRS: 3}),
        (3, {mixed.OURS: 1}),
    ]
    assert asked.seasons[0].why == {mixed.NEITHER: 1, namesakes.LENGTH: 1}
    assert asked.seasons[1].episodes[mixed.THEIRS] == [1, 2, 3]


def test_shows_that_run_alike_are_told_apart_by_name_alone_and_the_rest_is_said(home):
    home.add_newer()
    home.lengths(45, 45)
    home.video("old", 1, release="Harbour.Lights.S01E01.The.Boy.on.the.Pier.1080p.WEB-GRP")
    home.video("new", 2, release="Harbour.Lights.S01E02.2024.1080p.WEB-GRP")
    home.video("old", 3, release="Harbour.Lights.S01E03.1080p.WEB-GRP")
    namesakes.look_over(home.conn, read=lambda _p: 45 * 60.0)
    asked = home.question()
    [season] = asked.seasons
    assert season.files == {mixed.OURS: 1, mixed.UNTOLD: 2}
    assert season.why == {namesakes.UNSURE: 1, mixed.ALIKE: 1}
    assert asked.plan is None


# --- A guide that is wrong about the lengths ---------------------------------


@pytest.fixture
def spin_off(home):
    """The older show's guide says 43 minutes, and its season of ten runs 87. A spin-off that runs
    85, known by the show's name too, has the first five episodes of a season."""
    for n in range(5, 11):
        store.add_episode(home.conn, home.old, 1, n, title=f"Tide {n}", air_date_utc="2005-03-01")
    home.spin, _ = home.show(
        "Harbour Nights", 903, 2012, 85, [f"Night {n}" for n in range(1, 6)], "2012-02-22"
    )
    store.add_alias(home.conn, "series", home.spin, "Harbour Lights", "tmdb")
    home.conn.execute("UPDATE engine_series SET runtime_minutes = 43 WHERE id = ?", (home.old,))
    namesakes.link(home.conn)
    home.conn.commit()
    return home


def _length_of(minutes):
    """Reads a video as long as *minutes* says of what its first word is."""
    return lambda path: minutes[path.read_bytes().split(b"|")[0].decode()] * 60.0


LONG = _length_of({"old": 87, "short": 43, "new": 85})


def _marks(home):
    return namesakes.marked(home.conn)


def test_episodes_that_run_as_long_as_the_rest_of_their_season_are_not_asked_about(spin_off):
    for n in range(1, 11):
        spin_off.video("old", n, release=f"Harbour.Lights.S01E{n:02d}.1080p.WEB-GRP")
    namesakes.look_over(spin_off.conn, read=LONG)
    assert _marks(spin_off) == {} and namesakes.problems(spin_off.conn) == []


def test_so_it_is_where_the_two_shows_have_one_title(spin_off):
    spin_off.conn.execute(
        "UPDATE engine_series SET title = 'Harbour Lights (2012)' WHERE id = ?", (spin_off.spin,)
    )
    spin_off.conn.commit()
    for n in range(1, 11):
        spin_off.video("old", n)
    namesakes.look_over(spin_off.conn, read=LONG)
    assert _marks(spin_off) == {}


def test_a_question_asked_for_the_length_alone_goes_by_itself(spin_off, monkeypatch):
    files = [spin_off.video("old", n) for n in range(1, 11)]
    for file in files[:5]:
        spin_off.conn.execute(
            "UPDATE engine_episode_files SET other_show = 'Harbour Nights (2012)',"
            " other_show_state = 'double', length_seconds = 5220 WHERE id = ?",
            (file,),
        )
    spin_off.conn.commit()
    assert len(moves.questions(spin_off.conn)) == 1
    before = _videos(spin_off.root)
    wanted_then = spin_off.missing()
    namesakes.look_over(spin_off.conn, read=LONG)
    assert _marks(spin_off) == {} and moves.questions(spin_off.conn) == []
    assert _videos(spin_off.root) == before and spin_off.missing() == wanted_then


def test_a_file_named_as_the_show_is_not_asked_about_where_no_file_runs_as_its_guide_says(spin_off):
    # All it has of the season are episodes the spin-off has as well.
    for n in range(1, 4):
        spin_off.video("old", n, release=f"Harbour.Lights.S01E{n:02d}.1080p.WEB-GRP")
    namesakes.look_over(spin_off.conn, read=LONG)
    assert _marks(spin_off) == {}


def test_a_season_whose_lengths_split_in_two_is_still_asked_about(spin_off):
    wrong = [spin_off.video("new", n) for n in (1, 2, 3)]
    for n in range(4, 11):
        spin_off.video("short", n)
    namesakes.look_over(spin_off.conn, read=LONG)
    assert set(_marks(spin_off)) == set(wrong)


def test_a_file_with_the_other_shows_title_is_still_found_in_a_season_as_long(spin_off):
    named = spin_off.video("new", 1, release="Harbour.Nights.S01E01.Night.1.1080p.WEB-GRP")
    titled = spin_off.video("new", 2, release="Harbour.Lights.S01E02.2012.1080p.WEB-GRP")
    for n in range(3, 11):
        spin_off.video("old", n)
    namesakes.look_over(spin_off.conn, read=LONG)
    assert set(_marks(spin_off)) >= {titled}
    assert named in _marks(spin_off)


def test_a_whole_season_of_the_other_shows_is_still_found(home):
    home.add_newer()
    for n in range(1, 5):
        store.add_episode(home.conn, home.old, 2, n, title=f"Tide {n}", air_date_utc="2006-01-01")
        store.add_episode(home.conn, home.new, 2, n, title=f"Wave {n}", air_date_utc="2025-01-01")
        home.video("old", n)
    wrong = [home.video("new", n, season=2) for n in range(1, 5)]
    home.look_over()
    assert set(_marks(home)) == set(wrong)


@pytest.mark.parametrize("long", [1, 2])
def test_a_long_file_or_two_do_not_make_a_double_episode_the_seasons_length(spin_off, long):
    """A file that holds two episodes, beside others that do: the rest run as the guide says."""
    double = spin_off.video("old", 1)
    for n in range(6, 11):
        spin_off.video("old" if n < 6 + long else "short", n)
    namesakes.look_over(spin_off.conn, read=LONG)
    assert _marks(spin_off) == {double: namesakes.DOUBLE}


# --- What a person answers --------------------------------------------------


def test_a_keep_is_for_the_files_shown_and_a_later_one_is_asked_about(home):
    home.add_newer()
    kept = home.video("new", 1)
    home.look_over()
    line = home.question().line
    namesakes.settle(home.conn, line.file_id, replace=False, shown=line.shown)
    assert moves.questions(home.conn) == []

    later = home.video("new", 2)
    home.look_over()
    asked = home.question()
    assert asked.line.files == [later]
    assert (asked.count(mixed.KEPT), asked.count(mixed.THEIRS)) == (1, 1)
    assert home.state_of(kept) == namesakes.KEPT


def test_a_part_of_a_question_can_be_answered_alone(home):
    home.add_newer()
    theirs, unsure = (
        home.video("new", 1),
        home.video("old", 2, release="Harbour.Lights.S01E02.2024.WEB-GRP"),
    )
    home.look_over()
    line = home.question().line
    assert sorted(line.files) == sorted([theirs, unsure])
    namesakes.settle(home.conn, line.file_id, replace=True, shown=line.shown, sure=True)
    assert [home.state_of(f) for f in (theirs, unsure)] == [namesakes.ASKED, namesakes.LENGTH]


def test_what_a_replacement_downloads_goes_by_how_long_the_right_episode_runs(home):
    home.add_newer()
    file = home.video("new", 1)
    home.conn.execute("UPDATE engine_episode_files SET size_bytes = 5500 WHERE id = ?", (file,))
    home.conn.commit()
    home.look_over()
    assert home.question().downloads == {file: 2300}
    home.conn.execute("UPDATE engine_episodes SET monitored = 0")
    home.conn.commit()
    assert home.question().downloads == {}


# --- Where a file goes ------------------------------------------------------


def test_files_go_to_the_other_show_added_for_them_and_nothing_is_searched_for(home):
    home.outside()
    ours, *theirs = home.video("old", 1), home.video("new", 2), home.video("new", 3)
    subtitles = (
        home.folder(home.old)
        / "Season 1"
        / "Harbour Lights - S01E02 - The Lamp Returns WEBDL-1080p.en.srt"
    )
    subtitles.write_text("words")
    # Three episodes are missing beforehand: one of the older show's.
    before = home.missing()
    home.look_over()
    home.start()
    home.mover().run()

    assert home.added == [902]
    assert home.on_record(home.old) == {(1, 1): "old"}
    assert home.on_record(home.new) == {(1, 2): "new", (1, 3): "new"}
    season = home.folder(home.new) / "Season 1"
    assert sorted(p.name for p in season.iterdir()) == [
        "Harbour Lights (2024) - S01E02 - Keepers WEBDL-1080p.en.srt",
        "Harbour Lights (2024) - S01E02 - Keepers WEBDL-1080p.mkv",
        "Harbour Lights (2024) - S01E03 - The Rock WEBDL-1080p.mkv",
    ]
    assert set(home.scans) == {str(season), str(home.folder(home.old) / "Season 1")}
    assert home.missing() == before
    assert namesakes.marked(home.conn) == {}
    row = store.get_episode_file(home.conn, theirs[0])
    assert (row["quality_name"], row["length_seconds"]) == ("WEBDL-1080p", 3300)

    done = home.shown()
    assert (done.row["state"], done.moved, done.left) == (moves.DONE, 2, ())
    assert done.lacks.not_wanted == ((1, 2), (1, 3))
    assert store.get_episode_file(home.conn, ours)["series_id"] == home.old
    # The next look finds each file at home.
    home.look_over()
    assert moves.questions(home.conn) == []


def test_a_title_in_the_name_goes_before_the_number(home):
    home.add_newer()
    # Posted by another count of the episodes: "Into the Dark" is the other show's fourth.
    home.video("new", 1, release="Harbour.Lights.S01E01.Into.the.Dark.1080p.WEB-GRP")
    home.video("new", 2, release="Hafenlichter.S01E02.GERMAN.1080p.WEB-GRP")
    home.look_over()
    home.start()
    home.mover().run()
    assert set(home.on_record(home.new)) == {(1, 4), (1, 2)}


def test_the_title_a_file_was_filed_under_is_not_taken_for_the_other_shows(home):
    home.add_newer()
    # The other show calls its fourth episode as this show does its first.
    home.conn.execute(
        "UPDATE engine_episodes SET title = ? WHERE id = ?", (OLD_S1[0], home.new_eps[3])
    )
    home.conn.commit()
    home.video("new", 1)
    home.look_over()
    home.start()
    home.mover().run()
    assert set(home.on_record(home.new)) == {(1, 1)}


def test_what_has_no_certain_place_stays_and_is_said(home):
    home.add_newer()
    home.file(home.new, [home.new_eps[1]], None, name="there.mkv")
    for n in (5, 6):
        store.add_episode(home.conn, home.old, 1, n, title=f"Tide {n}", air_date_utc="2005-03-01")
    has_file = home.video("new", 2)
    # Both would be the third.
    twins = [
        home.video("new", 3, release="Harbour.Lights.S01E03.1080p.WEB-GRP"),
        home.video("new", 1, release="Harbour.Lights.S01E01.The.Rock.1080p.WEB-GRP"),
    ]
    goes = home.video("new", 4)
    home.look_over()
    home.conn.execute(
        "UPDATE engine_episode_files SET other_show = ?, other_show_state = 'lacks' WHERE id = ?",
        (NEWER, has_file),
    )
    lost = home.video("new", 5)
    home.conn.execute(
        "UPDATE engine_episode_files SET other_show = ?, other_show_state = 'lacks',"
        " length_seconds = 3300 WHERE id = ?",
        (NEWER, lost),
    )
    home.conn.commit()
    plan = home.question().plan
    assert plan.stays == {
        has_file: mixed.HAS_FILE, lost: mixed.NO_EPISODE,
        **dict.fromkeys(twins, mixed.TWO_FILES),
    }  # fmt: skip
    assert plan.goes == {goes: frozenset({(1, 4)})}


def test_a_file_that_comes_in_for_the_episode_meanwhile_is_not_replaced(home):
    home.add_newer()
    home.video("new", 1)
    home.look_over()
    home.start()

    def move(src, dest, **kw):
        done = mover_module.transfer(src, dest, **kw)
        home.file(home.new, [home.new_eps[0]], None, name="came.mkv")
        return done

    home.mover(move=move).run()
    assert home.shown().left == ((((1, 1),), mixed.HAS_FILE),)
    assert home.on_record(home.old) == {(1, 1): "new"}
    assert (home.folder(home.new) / "came.mkv").read_bytes() == b"what is there"
    assert home.eps[0] not in home.missing()


def _theirs(home, *files):
    """*files* are known to be the newer show's."""
    for file in files:
        home.conn.execute(
            "UPDATE engine_episode_files SET other_show = ?, other_show_state = 'lacks',"
            " length_seconds = 3300 WHERE id = ?",
            (NEWER, file),
        )
    home.conn.commit()


def test_a_file_that_does_not_run_as_the_episode_of_its_title_stays(home):
    home.add_newer()
    home.conn.execute(
        "UPDATE engine_episodes SET runtime_minutes = 90 WHERE id = ?", (home.new_eps[3],)
    )
    file = home.video("new", 1, release="Harbour.Lights.S01E01.Into.the.Dark.1080p.WEB-GRP")
    _theirs(home, file)
    assert home.question().plan.stays == {file: mixed.LENGTH}


def test_a_title_two_episodes_have_places_no_file(home):
    home.add_newer()
    home.conn.execute(
        "UPDATE engine_episodes SET title = ? WHERE id = ?", (NEW_S1[3], home.new_eps[1])
    )
    file = home.video("new", 1, release="Harbour.Lights.S01E04.Into.the.Dark.1080p.WEB-GRP")
    _theirs(home, file)
    assert home.question().plan.stays == {file: mixed.UNCLEAR}


@pytest.mark.parametrize(
    ("sure", "day", "placed"),
    [
        (True, "2024.02.24", True),
        (False, "2024.02.24", mixed.UNCLEAR),
        (True, "2024.06.01", mixed.NO_EPISODE),
    ],
)
def test_a_file_named_by_a_day_goes_only_to_the_episode_surely_of_that_day(home, sure, day, placed):
    home.add_newer()
    home.conn.execute(
        "UPDATE engine_episodes SET air_date_utc = '2024-02-24', aired_on = ? WHERE id = ?",
        ("2024-02-24" if sure else None, home.new_eps[2]),
    )
    file = home.video("new", 1, release=f"Harbour.Lights.{day}.1080p.WEB-GRP")
    _theirs(home, file)
    plan = home.question().plan
    if placed is True:
        assert plan.goes == {file: frozenset({(1, 3)})}
    else:
        assert plan.stays == {file: placed}


def test_a_file_of_two_episodes_stays_where_the_other_show_lacks_one(home):
    home.add_newer()
    file = home.video("new", 4, release="Harbour.Lights.S01E04E05.1080p.WEB-GRP")
    _theirs(home, file)
    assert home.question().plan.stays == {file: mixed.NO_EPISODE}


def test_a_file_of_an_episode_the_other_show_lacks_is_not_taken_for_the_one_it_is_filed_as(home):
    home.add_newer()
    file = home.video("new", 1, release="Harbour.Lights.S01E07.1080p.WEB-GRP")
    _theirs(home, file)
    assert home.question().plan.stays == {file: mixed.NO_EPISODE}


def test_a_move_takes_only_the_files_of_the_show_the_question_names(home):
    home.add_newer()
    third, _ = home.show("Harbour Lights (2015)", 903, 2015, 55, NEW_S1, "2015-02-22")
    namesakes.link(home.conn)
    newer, of_third = home.video("new", 1), home.video("new", 2)
    _theirs(home, newer, of_third)
    home.conn.execute(
        "UPDATE engine_episode_files SET other_show = 'Harbour Lights (2015)' WHERE id = ?",
        (of_third,),
    )
    home.conn.commit()
    asked = {line.other: mixed.look(home.conn, line) for line in moves.questions(home.conn)}
    assert set(asked) == {NEWER, "Harbour Lights (2015)"}
    assert (set(asked[NEWER].plan.goes), asked[NEWER].count(mixed.THEIRS)) == ({newer}, 1)
    moves.begin(home.conn, asked[NEWER], ISO)
    home.mover().run()
    assert home.on_record(home.new) == {(1, 1): "new"}
    assert home.on_record(home.old) == {(1, 2): "new"} and home.on_record(third) == {}


def test_the_subtitles_of_what_has_filled_the_old_place_since_stay_with_it(home, monkeypatch):
    _one_to_move(home)

    def unreadable(_video):
        raise OSError(errno.EIO, "no answer")

    with monkeypatch.context() as patched:
        patched.setattr(mover_module, "_beside", unreadable)
        home.mover().run()
    assert _stuck(home) == [(((1, 1),), "fault")]
    # The right episode has come in, under the name the other had, with its own subtitles.
    home.video("old", 1)
    folder = home.folder(home.old) / "Season 1"
    subtitles = folder / "Harbour Lights - S01E01 - The Boy on the Pier WEBDL-1080p.en.srt"
    subtitles.write_text("its own")
    home.mover().run()
    assert home.shown().moved == 1
    assert subtitles.read_text() == "its own"
    assert home.on_record(home.old) == {(1, 1): "old"} and home.on_record(home.new) == {
        (1, 1): "new"
    }


@pytest.mark.parametrize("same_size", [False, True])
def test_another_file_put_in_its_place_stays_and_is_read_again(home, same_size):
    home.add_newer()
    file = home.video("new", 1)
    home.video("new", 2)
    home.look_over()
    home.start()
    path = home.folder(home.old) / store.get_episode_file(home.conn, file)["relative_path"]
    path.write_bytes(b"old|1|1|" * 9 if same_size else b"old|the right one, put there by hand")
    os.utime(path, (1_700_000_000, 1_700_000_000))
    home.mover().run()
    assert home.on_record(home.old) == {(1, 1): "old"}
    assert home.on_record(home.new) == {(1, 2): "new"}
    assert home.shown().left == ((((1, 1),), mover_module.CHANGED),)
    home.look_over()
    assert store.get_episode_file(home.conn, file)["length_seconds"] == 23 * 60
    assert moves.questions(home.conn) == []


def test_a_file_cleared_while_the_move_waits_stays(home):
    home.add_newer()
    file = home.video("new", 1)
    home.look_over()
    home.start()
    namesakes._note(home.conn, store.get_episode_file(home.conn, file), None, None)
    home.mover().run()
    assert home.shown().left == ((((1, 1),), mover_module.CLEARED),)
    assert home.on_record(home.old) == {(1, 1): "new"}


def test_a_file_that_is_of_another_episode_by_now_stays(home):
    home.add_newer()
    file = home.video("new", 1)
    home.look_over()
    home.start()
    home.conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE id = ?", (home.eps[0],))
    home.conn.execute("UPDATE engine_episodes SET file_id = ? WHERE id = ?", (file, home.eps[1]))
    home.conn.commit()
    home.mover().run()
    assert home.on_record(home.old) == {(1, 2): "new"}
    assert home.shown().left == ((((1, 1),), mover_module.GONE),)


def test_a_season_deleted_as_its_file_is_moved_gets_no_file_that_is_gone(home):
    home.add_newer()
    file = home.video("new", 1)
    home.look_over()
    home.start()

    def deleted(src, dest, **kw):
        wanted.mark_evicted(home.conn, "series", home.old, 1, ISO)
        os.unlink(src)
        return mover_module.transfer(src, dest, **kw)

    home.mover(move=deleted).run()
    assert home.on_record(home.old) == {} == home.on_record(home.new)
    assert store.get_episode_file(home.conn, file) is None
    assert store.get_seasons(home.conn, home.old)[0]["evicted_at"] == ISO


def test_a_season_deleted_before_gets_the_file_and_nothing_else_of_it_is_wanted(home):
    home.add_newer()
    home.conn.execute("UPDATE engine_series SET monitored = 1")
    home.conn.commit()
    wanted.mark_evicted(home.conn, "series", home.new, 1, ISO)
    home.video("new", 1)
    home.look_over()
    home.start()
    home.mover().run()
    assert home.on_record(home.new) == {(1, 1): "new"}
    [season] = store.get_seasons(home.conn, home.new)
    assert (season["evicted_at"], season["monitored"]) == (None, 0)
    assert home.missing().isdisjoint(home.new_eps)


def test_what_belongs_to_a_video_goes_with_it_and_nothing_else(home):
    home.add_newer()
    home.video("new", 1, name="Harbour")
    folder = home.folder(home.old) / "Season 1"
    theirs = [".txt", ".en.forced.srt", "-thumb.jpg", ".nfo"]
    others = ["Harbour-trailer.mp4", "Harbour-trailer.srt", "Harbourmaster.srt", "poster.jpg"]
    for name in (*(f"Harbour{end}" for end in theirs), *others):
        (folder / name).write_text(name)
    home.look_over()
    home.start()
    home.mover().run()
    stem = "Harbour Lights (2024) - S01E01 - Finn WEBDL-1080p"
    there = {p.name for p in (home.folder(home.new) / "Season 1").iterdir()}
    assert there == {f"{stem}{end}" for end in (".mkv", *theirs)}
    assert {p.name for p in folder.iterdir()} == set(others)


# --- What holds a move up ---------------------------------------------------


def _waiting(home) -> str | None:
    waiting = home.shown().waiting
    return waiting and waiting[0]


def _one_to_move(home):
    home.add_newer()
    home.video("new", 1)
    home.look_over()
    home.start()


def test_a_move_waits_while_someone_watches_either_show(home):
    _one_to_move(home)
    insert_media_item(home.conn, id="77", media_type="tv", show_rating_key="70", file_path="/x")
    playing = json.dumps([{"path": str(home.folder(home.old) / "Season 1" / "x.mkv")}])
    home.conn.execute("UPDATE media_items SET tracked_files = ?", (playing,))
    home.conn.commit()
    home.playing = SimpleNamespace(
        readable=True, media_ids=frozenset(), show_keys=frozenset({"70"})
    )
    home.mover().run()
    assert (_waiting(home), home.on_record(home.new)) == ("watched", {})
    home.playing = SimpleNamespace(readable=False, media_ids=frozenset(), show_keys=frozenset())
    home.mover().run()
    assert (_waiting(home), home.on_record(home.new)) == ("plex", {})
    home.playing = NOBODY
    home.mover().run()
    assert (_waiting(home), home.on_record(home.new)) == (None, {(1, 1): "new"})


def test_a_move_waits_for_an_import_that_replaces_the_file(home):
    _one_to_move(home)
    [file] = home.conn.execute("SELECT file_id FROM show_move_files").fetchone()
    grab = state.begin_grab(
        home.conn, tracking_id="t", kind="tv", title_id=home.old, release_title="x",
        origin="backlog", now=ISO, episode_ids=[home.eps[0]],
    )  # fmt: skip
    step = state.begin_import_step(
        home.conn, grab, "/elsewhere/a.mkv", ISO, target_path="/elsewhere/b.mkv", old_file_id=file
    )
    home.mover().run()
    assert (_waiting(home), home.on_record(home.old)) == ("import", {(1, 1): "new"})
    state.advance_import_step(home.conn, step, "failed", ISO, error="no")
    home.mover().run()
    assert home.on_record(home.new) == {(1, 1): "new"}


def _stuck(home):
    return [(places, reason) for places, reason, _ in home.shown().stuck]


def test_subtitles_that_cannot_be_moved_hold_up_no_other_file_and_not_their_own_for_good(home):
    home.add_newer()
    for n in (1, 2, 3):
        home.video("new", n)
    subtitles = "Harbour Lights - S01E01 - The Boy on the Pier WEBDL-1080p.en.srt"
    (home.folder(home.old) / "Season 1" / subtitles).write_text("words")
    home.look_over()
    move = home.start()
    tried = []

    def unreadable(src, dest, **kw):
        if src.endswith(".srt"):
            tried.append(src)
            return Failed(Failure.PERMISSION_DENIED, "no")
        return mover_module.transfer(src, dest, **kw)

    home.mover(move=unreadable).run()
    assert (home.shown().moved, _stuck(home)) == (2, [(((1, 1),), "fault")])
    assert _waiting(home) == "fault"
    # It is tried again less and less often.
    mover = home.mover(move=unreadable)
    home.now -= timedelta(seconds=90)
    assert not mover.due()
    # Going back leaves it out of nothing.
    moves.press(home.conn, move, moves.STOP, ISO)
    moves.press(home.conn, move, moves.MOVE_BACK, ISO)
    home.now += timedelta(minutes=2)
    home.mover(move=unreadable).run()
    assert (home.shown().moved, home.shown().row["state"]) == (3, moves.DONE)
    assert set(home.on_record(home.old)) == {(1, 1), (1, 2), (1, 3)}

    moves.press(home.conn, move, moves.CLOSE, ISO)
    home.start()
    tried.clear()
    for _ in range(8):
        home.now += timedelta(hours=1)
        home.mover(move=unreadable).run()
    done = home.shown()
    assert (done.row["state"], done.moved, done.bare) == (moves.DONE, 3, (((1, 1),),))
    assert len(tried) == 5


def test_nothing_is_copied_from_a_folder_mediaman_may_not_delete_from(home, monkeypatch):
    home.add_newer()
    _on_another_disk(home)
    home.video("new", 1)
    home.look_over()
    home.start()
    access = os.access
    folder = str(home.folder(home.old) / "Season 1")
    with monkeypatch.context() as patched:
        patched.setattr(os, "access", lambda path, mode: path != folder and access(path, mode))
        home.mover().run()
    assert (_stuck(home), home.on_record(home.old)) == ([(((1, 1),), "fault")], {(1, 1): "new"})
    assert _videos(home.root.parent) == ["new|1|1|n"]
    home.mover().run()
    assert home.on_record(home.new) == {(1, 1): "new"}


def _far(home, monkeypatch, *numbers):
    """The newer show lies on another disk, and those of its files are to be moved there."""
    home.add_newer()
    _on_another_disk(home)
    monkeypatch.setattr("mediaman.domain.engine.importing.transfer.ROOM_MARGIN", 0)
    for n in numbers:
        home.video("new", n)
    home.look_over()
    home.start()
    return Weather(home, monkeypatch, two_disks=True)


def test_a_copy_ended_as_mediaman_stops_is_made_again_at_its_next_start(home, monkeypatch):
    weather = _far(home, monkeypatch, 1)
    stopping = iter([False, True])
    weather.on = True
    home.mover(should_stop=lambda: next(stopping, True)).run()
    weather.on = False
    assert (home.shown().to_go, _stuck(home)) == (1, [])
    assert _videos(home.root.parent) == ["new|1|1|n"]
    weather.run(None, "")
    assert home.on_record(home.new) == {(1, 1): "new"}


def test_the_first_copy_stays_while_someone_watches_it(home, monkeypatch):
    weather = _far(home, monkeypatch, 1)
    insert_media_item(
        home.conn,
        id="77",
        media_type="tv",
        show_rating_key="70",
        file_path=str(home.folder(home.old)),
    )
    place = Mover._place

    def then_watched(*args):
        done = place(*args)
        home.playing = SimpleNamespace(
            readable=True, media_ids=frozenset(), show_keys=frozenset({"70"})
        )
        return done

    with monkeypatch.context() as patched:
        patched.setattr(Mover, "_place", then_watched)
        weather.run(None, "")
    assert (_waiting(home), _videos(home.root)) == ("watched", ["new|1|1|n"])
    home.playing = NOBODY
    weather.run(None, "")
    assert _videos(home.root.parent) == ["new|1|1|n"] and _videos(home.root) == []


def test_a_first_copy_that_is_another_file_by_now_is_not_deleted(home, monkeypatch):
    weather = _far(home, monkeypatch, 1)
    [source] = home.root.rglob("*.mkv")
    place = Mover._place

    def then_replaced(*args):
        done = place(*args)
        source.write_bytes(b"old|put there meanwhile")
        return done

    monkeypatch.setattr(Mover, "_place", then_replaced)
    weather.run(None, "")
    assert source.read_bytes() == b"old|put there meanwhile"
    assert home.on_record(home.new) == {(1, 1): "new"}


def test_a_first_copy_goes_only_once_the_second_is_written_to_its_disk(home, monkeypatch):
    weather = _far(home, monkeypatch, 1)

    def fails(_path):
        raise OSError(errno.EIO, "the disk took no bytes")

    with monkeypatch.context() as patched:
        patched.setattr(mover_module, "sync_placed", fails)
        weather.run(None, "")
    assert (_stuck(home)[0][1], _videos(home.root)) == ("fault", ["new|1|1|n"])
    weather.run(None, "")
    assert _videos(home.root) == []


def test_a_file_waits_for_room_on_a_full_disk_and_is_not_let_go_of(home, monkeypatch):
    weather = _far(home, monkeypatch, 1, 2)
    monkeypatch.setattr("mediaman.domain.engine.importing.transfer.ROOM_MARGIN", 1 << 62)
    weather.run(None, "")
    assert {why for _, why in _stuck(home)} == {"room"} == {_waiting(home)}
    assert set(home.on_record(home.old)) == {(1, 1), (1, 2)}
    monkeypatch.setattr("mediaman.domain.engine.importing.transfer.ROOM_MARGIN", 0)
    weather.run(None, "")
    assert set(home.on_record(home.new)) == {(1, 1), (1, 2)}


def test_files_of_a_season_whose_own_disk_is_away_are_not_taken_for_gone(home):
    home.add_newer()
    for n in (1, 2):
        home.video("new", n)
    home.look_over()
    home.start()
    season = home.folder(home.old) / "Season 1"
    season.rename(home.root.parent / "unplugged")
    season.mkdir()  # its mount point
    home.mover().run()
    assert (_waiting(home), home.shown().to_go) == ("disk", 2)
    season.rmdir()
    (home.root.parent / "unplugged").rename(season)
    home.mover().run()
    assert home.shown().moved == 2


def test_a_move_waits_until_the_other_show_can_be_added(home):
    home.outside()
    home.video("new", 1)
    home.look_over()
    home.start()
    home.can_add = False
    home.mover().run()
    assert (_waiting(home), home.on_record(home.old)) == ("adding", {(1, 1): "new"})
    home.can_add = True
    home.mover().run()
    assert home.on_record(home.new) == {(1, 1): "new"}


def test_a_file_deleted_meanwhile_is_left_and_the_rest_goes(home):
    home.add_newer()
    home.video("new", 1)
    home.video("new", 2)
    home.look_over()
    home.start()
    next((home.folder(home.old) / "Season 1").glob("*S01E01*")).unlink()
    home.mover().run()
    assert set(home.on_record(home.new)) == {(1, 2)}
    assert [why for _, why in home.shown().left] == [mover_module.GONE]


# --- Presses ----------------------------------------------------------------


def test_a_second_press_moves_nothing_twice(home):
    home.add_newer()
    home.video("new", 1)
    home.look_over()
    asked = home.question()
    moves.begin(home.conn, asked, ISO)
    with pytest.raises(moves.Refused):
        moves.begin(home.conn, asked, ISO)
    assert len(moves.listed(home.conn)) == 1
    assert moves.questions(home.conn) == []


def _another_move_to(home, other_id):
    """A move of a third show's files to the newer show, *other_id* None where it is yet to be added."""
    home.conn.execute(
        "INSERT INTO show_moves (series_id, other_id, other_tmdb_id, title, other, state,"
        " created_at, updated_at) VALUES (999, ?, 902, 'Harbour Lights', ?, 'stopped', ?, ?)",
        (other_id, NEWER, ISO, ISO),
    )
    home.conn.commit()


@pytest.mark.parametrize("added", [True, False])
def test_no_two_shows_are_moved_to_one_at_a_time(home, added):
    home.outside()
    home.video("new", 1)
    home.look_over()
    move = home.start()
    home.mover().run()
    _another_move_to(home, home.new if added else None)
    # Nor does one go back while files come from elsewhere.
    with pytest.raises(moves.Refused, match="moving"):
        moves.press(home.conn, move, moves.MOVE_BACK, ISO)
    assert home.shown().row["series_id"] == 999
    home.video("new", 2)
    home.look_over()
    with pytest.raises(moves.Refused, match="moving"):
        moves.begin(home.conn, home.question(), ISO)


def test_a_stopped_move_goes_on_or_back_and_leaves_all_as_it_was(home):
    home.outside()
    for n in (1, 2, 3):
        home.video("new", n)
    home.look_over()
    names = sorted(str(p) for p in home.folder(home.old).rglob("*.mkv"))
    wanted = [e["monitored"] for e in store.list_episodes(home.conn, home.old)]
    marks = namesakes.marked(home.conn)
    move = home.start()

    def one_then_stop(src, dest, **kw):
        moves.press(home.conn, move, moves.STOP, ISO)
        return mover_module.transfer(src, dest, **kw)

    home.mover(move=one_then_stop).run()
    stopped = home.shown()
    assert (stopped.row["state"], stopped.moved, stopped.to_go) == (moves.STOPPED, 1, 2)
    moves.press(home.conn, move, moves.STOP, ISO)
    home.mover().run()
    assert home.shown().moved == 1

    moves.press(home.conn, move, moves.GO_ON, ISO)
    home.mover().run()
    assert (home.shown().moved, home.shown().row["state"]) == (3, moves.DONE)

    for _ in range(2):
        moves.press(home.conn, move, moves.MOVE_BACK, ISO)
    home.mover().run()
    back = home.shown()
    assert (back.row["state"], back.row["back"], back.moved) == (moves.DONE, 1, 3)
    assert sorted(str(p) for p in home.root.rglob("*.mkv")) == names
    assert [e["monitored"] for e in store.list_episodes(home.conn, home.old)] == wanted
    assert namesakes.marked(home.conn) == marks
    assert home.on_record(home.new) == {}
    # It is asked about again.
    assert home.question().count(mixed.THEIRS) == 3


def test_a_file_stays_with_the_other_show_where_its_old_place_was_filled(home):
    home.add_newer()
    home.video("new", 1)
    home.look_over()
    move = home.start()
    home.mover().run()
    right = home.video("old", 1)
    assert home.shown().lacks is None
    moves.press(home.conn, move, moves.MOVE_BACK, ISO)
    home.mover().run()
    assert home.on_record(home.new) == {(1, 1): "new"}
    assert store.get_episode(home.conn, home.eps[0])["file_id"] == right
    assert home.shown().left == ((((1, 1),), mixed.HAS_FILE),)


def test_a_look_that_began_before_a_move_marks_nothing_after_it(home):
    home.add_newer()
    file = home.video("new", 1)
    home.look_over()
    was = store.get_episode_file(home.conn, file)
    home.start()
    home.mover().run()
    namesakes._note(home.conn, was, NEWER, namesakes.LACKS)
    assert home.state_of(file) is None


# --- Whatever breaks --------------------------------------------------------


class PowerCut(BaseException):
    """Everything ends here; nothing after it runs."""


class Weather:
    """Cuts the power, or takes a disk away, before or after any step a move writes."""

    def __init__(self, home, monkeypatch, *, two_disks: bool) -> None:
        self.home, self.dead, self.on = home, False, False
        self.left = None  # steps until something happens
        self.event = "cut"
        self.away: Path | None = None
        self.rename = os.rename
        # As on a system that has no rename that refuses a target.
        monkeypatch.setattr("mediaman.domain.engine.importing.transfer._RENAME", None)
        self.roots = [home.root, *([home.root.parent / "tv2"] if two_disks else [])]
        for name in ("rename", "replace", "unlink", "mkdir"):
            monkeypatch.setattr(os, name, self.around(getattr(os, name), name))
        real = mover_module.own_transaction

        @contextmanager
        def transaction(conn):
            self.step()
            with real(conn):
                yield
                self.step()
            self.step()

        monkeypatch.setattr(mover_module, "own_transaction", transaction)

    def around(self, real, name):
        def call(*args, **kw):
            if self.on:
                self.step()
                if name == "rename" and self.disk(args[0]) != self.disk(args[1]):
                    raise OSError(errno.EXDEV, "another disk")
            done = real(*args, **kw)
            if self.on:
                self.step()
            return done

        return call

    def disk(self, path):
        return next((r for r in self.roots if str(path).startswith(f"{r}/")), None)

    def step(self):
        if not self.on:
            return
        if self.dead:
            raise PowerCut
        if self.left is not None:
            self.left -= 1
            if self.left < 0:
                self.left = None
                if self.event == "cut":
                    self.dead = True
                    raise PowerCut
                self.take_away(self.roots[-1])

    def take_away(self, root):
        if self.away is None:
            self.away = root
            self.rename(root, f"{root}.away")

    def bring_back(self):
        if self.away is not None:
            # What was written meanwhile was written under the mount point.
            assert not self.away.exists() or not list(self.away.rglob("*.mkv"))
            if self.away.exists():
                self.rename(self.away, f"{self.away}.under.{self.home.now.timestamp()}")
            self.rename(f"{self.away}.away", self.away)
            self.away = None

    def run(self, left, event):
        self.left, self.event, self.on, self.dead = left, event, True, False
        try:
            self.home.mover().run()
        except PowerCut:
            pass
        finally:
            self.on = False


def _on_another_disk(home):
    """The newer show's library folder is on a disk of its own."""
    second = home.root.parent / "tv2"
    (second / "Quiet Orchard").mkdir(parents=True)
    root = store.add_root_folder(home.conn, "tv", str(second), ISO)
    home.conn.execute("UPDATE engine_series SET root_folder_id = ? WHERE id = ?", (root, home.new))
    home.conn.commit()


def test_a_disk_that_goes_as_its_folder_is_made_gets_nothing_made_in_its_place(home, monkeypatch):
    home.add_newer()
    _on_another_disk(home)
    home.video("new", 1)
    home.look_over()
    home.start()
    second, real = home.root.parent / "tv2", os.mkdir

    def mkdir(path, *mode):
        if not (home.root.parent / "unplugged").exists():
            second.rename(home.root.parent / "unplugged")
            real(second)  # the mount point is left
        real(path, *mode)

    with monkeypatch.context() as patched:
        patched.setattr(os, "mkdir", mkdir)
        home.mover().run()
    assert list(second.iterdir()) == []
    home.mover().run()
    assert _waiting(home) == "disk"
    second.rmdir()
    (home.root.parent / "unplugged").rename(second)
    home.mover().run()
    assert home.on_record(home.new) == {(1, 1): "new"}


def test_the_first_copy_of_a_file_is_not_forgotten_on_a_disk_that_goes(home, monkeypatch):
    home.add_newer()
    _on_another_disk(home)
    monkeypatch.setattr("mediaman.domain.engine.importing.transfer.ROOM_MARGIN", 0)
    home.video("new", 1)
    home.look_over()
    home.start()
    weather = Weather(home, monkeypatch, two_disks=True)
    drop = mover_module._drop_copied

    def gone_by_then(*args):
        weather.take_away(home.root)
        drop(*args)

    with monkeypatch.context() as patched:
        patched.setattr(mover_module, "_drop_copied", gone_by_then)
        weather.run(None, "")
    assert (_waiting(home), home.shown().to_go) == ("disk", 1)
    weather.bring_back()
    home.mover().run()
    assert _videos(home.root.parent) == ["new|1|1|n"]
    assert home.shown().row["state"] == moves.DONE


def _sweep(home):
    """What mediaman does as it starts, and again now and then."""
    later = (now_utc() + timedelta(seconds=MIN_TEMP_AGE)).isoformat()
    Importer(lambda: home.conn, clock=lambda: later).sweep_copies(MIN_TEMP_AGE)


@pytest.mark.parametrize("two_disks", [False, True], ids=["one disk", "two disks"])
@pytest.mark.parametrize("seed", range(12))
def test_no_file_is_lost_or_doubled_whatever_ends_a_move_and_whenever(
    home, monkeypatch, seed, two_disks
):
    dice = random.Random(seed)
    home.add_newer()
    if two_disks:
        _on_another_disk(home)
        monkeypatch.setattr("mediaman.domain.engine.importing.transfer.ROOM_MARGIN", 0)
    home.video("old", 1)
    for n in (2, 3, 4):
        home.video("new", n)
    subtitles = "Harbour Lights - S01E03 - The South Mole WEBDL-1080p.en.srt"
    (home.folder(home.old) / "Season 1" / subtitles).write_text("words")
    home.look_over()
    everything = _videos(home.root)
    move = home.start()
    weather = Weather(home, monkeypatch, two_disks=two_disks)

    turned = False
    for turn in range(60):
        if turn < 12:
            weather.run(dice.randrange(25), dice.choice(["cut", "cut", "away"]))
            # A cut may leave a file that was copied twice, and never none.
            assert set(_videos(home.root.parent)) == set(everything)
            if dice.random() < 0.8:
                weather.bring_back()
            _sweep(home)
            row = home.shown().row
            if dice.random() < 0.3 and moves.STOP in home.shown().presses:
                moves.press(home.conn, move, moves.STOP, ISO)
            elif row["state"] == moves.STOPPED:
                turn_back = dice.random() < 0.4 and moves.MOVE_BACK in home.shown().presses
                turned = turned or turn_back
                moves.press(home.conn, move, moves.MOVE_BACK if turn_back else moves.GO_ON, ISO)
            continue
        weather.bring_back()
        if home.shown().row["state"] == moves.STOPPED:
            moves.press(home.conn, move, moves.GO_ON, ISO)
        home.mover().run()
        if home.shown().row["state"] == moves.DONE:
            break
    _sweep(home)
    done = home.shown()
    assert (done.row["state"], done.to_go) == (moves.DONE, 0)
    assert done.row["back"] == int(turned)

    assert _videos(home.root.parent) == everything
    theirs = {(1, n): "new" for n in (2, 3, 4)}
    if turned:
        assert home.on_record(home.old) == {(1, 1): "old", **theirs}
        assert home.on_record(home.new) == {}
    else:
        assert home.on_record(home.old) == {(1, 1): "old"}
        assert home.on_record(home.new) == theirs
    assert done.left == ()
    assert len(list(home.root.parent.rglob("*.srt"))) == 1
    assert list(home.root.parent.rglob(".mediaman-part-*")) == []
