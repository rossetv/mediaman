"""Two films share a name and a year, or a name one of them is only known by: whichever way a
release comes to one, it is not taken when it is the other's, and no file the library has goes for
one that nothing tells apart."""

from __future__ import annotations

from pathlib import Path

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import EngineError, GrabRefused, RejectionKind, TitleKey
from mediaman.domain.engine.decide import planner
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.decide.whose import Show
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.domain.engine.importing.run import Folder, Result, is_not_placed
from mediaman.domain.engine.library import namesakes, store, wanted
from mediaman.domain.engine.search.context import load_context
from tests.unit.domain.engine.test_shows_of_one_name import ISO, NOW, World

KEY = TitleKey("movie", 801)
SILENT = "Lantern.2019.2160p.WEB-DL.H.265-GRP"
HELD = "Lantern.2019.1080p.WEB-DL.H.264-GRP"


class Films(World):
    """The film Lantern (2019), 100 minutes, is wanted."""

    def __init__(self, conn, monkeypatch, tmp_path) -> None:
        super().__init__(conn, monkeypatch, tmp_path)
        films = tmp_path / "films"
        (films / "Another Film").mkdir(parents=True)
        self.film_profile = conn.execute(
            "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
            " max_quality) VALUES ('Films', 'movie', 'HDTV-720p', 'Bluray-2160p', 'Bluray-2160p')"
        ).lastrowid
        conn.commit()
        self.films = store.add_root_folder(conn, "movie", str(films), ISO)
        self.film = self.add("Lantern", 801, 2019, 100)
        self.unit = Unit("movie", self.film)
        self.tags = {"categories": (2040,)}

    def add(self, title, tmdb_id, year, minutes, *, path=None):
        film = store.add_movie(
            self.conn, tmdb_id=tmdb_id, title=title, now=ISO, year=year, runtime_minutes=minutes,
            profile_id=self.film_profile, root_folder_id=self.films, imdb_id=f"tt0000{tmdb_id}",
            path=path or f"{title} [{tmdb_id}]",
        )  # fmt: skip
        self.conn.commit()
        return film

    def other(self, minutes=92, *, title="Lantern", year=2019):
        """The other film, in the library, which nothing is wanted of."""
        other = self.add(title, 802, year, minutes)
        self.conn.execute("UPDATE engine_movies SET monitored = 0 WHERE id = ?", (other,))
        self.conn.commit()
        return other

    def outside(self, minutes=92):
        """The other film, which the library lacks, as a refresh learns of it."""
        film = Show("Lantern", 2019, minutes, tmdb_id=802, film=True)
        namesakes.learn_films(self.conn, self.film, [namesakes.as_kept(film, ended=True)], ISO)
        self.conn.commit()

    def hold(self, release=HELD, quality="WEBDL-1080p"):
        """The library has a good file of the film."""
        folder = Path(store.get_title_path(self.conn, "movie", self.film))
        folder.mkdir(parents=True)
        self.held = folder / "old.mkv"
        self.held.write_bytes(b"what is there")
        return store.add_movie_file(
            self.conn, self.film, "old.mkv", ISO, quality_name=quality, release_title=release
        )

    def upgrade(self, release, minutes, **how):
        return self.download(release, "a.mkv", minutes=minutes, there=100, origin="upgrade", **how)


@pytest.fixture
def world(conn, monkeypatch, tmp_path):
    w = Films(conn, monkeypatch, tmp_path)
    yield w
    for runner in w.runners:
        runner.stop()


def _known(world, how, minutes):
    if how == "in the library":
        world.other(minutes)
    elif how == "outside it":
        world.outside(minutes)
    else:
        other = world.other(minutes, title="The Lighthouse Keeper")
        store.add_alias(world.conn, "movie", other, "Lantern", "tmdb")


# --- Search, feed and a person's pick ----------------------------------------


@pytest.mark.parametrize("how", ["in the library", "outside it", "by an alias"])
@pytest.mark.parametrize(("minutes", "taken"), [(92, True), (97, False), (None, False)])
def test_a_good_file_is_put_at_risk_only_where_the_other_films_length_would_show(
    world, how, minutes, taken
):
    _known(world, how, minutes)
    world.hold()
    expected = [SILENT] if taken else []
    assert world.search(SILENT, reason="cutoff") == expected
    assert world.feed(SILENT) == expected


