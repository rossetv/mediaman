"""A finished job matched to its grab, and the files it holds mapped to episodes or a movie."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.decide.whose import Told
from mediaman.domain.engine.importing import select
from mediaman.domain.engine.importing.sample import NotAVideo
from mediaman.domain.engine.importing.select import (
    Episode,
    GrabMatch,
    Reason,
    VideoFile,
    select_files,
    video_files,
)
from mediaman.domain.engine.library import store

NOW = "2026-01-01T12:00:00+00:00"
JOB = Path("/media/incoming/job")
FULL = 2700.0  # a 45-minute episode
SHORT = 60.0  # a sample of it


def _job(tracking_id, name="Example.Show.S01E01.1080p.WEB-DL-GRP"):
    return DownloadJob(
        client_id="7",
        tracking_id=tracking_id,
        name=name,
        status=JobStatus.COMPLETED,
        category="tv",
        total_bytes=1,
        remaining_bytes=0,
        in_history=True,
    )


# === Job match ===


def test_a_job_is_matched_by_its_tracking_id_never_by_its_name(conn):
    series = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW)
    e1 = store.add_episode(conn, series, 1, 1)
    e2 = store.add_episode(conn, series, 1, 2)
    kw = {"kind": "tv", "title_id": series, "origin": "press", "now": NOW}
    state.begin_grab(
        conn, tracking_id="aaa", release_title="Example.Show.S01E01-GRP", episode_ids=[e1], **kw
    )
    other = state.begin_grab(
        conn, tracking_id="bbb", release_title="Example.Show.S01E02-GRP", episode_ids=[e2], **kw
    )

    match = select.find_grab(conn, _job("bbb", name="Example.Show.S01E01-GRP"))

    assert match is not None and match.grab_id == other
    assert [e.id for e in match.episodes] == [e2]
    assert select.find_grab(conn, _job(None, name="Example.Show.S01E02-GRP")) is None
    assert select.find_grab(conn, _job("ccc", name="Example.Show.S01E02-GRP")) is None


def test_a_matched_grab_carries_its_episodes_numbers_and_series_type(conn):
    series = store.add_series(conn, tmdb_id=2, title="Example Anime", now=NOW, series_type="anime")
    e = store.add_episode(conn, series, 1, 3, absolute_number=27)
    state.begin_grab(
        conn,
        tracking_id="t1",
        kind="tv",
        title_id=series,
        release_title="[Grp] Example Anime - 27",
        origin="press",
        now=NOW,
        episode_ids=[e],
    )
    match = select.find_grab(conn, _job("t1"))
    assert match.series_type == "anime"
    assert match.episodes == (Episode(id=e, season=1, number=3, absolute=27),)


def test_a_movie_job_is_matched_to_its_movie(conn):
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    state.begin_grab(
        conn,
        tracking_id="m1",
        kind="movie",
        title_id=movie,
        release_title="Example.Film.2020.1080p-GRP",
        origin="press",
        now=NOW,
        movie_id=movie,
    )
    match = select.find_grab(conn, _job("m1"))
    assert (match.kind, match.movie_id, match.episodes) == ("movie", movie, ())


# === File walk ===


def _write(path: Path, size: int = 10) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def test_the_walk_finds_videos_only_and_follows_no_symlink(tmp_path):
    job = tmp_path / "job"
    outside = tmp_path / "outside"
    _write(job / "Example.Show.S01E01.mkv", 30)
    _write(job / "Sub" / "Example.Show.S01E02.MP4")
    _write(job / "Example.Show.S01E01.nfo")
    _write(job / "._Example.Show.S01E03.mkv")
    _write(job / ".hidden" / "Example.Show.S01E04.mkv")
    _write(outside / "Other.Show.S02E01.mkv")
    os.symlink(outside, job / "linked")
    os.symlink(outside / "Other.Show.S02E01.mkv", job / "Other.Show.S02E01.mkv")

    found = video_files(job)

    assert [(f.relative, f.size) for f in found] == [
        ("Example.Show.S01E01.mkv", 30),
        ("Sub/Example.Show.S01E02.MP4", 10),
    ]


def test_a_job_folder_that_is_a_symlink_is_refused_not_read(tmp_path):
    _write(tmp_path / "real" / "Example.Show.S01E01.mkv")
    os.symlink(tmp_path / "real", tmp_path / "job")
    with pytest.raises(select.UnsafeJobPath):
        video_files(tmp_path / "job")


def test_a_missing_job_folder_is_an_error_not_an_empty_job(tmp_path):
    with pytest.raises(FileNotFoundError):
        video_files(tmp_path / "gone")


def test_a_job_that_is_one_file_gives_that_file(tmp_path):
    file = _write(tmp_path / "Example.Film.2020.mkv")
    assert [f.relative for f in video_files(file)] == ["Example.Film.2020.mkv"]


def test_a_job_with_too_many_entries_is_refused_not_cut_short(tmp_path, monkeypatch):
    monkeypatch.setattr(select, "MAX_ENTRIES", 3)
    for n in range(4):
        _write(tmp_path / f"Example.Show.S01E0{n + 1}.mkv")
    with pytest.raises(select.JobTooLarge):
        video_files(tmp_path)


def test_a_job_nested_too_deep_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(select, "MAX_DEPTH", 2)
    _write(tmp_path / "a" / "b" / "c" / "Example.Show.S01E01.mkv")
    with pytest.raises(select.JobTooLarge):
        video_files(tmp_path)


# === Selection ===


def _eps(*places, minutes=None, **numbers):
    return tuple(
        Episode(id=100 + n, season=s, number=e, minutes=minutes, **numbers.get(f"e{n}", {}))
        for n, (s, e) in enumerate(places)
    )


def _tv(release, episodes, series_type="standard"):
    return GrabMatch(1, "tv", 5, release, "completed", episodes=episodes, series_type=series_type)


def _film(release="Example.Film.2020.1080p.BluRay-GRP", minutes=None, titles=("Example Film",)):
    return GrabMatch(
        2, "movie", 9, release, "completed", movie_id=9, titles=titles, minutes=minutes
    )


def _file(relative, size=1000):
    return VideoFile(JOB / relative, relative, size)


def _reader(runtimes):
    """Reads each file's length in seconds, by name; "bad" for one that is no video."""

    def read(path):
        found = runtimes.get(path.name, FULL)
        if found == "bad":
            raise NotAVideo(path)
        return found

    return read


