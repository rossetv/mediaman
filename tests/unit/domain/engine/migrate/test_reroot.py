"""Renaming the arrs' folders to the ones mediaman sees, in the engine and in the arr data."""

from __future__ import annotations

import os

import pytest

from mediaman.domain.engine.library import on_disk, store
from mediaman.domain.engine.migrate import reroot
from mediaman.domain.engine.migrate.reroot import RootMapRefused, apply_root_map, pair_of

# Root can write a folder whatever its mode, so a read-only folder is no test there.
_READ_ONLY = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root writes read-only folders"
)

NOW = "2026-03-01T12:00:00+00:00"


def _map(*values):
    return [pair_of(*value.split("=", 1)) for value in values]


@pytest.fixture
def media(tmp_path):
    """mediaman's own media folder, with a tv folder in it."""
    (tmp_path / "media" / "tv").mkdir(parents=True)
    (tmp_path / "media" / "locked").mkdir(mode=0o555)
    return tmp_path / "media"


def _roots(conn):
    return sorted(row["path"] for row in conn.execute("SELECT path FROM engine_root_folders"))


def test_a_root_is_renamed_and_its_titles_follow(conn, media):
    tv = store.add_root_folder(conn, "tv", "/srv/arr/tv", NOW)
    show = store.add_series(
        conn, tmdb_id=1, title="Example Show", now=NOW, root_folder_id=tv, path="Example Show"
    )
    conn.commit()

    moved = apply_root_map(conn, _map(f"/srv/arr={media}"), {})
    conn.commit()

    assert moved == [("/srv/arr/tv", f"{media}/tv")]
    assert store.get_title_path(conn, "series", show) == f"{media}/tv/Example Show"


def test_a_prefix_never_matches_part_of_a_folder_name(conn, media):
    store.add_root_folder(conn, "tv", "/srv/tv", NOW)
    store.add_root_folder(conn, "movie", "/srv/tvshows", NOW)
    conn.commit()

    apply_root_map(conn, _map(f"/srv/tv={media}/tv"), {})

    assert _roots(conn) == sorted([f"{media}/tv", "/srv/tvshows"])


def test_the_arr_data_is_renamed_with_the_longest_prefix_winning(conn, media):
    (media / "anime").mkdir()
    data = {
        "sonarr_rootfolders": [{"path": "/srv/tv"}, {"path": "/srv/tv/anime/"}],
        "sonarr_series": [
            {"path": "/srv/tv/anime/Example Anime", "rootFolderPath": "/srv/tv/anime/"},
            {"path": "/srv/tv/Example Show", "rootFolderPath": "/srv/tv"},
        ],
        "radarr_movies": [{"path": "/srv/other/Example Film"}],
    }

    apply_root_map(conn, _map(f"/srv/tv={media}/tv", f"/srv/tv/anime={media}/anime"), data)

    assert [f["path"] for f in data["sonarr_rootfolders"]] == [f"{media}/tv", f"{media}/anime"]
    assert data["sonarr_series"] == [
        {"path": f"{media}/anime/Example Anime", "rootFolderPath": f"{media}/anime"},
        {"path": f"{media}/tv/Example Show", "rootFolderPath": f"{media}/tv"},
    ]
    assert data["radarr_movies"] == [{"path": "/srv/other/Example Film"}]


@pytest.mark.parametrize(
    ("pairs", "roots"),
    [
        (lambda media: [f"/srv/tv={media}/missing"], ["/srv/tv"]),
        pytest.param(lambda media: [f"/srv/tv={media}/locked"], ["/srv/tv"], marks=_READ_ONLY),
        (lambda media: [f"/srv/films={media}/tv"], ["/srv/tv"]),
        (lambda media: [f"/srv/tv={media}/tv"], ["/srv/tv", "MEDIA/tv"]),
        (lambda media: [f"/srv/tv={media}"], ["/srv/tv/a"]),
        pytest.param(lambda media: [f"/srv/tv={media}"], ["/srv/tv/locked"], marks=_READ_ONLY),
    ],
    ids=[
        "target-not-a-folder",
        "target-not-writable",
        "prefix-matches-nothing",
        "lands-on-another-root",
        "renamed-root-not-on-disk",
        "renamed-root-not-writable",
    ],
)
def test_a_map_that_cannot_be_used_is_refused_and_changes_nothing(conn, media, pairs, roots):
    for n, path in enumerate(roots):
        kind = "tv" if n == 0 else "movie"
        store.add_root_folder(conn, kind, path.replace("MEDIA", str(media)), NOW)
    conn.commit()
    before = _roots(conn)

    with pytest.raises(RootMapRefused):
        apply_root_map(conn, _map(*pairs(media)), {})

    assert _roots(conn) == before


