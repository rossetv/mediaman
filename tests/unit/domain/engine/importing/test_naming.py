"""Names and folders for imported files: the arrs' formats, safe characters, 255-byte parts."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.importing.naming import (
    NamedEpisode,
    UnsafeFolder,
    clean,
    cut,
    episode_target,
    movie_folder,
    movie_target,
    series_folder,
)
from mediaman.domain.engine.release.quality import BLURAY_1080P, WEBDL_1080P, Revision

PLAIN = Revision()


def _episode(series: str, year: int | None, *episodes: NamedEpisode, **kw: str | None):
    return episode_target(series, year, episodes, WEBDL_1080P, PLAIN, ".mkv", **kw)


def _parts(relative: str) -> list[str]:
    return relative.split("/")


class TestEpisodeNames:
    def test_a_single_episode_follows_the_standard_format(self):
        target = _episode("Harbour Lights", 2015, NamedEpisode(1, 2, "The Tide"))

        assert target.relative_path == (
            "Harbour Lights/Season 1/Harbour Lights - S01E02 - The Tide WEBDL-1080p.mkv"
        )
        assert target.folder == "Harbour Lights"
        assert not target.rename_later

    def test_a_multi_episode_file_names_the_first_and_last_episode(self):
        target = _episode(
            "Harbour Lights",
            None,
            NamedEpisode(2, 4, "Low Water"),
            NamedEpisode(2, 5, "High Water"),
            NamedEpisode(2, 6, "Slack Water"),
        )

        assert _parts(target.relative_path)[-1] == (
            "Harbour Lights - S02E04-E06 - Low Water + High Water + Slack Water WEBDL-1080p.mkv"
        )

    def test_two_parts_of_one_title_share_the_title(self):
        target = _episode(
            "Harbour Lights",
            None,
            NamedEpisode(1, 1, "Landfall (1)"),
            NamedEpisode(1, 2, "Landfall (2)"),
        )

        assert "- S01E01-E02 - Landfall WEBDL-1080p.mkv" in target.relative_path

    def test_season_zero_goes_in_specials(self):
        target = _episode("Harbour Lights", None, NamedEpisode(0, 1, "Pilot Cut"))

        assert _parts(target.relative_path)[1] == "Specials"

    def test_a_revision_shows_in_the_quality(self):
        target = episode_target(
            "Harbour Lights",
            None,
            [NamedEpisode(1, 1, "The Tide")],
            BLURAY_1080P,
            Revision(version=2),
            ".mkv",
        )

        assert target.relative_path.endswith("The Tide Bluray-1080p Proper.mkv")

    def test_a_series_and_its_episodes_carry_no_year(self):
        target = _episode("Harbour Lights", 2015, NamedEpisode(1, 2, "The Tide"))

        assert series_folder("Harbour Lights") == "Harbour Lights"
        assert "2015" not in target.relative_path

    def test_a_year_already_in_a_movie_title_is_not_added_twice(self):
        assert movie_folder("Quiet Valley (2019)", 2019) == "Quiet Valley (2019)"


class TestRenameLater:
    @pytest.mark.parametrize("title", [None, "", "  ", "TBA", "tba"])
    def test_a_title_not_known_yet_is_named_tba_and_flagged(self, title):
        target = _episode("Harbour Lights", None, NamedEpisode(1, 3, title))

        assert target.rename_later
        assert _parts(target.relative_path)[-1].endswith("S01E03 - TBA WEBDL-1080p.mkv")

    def test_one_unknown_title_in_a_pack_flags_the_file_and_keeps_the_known_one(self):
        target = _episode(
            "Harbour Lights",
            None,
            NamedEpisode(1, 3, "Slack Water"),
            NamedEpisode(1, 4, "TBA"),
        )

        assert target.rename_later
        assert "S01E03-E04 - Slack Water WEBDL" in target.relative_path


class TestMigratedPaths:
    def test_an_existing_series_folder_and_season_folder_are_kept(self):
        target = _episode(
            "Harbour Lights",
            2015,
            NamedEpisode(1, 2, "The Tide"),
            folder="Harbour Lights [old]",
            season_folder="S1",
        )

        assert target.folder == "Harbour Lights [old]"
        assert target.relative_path.startswith("Harbour Lights [old]/S1/Harbour Lights - ")

    def test_an_existing_movie_folder_is_kept_with_its_own_name(self):
        target = movie_target(
            "Quiet Valley", 2019, WEBDL_1080P, PLAIN, ".mkv", folder="Quiet Valley - 2019"
        )

        assert target.relative_path == ("Quiet Valley - 2019/Quiet Valley 2019.mkv")

    @pytest.mark.parametrize("bad", ["../outside", "/abs/path", "a/../b", "a//b", ".", "x\x00y"])
    def test_a_kept_folder_that_leaves_the_root_is_refused(self, bad):
        with pytest.raises(UnsafeFolder):
            movie_target("Quiet Valley", 2019, WEBDL_1080P, PLAIN, ".mkv", folder=bad)

    def test_a_season_folder_with_a_slash_is_refused(self):
        with pytest.raises(UnsafeFolder):
            _episode("Harbour Lights", None, NamedEpisode(1, 1, "x"), season_folder="a/b")

    def test_a_nested_series_folder_is_allowed(self):
        target = _episode(
            "Harbour Lights", None, NamedEpisode(1, 1, "x"), folder="Drama/Harbour Lights/"
        )

        assert target.folder == "Drama/Harbour Lights"


class TestMovieNames:
    def test_a_movie_has_its_year_in_brackets_in_its_folder_only(self):
        target = movie_target("Quiet Valley", 2019, BLURAY_1080P, PLAIN, "mkv")

        assert target.relative_path == "Quiet Valley (2019)/Quiet Valley 2019.mkv"

    def test_a_movie_without_a_year_has_none_in_its_name(self):
        target = movie_target("Quiet Valley", None, WEBDL_1080P, PLAIN, ".mp4")

        assert target.relative_path == "Quiet Valley/Quiet Valley.mp4"


class TestCharacters:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Part One: The Return", "Part One - The Return"),
            ("Ratio 3:2", "Ratio 3-2"),
            ("Who? What*", "Who! What-"),
            ('a/b\\c<d>e|f"g', "a+b+cdefg"),
            ("  .Trailing dots...  ", "Trailing dots"),
            ("tab\tand\x00null", "tabandnull"),
        ],
    )
    def test_characters_a_path_refuses_are_replaced_as_the_arrs_do(self, raw, expected):
        assert clean(raw) == expected

    def test_a_title_cannot_add_a_folder_or_climb_out(self):
        target = _episode("../../etc/passwd", None, NamedEpisode(1, 1, "a/b"))

        assert "/../" not in target.relative_path
        assert len(_parts(target.relative_path)) == 3

    def test_a_title_of_only_illegal_characters_still_gives_a_name(self):
        assert series_folder("<>|") == "_"


class TestByteLimit:
    def test_cut_never_splits_a_character(self):
        text = "é" * 200  # 2 bytes each

        for limit in (255, 254, 253):
            out = cut(text, limit)
            assert len(out.encode()) <= limit
            assert out == "é" * (limit // 2)

        assert cut("a" + "😀" * 10, 4) == "a"

    def test_a_long_multibyte_series_and_episode_title_fit_every_component(self):
        long = "界" * 200  # 3 bytes each
        target = _episode(long, 2015, NamedEpisode(1, 1, long))

        for part in _parts(target.relative_path):
            assert len(part.encode("utf-8")) <= 255
            part.encode("utf-8").decode("utf-8")  # still valid UTF-8

    def test_the_title_gives_way_before_the_quality_and_extension(self):
        target = _episode("Harbour Lights", None, NamedEpisode(1, 1, "x" * 400))

        name = _parts(target.relative_path)[-1]
        assert len(name.encode()) <= 255
        assert name.endswith(" WEBDL-1080p.mkv")
        assert name.startswith("Harbour Lights - S01E01 - xxx")

    def test_a_very_long_movie_title_keeps_its_year_and_extension(self):
        target = movie_target("é" * 300, 2019, WEBDL_1080P, PLAIN, ".mkv")

        folder, name = _parts(target.relative_path)
        assert len(folder.encode()) <= 255 and folder.endswith(" (2019)")
        assert len(name.encode()) <= 255 and name.endswith(" 2019.mkv")

    def test_a_title_that_leaves_no_room_is_cut_whole_to_a_valid_name(self):
        target = _episode("界" * 90, 2015, NamedEpisode(1, 1, "x"))

        assert all(len(p.encode()) <= 255 for p in _parts(target.relative_path))

    @pytest.mark.parametrize("ext", ["/x", "a\\b", "." + "m" * 20])
    def test_an_extension_that_is_not_one_is_refused(self, ext):
        with pytest.raises(ValueError):
            movie_target("Quiet Valley", None, WEBDL_1080P, PLAIN, ext)


class TestNoEpisodes:
    def test_a_file_with_no_episode_or_two_seasons_is_refused(self):
        with pytest.raises(ValueError):
            _episode("Harbour Lights", None)
        with pytest.raises(ValueError):
            _episode("Harbour Lights", None, NamedEpisode(1, 9, "a"), NamedEpisode(2, 1, "b"))