def _summary(selection):
    return (
        {c.file.relative: c.episode_ids or c.movie_id for c in selection.chosen},
        {f.file.relative: f.reason for f in selection.flagged},
    )


def _taken(files, grab):
    """What is chosen of *files*, each a name with its size and how many minutes it runs."""
    found = [_file(name, size) for name, (size, _minutes) in files.items()]
    lengths = {
        name.rsplit("/", 1)[-1]: minutes if minutes in (None, "bad") else minutes * 60
        for name, (_size, minutes) in files.items()
    }
    selection = select_files(found, grab, read=_reader(lengths))
    return set(_summary(selection)[0]), selection


def _accounted_for(files):
    """The files of a film's job that are chosen or flagged, and so not passed over."""
    chosen, flagged = _summary(_taken(files, _film())[1])
    return chosen.keys() | flagged.keys()


# --- which file of a grab ---


def test_one_episode_takes_its_main_file_whatever_its_name_and_skips_the_sample():
    files = [_file("a8f3k2.mkv", 900), _file("Sample/a8f3k2-sample.mkv", 20)]
    selection = select_files(
        files,
        _tv("Example.Show.S01E04.1080p-GRP", _eps((1, 4), minutes=45)),
        read=_reader({"a8f3k2-sample.mkv": SHORT}),
    )
    assert _summary(selection) == (
        {"a8f3k2.mkv": (100,)},
        {},
    )


def test_no_video_of_a_scrambled_pack_passes_for_the_one_episode_wanted_of_it():
    names = ["a8f3k2q9.mkv", "b7d1m4x0.mkv", "c5e2n6y8.mkv"]
    selection = select_files(
        [_file(name, 300) for name in names],
        _tv("Example.Show.S01.1080p-GRP", _eps((1, 4))),
        read=_reader({}),
    )
    assert _summary(selection) == ({}, dict.fromkeys(names, Reason.UNPARSED))


def test_the_one_video_of_a_season_of_one_episode_needs_no_name():
    selection = select_files(
        [_file("a8f3k2q9.mkv", 300), _file("b7d1m4x0.mkv", 20)],
        _tv("Example.Show.S01.1080p-GRP", _eps((1, 1))),
        read=_reader({}),
    )
    assert list(_summary(selection)[0]) == ["a8f3k2q9.mkv"]


def test_the_only_file_is_flagged_when_its_name_says_another_episode():
    selection = select_files(
        [_file("Example.Show.S01E05.mkv")],
        _tv("Example.Show.S01E04.1080p-GRP", _eps((1, 4))),
        read=_reader({}),
    )
    assert _summary(selection) == ({}, {"Example.Show.S01E05.mkv": Reason.NOT_IN_GRAB})


def test_the_largest_file_of_a_one_episode_grab_is_flagged_when_its_name_says_another_episode():
    selection = select_files(
        [_file("Example.Show.S01E05.mkv", 900), _file("a8f3k2.mkv", 300)],
        _tv("Example.Show.S01E04.1080p-GRP", _eps((1, 4))),
        read=_reader({}),
    )
    assert selection.chosen == ()
    assert _summary(selection)[1] == {
        "Example.Show.S01E05.mkv": Reason.NOT_IN_GRAB,
        "a8f3k2.mkv": Reason.NOT_MAIN,
    }


def test_a_multi_episode_file_is_filed_as_every_episode_its_name_gives():
    selection = select_files(
        [_file("Example.Show.S01E01E02.mkv")],
        _tv("Example.Show.S01E01E02.1080p-GRP", _eps((1, 1), (1, 2))),
        read=_reader({}),
    )
    assert _summary(selection)[0] == {"Example.Show.S01E01E02.mkv": (100, 101)}


def test_the_one_unnamed_file_of_an_episode_range_is_not_spread_over_the_range():
    selection = select_files(
        [_file("x9y8z7.mkv")],
        _tv("[Grp] Example Anime - 01-13 [1080p]", _eps(*[(1, n) for n in range(1, 14)])),
        read=_reader({}),
    )
    assert _summary(selection) == ({}, {"x9y8z7.mkv": Reason.UNPARSED})


