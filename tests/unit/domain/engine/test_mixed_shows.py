"""A show that holds many files of another show of its name: all of it is looked at before a person
is asked, once; the files that are surely the other show's go to it with nothing fetched and
nothing lost, whatever breaks on the way; and they can be brought back."""

from __future__ import annotations

import errno
import os
import random
import threading
from collections import Counter
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import EngineUnavailable
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.decide.whose import Show, Told
from mediaman.domain.engine.importing import mover as mover_module
from mediaman.domain.engine.importing.cleanup import MIN_TEMP_AGE
from mediaman.domain.engine.importing.mover import Mover
from mediaman.domain.engine.importing.run import Folder, Importer, Result, mark_root
from mediaman.domain.engine.importing.transfer import Failed, Failure
from mediaman.domain.engine.importing.watching import COMING_BACK, IN_DOUBT
from mediaman.domain.engine.library import mixed, moves, namesakes, presence, store, wanted
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.platform.storage import disk_reads
from mediaman.shared.time import now_utc
from tests.unit.domain.engine.test_shows_of_one_name import ISO, NEW_S1, OLD_S1, World

NEWER = "Harbour Lights (2024)"
NOBODY = PlayingNow(frozenset(), frozenset(), readable=True)


def _plays(path, **more):
    """Plex plays the file at *path*, under a key the library does not list yet."""
    told = {"media": "episode", "rating_key": "new", "path": f"/data/tv/{path.name}", **more}
    session = PlexSession("mia", "A TV", "tv", "", False, True, 0.0, **told)
    return PlayingNow(frozenset(), frozenset(), readable=True, sessions=(session,))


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

    def video(self, whose: str, n: int, *, release=None, season=1, name=None, group=None) -> int:
        """A file under the older show's episode *n* of what is the *whose* show's. By default it was
        renamed for that episode, from a release that says no more than its number."""
        if release is None:
            release = f"Harbour.Lights.S{season:02d}E{n:02d}.1080p.WEB-GRP"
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
            size_bytes=len(f"{whose}|{season}|{n}|") * 9, release_group=group,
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
        mover = Mover(
            lambda: self.conn,
            add_show=self.add_show,
            playing=lambda _conn: self.playing,
            request_scan=self.scans.append,
            clock=lambda: self.now.isoformat(),
            **parts,
        )
        # Past the minutes in which a TV may come back after a start.
        self.now += COMING_BACK + timedelta(minutes=1)
        return mover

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


# --- The episode's title in the name -----------------------------------------


TIDES = ("Slack Water", "The Long Ebb", "Moonrise (1)", "Moonrise (2)", "Tide 5")
WAVES = ("Café Rouge", "Mr. O'Neil's Boat", "Two Storms (1)", "Two Storms (2)", "Episode 5")


@pytest.fixture
def alike(home):
    """Both shows run about as long as every file, 42 minutes, whatever their guides say (30 and
    43), and only the episodes' titles tell them apart. The second season has five of each."""
    home.add_newer()
    home.lengths(30, 43)
    for show, titles, aired in (
        (home.old, TIDES, "2006-03-01"),
        (home.new, WAVES, "2025-03-01"),
    ):
        for n, title in enumerate(titles, 1):
            store.add_episode(home.conn, show, 2, n, title=title, air_date_utc=aired)
    return home


def _look(home, minutes=42):
    namesakes.look_over(home.conn, read=lambda _path: minutes * 60.0)


def _call(home, show, n, title):
    home.conn.execute(
        "UPDATE engine_episodes SET title = ? WHERE series_id = ? AND season_number = 2"
        " AND episode_number = ?",
        (title, show, n),
    )
    home.conn.commit()


def _second(home, n) -> int:
    """The older show's episode *n* of the second season."""
    [episode] = [
        e["id"]
        for e in store.list_episodes(home.conn, home.old)
        if (e["season_number"], e["episode_number"]) == (2, n)
    ]
    return episode


def _named(home, n, title, **kw):
    """A file of the second season nobody knows the release of, named with that title."""
    return home.video(
        "x",
        n,
        season=2,
        release="",
        name=f"Harbour Lights - S02E{n:02d} - {title} WEBDL-1080p",
        **kw,
    )


def test_a_mix_whose_names_carry_the_titles_is_one_question_and_nearly_all_can_be_moved(alike):
    theirs = [
        _named(alike, 1, "Cafe Rouge"),
        alike.video("x", 2, season=2, release="Harbour.Lights.S02E02.Mr.ONeils.Boat.1080p.WEB-GRP"),
        _named(alike, 3, "Two Storms Part 1"),
        alike.video(
            "x", 4, season=2, release="Harbour_Lights_S02E04_Two_Storms_Pt_2_1080p_WEB-GRP"
        ),
    ]
    unsure = _named(alike, 5, "Episode 5")
    alike.video("x", 1)
    alike.video("x", 2, release="Harbour.Lights.S01E02.The.Lamp.Returns.1080p.WEB-GRP")
    _look(alike)
    asked = alike.question()
    assert set(asked.plan.goes) == set(theirs) and asked.plan.stays == {}
    assert asked.count(mixed.THEIRS) == 4
    assert asked.seasons[1].why == {namesakes.BESIDE: 1}
    assert _marks(alike).keys() == {*theirs, unsure}

    alike.start()
    alike.mover().run()
    assert set(alike.on_record(alike.new)) == {(2, 1), (2, 2), (2, 3), (2, 4)}
    # It is no more this show's for those having gone.
    _look(alike)
    assert _marks(alike) == {unsure: namesakes.BESIDE}


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        ("Slack Water", "Episode 5", "Episode 5"),
        ("Slack Water", "Part Two", "Part 2"),
        ("Slack Water", "Week 3", "Week 3"),
        ("Slack Water", "17", "17"),
        ("Slack Water", "12 March 2019", "12 March 2019"),
        ("Slack Water", "The Harbour", "The Harbour"),  # a word of the shows' name
        ("Slack Water", "Up", "Up"),
        ("The Storm", "Storm", "Storm"),  # both have it there
        ("Slack Water", "Christmas Special", "Christmas Special"),
        ("Slack Water", "Auditions 3", "Auditions 3"),
        ("Slack Water", "Semi-Final", "Semi-Final"),
        ("Slack Water", "Behind the Scenes", "Behind the Scenes"),
        ("Slack Water", "Season 2 Finale", "Season 2 Finale"),
        ("Slack Water", "Reunion Part 2", "Reunion Part 2"),
        ("Slack Water", "Harbour Lights Christmas Special", "Harbour Lights Christmas Special"),
        ("Slack Water", "Café Rouge", "Café Rouge Top 40"),  # two words are too few
        ("The Long Swim Home", "The Long Swim", "The Long Swim Home Again"),
        ("Big Swim Home", "The Long Swim", "The Long Swim Big Home"),
    ],
)
def test_a_title_that_tells_nothing_is_no_proof(alike, old, new, said):
    _call(alike, alike.old, 1, old)
    _call(alike, alike.new, 1, new)
    file = _named(alike, 1, said)
    _look(alike)
    assert alike.state_of(file) not in namesakes.SURE


@pytest.mark.parametrize("minutes", [23, 43, 90, None])
def test_a_title_is_proof_whatever_the_file_runs(alike, minutes):
    alike.lengths(23, 55)
    theirs = _named(alike, 1, "Café Rouge")
    ours = alike.video(
        "x", 2, season=2, release="", name="harbour.lights.s02e02.the.long.ebb.1080p.web-grp"
    )
    namesakes.look_over(alike.conn, read=lambda _path: minutes and minutes * 60.0)
    assert _marks(alike) == {theirs: namesakes.LACKS}
    assert set(alike.question().plan.goes) == {theirs}
    assert ours not in _marks(alike)


@pytest.mark.parametrize("ours_too", [False, True])
def test_a_file_with_the_other_shows_title_is_not_cleared_by_what_runs_alike_beside_it(
    alike, ours_too
):
    """The guide says 90 minutes, and the rest of the season runs 42 as the file does. This show may
    have an episode of that title too, of another number."""
    if ours_too:
        alike.conn.execute(
            "UPDATE engine_episodes SET title = 'Café Rouge' WHERE id = ?", (alike.eps[0],)
        )
    alike.lengths(90, 45)
    alike.conn.execute("UPDATE engine_series SET status = 'Ended' WHERE id = ?", (alike.new,))
    alike.conn.execute(
        "DELETE FROM engine_episodes WHERE series_id = ? AND season_number = 2"
        " AND episode_number > 1",
        (alike.new,),
    )
    alike.conn.commit()
    file = _named(alike, 1, "Café Rouge")
    for n in (2, 3, 4):
        alike.video("x", n, season=2)
    _look(alike)
    assert _marks(alike) == {file: namesakes.LACKS}


@pytest.mark.parametrize("proof", [True, False])
def test_a_file_named_as_one_show_is_never_filed_against_a_third(alike, proof):
    """Its 42 minutes miss the guide of the show its name has the title of, and fit another's."""
    alike.lengths(90, 60)
    third, _ = alike.show("Harbour Lights (2015)", 903, 2015, 45, (), "2015-02-22")
    store.add_episode(alike.conn, third, 2, 1, title="Low Pressure", air_date_utc="2016-02-01")
    if not proof:
        # This show has an episode of that title too, and may be numbered otherwise.
        alike.conn.execute(
            "UPDATE engine_episodes SET title = 'Café Rouge' WHERE id = ?", (alike.eps[0],)
        )
    namesakes.link(alike.conn)
    alike.conn.commit()
    file = _named(alike, 1, "Café Rouge")
    _look(alike)
    row = store.get_episode_file(alike.conn, file)
    assert row["other_show"] == NEWER
    assert row["other_show_state"] == (namesakes.LACKS if proof else namesakes.UNSURE)

    # The same file, on its way in, is refused as that show's or kept for a person.
    alike.conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE file_id = ?", (file,))
    alike.conn.execute("DELETE FROM engine_episode_files WHERE id = ?", (file,))
    alike.conn.commit()
    [episode] = [
        e["id"]
        for e in store.list_episodes(alike.conn, alike.old)
        if (e["season_number"], e["episode_number"]) == (2, 1)
    ]
    done, _ = alike.download(
        "Harbour.Lights.S02E01.Cafe.Rouge.1080p.WEB-GRP", "a.mkv", episodes=[episode], minutes=42
    )
    assert done.result is Result.FAILED
    assert "(2024)" in done.detail and "(2015)" not in done.detail
    assert (done.folder is Folder.MAY_GO) is proof


def test_the_title_a_file_was_filed_with_leaves_a_doubt_where_its_length_is_the_other_shows(alike):
    """Every file filed as that episode has it, so a person is asked, and nothing is moved."""
    alike.lengths(90, 45)
    file = _named(alike, 1, "Slack Water")
    _look(alike)
    assert _marks(alike) == {file: namesakes.RUNS}
    asked = alike.question()
    assert asked.count(mixed.THEIRS) == 0 and not (asked.plan and asked.plan.goes)


