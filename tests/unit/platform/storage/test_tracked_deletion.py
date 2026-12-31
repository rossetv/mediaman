"""Tests for deleting an item's tracked files and the folders they leave empty."""

from __future__ import annotations

import os
from contextlib import contextmanager

import pytest

from mediaman.platform.storage import (
    DeletionRefused,
    delete_tracked_files,
    mounts,
    path_on_delete_root_device,
    path_within_delete_roots,
    remove_empty_folders,
)
from mediaman.platform.storage.deletion import paths_deletable
from tests.helpers.mountinfo import container_mounts

#: A bind mount of another host folder inside the root; it reports the root's device id.
_OTHER_MOUNT = "31 20 0:52 /Volumes/Disk2/Movies {base}/tv/Movies rw - virtiofs share rw"


def _write(path, size=10):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def _tracked(*paths):
    return [{"path": str(p), "size": p.stat().st_size if p.exists() else 0} for p in paths]


def _up_to(result, folder):
    return {path: str(folder) for path in result.removed}


def test_untracked_episode_and_its_season_folder_are_kept(tmp_path):
    root = tmp_path / "tv"
    season = root / "Show" / "Season 01"
    e1 = _write(season / "Show S01E01.mkv")
    e2 = _write(season / "Show S01E02.mkv")
    untracked = _write(season / "Show S01E03.mkv")

    result = delete_tracked_files(_tracked(e1, e2), allowed_roots=[str(root)])
    removed_folders = remove_empty_folders(
        result.removed, allowed_roots=[str(root)], boundaries=_up_to(result, root / "Show")
    )

    assert not e1.exists() and not e2.exists()
    assert untracked.exists()
    assert season.is_dir()
    assert removed_folders == []


def test_sidecars_of_a_tracked_film_go_but_a_stem_prefix_film_keeps_its_own(tmp_path):
    root = tmp_path / "movies"
    folder = root / "Alien"
    film = _write(folder / "Alien.mkv")
    sidecars = [
        _write(folder / "Alien.srt"),
        _write(folder / "Alien.en.srt"),
        _write(folder / "Alien.pt-BR.forced.ass"),
        _write(folder / "Alien.zh-Hans.srt"),
        _write(folder / "Alien.ger.sdh.srt"),
        _write(folder / "Alien.nfo"),
    ]
    kept = [
        _write(folder / "Alien.Resurrection.en.srt"),
        _write(folder / "Alien.Two.mkv"),
        _write(folder / "Alien.Two.srt"),
    ]

    result = delete_tracked_files(_tracked(film), allowed_roots=[str(root)])

    assert not film.exists()
    assert all(not s.exists() for s in sidecars)
    assert all(k.exists() for k in kept)
    assert sorted(result.removed) == sorted(str(p) for p in [film, *sidecars])


def test_a_sidecar_another_item_tracks_is_kept(tmp_path):
    root = tmp_path / "movies"
    film = _write(root / "Film" / "Film.mkv")
    shared = _write(root / "Film" / "Film.en.srt")

    delete_tracked_files(_tracked(film), allowed_roots=[str(root)], protected_paths={str(shared)})

    assert shared.exists()


def test_a_folder_left_with_only_artwork_goes_and_a_busy_parent_stays(tmp_path):
    root = tmp_path / "tv"
    show = root / "Show"
    season = show / "Season 02"
    episode = _write(season / "Show S02E01.mkv")
    _write(season / "poster.jpg")
    _write(season / "tvshow.nfo")
    kept = _write(show / "Season 01" / "Show S01E01.mkv")

    result = delete_tracked_files(_tracked(episode), allowed_roots=[str(root)])
    removed_folders = remove_empty_folders(
        result.removed, allowed_roots=[str(root)], boundaries=_up_to(result, show)
    )

    assert removed_folders == [str(season)]
    assert not season.exists()
    assert show.is_dir() and kept.exists()


def test_a_folder_with_non_artwork_left_is_kept(tmp_path):
    root = tmp_path / "movies"
    film = _write(root / "Film" / "Film.mkv")
    _write(root / "Film" / "poster.jpg")
    notes = _write(root / "Film" / "notes.txt")

    result = delete_tracked_files(_tracked(film), allowed_roots=[str(root)])

    boundaries = _up_to(result, root / "Film")
    assert (
        remove_empty_folders(result.removed, allowed_roots=[str(root)], boundaries=boundaries) == []
    )
    assert notes.exists() and (root / "Film" / "poster.jpg").exists()