def test_a_season_pack_maps_each_file_by_its_own_name():
    files = [
        _file("Example.Show.S01E01.mkv"),
        _file("Example.Show.S01E02E03.mkv"),
        _file("Example.Show.S01E03.mkv"),
        _file("Example.Show.S02E01.mkv"),
        _file("Example.Show.Recap.mkv"),
    ]
    selection = select_files(
        files, _tv("Example.Show.S01.1080p-GRP", _eps((1, 1), (1, 2), (1, 3))), read=_reader({})
    )
    assert _summary(selection) == (
        {"Example.Show.S01E01.mkv": (100,)},
        {
            "Example.Show.S02E01.mkv": Reason.NOT_IN_GRAB,
            "Example.Show.Recap.mkv": Reason.UNPARSED,
            "Example.Show.S01E02E03.mkv": Reason.SAME_EPISODE,
            "Example.Show.S01E03.mkv": Reason.SAME_EPISODE,
        },
    )


def test_a_pack_for_one_wanted_episode_takes_only_the_file_named_for_it():
    files = [_file("Example.Show.S01E01.mkv", 2000), _file("Example.Show.S01E02.mkv", 900)]
    selection = select_files(
        files, _tv("Example.Show.S01.1080p-GRP", _eps((1, 2))), read=_reader({})
    )
    assert _summary(selection) == (
        {"Example.Show.S01E02.mkv": (100,)},
        {"Example.Show.S01E01.mkv": Reason.NOT_IN_GRAB},
    )


def test_anime_files_map_by_absolute_number():
    episodes = _eps((1, 12), (2, 1), e0={"absolute": 12}, e1={"absolute": 13})
    files = [
        _file("[Grp] Example Anime - 12 [1080p].mkv"),
        _file("[Grp] Example Anime - 13 [1080p].mkv"),
    ]
    selection = select_files(
        files, _tv("[Grp] Example Anime (01-13) [1080p]", episodes, "anime"), read=_reader({})
    )
    assert _summary(selection)[0] == {
        "[Grp] Example Anime - 12 [1080p].mkv": (100,),
        "[Grp] Example Anime - 13 [1080p].mkv": (101,),
    }


def test_a_name_two_numberings_read_as_different_episodes_is_flagged():
    episodes = _eps((1, 1), (1, 2), e1={"scene_season": 1, "scene_number": 1})
    files = [_file("Example.Show.S01E01.mkv"), _file("Example.Show.S01E02.mkv")]
    selection = select_files(files, _tv("Example.Show.S01-GRP", episodes), read=_reader({}))
    assert _summary(selection)[1]["Example.Show.S01E01.mkv"] is Reason.AMBIGUOUS


def test_when_nothing_is_chosen_the_samples_are_flagged_for_a_person():
    selection = select_files(
        [_file("a8f3k2.mkv")],
        _tv("Example.Show.S01E04-GRP", _eps((1, 4), minutes=22)),
        read=_reader({"a8f3k2.mkv": SHORT}),
    )
    assert _summary(selection) == ({}, {"a8f3k2.mkv": Reason.SAMPLE})


@pytest.mark.parametrize(("quality", "sample"), [("480p", False), ("1080p", True)])
def test_a_file_only_its_size_can_judge_is_held_to_what_its_release_says_it_is(
    tmp_path, quality, sample
):
    path = tmp_path / "a8f3k2.avi"
    with path.open("wb") as file:
        file.write(b"RIFF\x00\x00\x00\x00AVI ")
        file.truncate(100 * 1024 * 1024)
    selection = select_files(
        [VideoFile(path, path.name, path.stat().st_size)],
        _tv(f"Example.Show.S01E04.{quality}.WEB-DL.x264-GRP", _eps((1, 4), minutes=45)),
        read=lambda _path: None,
    )
    assert bool(selection.chosen) is not sample


# --- by length ---


@pytest.mark.parametrize(
    "name",
    [
        "Example.Film.2020.DUAL.PT5.1.mkv",
        "a8f3k2.mkv",
        "movie-interview.mkv",
        "Sample/movie.mkv",
        "Featurettes/movie.mkv",
    ],
)
@pytest.mark.parametrize(("minutes", "whole"), [(100, True), (66, True), (64, False), (50, False)])
def test_a_film_is_told_from_a_part_of_it_by_how_long_it_runs_not_by_its_name(name, minutes, whole):
    files = {name: (1000, minutes), "other.mkv": (300, 20)}
    taken, selection = _taken(files, _film(minutes=100))
    assert taken == ({name} if whole else set())
    if not whole:
        details = {left.file.relative: left.detail for left in selection.flagged}
        assert details[name] == f"it runs {minutes} of 100 minutes"


@pytest.mark.parametrize("name", ["Film.1of2.mkv", "CD1/a8f3k2.mkv", "Film.Part.1.mkv"])
@pytest.mark.parametrize(("minutes", "whole"), [(100, True), (91, True), (89, False)])
def test_a_part_number_counts_until_a_film_runs_nearly_its_runtime(name, minutes, whole):
    assert _taken({name: (1000, minutes)}, _film(minutes=100))[0] == ({name} if whole else set())


def test_each_episode_is_held_to_its_own_runtime_and_a_double_to_both():
    episodes = tuple(
        Episode(id=n, season=1, number=n, minutes=minutes)
        for n, minutes in enumerate([90, 45, 45, 45], start=1)
    )
    files = {
        "Show.S01E01.mkv": (2000, 45),
        "Show.S01E02.The.Storm.Part.1.mkv": (900, 44),
        "Show.S01E03E04.mkv": (900, 46),
    }
    taken, selection = _taken(files, _tv("Show.S01-GRP", episodes))
    assert taken == {"Show.S01E02.The.Storm.Part.1.mkv"}
    assert {left.reason for left in selection.flagged} == {Reason.PART}