@pytest.mark.parametrize(
    ("release", "name", "how"),
    [
        ("Slack.Water", "cafe.rouge", namesakes.TORN),
        ("Cafe.Rouge", "slack.water", namesakes.TORN),
        ("Slack.Water.2024", "", namesakes.TORN),
        ("Slack.Water", "2024", namesakes.TORN),
        ("Cafe.Rouge.2005", "", namesakes.TORN),
        ("Cafe.Rouge.2024", "", namesakes.LACKS),
        ("Cafe.Rouge", "cafe.rouge", namesakes.LACKS),
        ("Slack.Water", "slack.water", None),
    ],
)
@pytest.mark.parametrize("minutes", [23, 42, 55])
def test_signs_of_two_shows_leave_a_file_to_a_person_whatever_it_runs(
    alike, release, name, how, minutes
):
    alike.lengths(23, 55)
    file = alike.video(
        "x",
        1,
        season=2,
        release=f"Harbour.Lights.S02E01.{release}.1080p.WEB-GRP",
        name=f"harbour.lights.s02e01.{name}.1080p.web-grp",
    )
    _look(alike, minutes)
    assert alike.state_of(file) == how


# Here the older show's guide lacks its titles, so that one of the newer's in a name is a sign alone.

SEVEN = (
    "Salt Lantern",
    "Copper Tide",
    "Grey Anchor",
    "Broken Oar",
    "Quiet Reef",
    "Last Ferry",
    "High Fog",
)


@pytest.fixture
def untitled(alike):
    """The second season of the older show has seven episodes its guide has no titles for."""
    for n in range(6, 8):
        for show, aired in ((alike.old, "2006-03-01"), (alike.new, "2025-03-01")):
            store.add_episode(alike.conn, show, 2, n, title="", air_date_utc=aired)
    for n, title in enumerate(SEVEN, 1):
        _call(alike, alike.old, n, f"Episode {n}")
        _call(alike, alike.new, n, title)
    return alike


def _sign(home, n, more="") -> int:
    said = f"{SEVEN[n - 1]} {more}".strip().replace(" ", ".")
    release = f"Harbour.Lights.S02E{n:02d}.{said}.1080p.WEB-GRP"
    return home.video("x", n, season=2, release=release)


def test_a_season_after_season_of_another_show_is_one_question_told_apart_by_titles(alike):
    """Two hundred files run as both shows do. One guide has no titles, and another show of the name
    has none either."""
    first = ("Salt", "Copper", "Grey", "Broken", "Quiet", "Last", "High", "Red", "Lost", "Cold")
    second = ("Lantern", "Tide", "Anchor", "Oar", "Reef", "Ferry", "Fog", "Buoy", "Mast", "Rope")
    third, _ = alike.show("Harbour Lights (2015)", 903, 2015, 43, (), "2015-02-22")
    theirs, longer, silent = [], [], []
    for at in range(200):
        season, n = 3 + at // 20, 1 + at % 20
        title = f"{first[at // 10 % 10]} {second[at % 10]} {'Down' if at < 100 else 'Ashore'}"
        for show, called in (
            (alike.old, f"Episode {n}"),
            (third, f"Episode {n}"),
            (alike.new, title),
        ):
            store.add_episode(alike.conn, show, season, n, title=called, air_date_utc="2025-03-01")
        if n in (7, 14):
            # A name that ends on the number, or that words the title otherwise.
            kind, said = silent, "" if n == 7 else "Another.Name"
        elif n == 20:
            kind, said = longer, f"{title} Top 40"
        else:
            kind, said = theirs, title
        name = f"Harbour.Lights.S{season:02d}E{n:02d}.{said}".replace(" ", ".").strip(".")
        kind.append(alike.video("x", n, season=season, release=f"{name}.1080p.WEB-GRP"))
    namesakes.link(alike.conn)
    alike.conn.commit()
    ours = [
        alike.video("x", n, release=f"Harbour.Lights.S01E{n:02d}.1080p.WEB-GRP") for n in (1, 2)
    ]
    _look(alike)
    marks = _marks(alike)
    asked = alike.question()
    assert (len(theirs), len(longer), len(silent)) == (170, 10, 20)
    assert set(asked.plan.goes) == set(theirs) and asked.plan.stays == {}
    assert (asked.count(mixed.THEIRS), asked.signs) == (170, 170)
    whys = sum((season.why for season in asked.seasons if season.number > 2), Counter())
    assert whys == {namesakes.UNSURE: 10, namesakes.BESIDE: 20}
    assert {f for f, how in marks.items() if how == namesakes.BESIDE} == set(silent)
    assert not set(ours) & marks.keys() and asked.seasons[0].files.total() == 2


@pytest.mark.parametrize(
    ("minutes", "older", "newer", "how"),
    [
        (42, 30, 43, namesakes.LACKS),
        (90, 30, 43, namesakes.LACKS),  # it runs as neither
        (55, 23, 55, namesakes.LACKS),
        (23, 23, 55, namesakes.LENGTH),
    ],
)
@pytest.mark.parametrize(
    "lacks", ["Episode 1", "Part 1", "Folge 1", "1. Bölüm", "第1話", "1", "TBA", None]
)
def test_a_title_only_the_other_show_has_is_a_sign_where_the_guide_here_lacks_one(
    untitled, minutes, older, newer, how, lacks
):
    _call(untitled, untitled.old, 1, lacks)
    untitled.lengths(older, newer)
    file = _sign(untitled, 1)
    _look(untitled, minutes)
    assert _marks(untitled) == {file: how}
    asked = untitled.question()
    sure = how in namesakes.SURE
    assert (asked.signs, asked.count(mixed.THEIRS)) == ((1, 1) if sure else (0, 0))
    assert not sure or asked.plan.goes == {file: frozenset({(2, 1)})}


@pytest.mark.parametrize("real", ["Christmas Special", "The Lost Oar", "Top 1 Compete", "Route 1"])
def test_a_title_the_guide_here_does_have_makes_it_sure(untitled, real):
    _call(untitled, untitled.old, 1, real)
    untitled.lengths(23, 55)
    _sign(untitled, 1)
    _look(untitled, 23)
    asked = untitled.question()
    assert (asked.count(mixed.THEIRS), asked.signs) == (1, 0)


@pytest.mark.parametrize(
    # Two of the ten both have titles for may be by chance.
    ("alike_ones", "how"),
    [(0, namesakes.LACKS), (2, namesakes.LACKS), (3, namesakes.UNSURE)],
)
def test_a_title_is_no_sign_between_shows_that_call_their_episodes_alike(untitled, alike_ones, how):
    for n in range(2, 8):
        _call(untitled, untitled.old, n, SEVEN[n - 1] if n < 2 + alike_ones else f"Own Wreck {n}00")
    file = _sign(untitled, 1)
    _look(untitled)
    assert untitled.state_of(file) == how


@pytest.mark.parametrize("signs", [4, 5])
def test_titles_make_a_season_anothers_only_where_there_are_many(untitled, signs):
    for n in range(1, signs + 1):
        _sign(untitled, n)
    silent = untitled.video("x", 7, season=2)
    _look(untitled)
    assert untitled.state_of(silent) == (namesakes.BESIDE if signs == 5 else None)


@pytest.mark.parametrize("stand_in", ["Folge 1", "Part 1", "Episode 1"])
def test_a_stand_in_in_both_a_name_and_the_other_guide_is_no_title(untitled, stand_in):
    _call(untitled, untitled.new, 1, stand_in)
    file = untitled.video(
        "x",
        1,
        season=2,
        release=f"Harbour.Lights.S02E01.{stand_in}.1080p.WEB-GRP".replace(" ", "."),
    )
    _look(untitled)
    assert untitled.state_of(file) is None


def test_a_year_of_this_show_is_worth_more_than_the_sign_of_its_title(alike):
    """A better copy whose name has the year takes the file's place unasked."""
    _call(alike, alike.new, 1, "Episode 1")
    here = alike.file(alike.old, [_second(alike, 1)], None, name="right.mkv", quality="WEBDL-1080p")
    done, _ = alike.download(
        "Harbour.Lights.2005.S02E01.2160p.WEB-DL.H.265-GRP",
        "Harbour.Lights.S02E01.Slack.Water.2160p.WEB-GRP.mkv",
        episodes=[_second(alike, 1)],
        minutes=42,
        there=42,
        origin="upgrade",
    )
    assert done.result is Result.IMPORTED
    assert store.get_episode(alike.conn, _second(alike, 1))["file_id"] != here


def test_one_title_on_many_files_does_not_make_a_season_anothers(untitled):
    for n in range(1, 6):
        _call(untitled, untitled.new, n, "Salt Lantern")
        untitled.video(
            "x", n, season=2, release=f"Harbour.Lights.S02E{n:02d}.Salt.Lantern.1080p.WEB-GRP"
        )
    silent = untitled.video("x", 7, season=2)
    _look(untitled)
    assert untitled.state_of(silent) is None


@pytest.mark.parametrize(
    ("minutes", "older", "newer", "how", "folder"),
    [
        (42, 30, 43, namesakes.UNSURE, Folder.KEPT),
        (23, 23, 55, None, None),
        (55, 23, 55, namesakes.LACKS, Folder.MAY_GO),
    ],
)
@pytest.mark.parametrize("ours", ["Episode 2", "Into Dark Woods"])
def test_a_title_with_other_words_after_it_only_leans(
    alike, minutes, older, newer, how, folder, ours
):
    """The words may be this show's title, which its guide has otherwise. Where that has none for the
    episode, no such release is fetched; a file by one is judged all the same."""
    alike.lengths(older, newer)
    _call(alike, alike.new, 2, "Into the Dark")
    _call(alike, alike.old, 2, ours)
    release = "Harbour.Lights.S02E02.Into.the.Dark.Wood.1080p.WEB-GRP"
    assert _taken(alike, release) == ([] if ours == "Episode 2" else [release])
    done, _ = alike.download(release, "a.mkv", episodes=[_second(alike, 2)], minutes=minutes)
    assert done.result is (Result.FAILED if how else Result.IMPORTED)
    assert folder is None or done.folder is folder
    file = store.get_episode(alike.conn, _second(alike, 2))["file_id"]
    if how is not None:
        file = alike.video("x", 2, season=2, release=release)
    _look(alike, minutes)
    assert alike.state_of(file) == how


def test_the_start_of_a_title_gives_way_to_a_whole_one_and_to_a_name_that_says_nothing(alike):
    _call(alike, alike.new, 2, "Into the Dark")
    loose = "Harbour.Lights.S02E02.Into.the.Dark.Wood.1080p.WEB-DL.H.264-GRP"
    silent = "Harbour.Lights.S02E02.1080p.WEB-DL.H.264-GRP"
    assert _taken(alike, loose, silent) == [silent]
    file = alike.video("x", 2, season=2, release=loose, name="harbour.lights.s02e02.the.long.ebb")
    _look(alike)
    assert alike.state_of(file) is None


def _taken(home, *names, reason="backlog"):
    home.unit = Unit("tv", home.old, 2)
    return home.search(*names, reason=reason)


def test_a_file_goes_by_its_number_only_where_the_start_of_a_title_agrees(alike):
    alike.lengths(23, 55)
    _call(alike, alike.new, 4, "Into the Dark")
    files = [
        alike.video(
            "x",
            n,
            season=2,
            release=f"Harbour.Lights.S02E{n:02d}.Into.the.Dark.Again.1080p.WEB-GRP",
        )
        for n in (2, 4)
    ]
    _look(alike, 55)
    plan = alike.question().plan
    assert (plan.goes, plan.stays) == (
        {files[1]: frozenset({(2, 4)})},
        {files[0]: mixed.UNCLEAR},
    )