def test_a_film_with_no_file_still_gets_a_release_that_tells_nothing(world):
    world.other(97)
    assert world.search(SILENT) == [SILENT] == world.feed(SILENT)


@pytest.mark.parametrize("year", [1982, 2016])
def test_a_remake_years_apart_holds_no_release_of_its_year_back(world, year):
    world.other(100, year=year)
    world.hold()
    assert world.search(SILENT, reason="cutoff") == [SILENT] == world.feed(SILENT)
    assert world.upgrade(SILENT, 130)[0].result is Result.IMPORTED


def test_a_release_tagged_as_the_other_film_is_refused(world):
    world.other()
    world.conn.execute("UPDATE engine_movies SET imdb_id = NULL WHERE id = ?", (world.film,))
    world.conn.commit()
    world.tags["imdbid"] = "0000802"
    assert world.search(SILENT) == [] == world.feed(SILENT)


def test_the_films_own_id_does_not_put_its_file_at_risk(world):
    world.other(97)
    world.tags["tmdbid"] = 801
    assert world.search(SILENT) == [SILENT]
    world.hold()
    assert world.search(SILENT, reason="cutoff") == []


def test_a_person_may_pick_a_release_that_tells_nothing(world):
    world.other(97)
    world.hold()
    runner, _ = world.runner(SILENT)
    [release] = runner.search_releases(KEY)
    assert [r.kind for r in release.rejections] == [RejectionKind.EXISTING_FILE]
    assert release.takeable(replace_existing=True)


# --- What is no release of the film ------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "Lantern.2.2021.1080p.WEB-DL.H.264-GRP",
        "Lantern.1982.1080p.WEB-DL.H.264-GRP",
        "Other.Film.2007.1080p.WEB-DL.H.264-GRP",
        "Lantern.Trilogy.2019.1080p.WEB-DL.H.264-GRP",
        "Lantern.Trilogy.2015-2019.1080p.WEB-DL.H.264-GRP",
        "Lantern.Street.2020.1080p.WEB-DL.H.264-GRP",
        "Lantern.2019.S01E05.1080p.WEB-DL.H.264-GRP",
    ],
)
def test_the_films_id_does_not_make_another_titles_release_its_own(world, name):
    world.tags["tmdbid"] = 801
    assert world.search(name) == [] == world.feed(name)
    assert world.runner(name)[0].search_releases(KEY) == ()


@pytest.mark.parametrize(
    "name",
    [
        "Laterne.2019.GERMAN.DL.1080p.WEB-DL.H.264-GRP",
        "La.Linterna.2020.SPANISH.1080p.WEB-DL.H.264-GRP",
        "Lantern.The.Last.Keeper.2019.1080p.WEB-DL.H.264-GRP",
        "Lantern.2020.1080p.WEB-DL.H.264-GRP",
    ],
)
def test_an_id_stands_in_for_a_name_that_contradicts_nothing(world, name):
    world.tags["tmdbid"] = 801
    assert world.search(name) == [name] == world.feed(name)


@pytest.mark.parametrize(
    ("title", "year", "name"),
    [
        ("The Quiet Harbor", 2015, "The.Quiet.Harbour.2015"),
        ("The Quiet Harbour", 2015, "The.Quiet.Harbor.2015"),
        ("Gray Colour", 2015, "Grey.Color.2015"),
        ("Theatre of Lanterns", 2015, "Theater.of.Lanterns.2015"),
        ("Lanterns Eleven", 2001, "Lanterns.11.2001"),
        ("Lantern: The Long Night", 2012, "Lantern.3.The.Long.Night.2012"),
        ("Lantern Street", 2012, "Lantern.Street.2.2012"),
        ("Someone's Lantern Street", 2012, "Lantern.Street.2012"),
        ("The Lantern Keepers", 2015, "The.Lantern.Keeper.2015"),
        ("Ocean Lantern", 2004, "Oceans.Lantern.2004"),
    ],
)
def test_the_films_own_id_and_year_let_it_be_named_otherwise(world, title, year, name):
    """It is fetched where there is no file, offered to a person, and replaces none unasked."""
    world.film = world.add(title, 804, year, 100)
    world.unit, world.tags["tmdbid"] = Unit("movie", world.film), 804
    name += ".2160p.WEB-DL.H.265-GRP"
    assert world.search(name) == [name] == world.feed(name)
    world.hold()
    key = TitleKey("movie", 804)
    assert [r.name for r in world.runner(name)[0].search_releases(key)] == [name]
    if "11" not in name:  # which is the very name, its number in figures
        assert world.search(name, reason="cutoff") == []