def test_a_slot_with_its_adverts_does_not_make_an_episode_a_part():
    assert _taken({"a.mkv": (900, 41)}, _tv("Show.S01E01", _eps((1, 1), minutes=60)))[0]


@pytest.mark.parametrize(
    ("files", "taken"),
    [
        # A later posting wins, from any group and whatever its size and quality.
        ({"Film.1080p-A.mkv": (9000, 100), "Film.PROPER.720p-B.mkv": (4000, 100)}, 1),
        ({"Film.PROPER-A.mkv": (9000, 100), "Film.REAL.PROPER-B.mkv": (4000, 100)}, 1),
        # Then the better quality, then the larger.
        ({"Film.720p-A.mkv": (9000, 100), "Film.1080p-B.mkv": (4000, 100)}, 1),
        ({"Film.1080p-A.mkv": (4000, 100), "Film.1080p-B.mkv": (9000, 100)}, 1),
        # But only among those that are the whole.
        ({"Film.1080p-A.mkv": (4000, 100), "Film.PROPER.2160p-B.mkv": (9000, 50)}, 0),
        # A long extra is not the film, however good its name.
        ({"a8f3k2.mkv": (9000, 100), "Featurettes/Making.Of.2160p.mkv": (4000, 80)}, 0),
    ],
)
def test_of_several_whole_films_the_latest_posting_then_the_best_is_taken(files, taken):
    assert _taken(files, _film(minutes=100))[0] == {list(files)[taken]}


@pytest.mark.parametrize("length", [None, "bad"])
def test_a_smaller_video_is_not_taken_while_a_far_larger_one_cannot_be_read(length):
    files = {"main.mkv": (9000, length), "other.mkv": (800, 100)}
    assert _taken(files, _film(minutes=100))[0] == set()
    # A whole one of about its size is, though a smaller later posting is beside it.
    files |= {"Film.PROPER.mkv": (800, 100), "Film.mkv": (8000, 100)}
    assert _taken(files, _film(minutes=100))[0] == {"Film.mkv"}


def test_a_video_of_no_name_is_not_the_episode_while_parts_of_it_are_there_by_name():
    parts = {"Show.S01E01.cd1.mkv": (900, 22), "Show.S01E01.cd2.mkv": (900, 22)}
    grab = _tv("Show.S01E01-GRP", _eps((1, 1), minutes=45))
    assert _taken({"a8f3k2.mkv": (1000, 45)} | parts, grab)[0] == set()
    assert _taken({"a8f3k2.mkv": (1000, 45), "Show.S01E01.nfo.mkv": (20, 12)}, grab)[0]


def test_a_long_video_in_a_folder_of_extras_is_not_taken_for_a_film_that_runs_shorter():
    extra, name = "Featurettes/a8f3k2.mkv", "Featurettes/Example.Film.2020.mkv"
    # Though the stored runtime is wrong, and what is beside it is no film either.
    assert not _taken({extra: (300, 76), "x81hd.mkv": (2300, 6)}, _film(minutes=46))[0]
    assert _taken({name: (300, 76), "x81hd.mkv": (2300, 6)}, _film(minutes=46))[0] == {name}
    assert _taken({extra: (300, 46), "x81hd.mkv": (2300, 6)}, _film(minutes=46))[0] == {extra}
    # A sample beside it is no other video, and a folder "Other" says little of a longer cut.
    lone = {"Other/x81hd.mkv": (2300, 120), "x81hd-sample.mkv": (30, 1)}
    assert _taken(lone, _film(minutes=100))[0] == {"Other/x81hd.mkv"}


@pytest.mark.parametrize(
    ("name", "title", "taken"),
    [
        ("Making.Of", "The Storm", False),
        ("Making.Of.1080p.WEB-DL-GRP", None, False),
        ("Behind.The.Scenes", "TBA", False),
        ("Deleted.Scenes", "Episode 2", False),
        ("Making.Of.The.Storm", "The Storm", False),
        ("The.Making.Of", "The Making Of", True),
        ("The.Making.Of.Harbour.Lights", "The Making of Harbour Lights", True),
        ("The.Making.Of.Harbour.Lights", None, True),
        ("The.Interview", "The Storm", True),
        ("1080p.Incl.Extras", "The Storm", True),
    ],
)
def test_an_extra_that_numbers_its_episode_is_not_the_episode(name, title, taken):
    file = f"Show.S01E02.{name}.mkv"
    grab = _tv("Show.S01E02-GRP", _eps((1, 2), minutes=44, e0={"title": title}))
    found, selection = _taken({file: (3000, 35), "a8f3k2.mkv": (20, 0.9)}, grab)
    assert found == ({file} if taken else set())
    assert taken or "extra" in {f.file.relative: f.detail for f in selection.flagged}[file]


def test_what_names_a_wanted_episode_is_no_extra_beside_a_larger_other_one():
    files = {
        "Show.S01E01.mkv": (2000, 90),
        "Show - S01E02 - Exit-Interview.mkv": (900, 44),
        "Show.S01E03-SCENE.mkv": (900, 44),
        "Show.S01E01-sample.mkv": (20, 1),
    }
    taken, selection = _taken(files, _tv("Show.S01-GRP", _eps((1, 1), (1, 2), (1, 3))))
    assert taken == set(files) - {"Show.S01E01-sample.mkv"}
    assert "Show.S01E01-sample.mkv" not in _summary(selection)[1]