@pytest.mark.parametrize("year", ["", ".2005", ".2024"])
@pytest.mark.parametrize("swapped", [False, True])
def test_a_remake_whose_guide_has_no_titles_gives_no_right_file_away(alike, year, swapped):
    """Both run alike. The newer show uses a title of the older again, or, *swapped*, the older one,
    where the files are, is the one whose guide lacks it."""
    _call(alike, alike.new if swapped else alike.old, 1, "The Long Swim")
    _call(alike, alike.old if swapped else alike.new, 1, "Episode 1")
    file = alike.video(
        "x", 1, season=2, release=f"Harbour.Lights{year}.S02E01.The.Long.Swim.1080p.WEB-GRP"
    )
    _look(alike)
    # A year of the show whose title it is agrees with that; one of the other's contradicts it.
    asks = (
        {"": namesakes.LACKS, ".2005": namesakes.TORN, ".2024": namesakes.LACKS}
        if swapped
        else {".2024": namesakes.TORN}
    )
    assert alike.state_of(file) == asks.get(year)


@pytest.mark.parametrize("year", ["", ".2005", ".2024"])
@pytest.mark.parametrize("swapped", [False, True])
@pytest.mark.parametrize("restarted", [False, True])
def test_no_right_file_goes_for_a_release_with_a_title_a_guide_may_lack(
    alike, year, swapped, restarted
):
    _call(alike, alike.new if swapped else alike.old, 1, "The Long Swim")
    _call(alike, alike.old if swapped else alike.new, 1, "Episode 1")
    here = alike.file(alike.old, [_second(alike, 1)], None, name="right.mkv", quality="WEBDL-1080p")
    release = f"Harbour.Lights{year}.S02E01.The.Long.Swim.2160p.WEB-DL.H.265-GRP"
    # Its own year proves it this show's.
    proved = not swapped and year == ".2005"
    assert _taken(alike, release, reason="cutoff") == ([release] if proved else [])
    more = {"episodes": [_second(alike, 1)], "minutes": 42, "there": 42, "origin": "upgrade"}
    if restarted:
        done = _resumed(alike, release, 42, **more)
        assert (done.result is Result.HELD) is not proved
    else:
        done, _ = alike.download(release, "a.mkv", **more)
        assert proved or done.folder is Folder.KEPT
    assert (store.get_episode(alike.conn, _second(alike, 1))["file_id"] == here) is not proved
    assert (alike.folder(alike.old) / "right.mkv").exists() is not proved


@pytest.mark.parametrize("minutes", [42, 55, 23])
def test_a_download_with_a_title_only_the_other_show_has_is_kept_for_a_person(untitled, minutes):
    untitled.lengths(23, 55)
    release = "Harbour.Lights.S02E01.Salt.Lantern.1080p.WEB-GRP"
    assert _taken(untitled, release) == []
    done, _ = untitled.download(release, "a.mkv", episodes=[_second(untitled, 1)], minutes=minutes)
    assert (done.result, done.folder) == (Result.FAILED, Folder.KEPT)


@pytest.mark.parametrize(
    ("minutes", "newer", "how"), [(33, 55, None), (33, 33, None), (55, 55, namesakes.RUNS)]
)
def test_a_title_of_this_show_clears_its_file_unless_that_runs_as_the_other_does(
    alike, minutes, newer, how
):
    alike.lengths(23, newer)
    _call(alike, alike.new, 1, "Episode 1")
    release = "Harbour.Lights.S02E01.Slack.Water.1080p.WEB-GRP"
    done, _ = alike.download(release, "a.mkv", episodes=[_second(alike, 1)], minutes=minutes)
    assert done.result is (Result.FAILED if how else Result.IMPORTED)
    assert _marks(alike) == {}
    file = store.get_episode(alike.conn, _second(alike, 1))["file_id"]
    if how:
        file = alike.video("x", 1, season=2, release=release)
    _look(alike, minutes)
    assert alike.state_of(file) == how


def test_a_file_cleared_by_such_a_title_does_not_vouch_for_one_beside_it(alike):
    alike.lengths(42, 55)
    alike.conn.execute(
        "UPDATE engine_episodes SET runtime_minutes = 90 WHERE id = ?", (_second(alike, 5),)
    )
    for n in (1, 2):
        _call(alike, alike.new, n, f"Episode {n}")
        release = f"Harbour.Lights.S02E{n:02d}.{TIDES[n - 1].replace(' ', '.')}.1080p.WEB-GRP"
        alike.video("x", n, season=2, release=release)
    file = alike.video("x", 5, season=2)
    _look(alike, 50)
    assert alike.state_of(file) == namesakes.LACKS


AIRED = {"older": "2006-03-01", "newer": "2025-03-01"}


def _season(home, number, older, newer, files, *, minutes=60):
    """A season of both shows by the titles their guides give, None for no such episode, with the
    *files* here: by the episode's number, what a name says after it and the release group."""
    for n, (here, there) in enumerate(zip(older, newer, strict=True), 1):
        for show, title, aired in (
            (home.old, here, AIRED["older"]),
            (home.new, there, AIRED["newer"]),
        ):
            if title is not None:
                store.add_episode(
                    home.conn, show, number, n, title=title, air_date_utc=aired,
                    runtime_minutes=minutes if show == home.old else 60,
                )  # fmt: skip
    ids = {}
    for n, (said, group) in files.items():
        year, said = (".2005", "") if said == "2005" else ("", f".{said}" if said else "")
        name = f"Harbour.Lights{year}.S{number:02d}E{n:02d}{said}.1080p.WEB".replace(" ", ".")
        if said == ".pack":
            name = f"Harbour.Lights.S{number:02d}.1080p.WEB"
        ids[n] = home.video("x", n, season=number, release=f"{name}-{group or 'GRP'}", group=group)
    return ids


def _called(first, count):
    """Real titles, each another."""
    words = ("Lantern", "Tide", "Anchor", "Oar", "Reef", "Ferry", "Fog", "Buoy", "Mast", "Rope")
    return [f"{first} {words[n % 10]}{' Again' if n > 9 else ''}" for n in range(count)]


def test_a_library_mixed_in_every_way_is_told_apart_file_by_file(alike):
    """All run 42 minutes. The guides say 60, or 30 of a season here, so that a length speaks for
    this show, and this show's has no titles."""
    guide = [f"Episode {n}" for n in range(1, 21)]

    # Mostly the other's.
    salt = [*_called("Salt", 15), "Finale", "Top 17 Compete", "Low Fog", "High Fog", None]
    here = [*guide[:17], "Top 18 Compete", *guide[18:]]
    third = _season(
        alike, 3, here, salt,
        {
            **{n: (salt[n - 1], "WAVE") for n in range(1, 18)},
            18: ("Top 18 Compete", "WAVY"),
            19: ("", ""),
            20: ("pack", ""),  # the other show has none of that number
        },
        minutes=30,
    )  # fmt: skip

    # Half of it: the release groups tell of what is left.
    copper = [*_called("Copper", 19), None]
    fourth = _season(
        alike, 4, guide, copper,
        {
            **{n: (copper[n - 1], "TIDE") for n in range(1, 9)},
            **dict.fromkeys(range(9, 17), ("2005", "OWNS")),
            17: ("", "TIDE"),
            18: ("", "OWNS"),
            19: ("", ""),
            20: ("", ""),
        },
    )  # fmt: skip

    # A few of it, which is too little against a length.
    grey = [*_called("Grey", 3), "Finale", "Cold Fog", "Reunion", *_called("Late", 4)]
    fifth = _season(
        alike, 5, guide[:10], grey,
        {
            **{n: (grey[n - 1], "") for n in range(1, 5)},
            5: ("Reunion", ""),  # which is the other's next
            **dict.fromkeys(range(6, 11), ("", "OWNS")),
        },
    )  # fmt: skip
    alike.conn.commit()
    _look(alike)

    movable = {*(third[n] for n in range(1, 18) if n != 16), *(fourth[n] for n in range(1, 9))}
    asked = alike.question()
    assert set(asked.plan.goes) == movable and asked.plan.stays == {}
    expected = {
        **dict.fromkeys(movable, namesakes.LACKS),
        # The finale runs as this show does, which its season alone speaks against.
        **dict.fromkeys((third[16], third[19], fourth[17]), namesakes.BESIDE),
        **dict.fromkeys((fifth[n] for n in range(1, 4)), namesakes.LENGTH),
    }
    assert _marks(alike) == expected
    assert (len(movable), asked.signs) == (24, 24)
    assert {kind: asked.count(kind) for kind in (mixed.THEIRS, mixed.UNTOLD, mixed.OURS)} == {
        mixed.THEIRS: 24,
        mixed.UNTOLD: 14,
        mixed.OURS: 12,
    }
    # The last of these are said to be untold, and not asked about.
    assert sum((season.why for season in asked.seasons), Counter()) == {
        namesakes.BESIDE: 3,
        namesakes.LENGTH: 3,
        mixed.ALIKE: 8,
    }

    # All of them go, though fewer and fewer are left to tell of the rest.
    alike.start()
    mover = alike.mover()
    for _ in range(3):
        _look(alike)
        mover.run()
    assert len(alike.on_record(alike.new)) == 24 and alike.shown().left == ()
    _look(alike)
    assert _marks(alike) == {f: how for f, how in expected.items() if f not in movable}


@pytest.mark.parametrize(
    ("signed", "ours", "group", "how"),
    [
        (5, 0, "TIDE", namesakes.BESIDE),
        (5, 0, "tide", namesakes.BESIDE),
        (4, 0, "TIDE", None),
        (5, 1, "TIDE", None),  # it posts this show's too
        (5, 0, None, None),
        (5, 0, "", None),
    ],
)
def test_a_release_group_known_by_the_other_shows_files_raises_a_question(
    alike, signed, ours, group, how
):
    guide = [f"Episode {n}" for n in range(1, 15)]
    copper = _called("Copper", 14)
    files = _season(
        alike, 3, guide, copper,
        {
            **{n: (copper[n - 1], group and "TIDE") for n in range(1, signed + 1)},
            **{n: ("2005", "TIDE" if n - 6 < ours else "OWNS") for n in range(6, 14)},
            14: ("", group),
        },
    )  # fmt: skip
    alike.conn.commit()
    _look(alike)
    assert alike.state_of(files[14]) == how
    assert files[14] not in alike.question().plan.goes if signed == 5 else True


@pytest.mark.parametrize("kept", [namesakes.BESIDE, namesakes.LENGTH])
def test_a_file_a_person_kept_tells_whose_a_release_group_is(alike, kept):
    copper = _called("Copper", 14)
    files = _season(
        alike, 3, [f"Episode {n}" for n in range(1, 15)], copper,
        {
            **{n: (copper[n - 1], "TIDE") for n in range(1, 6)},
            **dict.fromkeys(range(6, 13), ("2005", "OWNS")),
            13: ("", "TIDE" if kept == namesakes.BESIDE else "OWNS"),
        },
    )  # fmt: skip
    [alone] = _season(alike, 4, ["Episode 1"], ["Grey Tide"], {1: ("Grey Tide", "")}).values()
    if kept == namesakes.LENGTH:
        alike.conn.execute(
            "UPDATE engine_episode_files SET release_group = 'TIDE' WHERE id = ?", (alone,)
        )
    alike.conn.commit()
    _look(alike)
    assert alike.state_of(files[13] if kept == namesakes.BESIDE else alone) == kept
    line = alike.question().line
    namesakes.settle(alike.conn, line.file_id, replace=False, shown=line.shown, sure=False)
    later = alike.video(
        "x", 14, season=3, release="Harbour.Lights.S03E14.1080p.WEB-TIDE", group="TIDE"
    )
    _look(alike)
    assert alike.state_of(later) is None