def test_emptied_folders_walk_up_but_stop_below_the_root(tmp_path):
    root = tmp_path / "tv"
    episode = _write(root / "Show" / "Season 01" / "e01.mkv")
    _write(root / "Show" / "fanart.jpg")
    _write(root / "Show" / "season01-poster.png")

    result = delete_tracked_files(_tracked(episode), allowed_roots=[str(root)])
    removed_folders = remove_empty_folders(
        result.removed, allowed_roots=[str(root)], boundaries=_up_to(result, root / "Show")
    )

    assert removed_folders == [str(root / "Show" / "Season 01"), str(root / "Show")]
    assert root.is_dir()


def test_a_missing_tracked_file_is_reported_and_not_counted(tmp_path):
    root = tmp_path / "tv"
    present = _write(root / "Show" / "e01.mkv", size=100)
    missing = root / "Show" / "e02.mkv"

    result = delete_tracked_files(
        [{"path": str(present), "size": 100}, {"path": str(missing), "size": 5000}],
        allowed_roots=[str(root)],
    )

    assert result.removed == [str(present)]
    assert result.not_found == [str(missing)]
    assert result.bytes_freed == 100


def test_the_sidecars_of_an_already_removed_video_are_swept_when_named(tmp_path):
    root = tmp_path / "movies"
    video = root / "Film" / "Film.mkv"
    sidecar = _write(root / "Film" / "Film.en.srt", size=7)
    other = root / "Other" / "Other.mkv"
    other_sidecar = _write(root / "Other" / "Other.en.srt")

    result = delete_tracked_files(
        [{"path": str(video), "size": 100}, {"path": str(other), "size": 100}],
        allowed_roots=[str(root)],
        sweep_sidecars_of={str(video)},
    )

    assert not sidecar.exists()
    assert result.removed == [str(sidecar)]
    assert result.bytes_freed == 7
    assert other_sidecar.exists()


def test_a_swept_video_under_a_dropped_mount_is_reported_failed(tmp_path):
    root = _write(tmp_path / "media" / "local" / "Other.mkv").parent.parent
    (root / "nas").mkdir()
    video = root / "nas" / "Film" / "Film.mkv"

    result = delete_tracked_files(
        [{"path": str(video), "size": 100}],
        allowed_roots=[str(root)],
        sweep_sidecars_of={str(video)},
    )

    assert [path for path, _ in result.failed] == [str(video)]


def test_a_swept_video_whose_folder_is_missing_names_the_empty_folder_above_it(tmp_path):
    root = _write(tmp_path / "tv" / "Other" / "o.mkv").parent.parent
    (root / "Show").mkdir()
    video = root / "Show" / "Season 1" / "e01.mkv"

    result = delete_tracked_files(
        [{"path": str(video), "size": 100}],
        allowed_roots=[str(root)],
        sweep_sidecars_of={str(video)},
    )

    [(path, reason)] = result.failed
    assert path == str(video)
    # Named on its own, not only as the start of the missing folder's path.
    assert str(root / "Show") in reason.replace(str(video.parent), "")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores folder permissions")
def test_a_swept_video_whose_folder_cannot_be_listed_is_reported_failed(tmp_path):
    root = tmp_path / "movies"
    _write(root / "Film" / "Film.en.srt")
    video = root / "Film" / "Film.mkv"
    video.parent.chmod(0o311)
    try:
        result = delete_tracked_files(
            [{"path": str(video), "size": 100}],
            allowed_roots=[str(root)],
            sweep_sidecars_of={str(video)},
        )
    finally:
        video.parent.chmod(0o755)

    assert [path for path, _ in result.failed] == [str(video)]


def test_a_swept_video_whose_folder_holds_no_sidecars_is_not_failed(tmp_path):
    root = tmp_path / "movies"
    video = root / "Film" / "Film.mkv"
    _write(root / "Film" / "poster.jpg")

    result = delete_tracked_files(
        [{"path": str(video), "size": 100}],
        allowed_roots=[str(root)],
        sweep_sidecars_of={str(video)},
    )

    assert result.failed == []
    assert result.removed == []