def test_a_prefix_the_engine_no_longer_has_is_still_used_when_the_apps_list_it(conn, media):
    store.add_root_folder(conn, "tv", f"{media}/tv", NOW)
    conn.commit()
    data = {"sonarr_rootfolders": [{"path": "/srv/tv"}]}

    assert apply_root_map(conn, _map(f"/srv/tv={media}/tv"), data) == []
    assert data["sonarr_rootfolders"] == [{"path": f"{media}/tv"}]


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [("tv", "/media/tv"), ("/", "/media"), ("/srv/tv", "media/tv"), ("/srv/../tv", "/media")],
)
def test_a_pair_that_is_not_two_absolute_folders_is_refused(theirs, ours):
    with pytest.raises(RootMapRefused):
        pair_of(theirs, ours)


def test_a_folder_chosen_here_is_not_renamed_by_a_name_an_app_uses_for_another(conn, media):
    # What the app calls media is media/tv here, which the person chose before.
    store.add_root_folder(conn, "tv", f"{media}/tv", NOW)
    conn.commit()
    data = {
        "sonarr_rootfolders": [{"path": str(media)}],
        "sonarr_series": [{"path": f"{media}/Example Show", "rootFolderPath": str(media)}],
    }

    assert apply_root_map(conn, _map(f"{media}={media}/tv"), data) == []

    assert _roots(conn) == [f"{media}/tv"]
    assert data["sonarr_series"][0]["path"] == f"{media}/tv/Example Show"


def test_a_pair_kept_from_before_does_not_rename_the_folder_it_led_to_again(conn, media):
    tv = store.add_root_folder(conn, "tv", f"{media}/tv", NOW)
    show = store.add_series(conn, tmdb_id=1, title="Show", now=NOW, root_folder_id=tv, path="Show")
    conn.execute("INSERT INTO arr_id_map VALUES ('sonarr', 'series', 5, ?)", (show,))
    conn.commit()
    pairs = _map(f"{media}={media}/tv")
    data = {"sonarr_rootfolders": [{"path": str(media)}]}

    assert apply_root_map(conn, pairs, data, pairs) == []
    assert _roots(conn) == [f"{media}/tv"]
    assert data["sonarr_rootfolders"] == [{"path": f"{media}/tv"}]


def _library(tmp_path, conn, **ours: str):
    """mediaman's own folders, ``name=kind``; returns what puts a file of a size into one."""
    for name, kind in ours.items():
        (tmp_path / name).mkdir()
        store.add_root_folder(conn, kind, str(tmp_path / name), "2026")

    def put(name: str, film: int, size: int = 10) -> None:
        path = tmp_path / name / f"Film {film}" / "film.mkv"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"x" * size)

    return put


def _films(count: int, with_files: int | None = None, root: str = "/movies") -> dict:
    """What a films app answers that sees its library at *root*, each file ten bytes long."""
    files = count if with_files is None else with_files
    return {
        "radarr_rootfolders": [{"path": root}],
        "radarr_movies": [
            {
                "id": n,
                "path": f"{root}/Film {n}",
                **({"movieFile": {"relativePath": "film.mkv", "size": 10}} if n <= files else {}),
            }
            for n in range(1, count + 1)
        ],
    }