def test_an_episode_said_to_be_a_part_is_whole_where_it_runs_most_of_its_runtime():
    grab = _tv("Show.S01E01-GRP", _eps((1, 1), minutes=45))
    assert _taken({"Show.S01E01.Part.1.mkv": (900, 35)}, grab)[0]
    halves = {"Show.S01E01.Part.1.mkv": (900, 35), "Show.S01E01.Part.2.mkv": (300, 12)}
    assert not _taken(halves, grab)[0]
    # Nor does it take the place of a file that runs longer.
    there = select.Elsewhere(library=lambda _ids: 44 * 60.0)
    [half] = files = [_file("Show.S01E01.Part.1.mkv")]
    read = {half.path.name: 35 * 60.0}
    assert not select_files(files, grab, read=_reader(read), elsewhere=there).chosen


# --- by name, where no length can tell ---


@pytest.mark.parametrize(
    ("name", "titles", "whole"),
    [
        ("Example.Film.2020.1of2.avi", ("Example Film",), False),
        ("CD1/a8f3k2.avi", ("Example Film",), False),
        ("Example.Film.Part.1.2020.avi", ("Example Film",), False),
        ("Example.Film.pt.II.avi", ("Example Film",), False),
        ("Example.Film.Part.4.avi", ("Example Film", "Example Film: Part IV"), True),
        ("Example.Film.Part.4.1of2.avi", ("Example Film: Part IV",), False),
        ("Example.Film.2020.DUAL.PT5.1.avi", ("Example Film",), True),
        ("Example.Film.2020.PT.5.1.avi", ("Example Film",), True),
        ("Example.Film.2020.720p-PTV.avi", ("Example Film",), True),
    ],
)
@pytest.mark.parametrize("length", [None, 50])
def test_a_part_number_no_title_has_keeps_a_file_whose_length_says_nothing(
    name, titles, whole, length
):
    taken, selection = _taken({name: (1000, length)}, _film(titles=titles))
    assert taken == ({name} if whole else set())
    assert whole or selection.flagged[0].detail


def test_a_part_number_of_the_release_keeps_a_film_whose_length_says_nothing():
    grab = _film("Example.Film.2020.CD1.DVDRip-GRP")
    assert _taken({"a8f3k2.avi": (1000, None)}, grab)[0] == set()


@pytest.mark.parametrize("title", ["The Storm: Part 1", "The Storm (1)"])
def test_an_episodes_title_may_number_a_part(title):
    episodes = _eps((1, 1), (1, 2), e0={"title": title})
    files = {"Show.S01E01.The.Storm.Part.1.mkv": (900, 44), "Show.S01E02.CD1.mkv": (900, 44)}
    assert _taken(files, _tv("Show.S01-GRP", episodes))[0] == {"Show.S01E01.The.Storm.Part.1.mkv"}


@pytest.mark.parametrize(
    ("files", "whole"),
    [
        ({"Show.S01E01.Part.1.mkv": (900, 44)}, True),
        ({"Show.S01E01.Part.1.mkv": (900, 44), "Show.S01E01.Part.2.mkv": (300, 40)}, False),
        ({"Show.Part.1.mkv": (900, 44)}, False),
        ({"Show.S01E01.Pt1.mkv": (900, 44)}, True),
        ({"Show.S01E01.1of2.mkv": (900, 44)}, True),
        ({"Show.S01E01.CD1.mkv": (900, 44)}, False),
    ],
    ids=["alone", "beside its other half", "with no episode named", "pt", "of", "a disc"],
)
def test_a_part_number_alone_does_not_refuse_the_episode_a_name_gives(files, whole):
    assert _taken(files, _tv("Show.S01E01-GRP", _eps((1, 1))))[0] == (
        set(files) if whole else set()
    )


@pytest.mark.parametrize(
    ("files", "taken"),
    [
        # Two of about one size may be two halves, and nothing says which is the film.
        ({"a.avi": (1000, None), "b.avi": (900, None)}, None),
        ({"film-a.mkv": (1000, 50), "film-b.mkv": (600, 50)}, None),
        # Far longer and far smaller: the film, or a long making of.
        ({"a.mkv": (9000, 100), "b.mkv": (500, 200)}, None),
        ({"a.avi": (9000, None), "b.avi": (800, None), "c.avi": (100, None)}, "a.avi"),
        ({"a.mkv": (9000, 100), "b.mkv": (8000, 30)}, "a.mkv"),
        # A later posting explains the second one, but not one that is much smaller or shorter.
        ({"Film-A.mkv": (1000, 100), "Film.PROPER-B.mkv": (900, 100)}, "Film.PROPER-B.mkv"),
        ({"Film.avi": (1000, None), "Film.PROPER.avi": (900, None)}, "Film.PROPER.avi"),
        ({"Film.avi": (1000, None), "Film.PROPER.avi": (500, None)}, "Film.avi"),
        ({"Film.mkv": (1000, 100), "Film.PROPER.mkv": (900, 1)}, "Film.mkv"),
        ({"Film.avi": (1000, None), "Film.PROPER.mkv": (500, 50)}, None),
        # Nor one nothing shows to be a video.
        ({"Film.mkv": (1000, 100), "Film.PROPER.mkv": (1000, None)}, "Film.mkv"),
        ({"Film.mkv": (1000, 100), "Film.duplicate1.mkv": (1001, 100)}, "Film.duplicate1.mkv"),
        # One that could not be checked never sets a bad one of its size aside.
        ({"bad.mkv": (1200, "bad"), "b.avi": (800, None)}, None),
    ],
)
def test_where_no_length_can_tell_one_video_is_taken_only_when_nothing_else_may_be_it(files, taken):
    assert _taken(files, _film())[0] == ({taken} if taken else set())