@pytest.mark.parametrize("part", ["S01E05", "S01", "1x05", "Season.1"])
def test_an_episode_of_a_show_is_not_taken_for_the_film_of_its_name(world, part):
    name = f"Lantern.2019.{part}.1080p.WEB-DL.H.264-GRP"
    assert world.search(name) == [] == world.feed(name)


def test_a_codec_written_after_the_channels_numbers_no_episode(world):
    name = "Lantern.2019.1080p.BluRay.DD5.1x264-GRP"
    assert world.search(name) == [name]


def test_a_film_that_has_a_season_in_its_name_is_found(world):
    film = world.add("Fishing Season 2", 803, 2008, 80)
    world.unit = Unit("movie", film)
    name = "Fishing.Season.2.2008.1080p.WEB-DL.H.264-GRP"
    assert world.search(name) == [name]


@pytest.mark.parametrize(("year", "taken"), [(2019, False), (1982, True)])
def test_a_name_that_is_another_films_in_the_library_is_that_films_whatever_its_id_tag(
    world, year, taken
):
    world.other(title="Lantern Street", year=year)
    world.film = world.add("Lantern Street Nights", 804, 2019, 100)
    world.unit, world.tags["tmdbid"] = Unit("movie", world.film), 804
    name = "Lantern.Street.2019.1080p.WEB-DL.H.264-GRP"
    assert world.search(name) == ([name] if taken else []) == world.feed(name)


# --- A finished download ------------------------------------------------------


@pytest.mark.parametrize("tags", ["DD5.1x264", "AAC2.0x265", "DTS5.1x265"])
def test_a_file_whose_codec_follows_its_channels_is_no_episode(world, tags):
    world.hold()
    release = f"Lantern.2019.2160p.BluRay.{tags}-GRP"
    done, _ = world.download(release, f"{release}.mkv", minutes=100, there=100, origin="upgrade")
    assert done.result is Result.IMPORTED


@pytest.mark.parametrize("how", ["in the library", "outside it", "by an alias"])
@pytest.mark.parametrize("picked", [False, True])
def test_a_download_that_runs_as_the_other_film_takes_no_files_place(world, how, picked):
    _known(world, how, 92)
    world.hold()
    done, grab = world.upgrade(SILENT, 92, picked=picked)
    assert (done.result, done.folder) == (Result.FAILED, Folder.MAY_GO)
    assert world.held.exists()
    assert "(2019, 92 minutes), not Lantern (2019, 100 minutes)" in grab["last_error"]
    assert world.next == [Unit("movie", world.film)]


@pytest.mark.parametrize(
    ("other", "minutes"),
    [
        (97, 100),  # both run alike
        (92, 96),  # neither's, or this one's sped up
        (92, 130),  # another cut, of which film nobody can tell
    ],
)
def test_a_download_nothing_tells_apart_is_left_for_a_person_and_the_file_stays(
    world, other, minutes
):
    world.other(other)
    world.hold()
    done, grab = world.upgrade(SILENT, minutes)
    assert done.result is Result.FAILED and done.folder is Folder.KEPT
    assert world.held.exists() and (world.job / "a.mkv").exists()
    assert is_not_placed(grab["state"], grab["last_error"])


def test_a_download_that_runs_as_the_film_takes_its_files_place(world):
    world.other()
    world.hold()
    assert world.upgrade(SILENT, 101)[0].result is Result.IMPORTED
    assert not world.held.exists()


def test_a_person_gets_the_other_cut_they_picked(world):
    world.other()
    world.hold()
    assert world.upgrade(SILENT, 130, picked=True)[0].result is Result.IMPORTED


@pytest.mark.parametrize(("minutes", "goes"), [(100, True), (96, False), (130, False)])
def test_a_copy_the_engine_chose_for_a_person_replaces_only_where_it_is_surely_the_film(
    world, minutes, goes
):
    world.other()
    world.hold()
    done, _ = world.upgrade(SILENT, minutes, asked=True)
    assert done.result is (Result.IMPORTED if goes else Result.FAILED)
    assert world.held.exists() is not goes