def test_a_folder_of_theirs_is_the_one_of_ours_that_holds_the_same_files(conn, tmp_path):
    put = _library(tmp_path, conn, films="movie", films4k="movie", shows="tv")
    for n in range(1, 41):
        put("films", n)
        put("films4k", n, size=99)  # the same titles, in other copies
        put("shows", n)  # of another kind

    pairs, lost = reroot.find_folders(conn, _films(40), [])

    assert (pairs, lost) == ([("/movies", str(tmp_path / "films"), "radarr")], [])


@pytest.mark.parametrize(
    ("there", "fits"), [((1, 2, 3), True), ((1,), False), ((), False)], ids=str
)
def test_half_of_the_files_must_be_there(conn, tmp_path, there, fits):
    put = _library(tmp_path, conn, films="movie")
    for n in there:
        put("films", n)

    pairs, lost = reroot.find_folders(conn, _films(5), [])

    assert bool(pairs) is fits
    assert lost == ([] if fits else [("/movies", "radarr")])


def test_two_folders_with_the_same_files_are_told_apart_only_by_their_name(conn, tmp_path):
    put = _library(tmp_path, conn, films="movie", mirror="movie")
    for n in range(1, 11):
        put("films", n)
        if n < 10:
            put("mirror", n)

    assert reroot.find_folders(conn, _films(10), []) == ([], [("/movies", "radarr")])
    # The name the app has for it is a folder here, with the files in it.
    assert reroot.find_folders(conn, _films(10, root=str(tmp_path / "mirror")), []) == ([], [])


@pytest.mark.parametrize(("count", "with_files"), [(1, 1), (2, 0)])
def test_a_nearly_empty_library_asks_nothing(conn, tmp_path, count, with_files):
    put = _library(tmp_path, conn, films="movie", shows="tv")
    put("films", 1)

    pairs, lost = reroot.find_folders(conn, _films(count, with_files), [])

    assert (pairs, lost) == ([("/movies", str(tmp_path / "films"), "radarr")], [])


def test_with_nothing_downloaded_yet_a_folder_is_not_guessed_among_several(conn, tmp_path):
    _library(tmp_path, conn, films="movie", more="movie")

    assert reroot.find_folders(conn, _films(2, 0), []) == ([], [("/movies", "radarr")])


def test_a_disk_that_does_not_answer_is_said_and_a_copy_of_its_files_is_not_taken(
    conn, tmp_path, monkeypatch
):
    put = _library(tmp_path, conn, films="movie", mirror="movie")
    for n in (1, 2, 3):
        put("mirror", n)
    unusable = on_disk.unusable

    def silent(root, sizes):
        if root.endswith("/films"):
            raise on_disk.DiskSilent(root)
        return unusable(root, sizes)

    monkeypatch.setattr(on_disk, "unusable", silent)
    with pytest.raises(on_disk.DiskSilent):
        reroot.find_folders(conn, _films(3), [])
    # It holds nobody up where the files are found under the app's own name for the folder.
    assert reroot.find_folders(conn, _films(3, root=str(tmp_path / "mirror")), []) == ([], [])


def test_a_folder_of_theirs_with_no_title_is_not_asked_about_nor_kept(conn, tmp_path):
    put = _library(tmp_path, conn, films="movie")
    put("films", 1)
    data = _films(1)
    data["radarr_rootfolders"].append({"path": "/old"})

    _, lost = reroot.find_folders(conn, data, [])

    assert (lost, data["radarr_rootfolders"]) == ([], [{"path": "/movies"}])


def test_a_place_typed_that_holds_none_of_the_files_is_not_taken(conn, tmp_path):
    put = _library(tmp_path, conn, films="movie", wrong="movie")
    put("films", 1)

    _, lost = reroot.find_folders(conn, _films(1), [("/movies", str(tmp_path / "wrong"), "radarr")])

    assert lost == [("/movies", "radarr")]