def test_two_halves_that_cannot_be_opened_are_not_told_by_a_runtime(tmp_path):
    paths = [tmp_path / "vid1.avi", tmp_path / "vid2.avi"]
    for path in paths:
        with path.open("wb") as file:
            file.write(b"RIFF\x00\x00\x00\x00AVI ")
            file.truncate(300 * 1024 * 1024)
    files = [VideoFile(p, p.name, p.stat().st_size) for p in paths]
    grab = _tv("Show.S01E01-GRP", _eps((1, 1), minutes=45))
    assert select_files(files, grab, read=lambda _path: None).chosen == ()
    assert select_files(files[:1], grab, read=lambda _path: None).chosen


@pytest.mark.parametrize("name", ["sample/a8f3k2.mkv", "a8f3k2-SAMPLE.mkv", "movie-scene.mkv"])
def test_a_sample_or_an_extra_is_told_by_its_name_beside_a_far_larger_and_longer_video(name):
    beside = {"Example.Film.2020.mkv": (20000, 100)}
    taken, selection = _taken({name: (9000, 10)} | beside, _film())
    assert taken == set(beside) and _summary(selection)[1] == {}
    # As long as the other, it may be the film itself: it is never passed over as worthless.
    assert name in _accounted_for({name: (9000, 100)} | beside)
    assert _taken({name: (9000, 10)}, _film())[0] == {name}
    # Nor does one that is no video say anything of it.
    broken = {"Example.Film.2020.mkv": (20000, "bad")}
    assert name in _accounted_for({name: (9000, 50)} | broken)


def test_a_title_that_merely_holds_the_word_is_not_taken_for_a_sample():
    files = {"sampler/The.Sampler.2020.mkv": (400, 10), "a.mkv": (1000, 100)}
    assert _accounted_for(files) == set(files)


# --- copies ---


@pytest.mark.parametrize(
    ("other", "reason"),
    [
        (("Show.S01E01.duplicate1.mkv", 990), Reason.DUPLICATE),
        # Another size or another name: it may be something else.
        (("Show.S01E01.duplicate1.mkv", 900), Reason.NOT_MAIN),
        (("Show.S01E01.Extended.mkv", 990), Reason.NOT_MAIN),
        (("Show.S01E01.cd2.mkv", 990), Reason.NOT_MAIN),
    ],
)
@pytest.mark.parametrize("pack", [False, True], ids=["one episode", "a pack"])
def test_only_the_same_name_at_the_same_size_is_a_copy(other, reason, pack):
    episodes = _eps((1, 1), *([(1, 2)] if pack else []), minutes=45)
    files = [_file("Show.S01E01.mkv", 1000), _file(*other)]
    chosen, flagged = _summary(select_files(files, _tv("Show", episodes), read=_reader({})))
    assert chosen == {"Show.S01E01.mkv": (100,)}
    assert flagged == {other[0]: reason}


# --- what a grab says of its title ---


def test_a_grab_carries_every_name_of_its_title_and_how_long_each_part_of_it_runs(conn):
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW, runtime_minutes=118)
    conn.execute(
        "INSERT INTO engine_title_aliases (kind, title_id, alias, alias_normalised, source)"
        " VALUES ('movie', ?, 'Example Film Part II', 'examplefilmpartii', 'tmdb')",
        (movie,),
    )
    conn.commit()
    show = store.add_series(conn, tmdb_id=1, title="Example Show", now=NOW, runtime_minutes=45)
    special = store.add_episode(conn, show, 0, 1)
    pilot = store.add_episode(conn, show, 1, 1, runtime_minutes=90, title="Pilot")
    second = store.add_episode(conn, show, 1, 2)
    kw = {"origin": "press", "now": NOW}
    state.begin_grab(
        conn, tracking_id="m1", kind="movie", title_id=movie, release_title="Example.Film-GRP",
        movie_id=movie, **kw,
    )  # fmt: skip
    state.begin_grab(
        conn, tracking_id="t1", kind="tv", title_id=show, release_title="Example.Show-GRP",
        episode_ids=[special, pilot, second], **kw,
    )  # fmt: skip
    film, tv = select.find_grab(conn, _job("m1")), select.find_grab(conn, _job("t1"))
    assert set(film.titles) == {"Example Film", "Example Film Part II"} and film.minutes == 118
    # A special runs any length, so the show's own says nothing of one.
    assert [(e.title, e.minutes) for e in tv.episodes] == [(None, None), ("Pilot", 90), (None, 45)]
    assert tv.titles == ("Example Show",)


# === A season said beside a number ===