def test_a_copy_the_engine_chose_that_runs_twice_as_long_takes_no_files_place(world):
    world.hold()
    done, _ = world.upgrade(SILENT, 210, asked=True)
    assert done.result is Result.FAILED and world.held.exists()


def test_a_copy_nobody_picked_is_not_fetched_where_its_length_would_not_tell(world):
    world.other(97)
    world.hold()
    runner, _ = world.runner(SILENT)
    [release] = runner.search_releases(KEY)
    verdict, ctx = runner.verdict_for(release, replace_existing=True)
    grabber = Grabber(object(), {}, world.status, connect=lambda: world.conn)

    def grab(**how):
        return grabber.grab(verdict, ctx, origin="press", replace_existing=True, **how)

    with pytest.raises(GrabRefused, match="may be another title's"):
        grab()
    # A person's pick goes on, here to an indexer that is not there.
    with pytest.raises(EngineError) as refused:
        grab(picked=True)
    assert "another title" not in str(refused.value)


@pytest.mark.parametrize(("other", "taken"), [(92, True), (97, False)])
def test_the_next_copy_after_a_persons_pick_failed_is_the_engines_choice(world, other, taken):
    world.other(other)
    world.hold()
    better = "Lantern.2019.2160p.WEB-DL.DV.H.265-OTHER"
    runner, grabber = world.runner(better)
    runner.search_releases(KEY)
    failed = state.begin_grab(
        world.conn, tracking_id="pick", kind="movie", title_id=world.film, movie_id=world.film,
        release_title=SILENT, guid=f"guid-{SILENT}", origin="upgrade", now=ISO, asked=1,
    )  # fmt: skip
    state.set_grab_state(world.conn, failed, "failed", ISO)
    runner.retry_next(world.unit, frozenset({world.film}))
    assert (grabber.names, grabber.picked) == (([better], [False]) if taken else ([], []))


def test_a_better_copy_of_a_film_that_got_a_file_meanwhile_is_not_deleted(world):
    """The download was for want of a file, and nothing tells the two films apart."""
    world.other(100)
    world.hold()
    done, grab = world.download(SILENT, "a.mkv", minutes=100, there=100, origin="press")
    assert done.folder is Folder.KEPT and is_not_placed(grab["state"], grab["last_error"])
    assert (world.job / "a.mkv").exists() and world.held.exists()


def test_a_better_copy_that_is_surely_the_films_is_imported_over_a_file_that_came_meanwhile(world):
    world.other()
    world.hold()
    done, _ = world.download(SILENT, "a.mkv", minutes=100, there=100, origin="press")
    assert done.result is Result.IMPORTED and not world.held.exists()


@pytest.mark.parametrize(("minutes", "result"), [(92, Result.FAILED), (130, Result.IMPORTED)])
def test_a_film_with_no_file_gets_a_download_no_length_speaks_against(world, minutes, result):
    world.other()
    done, _ = world.download(SILENT, "a.mkv", minutes=minutes)
    assert done.result is result


@pytest.mark.parametrize(("minutes", "goes"), [(100, True), (80, False)])
def test_a_picked_release_by_a_name_nobody_knows_has_to_run_as_the_film_does(world, minutes, goes):
    world.hold()
    done, grab = world.upgrade("Laterne.2019.GERMAN.2160p.WEB-DL.H.265-GRP", minutes, picked=True)
    assert done.result is (Result.IMPORTED if goes else Result.FAILED)
    assert world.held.exists() is not goes
    if not goes:
        assert is_not_placed(grab["state"], grab["last_error"])
        assert "its name says Laterne" in grab["last_error"]


def test_a_film_with_no_folder_gets_one_with_its_year_and_id(world):
    world.conn.execute("UPDATE engine_movies SET path = NULL WHERE id = ?", (world.film,))
    world.conn.commit()
    assert world.download(SILENT, "a.mkv", minutes=100)[0].result is Result.IMPORTED
    folder = Path(store.get_title_path(world.conn, "movie", world.film))
    assert folder.name == "Lantern (2019) {tmdb-801}"


# --- A film's only file, taken in doubt ---------------------------------------