def test_a_tracked_file_outside_the_roots_is_refused_before_anything_is_removed(tmp_path):
    root = tmp_path / "tv"
    inside = _write(root / "Show" / "e01.mkv")
    outside = _write(tmp_path / "elsewhere" / "e02.mkv")

    with pytest.raises(DeletionRefused):
        delete_tracked_files(_tracked(inside, outside), allowed_roots=[str(root)])

    assert inside.exists() and outside.exists()


def test_a_symlinked_tracked_file_is_refused_and_its_target_kept(tmp_path):
    root = tmp_path / "movies"
    target = _write(root / "Real" / "Film.mkv")
    link = root / "Linked" / "Film.mkv"
    link.parent.mkdir(parents=True)
    os.symlink(target, link)

    with pytest.raises(DeletionRefused):
        delete_tracked_files(_tracked(link), allowed_roots=[str(root)])

    assert target.exists() and link.is_symlink()


def test_a_symlinked_sidecar_and_a_symlinked_folder_are_not_followed(tmp_path):
    root = tmp_path / "movies"
    elsewhere = _write(tmp_path / "elsewhere" / "subs.srt")
    film = _write(root / "Film" / "Film.mkv")
    os.symlink(elsewhere, root / "Film" / "Film.en.srt")
    linked_dir = root / "Film" / "extras"
    os.symlink(tmp_path / "elsewhere", linked_dir)

    result = delete_tracked_files(_tracked(film), allowed_roots=[str(root)])
    removed_folders = remove_empty_folders(
        result.removed, allowed_roots=[str(root)], boundaries=_up_to(result, root / "Film")
    )

    assert elsewhere.exists()
    assert (root / "Film" / "Film.en.srt").is_symlink()
    assert removed_folders == []
    assert linked_dir.is_symlink()


def test_a_folder_holding_a_symlinked_poster_is_kept(tmp_path):
    root = tmp_path / "movies"
    elsewhere = _write(tmp_path / "elsewhere" / "art.jpg")
    film = _write(root / "Film" / "Film.mkv")
    os.symlink(elsewhere, root / "Film" / "poster.jpg")

    result = delete_tracked_files(_tracked(film), allowed_roots=[str(root)])

    boundaries = _up_to(result, root / "Film")
    assert (
        remove_empty_folders(result.removed, allowed_roots=[str(root)], boundaries=boundaries) == []
    )
    assert (root / "Film" / "poster.jpg").is_symlink() and elsewhere.exists()


def test_a_folder_reached_through_a_symlinked_parent_is_not_removed(tmp_path):
    root = tmp_path / "movies"
    film = _write(root / "Real" / "Film.mkv")
    os.symlink(root / "Real", root / "Linked")

    result = delete_tracked_files(
        [{"path": str(root / "Linked" / "Film.mkv"), "size": 10}], allowed_roots=[str(root)]
    )

    assert not film.exists()
    boundaries = _up_to(result, root / "Real")
    assert (
        remove_empty_folders(result.removed, allowed_roots=[str(root)], boundaries=boundaries) == []
    )
    assert (root / "Real").is_dir()


def test_a_word_that_is_no_language_tag_does_not_make_a_sidecar(tmp_path):
    root = tmp_path / "movies"
    folder = root / "Alien"
    film = _write(folder / "Alien.mkv")
    other_film = _write(folder / "Alien.Two.mts")
    kept = [_write(folder / "Alien.Two.srt"), _write(folder / "Alien.the.nfo")]

    delete_tracked_files(_tracked(film), allowed_roots=[str(root)])

    assert not film.exists()
    assert other_film.exists()
    assert all(k.exists() for k in kept)


def test_a_sidecar_stays_while_another_file_with_its_stem_remains(tmp_path):
    root = tmp_path / "movies"
    film = _write(root / "Film" / "Film.mkv")
    other_cut = _write(root / "Film" / "Film.mp4")
    subtitles = _write(root / "Film" / "Film.en.srt")

    result = delete_tracked_files(_tracked(film), allowed_roots=[str(root)])

    assert result.removed == [str(film)]
    assert other_cut.exists() and subtitles.exists()


