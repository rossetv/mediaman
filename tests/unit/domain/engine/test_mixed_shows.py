"""A show that holds many files of another show of its name: all of it is looked at before a person
is asked, once; the files that are surely the other show's go to it with nothing fetched and
nothing lost, whatever breaks on the way; and they can be brought back."""

from __future__ import annotations

import errno
import os
import threading
from datetime import timedelta
from pathlib import Path

import pytest

from mediaman.domain.engine.api import EngineUnavailable
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.decide.whose import Show, Told
from mediaman.domain.engine.importing.cleanup import MIN_TEMP_AGE
from mediaman.domain.engine.importing.run import Folder, Importer, Result
from mediaman.domain.engine.library import namesakes, store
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

    def add_show(self, conn, tmdb_id, beside):
        if not self.can_add:
            raise EngineUnavailable("no answer")
        assert (tmdb_id, beside) == (902, self.old)
        self.added.append(tmdb_id)
        self.add_newer()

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
        (42, 30, 43, namesakes.UNSURE, Folder.MAY_GO),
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
        assert proved or done.folder is Folder.MAY_GO
    assert (store.get_episode(alike.conn, _second(alike, 1))["file_id"] == here) is not proved
    assert (alike.folder(alike.old) / "right.mkv").exists() is not proved


@pytest.mark.parametrize("minutes", [42, 55, 23])
def test_a_download_with_a_title_only_the_other_show_has_is_kept_for_a_person(untitled, minutes):
    untitled.lengths(23, 55)
    release = "Harbour.Lights.S02E01.Salt.Lantern.1080p.WEB-GRP"
    assert _taken(untitled, release) == []
    done, _ = untitled.download(release, "a.mkv", episodes=[_second(untitled, 1)], minutes=minutes)
    assert (done.result, done.folder) == (Result.FAILED, Folder.MAY_GO)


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
    assert taken or done.folder is Folder.MAY_GO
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
    assert (done.result, done.folder) == (Result.FAILED, Folder.MAY_GO)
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
        assert done.result is Result.FAILED and done.folder is Folder.MAY_GO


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
    assert result is Result.IMPORTED or done.folder is Folder.MAY_GO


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


def test_so_it_is_where_the_two_shows_have_one_title(spin_off):
    spin_off.conn.execute(
        "UPDATE engine_series SET title = 'Harbour Lights (2012)' WHERE id = ?", (spin_off.spin,)
    )
    spin_off.conn.commit()
    for n in range(1, 11):
        spin_off.video("old", n)
    namesakes.look_over(spin_off.conn, read=LONG)
    assert _marks(spin_off) == {}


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
        assert (done.result, done.folder) == (Result.FAILED, Folder.MAY_GO)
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


@pytest.mark.parametrize("beside", ["none", "short"])
def test_with_no_file_as_long_to_go_by_a_download_named_as_the_show_is_kept_for_a_person(
    spin_off, beside
):
    """A season not in the library yet, or one that runs as the guide says: a show of another name."""
    _guide_is_wrong(spin_off, 70, *(range(2, 11) if beside == "short" else ()), kind="short")
    done, grab = spin_off.download(NEXT, "a.mkv", minutes=70, there=43)
    assert (done.result, done.folder, grab["state"]) == (Result.FAILED, Folder.MAY_GO, "held")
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


def _theirs(home, *files):
    """*files* are known to be the newer show's."""
    for file in files:
        home.conn.execute(
            "UPDATE engine_episode_files SET other_show = ?, other_show_state = 'lacks',"
            " length_seconds = 3300 WHERE id = ?",
            (NEWER, file),
        )
    home.conn.commit()


def _stale(home, file, how="outside"):
    """Mark a file as the newer show's, as an older guide had it."""
    row = store.get_episode_file(home.conn, file)
    namesakes._note(home.conn, row, NEWER, how)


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


SILENT = PlayingNow(frozenset(), frozenset(), readable=False)


def _stuck(home):
    return [(places, reason) for places, reason, _ in home.shown().stuck]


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


def test_a_file_waits_for_room_on_a_full_disk_and_is_not_let_go_of(home, monkeypatch):
    weather = _far(home, monkeypatch, 1, 2)
    monkeypatch.setattr("mediaman.domain.engine.importing.transfer.ROOM_MARGIN", 1 << 62)
    weather.run(None, "")
    assert {why for _, why in _stuck(home)} == {"room"} == {_waiting(home)}
    assert set(home.on_record(home.old)) == {(1, 1), (1, 2)}
    monkeypatch.setattr("mediaman.domain.engine.importing.transfer.ROOM_MARGIN", 0)
    weather.run(None, "")
    assert set(home.on_record(home.new)) == {(1, 1), (1, 2)}


# --- Presses ----------------------------------------------------------------


def _another_move_to(home, other_id):
    """A move of a third show's files to the newer show, *other_id* None where it is yet to be added."""
    home.conn.execute(
        "INSERT INTO show_moves (series_id, other_id, other_tmdb_id, title, other, state,"
        " created_at, updated_at) VALUES (999, ?, 902, 'Harbour Lights', ?, 'stopped', ?, ?)",
        (other_id, NEWER, ISO, ISO),
    )
    home.conn.commit()


# --- Whatever breaks --------------------------------------------------------


class PowerCut(BaseException):
    """Everything ends here; nothing after it runs."""


class Weather:
    """Cuts the power, or takes a disk away, before or after any step a move writes."""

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


def _on_another_disk(home):
    """The newer show's library folder is on a disk of its own."""
    second = home.root.parent / "tv2"
    (second / "Quiet Orchard").mkdir(parents=True)
    root = store.add_root_folder(home.conn, "tv", str(second), ISO)
    home.conn.execute("UPDATE engine_series SET root_folder_id = ? WHERE id = ?", (root, home.new))
    home.conn.commit()


def _sweep(home):
    """What mediaman does as it starts, and again now and then."""
    later = (now_utc() + timedelta(seconds=MIN_TEMP_AGE)).isoformat()
    Importer(lambda: home.conn, clock=lambda: later).sweep_copies(MIN_TEMP_AGE)
