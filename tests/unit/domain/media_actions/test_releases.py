"""Tests for the copy taken in place of a Dolby Vision file."""

from __future__ import annotations

from mediaman.domain.engine.api import Rejection, RejectionKind, Release, TitleKey
from mediaman.domain.media_actions.releases import engine_in_place_of

FILM = TitleKey("movie", 1)


def _release(name: str, quality: str = "WEBDL-2160p", **more) -> Release:
    return Release(FILM, name, 1, "Indexer", name, quality, 1, 1, **more)


def _found(releases, height: int | None = 2160) -> list[str]:
    return [r.guid for r in engine_in_place_of(releases, height, refuse_dolby_vision=True)]


def test_every_way_a_release_names_dolby_vision_rules_it_out() -> None:
    releases = [
        _release("Film.2020.2160p.WEB-DL.DV.HEVC"),
        _release("Film.2020.2160p.DoVi.x265"),
        _release("Film 2020 2160p Dolby Vision HEVC"),
        _release("Film.2020.2160p.WEB-DL", dolby_vision=True),
        _release("Film.2020.2160p.WEB-DL.HDR10.HEVC"),
    ]

    assert _found(releases) == ["Film.2020.2160p.WEB-DL.HDR10.HEVC"]


def test_a_copy_at_the_files_height_comes_before_a_1080p_one_the_engine_ranks_higher() -> None:
    releases = [
        _release("1080", "Bluray-1080p"),
        _release("4k-sdr"),
        _release("4k-second"),
    ]

    # Within a height the engine's own order is kept.
    assert _found(releases) == ["4k-sdr", "4k-second", "1080"]


def test_a_release_named_without_lines_is_placed_by_its_quality() -> None:
    releases = [_release("raw", "Raw-HD"), _release("sd", "DVD"), _release("uhd", "Bluray-2160p")]

    assert _found(releases) == ["uhd", "raw"]


def test_none_is_found_where_only_dolby_vision_or_unwanted_releases_are_there() -> None:
    blocked = Rejection(RejectionKind.BLOCKLISTED, "A download of it failed before.")
    releases = [
        _release("Film.2020.2160p.DV"),
        _release("720", "WEBDL-720p"),
        _release("blocked", rejections=(blocked,)),
    ]

    assert _found(releases) == []


def test_a_release_refused_only_for_the_file_already_there_is_taken() -> None:
    # The Dolby Vision file there may rank above any copy without it.
    there = Rejection(RejectionKind.EXISTING_FILE, "The file there is as good.")

    assert _found([_release("hdr10", rejections=(there,))]) == ["hdr10"]