def test_a_group_known_from_this_shows_files_alone_keeps_a_file_out_of_the_question(alike):
    guide, copper = [f"Episode {n}" for n in range(1, 11)], _called("Copper", 10)
    files = _season(
        alike, 3, guide, copper,
        {
            **{n: (copper[n - 1], "TIDE") for n in range(1, 8)},
            8: ("2005", "OWNS"),
            9: ("", "OWNS"),
            10: ("", "ELSE"),
        },
    )  # fmt: skip
    alike.conn.commit()
    _look(alike)
    assert alike.state_of(files[9]) is None
    assert alike.state_of(files[10]) == namesakes.BESIDE


def test_a_file_stays_the_others_as_those_beside_it_are_moved_away(alike):
    copper = _called("Copper", 6)
    files = _season(
        alike, 3, [f"Episode {n}" for n in range(1, 7)], copper,
        {n: (title, "") for n, title in enumerate(copper, 1)},
    )  # fmt: skip
    alike.conn.commit()
    _look(alike)
    for n in range(1, 5):
        alike.conn.execute(
            "UPDATE engine_episodes SET file_id = NULL WHERE file_id = ?", (files[n],)
        )
        alike.conn.execute("DELETE FROM engine_episode_files WHERE id = ?", (files[n],))
    alike.conn.commit()
    _look(alike)
    assert _marks(alike) == dict.fromkeys((files[5], files[6]), namesakes.LACKS)


def test_files_asked_about_for_their_group_do_not_vouch_for_one_beside_them(alike):
    copper = _called("Copper", 6)
    _season(
        alike, 3, [f"Episode {n}" for n in range(1, 7)], copper,
        {n: (title, "TIDE") for n, title in enumerate(copper, 1)},
    )  # fmt: skip
    alike.lengths(43, 43)
    alike.conn.execute(
        "UPDATE engine_episodes SET runtime_minutes = 90 WHERE id = ?", (_second(alike, 1),)
    )
    file = alike.video("x", 1, season=2)
    for n in (2, 3):
        release = f"Harbour.Lights.S02E{n:02d}.1080p.WEB-TIDE"
        alike.video("x", n, season=2, release=release, group="TIDE")
    alike.conn.commit()
    _look(alike)
    _look(alike)
    assert alike.state_of(file) == namesakes.LACKS


@pytest.mark.parametrize(
    ("minutes", "how"),
    [(23, None), (55, namesakes.LACKS), (42, namesakes.LACKS)],
)
def test_this_shows_own_pilot_and_finale_are_not_the_others_that_has_them_too(alike, minutes, how):
    """Five files of the other show lie beside them. Its guide and this one are far apart, so that
    a length tells: 42 minutes are nobody's."""
    alike.lengths(23, 55)
    copper = ["Pilot", *_called("Copper", 14)]
    copper[9] = "Finale"
    files = _season(
        alike, 3, [f"Episode {n}" for n in range(1, 16)], copper,
        {
            1: ("Pilot", "OWNS"),
            **dict.fromkeys(range(2, 10), ("", "OWNS")),
            10: ("Finale", "OWNS"),
            **{n: (copper[n - 1], "TIDE") for n in range(11, 16)},
        },
        minutes=23,
    )  # fmt: skip
    alike.conn.execute(
        "UPDATE engine_episodes SET runtime_minutes = 55 WHERE series_id = ? AND season_number = 3",
        (alike.new,),
    )
    alike.conn.commit()
    foreign = {files[n] for n in range(11, 16)}
    theirs = {str(alike.folder(alike.old) / _path_of(alike, f)) for f in foreign}
    namesakes.look_over(
        alike.conn, read=lambda path: (55 if str(path) in theirs else minutes) * 60.0
    )
    marks = _marks(alike)
    assert (marks.get(files[1]), marks.get(files[10])) == (how, how)
    assert set(alike.question().plan.goes) >= foreign


def _path_of(home, file):
    return store.get_episode_file(home.conn, file)["relative_path"]


@pytest.mark.parametrize(("minutes", "taken"), [(23, True), (42, False)])
def test_a_download_with_such_a_title_goes_in_only_where_its_length_is_this_shows(
    alike, minutes, taken
):
    alike.lengths(23, 55)
    _call(alike, alike.old, 1, "Episode 1")
    _call(alike, alike.new, 1, "Pilot")
    done, _ = alike.download(
        "Harbour.Lights.S02E01.Pilot.1080p.WEB-GRP",
        "a.mkv",
        episodes=[_second(alike, 1)],
        minutes=minutes,
    )
    assert done.result is (Result.IMPORTED if taken else Result.FAILED)
    assert taken or done.folder is Folder.KEPT
    assert _marks(alike) == {}


@pytest.mark.parametrize(("both", "how"), [(False, namesakes.BESIDE), (True, None)])
def test_a_release_group_speaks_louder_than_a_length_that_fits_this_show(alike, both, how):
    """In a season with nothing else of the other show."""
    copper = _called("Copper", 7)
    _season(
        alike, 3, [f"Episode {n}" for n in range(1, 8)], copper,
        {
            **{n: (copper[n - 1], "TIDE") for n in range(1, 6)},
            6: ("2005", "TIDE" if both else "OWNS"),
        },
    )  # fmt: skip
    files = _season(
        alike, 4, ["Episode 1", "Episode 2", "Episode 3"], ["Grey Tide", "Grey Reef", None],
        {1: ("", "TIDE"), 2: ("", "ELSE"), 3: ("pack", "")},
    )  # fmt: skip
    alike.lengths(23, 55)
    alike.conn.execute("UPDATE engine_episodes SET runtime_minutes = NULL WHERE season_number = 4")
    alike.conn.commit()
    _look(alike, 23)
    assert [alike.state_of(files[n]) for n in (1, 2, 3)] == [how, None, None]
    assert files[1] not in alike.question().plan.goes


def test_a_file_a_person_kept_is_no_support_for_the_others(alike):
    copper = _called("Copper", 6)
    files = _season(
        alike, 3, [f"Episode {n}" for n in range(1, 7)], copper,
        {n: (title, "") for n, title in enumerate(copper[:4], 1)},
    )  # fmt: skip
    alike.conn.commit()
    _look(alike)
    line = alike.question().line
    namesakes.settle(alike.conn, line.file_id, replace=False, shown=line.shown)
    # A fifth and a sixth come in, which would be enough with the four.
    later = [
        alike.video(
            "x", n, season=3, release=f"Harbour.Lights.S03E{n:02d}.{copper[n - 1]}.1080p.WEB-GRP"
            .replace(" ", "."),
        )
        for n in (5, 6)
    ]  # fmt: skip
    _look(alike)
    marks = _marks(alike)
    assert {marks[f] for f in files.values()} == {namesakes.KEPT}
    assert [marks[f] for f in later] == [namesakes.LENGTH] * 2


@pytest.mark.parametrize("back", [False, True])
def test_a_moved_file_is_not_asked_about_again_in_its_new_show(alike, back):
    """It runs as the first show's guide says, and its name is silent about that."""
    copper = _called("Copper", 6)
    files = _season(
        alike, 3, [f"Episode {n}" for n in range(1, 7)], copper,
        {n: (title, "") for n, title in enumerate(copper, 1)},
        minutes=42,
    )  # fmt: skip
    # By its guide the other show runs far longer.
    alike.conn.execute(
        "UPDATE engine_episodes SET runtime_minutes = 90 WHERE series_id = ? AND season_number = 3",
        (alike.new,),
    )
    alike.conn.commit()
    _look(alike)
    assert set(alike.question().plan.goes) == set(files.values())
    move = alike.start()
    mover = alike.mover()
    mover.run()
    assert len(alike.on_record(alike.new)) == 6
    # Their names there say nothing any more: the guide lost those titles.
    alike.conn.execute("UPDATE engine_episodes SET title = '' WHERE series_id = ?", (alike.new,))
    alike.conn.commit()
    _look(alike)
    assert _marks(alike) == {} and moves.questions(alike.conn) == []
    if back:
        for n, title in enumerate(copper, 1):
            alike.conn.execute(
                "UPDATE engine_episodes SET title = ? WHERE series_id = ? AND season_number = 3"
                " AND episode_number = ?",
                (title, alike.new, n),
            )
        alike.conn.commit()
        moves.press(alike.conn, move, moves.MOVE_BACK, ISO)
        mover.run()
        _look(alike)
        assert set(alike.question().plan.goes) == set(files.values())
        return
    # What speaks for a third show is another matter, and so is another video in its place.
    third, _ = alike.show("Harbour Lights (2015)", 903, 2015, 43, (), "2015-02-22")
    store.add_episode(alike.conn, third, 3, 1, title="Low Pressure", air_date_utc="2016-02-01")
    namesakes.link(alike.conn)
    alike.conn.execute(
        "UPDATE engine_episode_files SET release_title = ? WHERE id = ?",
        ("Harbour.Lights.2015.S03E01.Low.Pressure.1080p.WEB-GRP", files[1]),
    )
    alike.conn.commit()
    namesakes.read_again(alike.conn, files[2], alike.folder(alike.new) / _path_of(alike, files[2]))
    _look(alike)
    assert _marks(alike).keys() == {files[1], files[2]}


@pytest.mark.parametrize(
    ("there", "said", "more", "how"),
    [
        ("Finale", "S02E01.Finale", "", namesakes.UNSURE),
        ("Finale (2)", "S02E01.Finale", "", None),  # it is not the whole of it
        ("Finale", "2005.S02E01.Finale", "", namesakes.TORN),
        ("Finale", "2005.S02E01", "s02e01.finale", namesakes.TORN),
    ],
)
def test_such_a_title_is_weighed_as_any_sign_is(alike, there, said, more, how):
    alike.lengths(43, 43)
    _call(alike, alike.old, 1, "Episode 1")
    _call(alike, alike.new, 1, there)
    file = alike.video(
        "x",
        1,
        season=2,
        release=f"Harbour.Lights.{said}.1080p.WEB-GRP",
        name=more and f"harbour.lights.{more}.1080p.web-grp",
    )
    _look(alike)
    assert alike.state_of(file) == how


def test_such_a_title_says_nothing_between_shows_that_call_their_episodes_alike(untitled):
    for n in range(2, 6):
        _call(untitled, untitled.old, n, SEVEN[n - 1])
    _call(untitled, untitled.new, 1, "Finale")
    file = untitled.video("x", 1, season=2, release="Harbour.Lights.S02E01.Finale.1080p.WEB-GRP")
    _look(untitled)
    assert untitled.state_of(file) is None


def test_such_a_title_does_not_count_among_those_that_outweigh_a_length(alike):
    copper = [*_called("Copper", 4), "Finale"]
    files = _season(
        alike, 3, [f"Episode {n}" for n in range(1, 6)], copper,
        {n: (title, "") for n, title in enumerate(copper, 1)},
    )  # fmt: skip
    alike.conn.commit()
    _look(alike)
    assert _marks(alike) == {files[n]: namesakes.LENGTH for n in range(1, 5)}


@pytest.mark.parametrize("title", ["Finale", "Auditions #1", "Up"])
def test_a_title_many_shows_use_leans_only_at_that_very_number(alike, title):
    alike.lengths(30, 43)
    said = title.replace(" #", ".")
    release = f"Harbour.Lights.S02E01.{said}.1080p.WEB-GRP"
    _call(alike, alike.old, 1, "Episode 1")
    _call(alike, alike.new, 2, title)
    assert _taken(alike, release) == [release]
    _call(alike, alike.new, 1, title)
    assert _taken(alike, release) == []
    done, _ = alike.download(release, "a.mkv", episodes=[_second(alike, 1)], minutes=42)
    assert (done.result, done.folder) == (Result.FAILED, Folder.KEPT)
    file = alike.video("x", 1, season=2, release=release)
    _look(alike)
    assert _marks(alike) == {file: namesakes.UNSURE}

    # Its other number says nothing of it, nor does it where this show has a title of its own.
    _call(alike, alike.new, 1, "Slack Tide")
    _look(alike)
    assert _marks(alike) == {}
    _call(alike, alike.new, 1, title)
    _call(alike, alike.old, 1, "Slack Water")
    _look(alike)
    assert _marks(alike) == {}