def test_a_protected_tracked_file_is_kept(tmp_path):
    root = tmp_path / "movies"
    film = _write(root / "Film" / "Film.mkv")
    shared = _write(root / "Film" / "Shared.mkv")

    result = delete_tracked_files(
        _tracked(film, shared), allowed_roots=[str(root)], protected_paths={str(shared)}
    )

    assert shared.exists() and not film.exists()
    assert result.removed == [str(film)]


def test_a_protected_file_reached_through_a_symlinked_folder_is_kept(tmp_path):
    root = tmp_path / "movies"
    shared = _write(root / "Real" / "Shared.mkv")
    os.symlink(root / "Real", root / "Linked")

    result = delete_tracked_files(
        [{"path": str(root / "Linked" / "Shared.mkv"), "size": 10}],
        allowed_roots=[str(root)],
        protected_paths={str(shared)},
    )

    assert shared.exists()
    assert result.removed == []


def test_a_tracked_file_on_another_device_is_refused_before_anything_is_removed(
    tmp_path, monkeypatch
):
    root = tmp_path / "tv"
    first = _write(root / "Show" / "e01.mkv")
    foreign = _write(root / "Show" / "e02.mkv")
    real_lstat = os.lstat

    def lstat_with_foreign_device(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if os.fspath(path) == str(foreign):
            fields = list(st)
            fields[2] = st.st_dev + 1
            return os.stat_result(fields)
        return st

    monkeypatch.setattr(os, "lstat", lstat_with_foreign_device)

    with pytest.raises(DeletionRefused):
        delete_tracked_files(_tracked(first, foreign), allowed_roots=[str(root)])

    assert first.exists() and foreign.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores folder permissions")
def test_a_file_that_cannot_be_unlinked_is_reported_and_the_rest_still_counted(tmp_path):
    root = tmp_path / "tv"
    removable = _write(root / "Show" / "e01.mkv", size=100)
    locked_folder = root / "Locked"
    stuck = _write(locked_folder / "e02.mkv")
    locked_folder.chmod(0o555)
    try:
        result = delete_tracked_files(_tracked(removable, stuck), allowed_roots=[str(root)])
    finally:
        locked_folder.chmod(0o755)

    assert result.removed == [str(removable)]
    assert result.bytes_freed == 100
    assert [path for path, _reason in result.failed] == [str(stuck)]
    assert stuck.exists()


def test_emptied_folders_are_not_removed_above_the_boundary(tmp_path):
    root = tmp_path / "data"
    film = _write(root / "movies" / "Film" / "Film.mkv")

    result = delete_tracked_files(_tracked(film), allowed_roots=[str(root)])
    removed_folders = remove_empty_folders(
        result.removed, allowed_roots=[str(root)], boundaries=_up_to(result, film.parent)
    )

    assert removed_folders == [str(film.parent)]
    assert (root / "movies").is_dir()


def test_a_configured_root_below_the_boundary_is_never_removed(tmp_path):
    outer = tmp_path / "x"
    movies = outer / "library" / "movies"
    film = _write(movies / "F" / "F.mkv")
    roots = [str(outer), str(movies)]

    result = delete_tracked_files(_tracked(film), allowed_roots=roots)
    removed_folders = remove_empty_folders(
        result.removed, allowed_roots=roots, boundaries=_up_to(result, outer / "library")
    )

    assert removed_folders == [str(movies / "F")]
    assert movies.is_dir()


@pytest.mark.parametrize("boundary", ["root", "outside", "missing"])
def test_a_boundary_that_is_not_below_a_root_removes_only_the_files_own_folder(tmp_path, boundary):
    root = tmp_path / "tv"
    episode = _write(root / "Show" / "Season 01" / "e01.mkv")
    _write(root / "Show" / "fanart.jpg")
    given = {"root": str(root), "outside": str(tmp_path / "elsewhere"), "missing": None}[boundary]
    boundaries = {} if given is None else {str(episode): given}

    result = delete_tracked_files(_tracked(episode), allowed_roots=[str(root)])
    removed_folders = remove_empty_folders(
        result.removed, allowed_roots=[str(root)], boundaries=boundaries
    )

    assert removed_folders == [str(root / "Show" / "Season 01")]
    assert (root / "Show" / "fanart.jpg").exists()


def test_a_tracked_file_in_a_bind_mount_inside_the_root_is_refused_though_the_device_id_is_one(
    tmp_path, monkeypatch
):
    base = container_mounts(monkeypatch, tmp_path, _OTHER_MOUNT)
    root = tmp_path / "tv"
    first = _write(root / "Show" / "e01.mkv")
    mounted = _write(root / "Movies" / "Film.mkv")
    assert os.path.realpath(root) == f"{base}/tv"

    with pytest.raises(DeletionRefused):
        delete_tracked_files(_tracked(first, mounted), allowed_roots=[str(root)])

    assert first.exists() and mounted.exists()
    assert not path_on_delete_root_device(str(mounted), [str(root)])
    assert path_on_delete_root_device(str(first), [str(root)])


def test_a_folder_walk_does_not_remove_a_bare_folder_that_is_a_mount_of_another_disk(
    tmp_path, monkeypatch
):
    container_mounts(monkeypatch, tmp_path, _OTHER_MOUNT)
    root = tmp_path / "tv"
    gone = root / "Movies" / "Film" / "Film.mkv"
    _write(gone.parent / "poster.jpg")
    _write(root / "Show" / "keep.mkv")

    removed = remove_empty_folders(
        [str(gone)], allowed_roots=[str(root)], boundaries={str(gone): str(root / "Movies")}
    )

    assert removed == []
    assert (gone.parent / "poster.jpg").exists()


@pytest.mark.parametrize(
    ("roots", "some_may"),
    [
        (["{base}/tv"], True),
        (["{base}/tv/Show", "{base}/tv"], True),
        (["{base}/tv", "{base}/not-there"], True),
        (["{base}/not-there"], True),
        (["{base}/tv", "/usr"], False),
        (["{base}/tv", "{base}/link-to-tv"], False),
        (["{base}/tv", "tv"], False),
        ([], False),
    ],
    ids=["one", "nested", "one missing", "missing", "forbidden", "a link", "relative", "none"],
)
def test_many_paths_judged_together_get_the_answers_each_gets_alone(
    tmp_path, monkeypatch, roots, some_may
):
    base = container_mounts(
        monkeypatch,
        tmp_path,
        _OTHER_MOUNT,
        "22 20 0:30 / {base}/tv/Show/bound.mkv rw - fuse.grpcfuse /other rw",
    )
    _write(tmp_path / "tv" / "Show" / "Season 01" / "e01.mkv")
    _write(tmp_path / "tv" / "Show" / "bound.mkv")
    _write(tmp_path / "tv" / "Movies" / "Film.mkv")
    _write(tmp_path / "elsewhere" / "e09.mkv")
    (tmp_path / "link-to-tv").symlink_to(tmp_path / "tv")
    (tmp_path / "tv" / "out").symlink_to(tmp_path / "elsewhere")
    (tmp_path / "tv" / "Show" / "in.mkv").symlink_to(tmp_path / "tv" / "Show" / "bound.mkv")
    (tmp_path / "tv" / "Show" / "out.mkv").symlink_to(tmp_path / "elsewhere" / "e09.mkv")
    (tmp_path / "tv" / "Show" / "dangling.mkv").symlink_to(tmp_path / "gone")
    allowed = [root.format(base=base) for root in roots]
    paths = [
        path.format(base=base)
        for path in (
            "{base}/tv",
            "{base}/tv/",
            "{base}/tv/Show",
            "{base}/tv/Show/",
            "{base}/tv/Show/.",
            "{base}/tv/Show/..",
            "{base}/tv/Show/Season 01/e01.mkv",
            "{base}//tv//Show/./Season 01/e01.mkv",
            "{base}/tv/Show/../../elsewhere/e09.mkv",
            "{base}/elsewhere/../tv/Show/Season 01/e01.mkv",
            "{base}/tv/Show/bound.mkv",
            "{base}/tv/Movies",
            "{base}/tv/Movies/Film.mkv",
            "{base}/tv/out/e09.mkv",
            "{base}/link-to-tv/Show/Season 01/e01.mkv",
            "{base}/tv/Show/in.mkv",
            "{base}/tv/Show/out.mkv",
            "{base}/tv/Show/dangling.mkv",
            "{base}/tv/Show/gone.mkv",
            "{base}/not-there/Show/e01.mkv",
            "{base}/tv-other/e01.mkv",
            "/{base}/tv/Show/Season 01/e01.mkv",
            "tv/Show/Season 01/e01.mkv",
            "/",
            "",
        )
    ]
    alone = {
        path: path_within_delete_roots(path, allowed) and path_on_delete_root_device(path, allowed)
        for path in paths
    }

    assert paths_deletable(paths, allowed) == alone
    assert set(alone.values()) == ({True, False} if some_may else {False})


def test_a_file_on_another_device_than_its_root_may_not_go_judged_alone_or_with_others(
    tmp_path, monkeypatch
):
    here, away = _write(tmp_path / "tv" / "e01.mkv"), _write(tmp_path / "tv" / "e02.mkv")
    real, moved = os.lstat, os.path.realpath(away)

    def lstat(path, **kwargs):
        found = real(path, **kwargs)
        if os.fspath(path) != moved:
            return found
        fields = list(found)
        fields[2] += 1  # st_dev
        return os.stat_result(fields)

    monkeypatch.setattr(os, "lstat", lstat)
    roots = [str(tmp_path / "tv")]

    assert not path_on_delete_root_device(str(away), roots)
    assert path_on_delete_root_device(str(here), roots)
    assert paths_deletable([str(here), str(away)], roots) == {str(here): True, str(away): False}


def test_a_folder_of_episodes_is_listed_once_and_a_lone_film_is_looked_at(tmp_path, monkeypatch):
    seasons = [tmp_path / "tv" / f"Show {n}" / "Season 01" for n in range(3)]
    episodes = [str(_write(s / f"e{n:02}.mkv")) for s in seasons for n in range(20)]
    films = [str(_write(tmp_path / "tv" / f"Film {n}" / "film.mkv")) for n in range(3)]
    # A disk that tells no letter case apart finds this one, and the listing does not spell it so.
    other_case = str(seasons[0] / "E00.MKV")
    looked: list[str] = []
    listed: list[str] = []
    lstat, scandir = os.lstat, os.scandir

    def counted_lstat(path, **kwargs):
        if os.fspath(path).lower().endswith(".mkv"):
            looked.append(os.fspath(path))
        return lstat(path, **kwargs)

    alone = {os.path.realpath(path) for path in [other_case, *films]}
    container_mounts(monkeypatch, tmp_path)
    monkeypatch.setattr(os, "lstat", counted_lstat)
    monkeypatch.setattr(os, "scandir", lambda path: listed.append(str(path)) or scandir(path))
    asked = [*episodes, other_case, *films]

    assert paths_deletable(asked, [str(tmp_path / "tv")]) == dict.fromkeys(asked, True)
    assert sorted(listed) == sorted(os.path.realpath(season) for season in seasons)
    assert alone <= set(looked)
    # And one episode of each season, for the device they are on.
    assert sorted(os.path.dirname(path) for path in set(looked) - alone) == sorted(listed)
    assert len(looked) == len(alone) + len(seasons)


@pytest.mark.parametrize("mode", [0o755, 0o111, 0o444], ids=["open", "unlistable", "unsearchable"])
def test_the_answers_for_the_files_of_one_folder(tmp_path, monkeypatch, mode):
    base = tmp_path.resolve()
    show, away = base / "tv" / "Show", base / "tv" / "Away"
    plain = [_write(show / name) for name in ("e01.mkv", "e02.mkv", "Caf\u00e9.mkv")]
    away_files = [_write(away / f"e0{n}.mkv") for n in range(3)]
    _write(base / "elsewhere" / "e09.mkv")
    _write(show / "bound.mkv")
    (show / "in.mkv").symlink_to(plain[0])
    (show / "out.mkv").symlink_to(base / "elsewhere" / "e09.mkv")
    (show / "loop.mkv").symlink_to(show / "loop.mkv")
    (base / "tv" / "out").symlink_to(base / "elsewhere")
    (base / "tv" / "alias").symlink_to(show)
    container_mounts(monkeypatch, base, "31 20 0:52 /x {base}/tv/Show/bound.mkv rw - virtiofs s rw")
    real_lstat, real_stat = os.lstat, os.stat

    def moved(real):
        def look(path, **kwargs):
            found = real(path, **kwargs)
            if isinstance(path, int) or not os.fspath(path).startswith(str(away)):
                return found
            fields = list(found)
            fields[2] += 1  # st_dev
            return os.stat_result(fields)

        return look

    monkeypatch.setattr(os, "lstat", moved(real_lstat))
    monkeypatch.setattr(os, "stat", moved(real_stat))
    expected = {
        f"{show}/e01.mkv": True,
        f"{show}/e02.mkv": False,  # as known
        f"{show}/Caf\u00e9.mkv": True,
        f"{show}/Cafe\u0301.mkv": True,
        f"{show}/gone.mkv": True,
        f"{show}/in.mkv": True,
        f"{show}/out.mkv": False,
        f"{show}/bound.mkv": False,
        f"{show}/loop.mkv": False,
        f"{show}/.": True,
        f"{show}/..": False,
        f"{base}/tv/alias/e01.mkv": True,
        f"{base}/tv/out/e09.mkv": False,
        f"{base}/elsewhere/e09.mkv": False,
        f"{base}/not-there/e01.mkv": False,
        "tv/Show/e01.mkv": False,
        "": False,
        **{str(path): False for path in away_files},
    }
    if mode == 0o444:  # nothing in it can be looked at, so each counts as gone already
        expected |= dict.fromkeys((f"{show}/{n}.mkv" for n in ("in", "out", "bound", "loop")), True)
        expected |= {f"{base}/tv/alias/e01.mkv": True, f"{show}/.": True, f"{show}/..": False}
    elif mode == 0o111:  # nothing in it can be deleted
        within = [f"{show}/e01.mkv", f"{show}/Caf\u00e9.mkv", f"{base}/tv/alias/e01.mkv"]
        # A disk that keeps the two spellings apart has no file by the other one, which
        # counts as gone already.
        if os.path.lexists(f"{show}/Cafe\u0301.mkv"):
            within.append(f"{show}/Cafe\u0301.mkv")
        expected |= dict.fromkeys(within, False)
    known = {f"{show}/e02.mkv": False}
    show.chmod(mode)
    try:
        answers = paths_deletable(expected, [str(base / "tv")], known=known)
    finally:
        show.chmod(0o755)

    assert answers == expected


@pytest.mark.parametrize("table", [True, False], ids=["mount table", "no mount table"])
def test_a_folder_that_reports_another_device_than_its_files_answers_as_each_look(
    tmp_path, monkeypatch, table
):
    # An overlay whose layers lie on different disks does this, as btrfs subvolumes may.
    base = tmp_path.resolve()
    show = base / "tv" / "Show"
    files = [str(_write(show / f"e0{n}.mkv")) for n in range(4)]
    bound = str(_write(show / "bound.mkv"))
    plain, away = show / "Extras", show / "Volume"
    plain.mkdir()
    away.mkdir()
    if table:
        row = "31 20 0:52 /x {base}/tv/Show/bound.mkv rw - virtiofs s rw"
        container_mounts(monkeypatch, base, row)
        moved = {*files, str(away)}  # the file mounted over keeps the root's device
    else:
        monkeypatch.setattr(mounts, "_MOUNTINFO", str(base / "no-table"))
        moved = {files[2], str(away)}
    lstat, scandir = os.lstat, os.scandir

    def on_another_device(path, **kwargs):
        found = lstat(path, **kwargs)
        if os.fspath(path) not in moved:
            return found
        fields = list(found)
        fields[2] += 1  # st_dev
        return os.stat_result(fields)

    @contextmanager
    def mounted_first(path):
        with scandir(path) as found:
            yield sorted(found, key=lambda entry: entry.name != "bound.mkv")

    monkeypatch.setattr(os, "lstat", on_another_device)
    monkeypatch.setattr(os, "scandir", mounted_first)
    asked = [*files, bound, str(plain), str(away)]

    answers = paths_deletable(asked, [str(base / "tv")])

    assert answers == {path: path not in moved and not (table and path == bound) for path in asked}