def _anime_pack(conn, grabbed, names, series_type="anime"):
    """What is imported of the files *names*, and why the rest are left, for a grab of the
    places *grabbed* of a show whose numbers run through seasons of 12, 13, 12 and 12."""
    series = store.add_series(
        conn, tmdb_id=2, title="Example Show", now=NOW, series_type=series_type
    )
    places = [(s, n) for s, size in enumerate((12, 13, 12, 12), 1) for n in range(1, size + 1)]
    ids = {
        place: store.add_episode(conn, series, *place, absolute_number=count, runtime_minutes=45)
        for count, place in enumerate(places, 1)
    }
    state.begin_grab(
        conn,
        tracking_id="t1",
        kind="tv",
        title_id=series,
        release_title="[Grp] Example Show",
        origin="press",
        now=NOW,
        episode_ids=[ids[place] for place in grabbed],
    )
    files = [_file(f"[Grp] {name} [1080p].mkv") for name in names]
    selection = select_files(files, select.find_grab(conn, _job("t1")), read=_reader({}))
    at = {episode: place for place, episode in ids.items()}
    named = dict(zip((f.relative for f in files), names, strict=True))
    return (
        {named[c.file.relative]: [at[e] for e in c.episode_ids] for c in selection.chosen},
        {named[f.file.relative]: f.reason for f in selection.flagged},
    )


@pytest.mark.parametrize(
    ("grabbed", "name"),
    [
        ((2, 13), "Example Show II - 13"),
        ((4, 5), "Example Show IV - Arc - 05"),
        ((2, 5), "Example Show Season 2 - 05"),
        ((2, 5), "Example Show 2nd Season - 05"),
        # A part's number says too little, and the grab of one episode settles it.
        ((2, 9), "Example Show 2nd Season Part 2 - 02"),
    ],
)
def test_a_file_is_read_within_the_season_it_says(conn, grabbed, name) -> None:
    assert _anime_pack(conn, [grabbed], [name]) == ({name: [grabbed]}, {})


def test_each_file_of_a_seasons_pack_is_read_within_the_season_it_says(conn) -> None:
    season = [(2, n) for n in range(1, 14)]
    names = ["Example Show II - 05", "Example Show 2nd Season - 13", "Example Show - 14"]
    chosen, _ = _anime_pack(conn, season, names)
    assert chosen == {names[0]: [(2, 5)], names[1]: [(2, 13)], names[2]: [(2, 2)]}


@pytest.mark.parametrize(
    ("grabbed", "name"),
    [
        ((2, 13), "Example Show III - 13"),
        ((2, 13), "Example Show II - 12"),
        ((2, 1), "Example Show II - 13"),
        ((1, 2), "Example Show II Part 2 - 02"),
        ((1, 5), "Example Show S2 Part 2 - 05"),
    ],
)
def test_a_file_that_says_another_episode_or_season_is_refused(conn, grabbed, name) -> None:
    assert _anime_pack(conn, [grabbed], [name]) == ({}, {name: Reason.NOT_IN_GRAB})


@pytest.mark.parametrize("grabbed", [[(2, 2)], [(2, 1), (2, 2)]])
def test_a_number_that_says_too_little_is_never_guessed_among_files(conn, grabbed) -> None:
    names = ["Example Show 2nd Season Part 2 - 01", "Example Show 2nd Season Part 2 - 02"]
    assert _anime_pack(conn, grabbed, names) == ({}, dict.fromkeys(names, Reason.AMBIGUOUS))


def test_one_episode_with_a_short_season_before_more_words_is_no_seasons_pack() -> None:
    files = [_file("abc.mkv", 3000), _file("def.mkv", 1100)]
    grab = _tv("[Grp] Example Show S2 Part 2 - 17", _eps((2, 5)), "anime")
    selection = select_files(files, grab, read=_reader({}))
    assert _summary(selection)[0] == {"abc.mkv": (100,)}


@pytest.mark.parametrize("series_type", ["anime", "standard"])
def test_a_number_beside_a_season_is_that_seasons_whatever_else_the_batch_holds(conn, series_type):
    # The 13th of the season, and the 13th of the show is the season's first.
    names = ["Example Show S2 - 13", "Example Show S2 - 01"]
    chosen, _ = _anime_pack(conn, [(2, 1), (2, 13)], names, series_type)
    assert chosen == {names[0]: [(2, 13)], names[1]: [(2, 1)]}


def test_a_number_the_season_does_not_have_counts_through_the_show(conn):
    name = "Example Show S2 - 14"
    assert _anime_pack(conn, [(2, 2)], [name], "standard") == ({name: [(2, 2)]}, {})


def test_a_special_beside_a_seasons_pack_takes_no_episode_from_it(conn) -> None:
    season = [(2, n) for n in range(1, 14)]
    names = [f"Example Show S2 - {n:02}" for n in range(1, 14)]
    special = "Example Show S2 OVA - 01"

    chosen, flagged = _anime_pack(conn, season, [*names, special])

    assert chosen == {name: [place] for name, place in zip(names, season, strict=True)}
    assert flagged == {special: Reason.NOT_IN_GRAB}


@pytest.mark.parametrize("name", ["Example Show S2 OVA - 01", "Example Show S2 Specials - 01"])
def test_a_special_is_never_taken_for_the_one_episode_grabbed(conn, name) -> None:
    assert _anime_pack(conn, [(2, 1)], [name]) == ({}, {name: Reason.NOT_IN_GRAB})


def test_a_second_cours_files_counted_through_the_show_are_filed(conn) -> None:
    names = ["Example Show S2 2nd Cour - 14", "Example Show S2 2nd Cour - 15"]
    chosen, _ = _anime_pack(conn, [(2, 2), (2, 3)], names)
    assert chosen == {names[0]: [(2, 2)], names[1]: [(2, 3)]}


# === Files named by the day they aired ===