@pytest.mark.parametrize(
    ("then", "moved"),
    [("Salt Lantern", False), ("The Lost Oar", True), ("Episode 1", True)],
)
def test_a_guide_that_gets_its_titles_after_the_answer_keeps_a_right_file(untitled, then, moved):
    file = _sign(untitled, 1)
    _look(untitled)
    untitled.start()
    _call(untitled, untitled.old, 1, then)
    untitled.mover().run()
    assert set(untitled.on_record(untitled.new)) == ({(2, 1)} if moved else set())
    assert [why for _, why in untitled.shown().left] == ([] if moved else [mixed.CLEARED])
    assert (untitled.state_of(file) is None) is moved


def test_a_file_goes_nowhere_else_than_was_shown_when_the_other_show_is_added_with_a_newer_guide(
    home,
):
    home.outside()
    moved = home.video("new", 1, release="Harbour.Lights.S01E01.Finn.1080p.WEB-GRP")
    as_shown = home.video("new", 2, release="Harbour.Lights.S01E02.Keepers.1080p.WEB-GRP")
    home.look_over()
    assert home.question().plan.goes == {
        moved: frozenset({(1, 1)}),
        as_shown: frozenset({(1, 2)}),
    }

    def add_show(conn, *_args):
        home.add_newer()
        for n, title in ((1, "Low Water"), (3, "Finn")):
            conn.execute(
                "UPDATE engine_episodes SET title = ? WHERE series_id = ? AND episode_number = ?",
                (title, home.new, n),
            )
        conn.commit()

    home.add_show = add_show
    home.start()
    home.mover().run()
    assert set(home.on_record(home.new)) == {(1, 2)}
    assert [why for _, why in home.shown().left] == [mover_module.RENUMBERED]
    assert home.question().plan.goes == {moved: frozenset({(1, 3)})}


def test_no_disk_is_read_while_a_move_holds_up_every_other_write(home, monkeypatch):
    home.add_newer()
    # The other show has another episode of its own, on its disk.
    home.file(home.new, [home.new_eps[1]], None, name="own.mkv")
    home.video("new", 1)
    home.look_over()
    home.start()
    in_the_way = []
    for owner, name in ((namesakes.os.path, "isfile"), (namesakes.presence, "library_away")):
        real = getattr(owner, name)

        def reads(*args, _real=real, _name=name):
            in_the_way.extend([_name] * home.conn.in_transaction)
            return _real(*args)

        monkeypatch.setattr(owner, name, reads)
    home.mover().run()
    assert home.shown().row["state"] == moves.DONE and home.shown().moved == 1
    assert in_the_way == []


def test_a_file_kept_that_only_its_season_spoke_against_is_as_any_other_again(alike):
    for n, title in ((1, "Café Rouge"), (2, "Mr O'Neils Boat"), (3, "Two Storms (1)")):
        _named(alike, n, title)
    file = alike.video("x", 4, season=2)
    alike.lengths(43, 43)
    _look(alike)
    assert alike.state_of(file) == namesakes.BESIDE
    better = "Harbour.Lights.S02E04.Moonrise.Part.2.2160p.WEB-DL.H.265-GRP"
    assert _taken(alike, better, reason="cutoff") == []
    line = alike.question().line
    namesakes.settle(alike.conn, line.file_id, replace=False, shown=line.shown, sure=False)
    assert _taken(alike, better, reason="cutoff") == [better]
    _look(alike)
    assert file not in _marks(alike)
    assert alike.question().count(mixed.KEPT) == 1
    # What is known of it later is told as any other's is.
    alike.conn.execute(
        "UPDATE engine_episode_files SET release_title = ? WHERE id = ?",
        ("Harbour.Lights.S02E04.Two.Storms.Part.2.1080p.WEB-GRP", file),
    )
    alike.conn.commit()
    _look(alike)
    [why] = [row["why"] for row in alike.question().line.rows if row["file_id"] == file]
    assert why == namesakes.LACKS


def test_a_release_with_this_shows_title_is_its_own_whatever_its_length_says(alike):
    alike.lengths(23, 55)
    release = "Harbour.Lights.S01E01.The.Boy.on.the.Pier.1080p.WEB-GRP"
    file = alike.video("x", 1, release=release)
    _look(alike, 55)
    assert alike.state_of(file) is None


def _resumed(home, release, runs, **more):
    """The import of *release*, planned while no show of the name was known, and carried on."""

    def stops(*_args, **_kw):
        raise KeyboardInterrupt

    kept = dict(home.conn.execute("SELECT key, value FROM engine_meta").fetchall())
    home.conn.execute("DELETE FROM engine_meta WHERE key LIKE 'namesakes:%'")
    home.conn.commit()
    with pytest.raises(KeyboardInterrupt):
        home.download(release, "a.mkv", move=stops, **more)
    home.conn.executemany(
        "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)", kept.items()
    )
    home.conn.commit()
    grab = home.conn.execute("SELECT MAX(id) FROM engine_grabs").fetchone()[0]
    read = lambda _path: runs * 60.0  # noqa: E731
    return Importer(lambda: home.conn, clock=lambda: ISO, read=read).resume(grab)


REUSED = "Harbour.Lights.{}.S02E01.The.Long.Swim.{}-GRP"


@pytest.fixture
def reused(alike):
    """The newer show has the title of an episode of the older one again, and its guide has none."""
    alike.lengths(23, 55)
    _call(alike, alike.old, 1, "The Long Swim")
    _call(alike, alike.new, 1, "Episode 1")
    return alike


def test_a_title_the_other_guide_may_lack_replaces_no_right_file(reused):
    there = reused.file(
        reused.old, [_second(reused, 1)], None, name="right.mkv", quality="WEBDL-1080p"
    )
    remake, own = (REUSED.format(y, "2160p.WEB-DL.H.265") for y in (2024, 2005))
    reused.unit = Unit("tv", reused.old, 2)
    late = "Harbour.Lights.S02E01.The.Long.Swim.2024.2160p.WEB-DL.H.265-GRP"
    assert reused.search(remake, late, reason="cutoff") == []
    assert reused.search(own, reason="cutoff") == [own]
    for minutes in (23, 55):
        done, _ = reused.download(
            remake, "a.mkv", episodes=[_second(reused, 1)], minutes=minutes, tracking=f"t{minutes}"
        )
        assert store.get_episode(reused.conn, _second(reused, 1))["file_id"] == there
        assert done.result is Result.FAILED and done.folder is Folder.KEPT


@pytest.mark.parametrize(
    ("minutes", "how"), [(23, None), (36, namesakes.TORN), (55, namesakes.TORN)]
)
def test_a_show_whose_guide_lacks_a_title_it_uses_again_keeps_its_right_files(alike, minutes, how):
    """The other show's title, and this one's year: its length may clear it, and nothing moves it."""
    alike.lengths(23, 55)
    _call(alike, alike.new, 1, "The Long Swim")
    _call(alike, alike.old, 1, "Episode 1")
    release = REUSED.format(2005, "1080p.WEB")
    file = alike.video("x", 1, season=2, release=release)
    _look(alike, minutes)
    assert alike.state_of(file) == how
    alike.conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE file_id = ?", (file,))
    alike.conn.execute("DELETE FROM engine_episode_files WHERE id = ?", (file,))
    alike.conn.commit()
    done, _ = alike.download(release, "a.mkv", episodes=[_second(alike, 1)], minutes=minutes)
    assert done.result is (Result.FAILED if how else Result.IMPORTED)
    assert _marks(alike) == {}


@pytest.mark.parametrize(
    ("elsewhere", "there", "said", "how"),
    [
        # Many shows use these, or they are too short.
        ("Tell All", "Tell All (2)", "Tell All", None),
        ("Up", "Up", "Up", None),
        ("The Long Ebb", "Up", "Up", None),
        ("The Long Swim", "The Long Swim", "The Long Swim", namesakes.UNSURE),
        ("The Long Swim", "The Long Swim", "The Long Swim Again", namesakes.UNSURE),
    ],
)
def test_only_a_title_that_tells_raises_a_question(alike, elsewhere, there, said, how):
    """This show may have it for another episode. The file runs as neither guide says."""
    alike.lengths(90, 55)
    _call(alike, alike.old, 2, elsewhere)
    _call(alike, alike.new, 1, there)
    file = _named(alike, 1, said)
    _look(alike)
    assert alike.state_of(file) == how


def test_the_year_in_the_name_a_file_was_filed_with_is_no_sign_against_a_title(alike):
    file = alike.video(
        "x", 1, season=2, release="", name="Harbour Lights (2005) - S02E01 - Café Rouge WEBDL-1080p"
    )
    _look(alike)
    assert alike.state_of(file) == namesakes.LACKS


@pytest.mark.parametrize(
    ("release", "how"),
    [
        ("Harbour.Lights.S02E04.1080p.WEB-GRP", namesakes.BESIDE),
        ("Harbour.Lights.S02E04.Two.Bad.Gales.1080p.WEB-GRP", namesakes.BESIDE),
        ("Harbour.Lights.S02E04.Moonrise.Part.2.1080p.WEB-GRP", None),
        ("Harbour.Lights.2005.S02E04.1080p.WEB-GRP", None),
    ],
)
@pytest.mark.parametrize("foreign", [1, 3])
def test_a_file_nothing_tells_of_is_asked_about_where_its_season_is_mostly_anothers(
    alike, release, how, foreign
):
    for n, title in ((1, "Café Rouge"), (2, "Mr O'Neils Boat"), (3, "Two Storms (1)")):
        _named(alike, n, title if n <= foreign else TIDES[n - 1])
    file = alike.video("x", 4, season=2, release=release, group="OWNS")
    _look(alike)
    assert alike.state_of(file) == (how if foreign == 3 else None)
    assert file not in alike.question().plan.goes
    if how and foreign == 3:
        # What names it since settles it.
        alike.conn.execute(
            "UPDATE engine_episode_files SET release_title = ? WHERE id = ?",
            ("Harbour.Lights.S02E04.Moonrise.Part.2.1080p.WEB-GRP", file),
        )
        alike.conn.commit()
        _look(alike)
        assert alike.state_of(file) is None


def test_a_doubt_stays_when_the_other_shows_files_have_gone(alike):
    alike.lengths(90, 55)
    foreign = [_named(alike, n, title) for n, title in ((1, "Café Rouge"), (2, "Mr O'Neils Boat"))]
    file = alike.video("x", 4, season=2)
    # The other show has ended, and never had this one.
    alike.conn.execute("UPDATE engine_series SET status = 'Ended' WHERE id = ?", (alike.new,))
    store.add_episode(alike.conn, alike.old, 2, 6, title="Ebb", air_date_utc="2006-04-01")
    alike.conn.commit()
    alike.video("x", 6, season=2)
    foreign.append(_named(alike, 3, "Two Storms (1)"))
    _look(alike)
    assert _marks(alike) == {**dict.fromkeys(foreign, namesakes.LACKS), file: namesakes.BESIDE}
    for gone in foreign:
        alike.conn.execute("UPDATE engine_episodes SET file_id = NULL WHERE file_id = ?", (gone,))
        alike.conn.execute("DELETE FROM engine_episode_files WHERE id = ?", (gone,))
    alike.conn.commit()
    _look(alike)
    assert _marks(alike) == {file: namesakes.BESIDE}


