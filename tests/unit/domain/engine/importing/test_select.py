"""A finished job matched to its grab, and the files it holds mapped to episodes or a movie."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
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


def _eps(*places, **numbers):
    return tuple(
        Episode(id=100 + n, season=s, number=e, **numbers.get(f"e{n}", {}))
        for n, (s, e) in enumerate(places)
    )


def _tv(release, episodes, series_type="standard"):
    return GrabMatch(1, "tv", 5, release, "completed", episodes=episodes, series_type=series_type)


def _file(relative, size=1000):
    return VideoFile(JOB / relative, relative, size)


def _reader(runtimes):
    return lambda path: runtimes.get(path.name, FULL)


def _summary(selection):
    return (
        {c.file.relative: c.episode_ids or c.movie_id for c in selection.chosen},
        {f.file.relative: f.reason for f in selection.flagged},
        {s.file.relative: s.reason for s in selection.skipped},
    )


def test_one_episode_takes_its_main_file_whatever_its_name_and_skips_the_sample():
    files = [_file("a8f3k2.mkv", 900), _file("Sample/a8f3k2-sample.mkv", 20)]
    selection = select_files(
        files,
        _tv("Example.Show.S01E04.1080p-GRP", _eps((1, 4))),
        runtime_min=45,
        read=_reader({"a8f3k2-sample.mkv": SHORT}),
    )
    assert _summary(selection) == (
        {"a8f3k2.mkv": (100,)},
        {},
        {"Sample/a8f3k2-sample.mkv": Reason.SAMPLE},
    )


def test_the_only_file_is_flagged_when_its_name_says_another_episode():
    selection = select_files(
        [_file("Example.Show.S01E05.mkv")],
        _tv("Example.Show.S01E04.1080p-GRP", _eps((1, 4))),
        read=_reader({}),
    )
    assert _summary(selection) == ({}, {"Example.Show.S01E05.mkv": Reason.NOT_IN_GRAB}, {})


def test_one_episode_with_several_files_takes_the_largest_whatever_its_name_and_flags_the_rest():
    selection = select_files(
        [_file("a8f3k2.mkv", 900), _file("b7d1q9.mkv", 300), _file("Example.Show.S01E04.mkv", 100)],
        _tv("Example.Show.S01E04.1080p-GRP", _eps((1, 4))),
        read=_reader({}),
    )
    assert _summary(selection) == (
        {"a8f3k2.mkv": (100,)},
        {"b7d1q9.mkv": Reason.NOT_MAIN, "Example.Show.S01E04.mkv": Reason.NOT_MAIN},
        {},
    )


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


def test_a_file_is_not_taken_for_a_sample_when_the_runtime_is_not_known():
    selection = select_files(
        [_file("a8f3k2.mkv")],
        _tv("Example.Show.S01E04-GRP", _eps((1, 4))),
        runtime_min=None,
        read=_reader({"a8f3k2.mkv": SHORT}),
    )
    assert _summary(selection) == ({"a8f3k2.mkv": (100,)}, {}, {})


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
        _tv(f"Example.Show.S01E04.{quality}.WEB-DL.x264-GRP", _eps((1, 4))),
        runtime_min=45,
        read=lambda _path: None,
    )
    assert bool(selection.chosen) is not sample


def test_a_file_that_could_not_be_checked_never_sets_a_bad_one_aside():
    def read(path):
        if path.name == "bad.mkv":
            raise NotAVideo(path)

    files = [_file("bad.mkv", 900), _file("unchecked.mkv", 850)]
    selection = select_files(files, _tv("Example.Show.S01E04.1080p-GRP", _eps((1, 4))), read=read)
    assert selection.chosen == ()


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
    assert _summary(selection) == ({}, {"x9y8z7.mkv": Reason.UNPARSED}, {})


def test_a_season_pack_maps_each_file_by_its_own_name():
    episodes = _eps((1, 1), (1, 2), (1, 3), (1, 4))
    files = [
        _file("Example.Show.S01E01.mkv"),
        _file("Example.Show.S01E02E03.mkv"),
        _file("Example.Show.S01E04.mkv"),
        _file("Example.Show.S02E01.mkv"),
        _file("Example.Show.Recap.mkv"),
        _file("Example.Show.S01E04.Extended.mkv"),
    ]
    selection = select_files(files, _tv("Example.Show.S01.1080p-GRP", episodes), read=_reader({}))
    assert _summary(selection) == (
        {"Example.Show.S01E01.mkv": (100,), "Example.Show.S01E02E03.mkv": (101, 102)},
        {
            "Example.Show.S02E01.mkv": Reason.NOT_IN_GRAB,
            "Example.Show.Recap.mkv": Reason.UNPARSED,
            "Example.Show.S01E04.mkv": Reason.SAME_EPISODE,
            "Example.Show.S01E04.Extended.mkv": Reason.SAME_EPISODE,
        },
        {},
    )


def test_a_season_pack_with_one_file_is_not_spread_over_the_season():
    selection = select_files(
        [_file("q1w2e3.mkv")],
        _tv("Example.Show.S01.1080p-GRP", _eps((1, 1), (1, 2), (1, 3))),
        read=_reader({}),
    )
    assert _summary(selection) == ({}, {"q1w2e3.mkv": Reason.UNPARSED}, {})


def test_a_pack_for_one_wanted_episode_takes_only_the_file_named_for_it():
    files = [_file("Example.Show.S01E01.mkv", 2000), _file("Example.Show.S01E02.mkv", 900)]
    selection = select_files(
        files, _tv("Example.Show.S01.1080p-GRP", _eps((1, 2))), read=_reader({})
    )
    assert _summary(selection)[:2] == (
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


def test_a_file_whose_runtime_cannot_be_read_is_flagged_not_imported():
    selection = select_files(
        [_file("a8f3k2.mkv")],
        _tv("Example.Show.S01E04-GRP", _eps((1, 4))),
        runtime_min=45,
        read=_reader({"a8f3k2.mkv": None}),
    )
    assert _summary(selection) == ({}, {"a8f3k2.mkv": Reason.UNKNOWN_RUNTIME}, {})


def test_a_movie_takes_its_largest_file_and_leaves_extras_and_other_files():
    grab = GrabMatch(2, "movie", 9, "Example.Film.2020.1080p-GRP", "completed", movie_id=9)
    files = [
        _file("bonus.mkv", 800),
        _file("Example.Film.2020.mkv", 9000),
        _file("Featurettes/Making.Of.mkv", 500),
        _file("Example.Film.2020-trailer.mkv", 100),
    ]
    selection = select_files(files, grab, runtime_min=110, read=_reader({}))
    assert _summary(selection) == (
        {"Example.Film.2020.mkv": 9},
        {"bonus.mkv": Reason.NOT_MAIN},
        {
            "Featurettes/Making.Of.mkv": Reason.EXTRA,
            "Example.Film.2020-trailer.mkv": Reason.EXTRA,
        },
    )


def test_a_movie_whose_largest_file_has_no_runtime_takes_no_smaller_one():
    grab = GrabMatch(2, "movie", 9, "Example.Film.2020-GRP", "completed", movie_id=9)
    files = [_file("main.mkv", 9000), _file("other.mkv", 800)]
    selection = select_files(files, grab, runtime_min=110, read=_reader({"main.mkv": None}))
    assert selection.chosen == ()
    assert _summary(selection)[1] == {
        "main.mkv": Reason.UNKNOWN_RUNTIME,
        "other.mkv": Reason.NOT_MAIN,
    }


def test_when_nothing_is_chosen_the_samples_are_flagged_for_a_person():
    selection = select_files(
        [_file("a8f3k2.mkv")],
        _tv("Example.Show.S01E04-GRP", _eps((1, 4))),
        runtime_min=22,
        read=_reader({"a8f3k2.mkv": SHORT}),
    )
    assert _summary(selection) == ({}, {"a8f3k2.mkv": Reason.SAMPLE}, {})


@pytest.mark.parametrize(
    "relative",
    [
        "sample/a8f3k2.mkv",
        "SAMPLES/a8f3k2.mkv",
        "Sample.mkv",
        "a8f3k2-SAMPLE.mkv",
        "Example.Film.2020.sample.mkv",
    ],
)
def test_a_sample_is_told_by_its_name_when_no_runtime_is_known(relative):
    grab = GrabMatch(2, "movie", 9, "Example.Film.2020-GRP", "completed", movie_id=9)
    files = [_file("Example.Film.2020.mkv", 20000), _file(relative, 9000)]
    selection = select_files(files, grab, runtime_min=None, read=_reader({}))
    assert _summary(selection)[0] == {"Example.Film.2020.mkv": 9}
    assert _summary(selection)[2] == {relative: Reason.SAMPLE}


@pytest.mark.parametrize(
    "relative",
    ["grp-the-interview.mkv", "grp-the.big-short.mkv", "movie-scene.mkv", "Other/movie.mkv"],
)
def test_a_film_named_like_an_extra_is_taken_unless_a_far_larger_video_is_beside_it(relative):
    grab = GrabMatch(2, "movie", 9, "Example.Film.2020-GRP", "completed", movie_id=9)
    alone = select_files([_file(relative, 9000), _file("b.mkv", 20)], grab, read=_reader({}))
    assert _summary(alone)[0] == {relative: 9}
    beside = select_files([_file(relative, 9000), _file("b.mkv", 19000)], grab, read=_reader({}))
    assert _summary(beside)[0] == {"b.mkv": 9}
    assert _summary(beside)[2] == {relative: Reason.EXTRA}
    # One of about its size may be the film: it is left for a person, not passed over.
    even = select_files([_file(relative, 9000), _file("b.mkv", 9001)], grab, read=_reader({}))
    assert _summary(even)[1] == {relative: Reason.NOT_MAIN}


@pytest.mark.parametrize("relative", ["The.Sampler.2020.mkv", "sampler/The.Sampler.2020.mkv"])
def test_a_title_that_merely_holds_the_word_is_not_taken_for_a_sample(relative):
    grab = GrabMatch(2, "movie", 9, "The.Sampler.2020-GRP", "completed", movie_id=9)
    selection = select_files([_file(relative, 9000)], grab, runtime_min=None, read=_reader({}))
    assert _summary(selection)[0] == {relative: 9}


@pytest.mark.parametrize(
    "name", ["Sample.mkv", "Example.Film.2020-sample.mkv", "sample/Example.mkv"]
)
def test_the_only_video_is_kept_whatever_its_name(name):
    grab = GrabMatch(2, "movie", 9, "Example.Film.2020-GRP", "completed", movie_id=9)
    selection = select_files([_file(name, 9000)], grab, runtime_min=None, read=_reader({}))
    assert _summary(selection)[0] == {name: 9}


FILM = "Example.Film.2020.1080p.BluRay-GRP"


def _film(release=FILM):
    return GrabMatch(2, "movie", 9, release, "completed", movie_id=9)


@pytest.mark.parametrize(
    ("files", "runtimes"),
    [
        (["film.cd1.avi", "film.cd2.avi"], {}),
        (["CD1/aaa.mkv", "CD2/bbb.mkv"], {}),
        (["Film.Part.1.mkv", "Film.Part.2.mkv"], {}),
        (["Example.Film.2020.part2.mkv"], {}),
        # One part is bad: the other is still only a part.
        (["film-cd1.mkv", "film-cd2.mkv"], {"film-cd1.mkv": "bad"}),
        (["film.pt1.mkv", "film.pt2.mkv"], {"film.pt2.mkv": SHORT}),
        (["film.1of2.avi", "film.2of2.avi"], {}),
        (["film 2 of 2.avi"], {}),
        (["film.cd01.avi", "film.cd02.avi"], {}),
        (["film.part.one.mkv", "film.part.two.mkv"], {}),
        (["film-a.mkv", "film-b.mkv"], {}),
    ],
)
def test_a_part_of_a_split_film_is_never_taken_for_the_whole(files, runtimes):
    def read(path):
        if runtimes.get(path.name) == "bad":
            raise NotAVideo(path)
        return runtimes.get(path.name, FULL)

    selection = select_files(
        [_file(f, 1000 - n) for n, f in enumerate(files)], _film(), runtime_min=100, read=read
    )
    assert selection.chosen == ()
    assert Reason.PART in _summary(selection)[1].values()


@pytest.mark.parametrize(
    "release",
    ["Example.Film.Part.2.2020.1080p-GRP", "Example.Film.Part.Two.2020-GRP", "Film.Part.II-GRP"],
)
def test_a_film_whose_title_holds_a_part_number_is_taken(release):
    selection = select_files([_file("Example.Film.Part.2.mkv")], _film(release), read=_reader({}))
    assert _summary(selection)[0] == {"Example.Film.Part.2.mkv": 9}


def test_a_language_before_the_channel_count_is_no_part_number():
    name = "Example.Film.2020.PT.5.1.mkv"
    assert _summary(select_files([_file(name)], _film(), read=_reader({})))[0] == {name: 9}


@pytest.mark.parametrize(
    ("grab", "files", "taken"),
    [
        (
            _tv("Show.S01E01-GRP", (Episode(id=1, season=1, number=1),)),
            {"Show.S01E01.mkv": 1000, "Show.S01E01.duplicate1.mkv": 1001},
            "Show.S01E01.duplicate1.mkv",
        ),
        (
            _tv("Show.S01-GRP", (Episode(1, 1, 1), Episode(2, 1, 2))),
            {"Show.S01E01.mkv": 1000, "Show.S01E01.duplicate1.mkv": 1000, "Show.S01E02.mkv": 990},
            "Show.S01E01.mkv",
        ),
        (
            _tv("Show.S01-GRP", (Episode(1, 1, 1), Episode(2, 1, 2))),
            {"Show.S01E01.mkv": 1000, "Show.S01E01.PROPER.mkv": 990, "Show.S01E02.mkv": 1000},
            "Show.S01E01.PROPER.mkv",
        ),
        (
            _film(),
            {"Example.Film.mkv": 1000, "Example.Film.duplicate1.mkv": 999},
            "Example.Film.mkv",
        ),
    ],
)
def test_of_a_file_twice_in_one_download_the_best_is_taken_and_the_other_marked_a_copy(
    grab, files, taken
):
    selection = select_files(
        [_file(name, size) for name, size in files.items()], grab, read=_reader({})
    )
    chosen, flagged, _ = _summary(selection)
    assert taken in chosen
    copies = {name for name in files if name.startswith(taken.split(".")[0]) and name not in chosen}
    assert {name for name, why in flagged.items() if why is Reason.DUPLICATE} == copies
    assert not set(flagged) - copies


@pytest.mark.parametrize(
    "other",
    [
        # Another name and another size: it may be something else.
        ("Show.S01E01.Making.Of.mkv", 100),
        ("Show.S01E01.Extended.mkv", 999),
        # Half of a split episode is no copy of the other half.
        ("Show.S01E01.cd2.mkv", 999),
    ],
)
def test_what_may_not_be_the_same_video_is_no_copy(other):
    main = ("Show.S01E01.cd1.mkv" if "cd2" in other[0] else "Show.S01E01.mkv", 1000)
    grab = _tv("Show.S01E01-GRP", (Episode(id=1, season=1, number=1),))
    selection = select_files([_file(*main), _file(*other)], grab, read=_reader({}))
    assert Reason.DUPLICATE not in _summary(selection)[1].values()
    assert other[0] in _summary(selection)[1]


@pytest.mark.parametrize(
    ("files", "runtimes"),
    [
        # Not halves: one runs far longer than the other.
        ({"film-a.mkv": 1000, "film-b.mkv": 900}, {"film-b.mkv": 900.0}),
        ({"Film.2020.720p-PTV.mkv": 1000}, {}),
    ],
)
def test_a_letter_that_marks_no_half_leaves_the_film_whole(files, runtimes):
    selection = select_files(
        [_file(name, size) for name, size in files.items()],
        _film(),
        runtime_min=45,
        read=_reader(runtimes),
    )
    assert list(_summary(selection)[0]) == [next(iter(files))]


@pytest.mark.parametrize(
    ("name", "release", "titles"),
    [
        ("Friday.Film.Part.4.mkv", "Friday.Film.Part.IV.1984-GRP", ()),
        ("Film.Part.14.mkv", "Film.Part.XIV-GRP", ()),
        ("Film.Part.2.mkv", "Film.2.2020-GRP", ("Film", "The Film: Part Two")),
    ],
)
def test_a_part_number_of_the_films_own_name_is_no_split(name, release, titles):
    grab = GrabMatch(2, "movie", 9, release, "completed", movie_id=9, titles=titles)
    assert _summary(select_files([_file(name)], grab, read=_reader({})))[0] == {name: 9}


def test_a_film_is_matched_with_every_name_it_is_known_by(conn):
    movie = store.add_movie(conn, tmdb_id=9, title="Example Film", now=NOW)
    conn.execute(
        "INSERT INTO engine_title_aliases (kind, title_id, alias, alias_normalised, source)"
        " VALUES ('movie', ?, 'Example Film Part II', 'examplefilmpartii', 'tmdb')",
        (movie,),
    )
    conn.commit()
    state.begin_grab(
        conn, tracking_id="m1", kind="movie", title_id=movie, release_title="Example.Film-GRP",
        origin="press", now=NOW, movie_id=movie,
    )  # fmt: skip
    titles = select.find_grab(conn, _job("m1")).titles
    assert set(titles) == {"Example Film", "Example Film Part II"}


@pytest.mark.parametrize(
    ("other", "taken"),
    [
        ("Show.S01E02.duplicate1.mkv", "Show.S01E02.mkv"),
        ("Show.S01E02.PROPER.mkv", "Show.S01E02.PROPER.mkv"),
    ],
)
@pytest.mark.parametrize("pack", [False, True], ids=["one episode", "a pack"])
def test_of_one_name_in_two_sizes_the_later_posting_is_taken_and_neither_is_a_copy(
    other, taken, pack
):
    files = [_file("Show.S01E02.mkv", 1000), _file(other, 900)]
    episodes = (Episode(2, 1, 2), *((Episode(1, 1, 1),) if pack else ()))
    chosen, flagged, _ = _summary(select_files(files, _tv("Show", episodes), read=_reader({})))
    assert chosen == {taken: (2,)}
    assert list(flagged.values()) == [Reason.NOT_MAIN]


def test_a_later_posting_nothing_shows_to_be_a_video_does_not_pass_over_a_good_file():
    """A good file is not given up for one ffmpeg could not read."""
    files = [_file("Film.mkv", 1000), _file("Film.PROPER.mkv", 1000)]
    read = _reader({"Film.PROPER.mkv": None})
    assert _summary(select_files(files, _film(), read=read))[0] == {"Film.mkv": 9}


@pytest.mark.parametrize(
    ("files", "titles", "runtime"),
    [
        (["Example.Film.Part.Two.1of2.mkv"], ("Example Film: Part Two",), 45),
        (["Example.Film.Part.Two.2of2.mkv"], ("Example Film: Part Two",), 45),
        (["Example.Film.Part.Two.Part.2.mkv"], ("Example Film: Part Two",), 45),
        # As long as half the film, or of no known length to compare with.
        (["Example.Film.Part.One.2020.mkv"], (), 100),
        (["Example.Film.Part.One.2020.mkv"], (), None),
        (["Example.Film.2020.Part.One.mkv"], (), 45),
        # No name tells these two apart from parts, but neither runs as long as the film.
        (["xq1.mkv", "xq2.mkv"], (), 90),
    ],
)
def test_what_may_be_a_part_is_never_taken_for_the_film(files, titles, runtime):
    grab = GrabMatch(2, "movie", 9, "Example.Film.2020-GRP", "completed", movie_id=9, titles=titles)
    found = [_file(f, 1000 - n) for n, f in enumerate(files)]
    assert select_files(found, grab, runtime_min=runtime, read=_reader({})).chosen == ()


@pytest.mark.parametrize("name", ["Example.Film.Part.One.2020.mkv", "Example.Film.pt.1.(2020).mkv"])
def test_a_part_number_before_the_year_is_the_films_when_the_file_is_as_long_as_it(name):
    selection = select_files([_file(name)], _film(), runtime_min=50, read=_reader({}))
    assert _summary(selection)[0] == {name: 9}


def test_two_halves_named_a_and_b_of_different_lengths_are_not_the_film():
    files = [_file("film-a.mkv", 1000), _file("film-b.mkv", 600)]
    read = _reader({"film-b.mkv": 1500.0})
    assert select_files(files, _film(), runtime_min=70, read=read).chosen == ()


@pytest.mark.parametrize(
    ("name", "runtime", "whole"),
    [
        ("Show.S01E01.cd1.mkv", 45, False),
        ("Show.S01E01.1080p.Part.2.mkv", None, False),
        ("Show.S01E01.Part.2.mkv", 90, False),
        ("Show.S01E01.The.Siege.Part.2.1080p.mkv", 60, True),
    ],
)
def test_one_part_of_an_episode_is_not_the_episode_but_its_title_may_number_one(
    name, runtime, whole
):
    grab = _tv("Show.S01E01-GRP", (Episode(1, 1, 1),))
    selection = select_files([_file(name)], grab, runtime_min=runtime, read=_reader({}))
    assert bool(selection.chosen) is whole


def test_two_halves_of_no_known_runtime_are_told_by_their_size():
    files = [_file("film-a.mkv", 1000), _file("film-b.mkv", 900)]
    selection = select_files(files, _film(), read=lambda _path: None)
    assert selection.chosen == () and Reason.PART in _summary(selection)[1].values()