DATED = "Made.Up.Tonight.2026.12.01{}.1080p.WEB-DL-GRP"
#: Two aired on the first, and one on the second.
NIGHTS = {
    (1, 1): Told("Ada Example", "2026-12-01"),
    (1, 2): Told("Bob Someone", "2026-12-01"),
    (1, 3): Told("Cleo Other", "2026-12-02"),
}


@pytest.mark.parametrize(
    ("release", "places", "file", "chosen", "reason"),
    [
        (DATED.format(".Bob.Someone"), [2], DATED.format(".Bob.Someone"), {101}, None),
        # The release said which of that day's two it is, and the file says no other.
        (DATED.format(".Bob.Someone"), [2], DATED.format(""), {101}, None),
        (DATED.format(".Bob.Someone"), [2], DATED.format(".Ada.Example"), None, Reason.NOT_IN_GRAB),
        (DATED.format(".Bob.Someone"), [2], "Made.Up.Tonight.2026.12.09", None, Reason.NOT_IN_GRAB),
        (DATED.format(".Bob.Someone"), [2], "abc123", {101}, None),
        ("Made.Up.Tonight.S01.1080p-GRP", [1, 2, 3], "Made.Up.Tonight.2026.12.02", {102}, None),
        ("Made.Up.Tonight.S01.1080p-GRP", [1, 2, 3], DATED.format(""), None, Reason.AMBIGUOUS),
        # Of a pack only one episode is wanted: the file may be the other one of that day.
        ("Made.Up.Tonight.S01.1080p-GRP", [2], DATED.format(""), None, Reason.AMBIGUOUS),
        ("Made.Up.Tonight.S01.1080p-GRP", [2], "Made.Up.Tonight.2026.12.02", None,
         Reason.NOT_IN_GRAB),
        # A numbered release whose file holds the day it was made, when nothing aired.
        ("Made.Up.Tonight.S01E03.1080p-GRP", [3], "Made.Up.Tonight.2027.03.05", {102}, None),
    ],
)  # fmt: skip
def test_a_file_named_by_its_day_is_that_days_episode_or_held(
    release, places, file, chosen, reason
):
    grab = replace(_tv(release, tuple(Episode(99 + n, 1, n) for n in places)), told=NIGHTS)
    taken, flagged = _summary(select_files([_file(f"{file}.mkv")], grab, read=_reader({})))
    assert {i for ids in taken.values() for i in ids} == (chosen or set())
    assert list(flagged.values()) == ([reason] if reason else [])


def test_a_file_of_a_release_a_title_moved_to_the_night_beside_it_goes_with_it():
    """The release says it is the night after's; its file says the same day and no more."""
    nights = {
        (1, 1): Told("Ada Example", "2026-12-01"),
        (1, 2): Told("Bob Someone", "2026-12-02"),
    }
    grab = replace(_tv(DATED.format(".Bob.Someone"), (Episode(101, 1, 2),)), told=nights)

    def taken(name):
        return set(_summary(select_files([_file(name)], grab, read=_reader({})))[0].values())

    assert taken(DATED.format(".Bob.Someone") + ".mkv") == {(101,)}
    assert taken(DATED.format("") + ".mkv") == {(101,)}
    assert taken(DATED.format(".Ada.Example") + ".mkv") == set()
    assert taken(DATED.format(".Part.2") + ".mkv") == set()


def test_a_file_a_day_off_is_that_episodes_only_for_a_show_that_is_not_daily():
    weekly = {(1, n): Told(None, day) for n, day in ((1, "2026-12-09"), (2, "2026-12-02"))}
    grab = replace(_tv("Made.Up.Tonight.S01.1080p-GRP", (Episode(101, 1, 2),)), told=weekly)
    for by_date, chosen in ((False, 1), (True, 0)):
        files = [_file("Made.Up.Tonight.2026.12.01.mkv")]
        found = select_files(
            files, replace(grab, by_date=by_date, episodes=(*grab.episodes, Episode(102, 1, 1))),
            read=_reader({}),
        )  # fmt: skip
        assert len(found.chosen) == chosen


def test_a_grab_carries_what_aired_when_in_its_show(conn):
    series = store.add_series(conn, tmdb_id=1, title="Made Up Tonight", now=NOW)
    late = store.add_episode(
        conn, series, 1, 1, air_date_utc="2026-12-02T04:35:00+00:00", aired_on="2026-12-01"
    )
    store.add_episode(conn, series, 1, 2, air_date_utc="2026-12-02")
    state.begin_grab(
        conn, tracking_id="aaa", release_title=DATED.format(""), episode_ids=[late],
        kind="tv", title_id=series, origin="press", now=NOW,
    )  # fmt: skip
    match = select.find_grab(conn, _job("aaa"))
    told = {place: (t.aired, t.sure) for place, t in match.told.items()}
    assert told == {(1, 1): ("2026-12-01", True), (1, 2): ("2026-12-02", False)}
    assert not (match.by_date or match.daily)
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, '1')", (f"posted_by_date:{series}",)
    )
    match = select.find_grab(conn, _job("aaa"))
    assert match.by_date and match.daily


def test_a_pack_whose_arc_starts_its_numbers_again_files_nothing(conn) -> None:
    season = [(2, n) for n in range(1, 14)]
    names = [f"Example Show S2 Subtitle Arc - {n:02}" for n in range(1, 4)]

    assert _anime_pack(conn, season, names) == ({}, dict.fromkeys(names, Reason.AMBIGUOUS))