def _take_in_doubt(world, other=92, minutes=130, release=SILENT):
    """The film has no file, and gets one that may be the other film."""
    world.other(other)
    assert world.download(release, "a.mkv", minutes=minutes)[0].result is Result.IMPORTED
    return store.get_movie(world.conn, world.film)["file_id"]


def _mark(world):
    file = store.get_movie(world.conn, world.film)["file_id"]
    return store.get_movie_file(world.conn, file)["other_show_state"]


def _asked_about(world):
    return [line for line in namesakes.problems(world.conn) if "Lantern" in line]


def test_a_film_taken_in_doubt_is_put_before_a_person_until_they_keep_it(world):
    file = _take_in_doubt(world)
    [row] = namesakes.films_in_doubt(world.conn)
    assert (row["file_id"], row["other_show"]) == (file, "Lantern (2019, 92 minutes)")
    assert "may be another film" in _asked_about(world)[0]

    namesakes.settle(world.conn, file, replace=False, film=True)
    assert namesakes.films_in_doubt(world.conn) == [] == _asked_about(world)


@pytest.mark.parametrize(
    ("release", "taken"),
    [
        (HELD, False),  # a step down
        (SILENT.replace("GRP", "SURE"), True),
        (SILENT.replace("WEB-DL", "BluRay"), True),
    ],
)
def test_a_copy_as_good_that_is_surely_the_film_replaces_one_taken_in_doubt_by_itself(
    world, release, taken
):
    # It is looked for, though at that quality no better copy is.
    world.conn.execute(
        "UPDATE engine_quality_profiles SET cutoff_quality = 'WEBDL-2160p' WHERE kind = 'movie'"
    )
    file = _take_in_doubt(world)
    assert [u.unit for u in planner.wanted_lists(world.conn, NOW).cutoff_unmet] == [world.unit]
    assert world.search(release, reason="cutoff") == ([release] if taken else [])

    done, _ = world.download(
        release, "b.mkv", minutes=100, there=130, origin="upgrade", tracking="second"
    )
    assert done.result is (Result.IMPORTED if taken else Result.FAILED)
    assert _mark(world) == (None if taken else "taken")
    assert taken or store.get_movie(world.conn, world.film)["file_id"] == file


def test_a_film_a_person_keeps_lives_on_like_any_other(world):
    file = _take_in_doubt(world, release=HELD)
    namesakes.settle(world.conn, file, replace=False, film=True)
    # Better copies are looked for and taken, by the same rules as ever.
    assert [u.unit for u in planner.wanted_lists(world.conn, NOW).cutoff_unmet] == [world.unit]
    assert world.search(SILENT, reason="cutoff") == [SILENT]
    ctx = load_context(world.conn, world.unit, NOW)
    assert not ctx.standings[world.film].left_alone


def test_a_copy_in_doubt_does_not_replace_another_in_doubt(world):
    _take_in_doubt(world, other=97, minutes=100)
    better = SILENT.replace("WEB-DL", "BluRay")
    assert world.search(better, reason="cutoff") == [] == world.feed(better)
    done, _ = world.download(
        better, "b.mkv", minutes=100, there=100, origin="upgrade", tracking="second"
    )
    assert done.result is Result.FAILED and done.folder is Folder.KEPT


def test_a_film_a_person_has_replaced_is_looked_for_again_without_the_same_release(world):
    file = _take_in_doubt(world, other=97, minutes=100)
    namesakes.settle(world.conn, file, replace=True, film=True)
    assert world.film in {s for u in planner.wanted_lists(world.conn, NOW).missing for s in u.slots}
    assert world.search(SILENT) == []
    better = SILENT.replace("WEB-DL", "BluRay")
    assert world.search(better) == [better]
    done, _ = world.download(better, "b.mkv", minutes=100, there=100, tracking="second")
    assert done.result is Result.IMPORTED and _mark(world) == namesakes.TAKEN