def test_files_of_a_season_that_is_mostly_anothers_do_not_vouch_for_one_beside_them(alike):
    alike.lengths(90, 45)
    alike.conn.execute("UPDATE engine_series SET status = 'Ended' WHERE id = ?", (alike.new,))
    for n in (6, 7):
        store.add_episode(alike.conn, alike.old, 2, n, title=f"Ebb {n}", air_date_utc="2006-04-01")
        alike.video("x", n, season=2)
    file = alike.video("x", 5, season=2)
    alike.conn.commit()
    _look(alike)
    assert alike.state_of(file) is None
    for n, title in ((1, "Café Rouge"), (2, "Mr O'Neils Boat"), (3, "Two Storms (1)")):
        _named(alike, n, title)
    _named(alike, 4, "Two Storms (2)")
    _look(alike)
    assert alike.state_of(file) == namesakes.LACKS


def test_the_question_about_a_third_show_has_the_other_questions_files_apart(alike):
    third, _ = alike.show("Harbour Lights (2015)", 903, 2015, 43, (), "2015-02-22")
    for season, n in ((1, 1), (2, 5)):
        store.add_episode(alike.conn, third, season, n, title="Low", air_date_utc="2016-02-01")
    namesakes.link(alike.conn)
    alike.conn.commit()
    for n, title in ((1, "Café Rouge"), (2, "Mr O'Neils Boat"), (3, "Two Storms (1)")):
        _named(alike, n, title)
    alike.video("x", 1)
    alike.video("x", 5, season=2, release="Harbour.Lights.2015.S02E05.1080p.WEB-GRP")
    _look(alike)
    asked = {line.other: mixed.look(alike.conn, line) for line in moves.questions(alike.conn)}
    of = asked["Harbour Lights (2015)"]
    assert (of.count(mixed.UNTOLD), of.count(mixed.THEIRS), of.count(mixed.ELSEWHERE)) == (2, 0, 3)
    assert asked[NEWER].count(mixed.THEIRS) == 3


def test_files_with_this_shows_titles_vouch_for_one_beside_them(alike):
    alike.lengths(90, 45)
    file = alike.video("x", 1, season=2)
    _look(alike)
    assert alike.state_of(file) == namesakes.LACKS
    for n, title in ((2, "The.Long.Ebb"), (3, "Moonrise.Part.1")):
        release = f"Harbour.Lights.S02E{n:02d}.{title}.1080p.WEB-GRP"
        alike.video("x", n, season=2, release=release)
    _look(alike)
    assert _marks(alike) == {}


@pytest.mark.parametrize(
    "titles",
    [("Two Storms (1)", "Two Storms (2)", "Café Rouge"), ("Mr O'Neils Boat Top 40",) * 3],
)
def test_files_with_titles_of_the_other_show_do_not_vouch_for_one_beside_them(alike, titles):
    """The other show has no such numbers, and the names have its titles of others."""
    alike.lengths(90, 45)
    alike.conn.execute("UPDATE engine_series SET status = 'Ended' WHERE id = ?", (alike.new,))
    for n in (6, 7, 8):
        store.add_episode(
            alike.conn, alike.old, 2, n, title=f"Ebb {n} Again", air_date_utc="2025-04-01"
        )
    alike.conn.commit()
    file = alike.video("x", 1, season=2)
    for n, title in enumerate(titles, 6):
        _named(alike, n, title)
    _look(alike)
    assert alike.state_of(file) == namesakes.LACKS


def test_the_name_mediaman_gave_a_file_is_no_proof_that_it_is_this_shows(home):
    """It has the title of the episode it was filed as, whatever it is."""
    home.add_newer()
    file = home.video("new", 1)
    home.look_over()
    assert home.state_of(file) == namesakes.LACKS


@pytest.mark.parametrize("minutes", [23, 42, 55])
def test_a_download_goes_by_the_title_in_its_name_before_its_length(alike, minutes):
    alike.lengths(23, 55)
    season = {
        e["episode_number"]: e["id"]
        for e in store.list_episodes(alike.conn, alike.old)
        if e["season_number"] == 2
    }
    done, _ = alike.download(
        "Harbour.Lights.S02E01.Cafe.Rouge.1080p.WEB-GRP",
        "a.mkv",
        episodes=[season[1]],
        minutes=minutes,
        tracking="theirs",
    )
    assert done.result is Result.FAILED and "Harbour Lights (2024)" in done.detail
    assert done.folder is Folder.MAY_GO
    assert store.get_episode(alike.conn, season[1])["file_id"] is None
    (alike.job / "a.mkv").unlink(missing_ok=True)
    done, _ = alike.download(
        "Harbour.Lights.S02E02.The.Long.Ebb.1080p.WEB-GRP",
        "b.mkv",
        episodes=[season[2]],
        minutes=minutes,
        tracking="ours",
    )
    assert done.result is Result.IMPORTED and _marks(alike) == {}


@pytest.mark.parametrize(
    ("release", "name", "result"),
    [
        # Two shows' signs: a person says, whatever it runs.
        ("S02E01.Cafe.Rouge", "S02E01.Slack.Water", Result.FAILED),
        ("S02E01.Slack.Water", "S02E01.Cafe.Rouge", Result.FAILED),
        ("S01E01.The.Boy.on.the.Pier", "S01E01.2024", Result.FAILED),
        ("S01E01.The.Boy.on.the.Pier.2024", "S01E01", Result.FAILED),
        ("2005.S01E01.Finn", "S01E01", Result.FAILED),
        ("2005.S01E01.The.Boy.on.the.Pier", "S01E01", Result.IMPORTED),
    ],
)
def test_a_download_is_judged_by_the_titles_in_both_its_names(alike, release, name, result):
    alike.lengths(23, 55)
    [episode] = [
        e["id"]
        for e in store.list_episodes(alike.conn, alike.old)
        if f"S{e['season_number']:02d}E{e['episode_number']:02d}" in release
    ]
    done, _ = alike.download(
        f"Harbour.Lights.{release}.1080p.WEB-GRP",
        f"Harbour.Lights.{name}.1080p.WEB-GRP.mkv",
        episodes=[episode],
        minutes=23,
    )
    assert done.result is result
    assert result is Result.IMPORTED or done.folder is Folder.KEPT


# --- A guide that is wrong about the lengths ---------------------------------


NIGHTS = ("Low Fog", "Red Buoy", "Lost Oar", "Bell Rock", "Last Boat")


@pytest.fixture
def spin_off(home):
    """The older show's guide says 43 minutes, and its season of ten runs 87. A spin-off that runs
    85, known by the show's name too, has the first five episodes of a season."""
    for n in range(5, 11):
        store.add_episode(home.conn, home.old, 1, n, title=f"Tide {n}", air_date_utc="2005-03-01")
    home.spin, _ = home.show("Harbour Nights", 903, 2012, 85, [*NIGHTS], "2012-02-22")
    store.add_alias(home.conn, "series", home.spin, "Harbour Lights", "tmdb")
    home.conn.execute("UPDATE engine_series SET runtime_minutes = 43 WHERE id = ?", (home.old,))
    # It is over: what it has no episode for it never will.
    home.conn.execute("UPDATE engine_series SET status = 'Ended' WHERE id = ?", (home.spin,))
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


def test_with_no_file_that_is_surely_the_shows_to_go_by_it_is_asked(spin_off):
    # All it has are episodes the spin-off has as well.
    files = [
        spin_off.video("old", n, release=f"Harbour.Lights.S01E{n:02d}.1080p.WEB-GRP")
        for n in range(1, 4)
    ]
    namesakes.look_over(spin_off.conn, read=LONG)
    assert _marks(spin_off) == dict.fromkeys(files, namesakes.DOUBLE)


def test_a_later_season_that_runs_long_does_not_vouch_for_this_one(spin_off):
    file = spin_off.video("old", 1)
    for n in (1, 2, 3):
        store.add_episode(spin_off.conn, spin_off.old, 2, n, title=f"Ebb {n}", runtime_minutes=87)
        spin_off.video("old", n, season=2)
    namesakes.look_over(spin_off.conn, read=LONG)
    assert _marks(spin_off) == {file: namesakes.DOUBLE}


def test_one_file_that_is_surely_the_shows_does_not_vouch_for_the_season(spin_off):
    file = spin_off.video("old", 1)
    spin_off.video("old", 10)
    namesakes.look_over(spin_off.conn, read=LONG)
    assert _marks(spin_off) == {file: namesakes.DOUBLE}


@pytest.mark.parametrize("asked", [False, True])
def test_a_season_of_the_others_files_named_as_the_show_is_asked_about(spin_off, asked):
    """The spin-off's five files lie in the first season, named as the show; the show's own are in
    the others, and run as its guide says."""
    for season in (2, 3):
        for n in range(1, 6):
            store.add_episode(
                spin_off.conn, spin_off.old, season, n, title=f"Ebb {season} {n}",
                air_date_utc="2006-01-01",
            )  # fmt: skip
            spin_off.video("short", n, season=season)
    wrong = [
        spin_off.video("new", n, release=f"Harbour.Lights.S01E{n:02d}.1080p.WEB-GRP")
        for n in range(1, 6)
    ]
    if asked:
        for file in wrong:
            spin_off.conn.execute(
                "UPDATE engine_episode_files SET other_show = 'Harbour Nights (2012)',"
                " other_show_state = 'double', length_seconds = 5100 WHERE id = ?",
                (file,),
            )
        spin_off.conn.commit()
    namesakes.look_over(spin_off.conn, read=LONG)
    assert _marks(spin_off) == dict.fromkeys(wrong, namesakes.DOUBLE)


def test_a_season_the_other_show_is_still_in_proves_nothing_by_the_episodes_it_lacks(spin_off):
    """Of its ten episodes five are listed so far, and all ten files are its."""
    spin_off.conn.execute(
        "UPDATE engine_series SET title = 'Harbour Lights (2012)', status = 'Returning Series'"
        " WHERE id = ?",
        (spin_off.spin,),
    )
    spin_off.conn.commit()
    files = [spin_off.video("new", n) for n in range(1, 11)]
    namesakes.look_over(spin_off.conn, read=LONG)
    assert _marks(spin_off) == dict.fromkeys(files[:5], namesakes.DOUBLE)


def test_the_guide_vouches_for_the_season_where_it_is_right_about_other_episodes(spin_off):
    """It lists the rest of the season at 87, which the spin-off, still running, has as well."""
    for n in range(6, 11):
        store.add_episode(spin_off.conn, spin_off.spin, 1, n, title=f"Night {n}")
    spin_off.conn.execute(
        "UPDATE engine_series SET status = 'Returning Series' WHERE id = ?", (spin_off.spin,)
    )
    spin_off.conn.execute(
        "UPDATE engine_episodes SET runtime_minutes = 87 WHERE series_id = ? AND episode_number > 5",
        (spin_off.old,),
    )
    spin_off.conn.commit()
    for n in range(1, 11):
        spin_off.video("old", n)
    namesakes.look_over(spin_off.conn, read=LONG)
    assert _marks(spin_off) == {}


