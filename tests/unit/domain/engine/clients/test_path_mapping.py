from __future__ import annotations

import pytest

from mediaman.domain.engine.clients.path_mapping import PathMapper


def test_prefix_is_swapped_for_the_local_one():
    m = PathMapper([("/downloads/tv", "/mnt/media/tv")])
    assert m.map("/downloads/tv/Show/ep.mkv") == "/mnt/media/tv/Show/ep.mkv"
    assert m.map("/downloads/tv") == "/mnt/media/tv"


def test_unmapped_path_comes_back_unchanged():
    m = PathMapper([("/downloads/tv", "/mnt/tv")])
    assert m.map("/other/x") == "/other/x"
    assert PathMapper([]).map("/a/b") == "/a/b"


def test_a_partial_segment_does_not_match():
    m = PathMapper([("/data/tv", "/mnt/tv")])
    assert m.map("/data/tv2/Show") == "/data/tv2/Show"
    assert m.map("/data/tvshows") == "/data/tvshows"


def test_longest_prefix_wins_whatever_the_order():
    pairs = [("/data", "/mnt/all"), ("/data/tv", "/mnt/tv")]
    assert PathMapper(pairs).map("/data/tv/x") == "/mnt/tv/x"
    assert PathMapper(pairs[::-1]).map("/data/tv/x") == "/mnt/tv/x"
    assert PathMapper(pairs).map("/data/movies/x") == "/mnt/all/movies/x"


def test_trailing_slashes_on_either_side_are_ignored():
    m = PathMapper([("/data/tv/", "/mnt/tv/")])
    assert m.map("/data/tv/Show") == "/mnt/tv/Show"


def test_windows_remote_path_maps_case_insensitively_to_a_posix_local_path():
    m = PathMapper([("D:\\Downloads\\TV", "/mnt/tv")])
    assert m.map("d:\\downloads\\tv\\Show\\ep.mkv") == "/mnt/tv/Show/ep.mkv"
    assert m.map("D:/Downloads/TV/Show") == "/mnt/tv/Show"


def test_windows_partial_segment_does_not_match():
    m = PathMapper([("D:\\Downloads\\TV", "/mnt/tv")])
    assert m.map("D:\\Downloads\\TV2\\x") == "D:\\Downloads\\TV2\\x"


def test_posix_remote_paths_stay_case_sensitive():
    m = PathMapper([("/data/TV", "/mnt/tv")])
    assert m.map("/data/tv/x") == "/data/tv/x"


def test_root_prefix_maps_every_absolute_path():
    assert PathMapper([("/", "/mnt")]).map("/a/b") == "/mnt/a/b"


def test_windows_local_prefix_gets_backslashes():
    m = PathMapper([("/data/tv", "E:\\Media\\TV")])
    assert m.map("/data/tv/Show/ep.mkv") == "E:\\Media\\TV\\Show\\ep.mkv"


@pytest.mark.parametrize(
    "remote",
    ["/data/tv/../../etc/passwd", "/data/tv/..", "D:\\Downloads\\TV\\..\\..\\x"],
)
def test_a_remote_path_with_parent_segments_is_refused(remote):
    m = PathMapper([("/data/tv", "/mnt/tv"), ("D:\\Downloads\\TV", "/mnt/win")])
    with pytest.raises(ValueError):
        m.map(remote)


def test_parent_segments_behind_a_mixed_separator_style_are_refused():
    m = PathMapper([("\\data", "/mnt")])
    with pytest.raises(ValueError):
        m.map("/data/a\\..\\..\\etc")


def test_a_posix_name_holding_a_backslash_is_kept_intact():
    m = PathMapper([("/data/tv", "/mnt/tv")])
    assert m.map("/data/tv/Show\\Name/ep.mkv") == "/mnt/tv/Show\\Name/ep.mkv"
    assert m.map("/data/tv/a\\..\\b") == "/mnt/tv/a\\..\\b"


def test_a_backslash_prefixed_remote_is_windows_style():
    m = PathMapper([("\\\\nas\\share", "/mnt/share")])
    assert m.map("\\\\NAS\\Share\\Show") == "/mnt/share/Show"
