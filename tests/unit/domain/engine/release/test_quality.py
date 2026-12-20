"""The quality model and the two ladders."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.release import quality as q


def _ranks(kind: str, *qualities: q.Quality) -> list[int | None]:
    return [q.rank(kind, x) for x in qualities]


def test_tv_ladder_runs_from_sd_up_to_2160_remux() -> None:
    order = [
        q.SDTV,
        q.DVD,
        q.HDTV_720P,
        q.WEBDL_720P,
        q.BLURAY_720P,
        q.WEBDL_1080P,
        q.BLURAY_1080P,
        q.REMUX_1080P,
        q.HDTV_2160P,
        q.WEBDL_2160P,
        q.BLURAY_2160P,
        q.REMUX_2160P,
    ]
    ranks = _ranks("tv", *order)
    assert None not in ranks
    assert ranks == sorted(set(ranks))  # strictly increasing


def test_movie_ladder_puts_cam_era_below_sd_and_remux_on_top() -> None:
    order = [
        q.WORKPRINT,
        q.CAM,
        q.TELESYNC,
        q.TELECINE,
        q.DVDSCR,
        q.SDTV,
        q.DVD,
        q.WEBDL_720P,
        q.BLURAY_1080P,
        q.REMUX_1080P,
        q.BLURAY_2160P,
        q.REMUX_2160P,
    ]
    ranks = _ranks("movie", *order)
    assert None not in ranks
    assert ranks == sorted(set(ranks))


@pytest.mark.parametrize("kind", ["tv", "movie"])
@pytest.mark.parametrize("res", ["480P", "720P", "1080P", "2160P"])
def test_webrip_and_webdl_share_a_tier(kind: str, res: str) -> None:
    rip = getattr(q, f"WEBRIP_{res}")
    dl = getattr(q, f"WEBDL_{res}")
    assert q.rank(kind, rip) == q.rank(kind, dl)
    assert rip != dl


@pytest.mark.parametrize("kind", ["tv", "movie"])
def test_raw_hd_is_always_rejected_and_has_no_rank(kind: str) -> None:
    assert q.RAWHD.always_rejected
    assert q.rank(kind, q.RAWHD) is None


def test_br_disk_is_always_rejected_and_has_no_rank() -> None:
    assert q.BRDISK.always_rejected
    assert q.rank("movie", q.BRDISK) is None


def test_ordinary_qualities_are_not_always_rejected() -> None:
    assert not q.BLURAY_1080P.always_rejected
    assert not q.REMUX_2160P.always_rejected


def test_a_quality_from_the_other_ladder_has_no_rank() -> None:
    assert q.rank("tv", q.CAM) is None
    assert q.rank("tv", q.UNKNOWN) is not None


def test_remux_is_a_modifier_on_bluray() -> None:
    assert q.REMUX_1080P.source is q.Source.BLURAY
    assert q.REMUX_1080P.modifier is q.Modifier.REMUX
    assert q.REMUX_1080P.resolution == 1080


def test_a_higher_real_beats_a_higher_version() -> None:
    assert q.Revision(version=1, real=1) > q.Revision(version=3, real=0)
    assert q.Revision(version=2) > q.Revision(version=1)
    assert q.Revision(version=2, is_repack=True) == q.Revision(version=2)