def test_a_look_that_is_stopped_takes_no_question_back(spin_off):
    file = spin_off.video("old", 1)
    for n in range(6, 11):
        spin_off.video("old", n)
    spin_off.conn.execute(
        "UPDATE engine_episode_files SET other_show = 'Harbour Nights (2012)',"
        " other_show_state = 'double', length_seconds = 5220 WHERE id = ?",
        (file,),
    )
    spin_off.conn.commit()
    read = []

    def two(path):
        read.append(path)
        return LONG(path)

    namesakes.look_over(spin_off.conn, read=two, should_stop=lambda: len(read) >= 2)
    assert _marks(spin_off) == {file: namesakes.DOUBLE}


def test_a_season_whose_lengths_split_in_two_is_still_asked_about(spin_off):
    wrong = [spin_off.video("new", n) for n in (1, 2, 3)]
    for n in range(4, 11):
        spin_off.video("short", n)
    namesakes.look_over(spin_off.conn, read=LONG)
    assert set(_marks(spin_off)) == set(wrong)


def test_a_file_with_the_other_shows_title_is_still_found_in_a_season_as_long(spin_off):
    named = spin_off.video("new", 1, release="Harbour.Nights.S01E01.Low.Fog.1080p.WEB-GRP")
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


# As long as two episodes by the guide, and as long as none.
AS_LONG = pytest.mark.parametrize(
    ("theirs", "minutes"), [(85, 87), (70, 70)], ids=["double", "longer"]
)


def _guide_is_wrong(home, theirs, *numbers, kind="old"):
    """The spin-off runs *theirs*, and those episodes of the season are in the library."""
    home.conn.execute(
        "UPDATE engine_series SET runtime_minutes = ? WHERE id = ?", (theirs, home.spin)
    )
    home.conn.commit()
    for n in numbers:
        home.video(kind, n)


NEXT = "Harbour.Lights.S01E01.1080p.WEB-GRP"


@AS_LONG
def test_a_download_as_long_as_the_rest_of_its_season_is_imported(spin_off, theirs, minutes):
    _guide_is_wrong(spin_off, theirs, *range(2, 11))
    done, _ = spin_off.download(NEXT, "a.mkv", minutes=minutes, there=minutes)
    assert done.result is Result.IMPORTED
    # Nor is it asked about since.
    assert _marks(spin_off) == {}


@AS_LONG
def test_so_is_one_of_two_shows_of_one_title(spin_off, theirs, minutes):
    spin_off.conn.execute(
        "UPDATE engine_series SET title = 'Harbour Lights (2012)' WHERE id = ?", (spin_off.spin,)
    )
    _guide_is_wrong(spin_off, theirs, *range(6, 11))
    done, _ = spin_off.download(NEXT, "a.mkv", minutes=minutes, there=minutes)
    assert done.result is Result.IMPORTED


def test_an_import_gone_on_with_after_a_restart_goes_by_the_season_too(spin_off):
    def stops(*_args, **_kw):
        raise KeyboardInterrupt

    _guide_is_wrong(spin_off, 85, *range(2, 11))
    with pytest.raises(KeyboardInterrupt):
        spin_off.download(NEXT, "a.mkv", minutes=87, there=87, move=stops)
    grab = spin_off.conn.execute("SELECT id FROM engine_grabs").fetchone()[0]
    done = Importer(lambda: spin_off.conn, clock=lambda: ISO, read=lambda _p: 5220.0).resume(grab)
    assert done.result is Result.IMPORTED


def test_a_download_is_not_taken_for_the_shows_by_files_that_are_in_doubt_too(spin_off):
    _guide_is_wrong(spin_off, 85, 2, 3, 4)
    done, grab = spin_off.download(NEXT, "a.mkv", minutes=87, there=87)
    assert (done.result, grab["state"]) == (Result.HELD, "held")


BETTER = "Harbour.Lights.S01E01.2160p.WEB-DL.H.265-{}"


def _here(home):
    """What the first episode's file holds, and that it is still the episode's."""
    row = store.get_episode_file(home.conn, store.get_episode(home.conn, home.eps[0])["file_id"])
    return (home.folder(home.old) / row["relative_path"]).read_text()[:4]


@pytest.mark.parametrize("restarted", [False, True])
@AS_LONG
def test_no_file_goes_for_a_release_that_only_runs_as_its_season_does(
    spin_off, theirs, minutes, restarted
):
    """Whichever of the two shows it is of, it runs so: a person says."""
    _guide_is_wrong(spin_off, theirs, *range(1, 11))

    if restarted:
        done = _resumed(
            spin_off, BETTER.format("A"), minutes, minutes=minutes, there=minutes, origin="upgrade"
        )
        assert done.result is Result.HELD
    else:
        done, grab = spin_off.download(
            BETTER.format("A"), "a.mkv", minutes=minutes, there=minutes, origin="upgrade"
        )
        assert (done.result, done.folder) == (Result.FAILED, Folder.KEPT)
        assert (grab["state"], grab["in_doubt"]) == ("held", 1)
    assert _here(spin_off) == "old|"


def test_a_search_fetches_no_such_release_by_itself_once_the_file_there_was_read(spin_off):
    _guide_is_wrong(spin_off, 70, *range(1, 11))
    namesakes.look_over(spin_off.conn, read=_length_of({"old": 70}))
    better = BETTER.format("A")
    assert spin_off.search(better, reason="cutoff") == [] == spin_off.feed(better)
    # One whose name proves it is taken as ever.
    sure = "Harbour.Lights.S01E01.The.Boy.on.the.Pier.2160p.WEB-DL.H.265-GRP"
    assert spin_off.search(sure, reason="cutoff") == [sure]


def test_a_search_that_cannot_know_yet_stops_at_the_first_copy_kept_for_a_person(spin_off):
    """To judge that one the files of the season were read."""
    _guide_is_wrong(spin_off, 70, *range(1, 11))
    taken = []
    for n in range(state.MOST_IN_DOUBT + 2):
        name = BETTER.format(f"G{n}")
        if spin_off.search(name, reason="cutoff"):
            taken.append(name)
            spin_off.job = spin_off.job.with_name(f"job{n}")
            spin_off.job.mkdir()
            done, _ = spin_off.download(
                name, "a.mkv", minutes=70, there=70, origin="upgrade", tracking=name
            )
            assert done.folder is Folder.KEPT
    assert len(taken) == 1
    assert _here(spin_off) == "old|"


@pytest.mark.parametrize("beside", ["none", "short"])
def test_with_no_file_as_long_to_go_by_a_download_named_as_the_show_is_kept_for_a_person(
    spin_off, beside
):
    """A season not in the library yet, or one that runs as the guide says: a show of another name."""
    _guide_is_wrong(spin_off, 70, *(range(2, 11) if beside == "short" else ()), kind="short")
    done, grab = spin_off.download(NEXT, "a.mkv", minutes=70, there=43)
    assert (done.result, done.folder, grab["state"]) == (Result.FAILED, Folder.KEPT, "held")
    assert grab["in_doubt"] and "70 minutes" in grab["last_error"]
    assert (spin_off.job / "a.mkv").exists()
    assert store.get_episode(spin_off.conn, spin_off.eps[0])["file_id"] is None


def test_with_no_file_as_long_to_go_by_one_of_a_shared_title_is_refused_as_ever(home):
    home.add_newer()
    for n in (2, 3, 4):
        home.video("old", n)
    done, grab = home.download(NEXT, "a.mkv", minutes=55, there=23)
    assert (done.result, done.folder, grab["state"]) == (Result.FAILED, Folder.MAY_GO, "failed")
    assert store.get_episode(home.conn, home.eps[0])["file_id"] is None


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


@pytest.mark.parametrize("number", [4, 9])
def test_a_title_two_episodes_have_places_a_file_only_by_its_number_too(home, number):
    home.add_newer()
    home.conn.execute(
        "UPDATE engine_episodes SET title = ? WHERE id = ?", (NEW_S1[3], home.new_eps[1])
    )
    file = home.video(
        "new", 1, release=f"Harbour.Lights.S01E{number:02d}.Into.the.Dark.1080p.WEB-GRP"
    )
    _theirs(home, file)
    plan = home.question().plan
    if number == 4:
        assert plan.goes == {file: frozenset({(1, 4)})}
    else:
        assert plan.stays == {file: mixed.UNCLEAR}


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


def _stale(home, file, how="outside"):
    """Mark a file as the newer show's, as an older guide had it."""
    row = store.get_episode_file(home.conn, file)
    namesakes._note(home.conn, row, NEWER, how)


def test_the_card_offers_no_file_that_its_move_would_refuse(home):
    home.outside()
    theirs = home.video("new", 1)
    # Its name says the older show by now; where it would go there is still room for it.
    ours = home.video("new", 3, release="Harbour.Lights.2005.S01E03.1080p.WEB-GRP")
    home.look_over()
    _stale(home, ours)

    asked = home.question()

    assert set(asked.plan.goes) == {theirs}
    assert asked.plan.stays[ours] == mixed.CLEARED


def test_a_move_that_ends_has_the_files_judged_again(home):
    home.outside()
    home.video("new", 1)
    ours = home.video("old", 3)
    home.look_over()
    home.start()
    _stale(home, ours)
    namesakes.take_due(home.conn)

    home.mover().run()

    assert home.shown().row["state"] == moves.DONE
    assert namesakes.take_due(home.conn)


def test_a_guide_read_anew_has_the_files_judged_again_and_one_that_says_the_same_does_not(home):
    home.outside()
    assert namesakes.take_due(home.conn)
    home.outside()
    assert not namesakes.take_due(home.conn)
    home.outside(["Another", *NEW_S1[1:]])
    assert namesakes.take_due(home.conn)


def test_a_chosen_release_loses_a_mark_that_holds_no_more(home):
    home.outside()
    ours = home.video("old", 3)
    grab = home.conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state,"
        " picked, state_since, created_at, updated_at)"
        " VALUES ('t', 'tv', ?, 'r', 'backlog', 'imported', 1, ?, ?, ?)",
        (home.old, ISO, ISO, ISO),
    ).lastrowid
    home.conn.execute(
        "UPDATE engine_episode_files SET imported_from_grab_id = ? WHERE id = ?", (grab, ours)
    )
    home.conn.commit()
    _stale(home, ours)

    home.look_over()

    assert store.get_episode_file(home.conn, ours)["other_show_state"] is None


@pytest.mark.parametrize("replace", [False, True])
def test_a_look_writes_nothing_over_an_answer_a_person_gave_while_it_ran(home, replace):
    home.outside()
    answered = home.video("new", 1)
    home.look_over()
    # The look to come finds the other show in the library, and so would mark the file anew.
    home.add_newer()
    home.video("new", 2)
    home.conn.commit()
    said = []

    def read(path):
        if not said:
            namesakes.settle(home.conn, answered, replace=replace)
            home.conn.commit()
            said.append(store.get_episode_file(home.conn, answered)["other_show_state"])
        return home.runs(path)

    namesakes.look_over(home.conn, read=read)

    assert store.get_episode_file(home.conn, answered)["other_show_state"] == said[0]


def _without_its_guide(home):
    """The newer show is in the library, and its episodes are yet to be read."""
    home.add_newer()
    rows = [
        dict(r)
        for r in home.conn.execute("SELECT * FROM engine_episodes WHERE series_id = ?", (home.new,))
    ]
    home.conn.execute("DELETE FROM engine_episodes WHERE series_id = ?", (home.new,))
    # Nor how long they run: that comes with the guide.
    minutes = store.get_series(home.conn, home.new)["runtime_minutes"]
    how_long = "UPDATE engine_series SET runtime_minutes = ? WHERE id = ?"
    home.conn.execute(how_long, (None, home.new))
    home.conn.commit()

    def read_guide():
        home.conn.execute(how_long, (minutes, home.new))
        for row in rows:
            names = ", ".join(row)
            marks = ", ".join("?" for _ in row)
            home.conn.execute(
                f"INSERT INTO engine_episodes ({names}) VALUES ({marks})", tuple(row.values())
            )
        home.conn.commit()

    return read_guide