@pytest.mark.parametrize("before", [True, False], ids=["wanted", "not-wanted"])
@pytest.mark.parametrize("stop", ["the download", "the film"])
def test_keeping_a_film_after_its_replacement_was_stopped_leaves_it_as_before(world, stop, before):
    file = _take_in_doubt(world, release=HELD)
    if not before:
        wanted.unmonitor(world.conn, "movie", world.film, None, ISO)
    namesakes.settle(world.conn, file, replace=True, film=True)
    if stop == "the download":
        grab = state.begin_grab(
            world.conn, tracking_id="next", kind="movie", title_id=world.film,
            release_title=SILENT, origin="upgrade", now=ISO, movie_id=world.film,
        )  # fmt: skip
        state.cancel_grab(world.conn, grab, ISO, error="stopped")
        wanted.stop_upgrades(world.conn, grab)
    else:
        wanted.unmonitor(world.conn, "movie", world.film, None, ISO)

    namesakes.settle(world.conn, file, replace=False, film=True)

    upgrading = [u.unit for u in planner.wanted_lists(world.conn, NOW).cutoff_unmet]
    assert bool(store.get_movie(world.conn, world.film)["monitored"]) is before
    assert upgrading == ([world.unit] if before else [])


@pytest.mark.parametrize(("minutes", "mark"), [(100, None), (80, "taken"), (None, "taken")])
def test_a_film_taken_by_its_id_alone_is_in_doubt_unless_it_runs_as_long(world, minutes, mark):
    if minutes is None:  # nothing says how long the film is
        world.conn.execute("UPDATE engine_movies SET runtime_minutes = NULL")
        world.conn.commit()
    name = "Laterne.2019.GERMAN.1080p.WEB-DL.H.264-GRP"
    assert world.download(name, "a.mkv", minutes=minutes or 100)[0].result is Result.IMPORTED
    assert _mark(world) == mark


def test_a_release_a_person_picked_is_not_asked_about(world):
    world.other(97)
    done, _ = world.download(SILENT, "a.mkv", minutes=100, picked=True)
    assert done.result is Result.IMPORTED and _mark(world) is None


# --- Downloads kept for a person ----------------------------------------------


def _wait(world, *names, minutes=130):
    """A download of each of *names* waits for a person, as it may be the other film."""
    for name in names:
        done, _ = world.upgrade(name, minutes, tracking=name)
        assert done.folder is Folder.KEPT


def _waiting(world):
    return [g["release_title"] for g in state.kept_in_doubt(world.conn, "movie", world.film)]


FOUR = [SILENT.replace("GRP", f"GRP{n}") for n in range(4)]


def test_at_most_three_downloads_of_a_film_wait_for_a_person_the_newest(world):
    world.other()
    world.hold()
    _wait(world, *FOUR)
    assert _waiting(world) == FOUR[:0:-1]
    oldest = world.conn.execute("SELECT * FROM engine_grabs ORDER BY id").fetchone()
    assert oldest["state"] == "cancelled"
    assert world.held.exists()


def test_a_download_kept_for_the_name_inside_it_counts_as_one_of_the_three(world):
    """The release has the film's name, and the file in it another's."""
    for n in range(5):
        release = HELD.replace("GRP", f"GRP{n}")
        done, _ = world.download(
            release, "Quiet.Orchard.2011.1080p.mkv", minutes=100, tracking=release
        )
        assert done.folder is Folder.KEPT
    assert _waiting(world) == [HELD.replace("GRP", f"GRP{n}") for n in (4, 3, 2)]


def test_a_copy_let_go_still_counts_as_a_try_a_person_asked_for(world):
    world.other()
    world.hold()
    for name in FOUR:
        world.upgrade(name, 130, tracking=name, asked=True)
    assert allowance.kept_enough(world.conn, world.unit) == {world.film}


def test_while_three_wait_no_fourth_in_doubt_is_fetched(world):
    world.other()
    world.hold()
    _wait(world, *FOUR[:2])
    assert world.search(FOUR[3], reason="cutoff") == [FOUR[3]]
    _wait(world, FOUR[2])
    assert world.search(FOUR[3], reason="cutoff") == [] == world.feed(FOUR[3])


@pytest.mark.parametrize(("sure", "left"), [("2160p", []), ("1080p", [SILENT])])
def test_what_waits_goes_once_a_sure_copy_as_good_is_in(world, sure, left):
    world.other()
    world.hold(quality="HDTV-720p")
    _wait(world, SILENT)
    world.upgrade(HELD.replace("1080p", sure), 100, tracking="sure")
    assert _mark(world) is None and _waiting(world) == left


def test_what_waits_goes_once_a_person_keeps_the_file(world):
    file = _take_in_doubt(world)
    _wait(world, SILENT.replace("WEB-DL", "BluRay"))
    namesakes.settle(world.conn, file, replace=False, film=True)
    assert _waiting(world) == []
