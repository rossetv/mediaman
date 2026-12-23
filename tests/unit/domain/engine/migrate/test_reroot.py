"""Renaming the arrs' folders to the ones mediaman sees, in the engine and in the arr data."""

from __future__ import annotations

import os

import pytest

from mediaman.domain.engine.library import store
from mediaman.domain.engine.migrate.reroot import RootMapRefused, apply_root_map, parse_root_map

# Root can write a folder whatever its mode, so a read-only folder is no test there.
_READ_ONLY = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root writes read-only folders"
)

NOW = "2026-03-01T12:00:00+00:00"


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

    moved = apply_root_map(conn, parse_root_map([f"/srv/arr={media}"]), {})
    conn.commit()

    assert moved == [("/srv/arr/tv", f"{media}/tv")]
    assert store.get_title_path(conn, "series", show) == f"{media}/tv/Example Show"


def test_a_prefix_never_matches_part_of_a_folder_name(conn, media):
    store.add_root_folder(conn, "tv", "/srv/tv", NOW)
    store.add_root_folder(conn, "movie", "/srv/tvshows", NOW)
    conn.commit()

    apply_root_map(conn, parse_root_map([f"/srv/tv={media}/tv"]), {})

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

    apply_root_map(
        conn, parse_root_map([f"/srv/tv={media}/tv", f"/srv/tv/anime={media}/anime"]), data
    )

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
        apply_root_map(conn, parse_root_map(pairs(media)), {})

    assert _roots(conn) == before


def test_a_prefix_the_engine_no_longer_has_is_still_used_when_the_apps_list_it(conn, media):
    store.add_root_folder(conn, "tv", f"{media}/tv", NOW)
    conn.commit()
    data = {"sonarr_rootfolders": [{"path": "/srv/tv"}]}

    assert apply_root_map(conn, parse_root_map([f"/srv/tv={media}/tv"]), data) == []
    assert data["sonarr_rootfolders"] == [{"path": f"{media}/tv"}]


@pytest.mark.parametrize(
    "value", ["tv=/media/tv", "/srv/tv", "/=/media", "/srv/tv=media/tv", "/srv/../tv=/media"]
)
def test_a_pair_that_is_not_two_absolute_folders_is_refused(value):
    with pytest.raises(RootMapRefused):
        parse_root_map([value])


def test_an_arr_folder_mapped_twice_is_refused():
    with pytest.raises(RootMapRefused):
        parse_root_map(["/srv/tv=/media/a", "/srv/tv/=/media/b"])


def test_a_folder_chosen_here_is_not_renamed_by_a_name_an_app_uses_for_another(conn, media):
    # What the app calls media is media/tv here, which the person chose before.
    store.add_root_folder(conn, "tv", f"{media}/tv", NOW)
    conn.commit()
    data = {
        "sonarr_rootfolders": [{"path": str(media)}],
        "sonarr_series": [{"path": f"{media}/Example Show", "rootFolderPath": str(media)}],
    }

    assert apply_root_map(conn, parse_root_map([f"{media}={media}/tv"]), data) == []

    assert _roots(conn) == [f"{media}/tv"]
    assert data["sonarr_series"][0]["path"] == f"{media}/tv/Example Show"


def test_a_pair_kept_from_before_does_not_rename_the_folder_it_led_to_again(conn, media):
    tv = store.add_root_folder(conn, "tv", f"{media}/tv", NOW)
    show = store.add_series(conn, tmdb_id=1, title="Show", now=NOW, root_folder_id=tv, path="Show")
    conn.execute("INSERT INTO arr_id_map VALUES ('sonarr', 'series', 5, ?)", (show,))
    conn.commit()
    pairs = parse_root_map([f"{media}={media}/tv"])
    data = {"sonarr_rootfolders": [{"path": str(media)}]}

    assert apply_root_map(conn, pairs, data, pairs) == []
    assert _roots(conn) == [f"{media}/tv"]
    assert data["sonarr_rootfolders"] == [{"path": f"{media}/tv"}]