def test_a_chosen_release_keeps_its_mark_while_the_other_shows_guide_is_not_in(home):
    home.outside()
    ours = home.video("new", 1)
    home.look_over()
    grab = home.conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin, state,"
        " picked, state_since, created_at, updated_at)"
        " VALUES ('t', 'tv', ?, 'r', 'backlog', 'imported', 1, ?, ?, ?)",
        (home.old, ISO, ISO, ISO),
    ).lastrowid
    home.conn.execute(
        "UPDATE engine_episode_files SET imported_from_grab_id = ? WHERE id = ?", (grab, ours)
    )
    home.conn.commit()
    _without_its_guide(home)

    home.look_over()

    assert store.get_episode_file(home.conn, ours)["other_show_state"] == namesakes.OUTSIDE


def test_a_move_waits_for_the_other_shows_guide_and_takes_its_files_once_it_is_in(home):
    home.outside()
    file = home.video("new", 1)
    home.look_over()
    home.start()
    read_guide = []

    def add_show(conn, *_args):
        read_guide.append(_without_its_guide(home))
        home.look_over()  # the hourly one may run just then

    home.add_show = add_show
    home.mover().run()
    assert home.shown().waiting[0] == "adding"

    read_guide[0]()
    home.now += timedelta(hours=1)
    home.mover().run()

    assert store.get_episode_file(home.conn, file)["series_id"] == home.new
    assert (home.shown().moved, home.shown().left) == (1, ())


def test_no_file_is_offered_where_one_nobody_knows_lies_at_its_place(home):
    home.add_newer()
    file = home.video("new", 1)
    home.look_over()
    season = home.folder(home.new) / "Season 1"
    season.mkdir(parents=True)
    stray = season / f"Harbour Lights (2024) - S01E01 - {NEW_S1[0]} WEBDL-1080p.mkv"
    stray.write_bytes(b"put there by hand")

    asked = home.question()

    assert (dict(asked.plan.goes), asked.plan.stays) == ({}, {file: mixed.HAS_FILE})
    stray.unlink()
    assert set(home.question().plan.goes) == {file}


def test_the_question_looks_into_no_folder_of_a_disk_that_is_away(home, monkeypatch):
    home.add_newer()
    file = home.video("new", 1)
    home.look_over()
    theirs = str(home.folder(home.new))
    os.rename(home.root, f"{home.root}.away")
    looked = []
    real = os.path.lexists
    monkeypatch.setattr(os.path, "lexists", lambda path: looked.append(str(path)) or real(path))

    assert set(home.question().plan.goes) == {file}

    assert not [path for path in looked if path.startswith(theirs)]


def test_the_question_does_not_wait_for_a_disk_that_hangs(home, monkeypatch):
    home.add_newer()
    file = home.video("new", 1)
    home.look_over()
    theirs = str(home.folder(home.new))
    release, ended = threading.Event(), threading.Event()
    real = os.path.lexists

    def hangs(path):
        if str(path).startswith(theirs):
            release.wait(3)
            ended.set()
        return real(path)

    monkeypatch.setattr(os.path, "lexists", hangs)
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.05)

    assert set(home.question().plan.goes) == {file}

    assert not ended.is_set()  # it was not waited for
    release.set()


def test_a_disk_that_goes_while_the_viewers_are_asked_is_not_written_under(home, monkeypatch):
    home.add_newer()
    home.video("new", 1)
    home.look_over()
    home.start()
    asked = []
    real = Mover._nobody_watches

    def asks_and_the_disk_goes(mover, conn, way, file):
        real(mover, conn, way, file)
        asked.append(file["step"])
        if file["step"] != "planned":
            os.rename(home.root, f"{home.root}.away")
            home.root.mkdir()  # the bare mount point stays

    monkeypatch.setattr(Mover, "_nobody_watches", asks_and_the_disk_goes)

    home.mover().run()

    assert len(asked) == 2
    assert list(home.root.iterdir()) == []
    assert home.shown().waiting[0] == "asks"  # an empty library folder waits for a yes


def test_a_file_cleared_while_the_move_waits_stays(home):
    home.add_newer()
    file = home.video("new", 1)
    home.look_over()
    home.start()
    namesakes._note(home.conn, store.get_episode_file(home.conn, file), None, None)
    home.mover().run()
    assert home.shown().left == ((((1, 1),), mixed.CLEARED),)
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


def _file_of(home, n):
    [path] = (home.folder(home.old) / "Season 1").glob(f"*S01E{n:02d}*.mkv")
    return path


def test_a_file_that_is_watched_waits_and_the_others_go_on(home):
    home.add_newer()
    for n in (1, 2):
        home.video("new", n)
    home.look_over()
    move = home.start()
    home.playing = _plays(_file_of(home, 1))
    home.mover().run()
    assert (_waiting(home), home.on_record(home.new)) == ("watched", {(1, 2): "new"})
    assert _stuck(home) == []
    # What the library does not list yet is told by its file on the way back too.
    [there] = home.folder(home.new).rglob("*.mkv")
    moves.press(home.conn, move, moves.STOP, ISO)
    moves.press(home.conn, move, moves.MOVE_BACK, ISO)
    home.playing = _plays(there)
    home.mover().run()
    assert (_waiting(home), home.on_record(home.new)) == ("watched", {(1, 2): "new"})
    home.playing = NOBODY
    home.mover().run()
    assert set(home.on_record(home.old)) == {(1, 1), (1, 2)}


def test_nothing_is_moved_while_plex_cannot_say_who_watches(home):
    _one_to_move(home)
    home.playing = PlayingNow(frozenset(), frozenset(), readable=False)
    home.mover().run()
    assert (_waiting(home), home.on_record(home.new)) == ("plex", {})
    home.playing = NOBODY
    home.mover().run()
    assert (_waiting(home), home.on_record(home.new)) == (None, {(1, 1): "new"})


def test_the_hours_plex_may_be_silent_are_waited_once_for_the_whole_move(home):
    home.add_newer()
    for n in (1, 2, 3):
        home.video("new", n)
    home.look_over()
    home.start()
    home.playing = PlayingNow(frozenset(), frozenset(), readable=False)
    mover = home.mover()
    mover.run()
    home.now += IN_DOUBT - timedelta(minutes=5)
    mover.run()
    assert (_waiting(home), home.shown().moved) == ("plex", 0)
    home.now += timedelta(minutes=6)
    mover.run()
    assert home.shown().moved == 3


SILENT = PlayingNow(frozenset(), frozenset(), readable=False)


@pytest.mark.parametrize("silent", [True, False])
@pytest.mark.parametrize("press", [moves.MOVE_BACK, moves.GO_ON])
def test_a_press_days_later_waits_its_own_hours_for_who_may_be_watching(home, silent, press):
    """Plex says nothing, or has the file paused."""

    def doubted(path):
        return SILENT if silent else _plays(path, paused=True)

    _one_to_move(home)
    move = home.shown().row["id"]
    home.playing = doubted(_file_of(home, 1))
    mover = home.mover()
    mover.run()
    if press == moves.GO_ON:
        moves.press(home.conn, move, moves.STOP, ISO)
    else:
        home.now += IN_DOUBT + timedelta(minutes=1)
        mover.run()
        row = home.shown().row
        assert (row["state"], row["doubted_since"]) == (moves.DONE, None)
        home.playing = doubted(next(home.folder(home.new).rglob("*.mkv")))
    there = home.on_record(home.new)
    home.now += timedelta(days=3)
    moves.press(home.conn, move, press, ISO)
    mover.run()
    assert _waiting(home) == ("plex" if silent else "watched")
    assert home.on_record(home.new) == there
    home.now += IN_DOUBT + timedelta(minutes=1)
    mover.run()
    assert home.shown().row["state"] == moves.DONE


def test_hours_plex_was_silent_before_it_spoke_again_are_not_counted(home):
    _one_to_move(home)
    mover = home.mover()
    home.playing = PlayingNow(frozenset(), frozenset(), readable=False)
    mover.run()
    home.now += timedelta(hours=4)
    home.playing = _plays(_file_of(home, 1))
    mover.run()
    home.now += timedelta(hours=1)
    home.playing = PlayingNow(frozenset(), frozenset(), readable=False)
    mover.run()
    home.now += timedelta(hours=3)
    mover.run()
    assert (_waiting(home), home.shown().moved) == ("plex", 0)


def test_a_file_claimed_before_a_crash_is_not_moved_while_it_is_watched(home):
    _one_to_move(home)
    path = _file_of(home, 1)

    def cut(*_args, **_kw):
        raise PowerCut

    with pytest.raises(PowerCut):
        home.mover(move=cut).run()
    home.playing = _plays(path)
    home.mover().run()
    assert (_waiting(home), path.exists()) == ("watched", True)
    home.playing = NOBODY
    home.mover().run()
    assert home.on_record(home.new) == {(1, 1): "new"}


def test_after_a_start_a_move_gives_a_tv_time_to_come_back(home):
    _one_to_move(home)
    mover = home.mover()
    home.now -= timedelta(minutes=4)
    mover.run()
    assert (_waiting(home), home.on_record(home.new)) == ("watched", {})
    home.now += timedelta(minutes=4)
    mover.run()
    assert home.on_record(home.new) == {(1, 1): "new"}


def test_the_disk_is_not_read_while_everyone_else_waits_to_write(home, monkeypatch):
    _one_to_move(home)
    stamp_of, at = namesakes.stamp_of, []

    def seen(path):
        at.append(home.conn.in_transaction)
        return stamp_of(path)

    monkeypatch.setattr(namesakes, "stamp_of", seen)
    home.mover().run()
    assert home.on_record(home.new) == {(1, 1): "new"}
    assert at and not any(at)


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
    assert (home.shown().moved, _stuck(home)) == (2, [(((1, 1),), "trailing")])
    assert _waiting(home) == "trailing"
    # It is tried again less and less often.
    mover = home.mover(move=unreadable)
    home.now -= timedelta(minutes=5, seconds=30)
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
    watched = _file_of(home, 1)
    place = Mover._place

    def then_watched(*args):
        done = place(*args)
        home.playing = _plays(watched)
        home.now += timedelta(minutes=1)  # it was a long copy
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


def test_a_move_to_an_empty_folder_waits_for_the_answer_the_folder_asks_for(home):
    home.add_newer()
    home.video("new", 1)
    home.look_over()
    empty = home.root.with_name("tv2")
    empty.mkdir()
    root = store.add_root_folder(home.conn, "tv", str(empty), ISO)
    store.set_title_path(home.conn, "series", home.new, root, "Harbour Lights (2024)")
    home.start()
    mover = home.mover()
    mover.run()
    assert home.shown().waiting == (
        "asks",
        "The TV folder is empty. Say whether its disk is connected. The move goes on after that.",
    )
    assert home.on_record(home.new) == {}
    presence.say_connected(home.conn, str(empty), mark_root)
    home.now += timedelta(minutes=30)
    mover.run()
    assert home.on_record(home.new) == {(1, 1): "new"}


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
    assert _waiting(home) == "asks"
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