def test_a_folder_inside_another_is_found_by_where_the_outer_one_is(conn, tmp_path):
    put = _library(tmp_path, conn, films="movie", more="movie")
    for n in range(1, 4):
        put("films", n)
    (tmp_path / "films" / "Old").mkdir()
    for n in range(4, 7):
        (tmp_path / "films" / f"Film {n}").mkdir()
        put("films", n)
        (tmp_path / "films" / f"Film {n}").rename(tmp_path / "films" / "Old" / f"Film {n}")
    outer, inner = _films(3), _films(3, root="/movies/Old")
    for film in inner["radarr_movies"]:
        film.update(id=film["id"] + 3, path=f"/movies/Old/Film {film['id'] + 3}")
    data = {key: inner[key] + outer[key] for key in outer}  # the inner one first

    _, lost = reroot.find_folders(conn, data, [])

    assert lost == []


def test_the_sample_is_taken_from_all_over_a_small_library_too(conn, tmp_path):
    put = _library(tmp_path, conn, films="movie")
    for n in range(12, 31):  # 19 of 30, and of the first 20 only 9
        put("films", n)

    _, lost = reroot.find_folders(conn, _films(30), [])

    assert lost == []


def _nothing_downloaded(root: str, *folders: str) -> dict:
    """What a series app answers that has titles and no file yet."""
    return {
        "sonarr_rootfolders": [{"path": root}],
        "sonarr_series": [
            {"id": n, "path": f"{root}/{folder}", "statistics": {"episodeFileCount": 0}}
            for n, folder in enumerate(folders or ("Show 1", "Show 2"), 1)
        ],
    }


def test_with_nothing_downloaded_a_folder_around_ours_is_not_taken_for_ours(conn, tmp_path):
    _library(tmp_path, conn, tv="tv", films="movie")

    found = reroot.find_folders(conn, _nothing_downloaded(str(tmp_path)), [])

    assert found == ([(str(tmp_path), str(tmp_path / "tv"), "sonarr")], [])


def test_with_nothing_downloaded_the_films_folder_is_not_taken_when_typed_for_the_series(
    conn, tmp_path
):
    _library(tmp_path, conn, tv="tv", films="movie")
    typed = [("/media", str(tmp_path / "films"), "sonarr")]

    _, lost = reroot.find_folders(conn, _nothing_downloaded("/media"), typed)

    assert lost == [("/media", "sonarr")]


def test_with_nothing_downloaded_a_pair_remembered_of_the_films_is_not_taken_for_the_series(
    conn, tmp_path
):
    _library(tmp_path, conn, tv="tv", films="movie")
    reroot.keep_root_map(conn, [("/media", str(tmp_path / "films"), None)])

    found = reroot.find_folders(conn, _nothing_downloaded("/media"), [])

    assert found == ([("/media", str(tmp_path / "tv"), "sonarr")], [])


@pytest.mark.parametrize(
    ("root", "folders"), [("tv/anime", ()), ("", ("tv/Show 1", "tv/Show 2"))], ids=["in", "around"]
)
def test_with_nothing_downloaded_a_folder_whose_titles_lie_in_ours_is_as_it_is_named(
    conn, tmp_path, root, folders
):
    _library(tmp_path, conn, tv="tv", films="movie")
    (tmp_path / "tv" / "anime").mkdir()
    named = str(tmp_path / root).rstrip("/")

    assert reroot.find_folders(conn, _nothing_downloaded(named, *folders), []) == ([], [])


def test_a_disk_found_under_a_folder_s_old_name_is_dropped(conn, media):
    tv = store.add_root_folder(conn, "tv", "/srv/arr/tv", NOW)
    conn.execute(
        "INSERT INTO engine_disks (id, name, path, added_at) VALUES (1, 'arr', '/srv/arr', ?)",
        (NOW,),
    )
    conn.execute("UPDATE engine_root_folders SET disk_id = 1 WHERE id = ?", (tv,))
    conn.commit()

    apply_root_map(conn, _map(f"/srv/arr={media}"), {})
    conn.commit()

    assert conn.execute("SELECT COUNT(*) FROM engine_disks").fetchone()[0] == 0
    assert conn.execute("SELECT disk_id FROM engine_root_folders").fetchone()[0] is None
