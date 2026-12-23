"""A table of made-up release names: what each is read as, and whether it is taken.

Every rule that refuses a release has good ones beside it that must still be taken, titles that
hold the rule's own words among them.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from mediaman.domain.engine.api import RejectionKind
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.specs import evaluate
from mediaman.domain.engine.decide.types import (
    PROFILE_RULES,
    Candidate,
    Episode,
    Reason,
    TitleContext,
    Unit,
    Verdict,
)
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import QualityProfile
from mediaman.domain.engine.release.upgrade import Standing

GB = 1024**3


def _profile(kind: str, **changes: object) -> QualityProfile:
    base: dict[str, object] = {
        "kind": kind,
        "min_quality": q.HDTV_720P,
        "max_quality": q.REMUX_2160P,
        "cutoff": q.BLURAY_1080P,
        "preferred_language": "en",
        "refuse_without_preferred_language": True,
    }
    return QualityProfile(**(base | changes))  # type: ignore[arg-type]


def _movie(title: str = "Quiet Orchard", year: int = 2021, **profile: object) -> TitleContext:
    chosen = _profile("movie", **profile)
    return TitleContext(
        unit=Unit("movie", 7),
        names=(title,),
        profile=chosen,
        merged=chosen,
        year=year,
        original_language="en",
        wanted=frozenset({7}),
    )


def _show(
    title: str,
    episodes: tuple[Episode, ...],
    *,
    anime: bool = False,
    season: int | None = None,
) -> TitleContext:
    chosen = _profile("tv", refuse_without_preferred_language=not anime)
    return TitleContext(
        unit=Unit("tv", 1, season),
        names=(title,),
        profile=chosen,
        merged=chosen,
        series_type="anime" if anime else "standard",
        original_language="ja" if anime else "en",
        episodes=episodes,
        wanted=frozenset(e.id for e in episodes),
    )


def _seasons(*lengths: int, absolute: bool = False) -> tuple[Episode, ...]:
    episodes: list[Episode] = []
    for season, length in enumerate(lengths, 1):
        for number in range(1, length + 1):
            count = len(episodes) + 1 if absolute else None
            episodes.append(Episode(season * 100 + number, season, number, absolute=count))
    return tuple(episodes)


def _candidate(name: str, ctx: TitleContext, *, tagged: int | None = None) -> Candidate:
    item = NewznabItem(
        title=name,
        guid="g",
        link="https://indexer.example.invalid/get/1",
        size=4 * GB,
        pubdate=datetime(2026, 12, 1, tzinfo=UTC),
        indexer_id=1,
        categories=(),
        grabs=None,
        tvdbid=tagged if ctx.unit.kind == "tv" else None,
        imdbid=None,
        tmdbid=tagged if ctx.unit.kind == "movie" else None,
        tvmazeid=None,
    )
    return build_candidate(item, ctx)


def _verdict(name: str, ctx: TitleContext) -> Verdict:
    return evaluate(_candidate(name, ctx), ctx, blocklisted=False, free_bytes=None)


def _read(candidate: Candidate) -> str:
    """The parse as words: title, season, episodes, then languages and picture flags."""
    parsed = candidate.parsed
    if parsed.unparsed:
        return "?"
    words = [parsed.title]
    if parsed.series is not None:
        series = parsed.series
        if series.seasons:
            words.append("S" + "+".join(map(str, series.seasons)))
        if series.episodes:
            words.append("E" + "+".join(map(str, series.episodes)))
        if series.absolute_episodes:
            words.append("A" + "+".join(map(str, series.absolute_episodes)))
        if series.is_full_season:
            words.append("full")
    elif parsed.movie is not None:
        words.append(str(parsed.movie.year))
    if parsed.languages != ["unknown"]:
        words.append("[" + ",".join(parsed.languages) + "]")
    words += [flag for flag, on in (("dv", parsed.dolby_vision), ("hdr", parsed.hdr)) if on]
    return " ".join(words)


def _outcome(verdict: Verdict) -> str:
    """The reasons, those of the profile and those of an unfit post each under one word."""
    return ",".join(sorted({_group(r.reason) for r in verdict.rejections})) or "ok"


_UNFIT = {
    Reason.SUBTITLE_PACK,
    Reason.HARDCODED_SUBTITLES,
    Reason.THREE_D,
    Reason.UPSCALED,
    Reason.PASSWORD,
    Reason.PROGRAM,
    Reason.EXTRAS,
    Reason.PART_SEASON,
}


def _group(reason: Reason) -> str:
    return "profile" if reason in PROFILE_RULES else "unfit" if reason in _UNFIT else reason.value


def _check(name: str, ctx: TitleContext, read: str, outcome: str) -> None:
    verdict = _verdict(name, ctx)
    assert (_read(verdict.candidate), _outcome(verdict)) == (read, outcome)


# --- Films: the tags after "Quiet.Orchard.2021." -----------------------------

_FILMS = [
    # plain good releases
    ("1080p.BluRay.x264", "", "ok"),
    ("1080p.WEB-DL.DDP5.1.H.264", "", "ok"),
    ("720p.BluRay.x264", "", "ok"),
    ("2160p.UHD.BluRay.x265", "", "ok"),
    ("1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1", "", "ok"),
    ("PROPER.1080p.BluRay.x264", "", "ok"),
    ("REPACK.1080p.BluRay.x264", "", "ok"),
    ("Extended.1080p.BluRay.x264", "", "ok"),
    ("Directors.Cut.1080p.BluRay.x264", "", "ok"),
    ("IMAX.2160p.DSNP.WEB-DL.Atmos.x265", "", "ok"),
    ("1080p.AV1.Opus.WEBRip", "", "ok"),
    ("1080p.SBS.WEB-DL.H.264", "", "ok"),
    ("1080p.BluRay.Multi.Subs.x264", "", "ok"),
    ("1080p.BluRay.ENG.SUBS.x264", "", "ok"),
    ("1080p.BluRay.SOFTSUBS.x264", "", "ok"),
    ("2D.1080p.BluRay.x264", "", "ok"),
    ("1080p.BluRay.Special.Edition.x264", "", "ok"),
    # hardcoded subtitles
    ("1080p.HC.WEBRip.x264", "", "unfit"),
    ("HC.1080p.WEB-DL.x264", "", "unfit"),
    ("V2.1080p.HC.HDTV", "", "unfit"),
    ("KORSUB.1080p.WEB-DL.x264", "", "unfit"),
    ("1080p.KORSUBS.WEBRip", "", "unfit"),
    ("1080p.HardSub.WEB-DL", "", "unfit"),
    ("1080p.HARDSUBBED.WEB-DL", "", "unfit"),
    ("1080p.Hard-Coded.WEB-DL", "", "unfit"),
    # 3D
    ("1080p.BluRay.3D.x264", "", "unfit"),
    ("3D.1080p.BluRay.x264", "", "unfit"),
    ("1080p.BluRay.3D.HSBS.x264", "", "unfit"),
    ("1080p.BluRay.HSBS.x264", "", "unfit"),
    ("1080p.BluRay.H-SBS.x264", "", "unfit"),
    ("1080p.BluRay.Half-SBS.x264", "", "unfit"),
    ("1080p.BluRay.Half-OU.x264", "", "unfit"),
    ("1080p.BluRay.HOU.x264", "", "unfit"),
    ("1080p.BluRay.Full-SBS.x264", "", "unfit"),
    ("1080p.BD3D.x264", "", "unfit"),
    # trailers and extras
    ("Trailer.1080p.WEB-DL", "", "unfit"),
    ("Official.Trailer.2160p.WEB-DL", "", "unfit"),
    ("Teaser.1080p.WEB-DL", "", "unfit"),
    ("Extras.1080p.BluRay", "", "unfit"),
    ("Featurette.1080p.BluRay", "", "unfit"),
    ("Featurettes.1080p.BluRay", "", "unfit"),
    ("Bonus.Disc.1080p.BluRay.x264", "", "unfit"),
    ("Behind.the.Scenes.1080p.WEB-DL", "", "unfit"),
    ("Deleted.Scenes.1080p.BluRay", "", "unfit"),
    ("Making.Of.1080p.WEB-DL", "", "unfit"),
    ("Special.Features.1080p.BluRay", "", "unfit"),
    # the film with its extras beside it is the film
    ("1080p.BluRay.x264.Plus.Extras", "", "ok"),
    ("1080p.BluRay.x264+Extras", "", "ok"),
    ("1080p.BluRay.Incl.Extras.x264", "", "ok"),
    ("1080p.BluRay.With.Bonus.Features.x264", "", "ok"),
    ("1080p.BluRay.Extras.Included.x264", "", "ok"),
    ("1080p.BluRay.Includes.Extras.x264", "", "ok"),
    ("1080p.BluRay.Includes.Bonus.Disc.x264", "", "ok"),
    ("1080p.BluRay.REMUX + All Extras", "", "ok"),
    ("1080p.BluRay + The Extras", "", "ok"),
    ("1080p.BluRay.x264.DTS.Bonus.Features", "", "unfit"),
    ("Anniversary.Edition.Bonus.1080p.BluRay", "", "unfit"),
    ("1080p.BluRay.Extras", "", "unfit"),
    ("1080p.BluRay.Extras.Only", "", "unfit"),
    ("1080p.BluRay.Featurettes", "", "unfit"),
    ("1080p.BluRay.Behind.the.Scenes", "", "unfit"),
    ("1080p.BluRay.Deleted.Scenes", "", "unfit"),
    ("1080p.BluRay.Making.Of", "", "unfit"),
    ("1080p.BluRay.Interviews", "", "unfit"),
    ("1080p.BluRay.Gag.Reel", "", "unfit"),
    ("1080p.BluRay.Bonus", "", "unfit"),
    ("1080p.BluRay.All.Extras", "", "unfit"),
    ("1080p.BluRay.Bonus.Disc.x264", "", "unfit"),
    ("1080p.WEB-DL.Trailer", "", "unfit"),
    ("Gag.Reel.1080p.BluRay", "", "unfit"),
    # subtitle packs, and releases that name the subtitles they carry
    ("1080p.BluRay.English.Subs.Only", "", "ok"),
    ("1080p.BluRay.Forced.Subs.Only", "", "ok"),
    ("1080p.BluRay.x264.[Sub Only]", "", "ok"),
    ("SUBPACK.1080p.BluRay", "", "unfit"),
    ("NORDiC.SUBPACK.1080p.BluRay", "", "unfit"),
    ("1080p.BluRay.Subs.Only", "", "unfit"),
    # dubs without English
    ("GERMAN.DUBBED.1080p.BluRay.x264", "[de]", "profile"),
    ("FRENCH.1080p.WEB.H264", "[fr]", "profile"),
    ("TRUEFRENCH.1080p.BluRay.x264", "[fr]", "profile"),
    ("iTALiAN.AC3.1080p.BluRay", "[it]", "profile"),
    ("SPANISH.1080p.BluRay", "[es]", "profile"),
    ("LATINO.1080p.WEB-DL", "[es]", "profile"),
    ("RUS.1080p.BluRay", "[ru]", "profile"),
    ("HINDI.DUBBED.1080p.WEBRip.x264", "[hi]", "profile"),
    ("Hindi.HQ.Dub.1080p.WEBRip", "[hi]", "profile"),
    ("1080p.WEB-DL.HINDIDUB", "[hi]", "profile"),
    ("1080p.WEB-DL.GERDUB.x264", "[de]", "profile"),
    ("1080p.WEB-DL.DUBLADO.x264", "[pt]", "profile"),
    ("PL.1080p.BluRay.x264", "[pl]", "profile"),
    ("PLDUB.1080p.WEB-DL.x264", "[pl]", "profile"),
    ("1080p.WEB-DL.LEKTOR.PL", "[pl]", "profile"),
    ("1080p.WEB-DL.Lektor.x264", "[pl]", "profile"),
    ("1080p.WEB-DL.PL.DUB", "[pl]", "profile"),
    ("1080p.WEB-DL.DUBBING.PL", "[pl]", "profile"),
    ("CZ.1080p.WEB-DL.x264", "[cs]", "profile"),
    ("CZ.dabing.1080p.WEB-DL", "[cs]", "profile"),
    ("cz.dabing.1080p.WEB-DL", "[cs]", "profile"),
    ("1080p.WEB-DL.CZDUB.x264", "[cs]", "profile"),
    ("1080p.WEB.DUB.UA", "[uk]", "profile"),
    ("HUN.1080p.BluRay.x264", "[hu]", "profile"),
    ("1080p.WEB-DL.DUBPL.x264", "[pl]", "profile"),
    ("1080p.HDTV.x264.SK", "[sk]", "profile"),
    ("1080p.WEB-DL.RoDubbed", "[ro]", "profile"),
    ("Brazilian.1080p.BluRay.x264", "[pt]", "profile"),
    ("Malayalam.1080p.WEB-DL", "[ml]", "profile"),
    ("Kannada.1080p.WEB-DL", "[kn]", "profile"),
    ("Bengali.1080p.WEB-DL", "[bn]", "profile"),
    ("BGAUDIO.1080p.BluRay", "[bg]", "profile"),
    ("LATVIAN.1080p.WEBRip", "[lv]", "profile"),
    ("Vietnamese.1080p.WEB-DL", "[vi]", "profile"),
    ("1080p.WEB-DL.SwissGerman.x264", "[de]", "profile"),
    ("1080p.WEB-DL.by.Videomann", "[de]", "profile"),
    # languages with English among them, and Polish or Czech subtitles only
    ("MULTi.PL.1080p.BluRay.x264", "[multi,pl]", "ok"),
    ("PL.ENG.1080p.BluRay.x264", "[pl,en]", "ok"),
    ("DUAL.Audio.CZ.ENG.1080p.BluRay", "[multi,cs,en]", "ok"),
    ("1080p.BluRay.PL.SUBS.x264", "", "ok"),
    ("1080p.BluRay.SUB.PL.x264", "", "ok"),
    ("1080p.BluRay.NAPISY.PL.x264", "", "ok"),
    ("1080p.BluRay.CZ.titulky.x264", "", "ok"),
    ("1080p.BluRay.pl.x264", "", "ok"),
    # Dolby Vision and HDR (allowed here)
    ("2160p.WEB-DL.DV.HEVC", "dv", "ok"),
    ("2160p.WEB-DL.DoVi.H.265", "dv", "ok"),
    ("2160p.WEB-DL.Dolby.Vision.HEVC", "dv", "ok"),
    ("2160p.WEB-DL.DVHDR.HEVC", "dv hdr", "ok"),
    ("2160p.WEB-DL.DVHDR10+.HEVC", "dv hdr", "ok"),
    ("2160p.WEB-DL.DoViHDR.HEVC", "dv hdr", "ok"),
    ("2160p.WEB-DL.HDR.DVP8.HEVC", "dv hdr", "ok"),
    ("2160p.WEB-DL.DV.HDR10+.HEVC", "dv hdr", "ok"),
    ("2160p.WEB-DL.DV5.HEVC", "dv", "ok"),
    ("2160p.WEB-DL.DV7.HEVC", "dv", "ok"),
    ("2160p.WEB-DL.DoVi8.HEVC", "dv", "ok"),
    ("2160p.WEB-DL.DVHE.HEVC", "dv", "ok"),
    ("2160p.WEB-DL.dvhe.08.HEVC", "dv", "ok"),
    ("2160p.WEB-DL.HDRDV.HEVC", "dv hdr", "ok"),
    ("2160p.WEB-DL.HDR10DV.HEVC", "dv hdr", "ok"),
    ("2160p.Hybrid.WEB.DV.HDR.HEVC", "dv hdr", "ok"),
    ("2160p.WEB-DL.HDR10+.HEVC", "hdr", "ok"),
    ("2160p.WEB-DL.HDR.HEVC", "hdr", "ok"),
]


@pytest.mark.parametrize(("tags", "flags", "outcome"), _FILMS, ids=[t for t, _, _ in _FILMS])
def test_a_film_release(tags, flags, outcome):
    read = " ".join(w for w in ("Quiet Orchard 2021", flags) if w)
    _check(f"Quiet.Orchard.2021.{tags}-GRP", _movie(), read, outcome)


@pytest.mark.parametrize(
    "tags",
    [
        "2160p.WEB-DL.DV.P5.HEVC",
        "2160p.WEB-DL.DVHDR.HEVC",
        "2160p.WEB-DL.DVHDR10.HEVC",
        "2160p.WEB-DL.DoViHDR.HEVC",
        "2160p.WEB-DL.HDR.DVP8.HEVC",
        "2160p.WEB-DL.Dolby.Vision.HEVC",
    ],
)
def test_dolby_vision_is_refused_where_it_is_off(tags):
    verdict = _verdict(f"Quiet.Orchard.2021.{tags}-GRP", _movie(dolby_vision_allowed=False))
    assert [r.text for r in verdict.rejections] == ["Dolby Vision is not allowed"]


@pytest.mark.parametrize("tags", ["2160p.WEB-DL.HDR.HEVC", "1080p.BluRay.DVDRip.HDR"])
def test_hdr_without_dolby_vision_is_taken_where_dolby_vision_is_off(tags):
    ctx = _movie(dolby_vision_allowed=False, min_quality=q.DVD)
    assert _outcome(_verdict(f"Quiet.Orchard.2021.{tags}-GRP", ctx)) == "ok"


# --- Titles that hold the words ----------------------------------------------

_WORDY_FILMS = [
    ("Trailer Park Tales", 2021, "Trailer.Park.Tales.2021.1080p.BluRay.x264-GRP"),
    ("The Trailer", 2021, "The.Trailer.2021.1080p.BluRay.x264-GRP"),
    ("Extras", 2021, "Extras.2021.1080p.BluRay.x264-GRP"),
    ("Bonus", 2021, "Bonus.2021.1080p.WEB-DL-GRP"),
    ("Behind the Scenes", 2021, "Behind.the.Scenes.2021.1080p.WEB-DL-GRP"),
    ("The Making of Plans", 2021, "The.Making.of.Plans.2021.1080p.WEB-DL-GRP"),
    ("Quiet Orchard Part Two", 2024, "Quiet.Orchard.Part.Two.2024.1080p.WEB-DL-GRP"),
    ("The 3D Printer", 2021, "The.3D.Printer.2021.1080p.WEB-DL-GRP"),
    ("HC Andersen", 2021, "HC.Andersen.2021.1080p.WEB-DL-GRP"),
    ("DV", 2021, "DV.2021.1080p.BluRay-GRP"),
    ("05", 2021, "05.2021.1080p.BluRay-GRP"),
    ("Quiet Orchard", 2021, "Quiet.Orchard.2021.1080p.BluRay.x264-DV"),
    ("The French Dispatch", 2021, "The.French.Dispatch.2021.1080p.WEB-DL-GRP"),
    ("The Polish Wedding", 2021, "The.Polish.Wedding.2021.1080p.WEB-DL-GRP"),
    ("Dr PL", 2021, "Dr.PL.2021.1080p.WEB-DL-GRP"),
    ("The Interviews", 2021, "The.Interviews.2021.1080p.BluRay.x264-GRP"),
]


@pytest.mark.parametrize(
    ("title", "year", "name"), _WORDY_FILMS, ids=[t for t, _, _ in _WORDY_FILMS]
)
def test_a_film_whose_title_holds_the_words_is_taken(title, year, name):
    verdict = _verdict(name, _movie(title, year, dolby_vision_allowed=False))
    assert _outcome(verdict) == "ok"
    assert verdict.candidate.parsed.languages == ["unknown"]


_WORDY_EPISODES = [
    ("Trailer Park Tales", "Trailer.Park.Tales.S02E05.1080p.WEB-DL-GRP"),
    ("Extras", "Extras.S02E05.1080p.WEB-DL-GRP"),
    ("Extras", "Extras.S02.1080p.WEB-DL-GRP"),
    ("Bonus Round", "Bonus.Round.S02.COMPLETE.1080p.WEB-DL-GRP"),
    ("Part Two", "Part.Two.S02.1080p.WEB-DL-GRP"),
    ("Volume 2", "Volume.2.S02.1080p.WEB-DL-GRP"),
    ("3D Printers", "3D.Printers.S02E05.1080p.WEB-DL-GRP"),
    ("Harbour Lights", "Harbour.Lights.S02E05.3D.Printing.1080p.WEB-DL-GRP"),
    ("Harbour Lights", "Harbour.Lights.S02E05.The.Trailer.1080p.WEB-DL-GRP"),
    ("Harbour Lights", "Harbour.Lights.S02E05.Extras.1080p.WEB-DL-GRP"),
    ("Harbour Lights", "Harbour.Lights.S02E05.Part.2.720p.HDTV.x264-GRP"),
    ("Harbour Lights", "Harbour.Lights.S02E05.HC.Andersen.1080p.WEB-DL-GRP"),
    ("Harbour Lights", "Harbour.Lights.S02E05.Lektor.Lessons.1080p.WEB-DL-GRP"),
    ("Harbour Lights", "Harbour.Lights.S02E05.5.Days.Later.1080p.WEB-DL-GRP"),
    ("Harbour Lights", "Harbour.Lights.S02 - E05.1080p.WEB-DL-GRP"),
    ("Moon Tide", "[scnzbefnet][509103] Moon.Tide.S02E05.1080p.WEB-DL-GRP"),
]


@pytest.mark.parametrize(("title", "name"), _WORDY_EPISODES, ids=[n for _, n in _WORDY_EPISODES])
def test_a_show_or_episode_title_that_holds_the_words_is_taken(title, name):
    assert _outcome(_verdict(name, _show(title, _seasons(8, 8), season=2))) == "ok"


# --- Shows -------------------------------------------------------------------

_HARBOUR = _seasons(8, 8)

_SINGLES = [
    ("1080p.WEB-DL.H.264", "", "ok"),
    ("720p.HDTV.x264", "", "ok"),
    ("REPACK.1080p.WEB-DL", "", "ok"),
    ("v2.1080p.WEB-DL", "", "ok"),
    ("Japanese.Garden.1080p.WEB-DL", "", "ok"),
    ("The.French.Connection.1080p.WEB-DL", "", "ok"),
    ("1080p.SBS.WEB-DL", "", "ok"),
    ("Life.in.3D.1080p.WEB-DL", "", "ok"),
    ("GERMAN.DL.1080p.WEB-DL", "[de,unknown]", "ok"),
    ("1080p.WEB-DL.DV.HDR.H.265", "dv hdr", "ok"),
    ("2160p.WEB-DL.DVHDR.H.265", "dv hdr", "ok"),
    ("GERMAN.1080p.WEB-DL", "[de]", "profile"),
    ("FRENCH.1080p.WEB-DL", "[fr]", "profile"),
    ("PL.1080p.WEB-DL", "[pl]", "profile"),
    ("PLDUB.1080p.WEB-DL", "[pl]", "profile"),
    ("CZ.dabing.1080p.WEB-DL", "[cs]", "profile"),
    ("1080p.HC.WEBRip", "", "unfit"),
    ("HC.720p.HDTV.x264", "", "unfit"),
    ("HC.ENG.1080p.WEBRip", "", "unfit"),
    ("Pilot.HSBS.1080p", "", "unfit"),
    ("Pilot.Half-SBS.1080p", "", "unfit"),
    ("Pilot.HOU.1080p", "", "unfit"),
    ("KORSUB.1080p.WEB-DL", "", "unfit"),
    ("3D.1080p.BluRay", "", "unfit"),
    ("SUBPACK.1080p.WEB-DL", "", "unfit"),
    ("1080p.Subs.Only", "", "unfit"),
]


@pytest.mark.parametrize(("tags", "flags", "outcome"), _SINGLES, ids=[t for t, _, _ in _SINGLES])
def test_an_episode_release(tags, flags, outcome):
    read = " ".join(w for w in ("Harbour Lights S2 E5", flags) if w)
    ctx = _show("Harbour Lights", _HARBOUR, season=2)
    _check(f"Harbour.Lights.S02E05.{tags}-GRP", ctx, read, outcome)


_PACKS = [
    ("1080p.BluRay.x264", "", "ok"),
    ("COMPLETE.1080p.BluRay", "", "ok"),
    ("REPACK.1080p.WEB-DL", "", "ok"),
    ("2160p.WEB-DL.DV.HDR", "dv hdr", "ok"),
    ("1080p.BluRay.Multi.Subs", "", "ok"),
    ("1080p.BluRay.Plus.Extras", "", "ok"),
    ("1080p.BluRay+Extras", "", "ok"),
    ("COMPLETE.1080p.BluRay.Incl.Extras", "", "ok"),
    ("1080p.WEB-DL.ENG.PT.5.1", "[en]", "ok"),
    ("Extras.1080p.BluRay", "", "unfit"),
    ("Bonus.1080p.BluRay", "", "unfit"),
    ("Featurettes.1080p.BluRay", "", "unfit"),
    ("Deleted.Scenes.1080p.BluRay", "", "unfit"),
    ("Behind.The.Scenes.1080p.BluRay", "", "unfit"),
    ("Trailers.1080p.WEB-DL", "", "unfit"),
    ("Subpack.1080p.BluRay", "", "unfit"),
    ("NORDiC.SUBPACK.1080p", "", "unfit"),
    ("Part.1.1080p.WEB-DL", "", "unfit"),
    ("Part.Two.1080p.WEB-DL", "", "unfit"),
    ("Pt.2.1080p.WEB-DL", "", "unfit"),
    ("Vol.2.1080p.WEB-DL", "", "unfit"),
    ("Volume.1.1080p.WEB-DL", "", "unfit"),
    ("1080p.BluRay.HC", "", "unfit"),
    ("with.all.Extras.1080p.BluRay", "", "ok"),
    ("+.Specials.1080p.BluRay", "", "ok"),
    ("1080p.BluRay.DTS.Bonus.Features", "", "unfit"),
    ("Gag.Reel.1080p.BluRay", "", "unfit"),
    ("Bloopers.1080p.BluRay", "", "unfit"),
    ("Interviews.1080p.BluRay", "", "unfit"),
    ("Extra.1080p.BluRay", "", "unfit"),
    ("P1.1080p.BluRay", "", "unfit"),
    ("GERMAN.1080p.BluRay", "[de]", "profile"),
]


@pytest.mark.parametrize(("tags", "flags", "outcome"), _PACKS, ids=[t for t, _, _ in _PACKS])
def test_a_season_pack(tags, flags, outcome):
    read = " ".join(w for w in ("Harbour Lights S2 full", flags) if w)
    ctx = _show("Harbour Lights", _HARBOUR, season=2)
    _check(f"Harbour.Lights.S02.{tags}-GRP", ctx, read, outcome)


@pytest.mark.parametrize(
    ("marker", "seasons"),
    [
        ("Season.2", "2"),
        ("Season.2.Complete", "2"),
        ("S02.to.be.continued", "2"),
        ("S01-S03", "1+2+3"),
        ("S01-03", "1+2+3"),
        ("S01+S02", "1+2"),
        ("Seasons.1-3", "1+2+3"),
        ("Seasons.1.to.3", "1+2+3"),
        ("Seasons.1.thru.3", "1+2+3"),
        ("S01.to.S03", "1+2+3"),
        ("Season.1.and.2", "1+2"),
        ("Seasons.1.&.2", "1+2"),
        ("Season.01 - Season.03", "1+2+3"),
    ],
)
def test_a_pack_of_one_season_is_told_from_a_pack_of_several(marker, seasons):
    # One of season 1 is here, which a pack of several seasons is left for.
    here = {101: Standing(q.WEBDL_1080P)}
    ctx = replace(_show("Harbour Lights", _HARBOUR, season=2), standings=here)
    verdict = _verdict(f"Harbour.Lights.{marker}.1080p.BluRay-GRP", ctx)
    assert _read(verdict.candidate) == f"Harbour Lights S{seasons} full"
    several = "+" in seasons
    assert ("multi_season" in _outcome(verdict)) is several
    assert verdict.accepted is not several


# --- Anime, two seasons of twelve --------------------------------------------

_SORA = _seasons(12, 12, absolute=True)

_ANIME = [
    ("[GRP] Sora no Uta - 05 [1080p][WEB-DL]", "A5", "S1E5"),
    ("[GRP] Sora no Uta - 05v2 [1080p][WEB-DL]", "A5", "S1E5"),
    ("[GRP] Sora no Uta - 17 [1080p][WEB-DL]", "A17", "S2E5"),
    ("[GRP] Sora no Uta - 05 [BD 1080p HEVC FLAC]", "A5", "S1E5"),
    ("[GRP] Sora no Uta - 05 [1080p][WEB-DL][Multi-Subs]", "A5", "S1E5"),
    ("[GRP] Sora no Uta - 05 [1080p][WEB-DL][ENGDUB]", "A5 [en]", "S1E5"),
    ("[GRP] Sora no Uta - 05 [1080p][WEB-DL][Dual Audio]", "A5 [multi,en]", "S1E5"),
    ("Sora no Uta - 05 [1080p][WEB-DL]", "A5", "S1E5"),
    ("[GRP] Sora no Uta - 01-12 [1080p][WEB-DL][Batch]", "A1+2+3+4+5+6+7+8+9+10+11+12", "S1"),
    ("[GRP] Sora no Uta S2 - 05 [1080p][WEB-DL]", "S2 E5 A5", "S2E5"),
    ("[GRP] Sora no Uta S2 - 05v2 [1080p][WEB-DL]", "S2 E5 A5", "S2E5"),
    ("[GRP] Sora no Uta S02 - 05 [1080p][WEB-DL]", "S2 E5 A5", "S2E5"),
    ("[GRP] Sora no Uta Season 2 - 05 [1080p][WEB-DL]", "S2 E5 A5", "S2E5"),
    ("[GRP] Sora no Uta (Season 2) - 05 [1080p][WEB-DL]", "S2 E5 A5", "S2E5"),
    ("Sora no Uta S2 - 05 [1080p][WEB-DL]", "S2 E5 A5", "S2E5"),
    ("Sora no Uta Season 2 - 05 [1080p][WEB-DL]", "S2 E5 A5", "S2E5"),
    ("[GRP] Sora no Uta S1 - 05 [1080p][WEB-DL]", "S1 E5 A5", "S1E5"),
    # an absolute number beside the season
    ("[GRP] Sora no Uta S2 - 17 [1080p][WEB-DL]", "S2 E17 A17", "S2E5"),
    (
        "[GRP] Sora no Uta S2 - 01-12 [1080p][WEB-DL]",
        "S2 E1+2+3+4+5+6+7+8+9+10+11+12 A1+2+3+4+5+6+7+8+9+10+11+12",
        "S2",
    ),
    ("[GRP] Sora no Uta S02E05 [1080p][WEB-DL]", "S2 E5", "S2E5"),
    (
        "Sora no Uta S2 - 01-12 [1080p][WEB-DL][Batch]",
        "S2 E1+2+3+4+5+6+7+8+9+10+11+12 A1+2+3+4+5+6+7+8+9+10+11+12",
        "S2",
    ),
    (
        "Sora no Uta Season 2 - 01-12 [1080p][WEB-DL]",
        "S2 E1+2+3+4+5+6+7+8+9+10+11+12 A1+2+3+4+5+6+7+8+9+10+11+12",
        "S2",
    ),
    ("[GRP] Sora no Uta (Season 2) [1080p][WEB-DL][Multi-Subs] (Batch)", "S2 full", "S2"),
    ("[GRP] Sora no Uta S2 [05][1080p][WEB-DL]", "S2 E5 A5", "S2E5"),
    ("[GRP] Sora no Uta 13-24 [1080p][WEB-DL]", "A13+14+15+16+17+18+19+20+21+22+23+24", "S2"),
    ("Sora no Uta Episode 01-12 [1080p][WEB-DL]", "A1+2+3+4+5+6+7+8+9+10+11+12", "S1"),
    ("Sora.no.Uta.S01E05.1080p.WEB-DL.ENG.DUB-GRP", "S1 E5 [en]", "S1E5"),
]


@pytest.mark.parametrize(("name", "read", "taken"), _ANIME, ids=[n for n, _, _ in _ANIME])
def test_an_anime_release(name, read, taken):
    verdict = _verdict(name, _show("Sora no Uta", _SORA, anime=True))
    assert _read(verdict.candidate) == f"Sora no Uta {read}"
    assert _outcome(verdict) == "ok"
    held = [e for e in _SORA if e.id in verdict.candidate.episode_ids]
    first = held[0]
    whole = f"S{first.season}" if len(held) == 12 else f"S{first.season}E{first.number}"
    assert whole == taken


@pytest.mark.parametrize(
    ("name", "outcome"),
    [
        # a half episode is a recap, not the episode it follows
        ("[GRP] Sora no Uta - 05.5 [1080p][WEB-DL]", "no_episode"),
        ("[GRP] Sora no Uta S2 - 05.5 [1080p][WEB-DL]", "no_episode"),
        ("[GRP] Sora no Uta Episode 05.5 [1080p][WEB-DL]", "no_episode"),
        ("[GRP] Sora no Uta [05.5][1080p][WEB-DL]", "no_episode"),
        ("Sora no Uta - 05.5 [1080p][WEB-DL]", "no_episode"),
        ("[GRP] Sora no Uta - NCOP1 [1080p][WEB-DL]", "no_episode"),
        ("[GRP] Sora no Uta - OVA 01 [1080p][WEB-DL]", "no_episode"),
        ("[GRP] Sora no Uta S3 - 05 [1080p][WEB-DL]", "no_episode"),
        ("[GRP] Sora no Uta S02E05.5 [1080p][WEB-DL]", "no_episode"),
        ("Sora.no.Uta.S01E12.5.1080p.WEB-DL-GRP", "no_episode"),
        ("[GRP] Sora no Uta S2 - Episode 4 [1080p][WEB-DL]", "no_episode"),
        ("[GRP] Sora no Uta S2 [Vol.1][BD 1080p]", "unfit"),
        ("[GRP] Sora no Uta S2 (Part 2) [BD 1080p]", "unfit"),
        ("[GRP] Sora no Uta - 05 [1080p][WEB-DL][HardSub FRE]", "unfit"),
    ],
)
def test_an_anime_release_that_is_not_an_episode_is_refused(name, outcome):
    assert _outcome(_verdict(name, _show("Sora no Uta", _SORA, anime=True))) == outcome


@pytest.mark.parametrize(
    ("episodes", "number"),
    [
        # one stored season where the site counts two: its "S2 - 05" is not absolute 5
        (_seasons(24, absolute=True), "S2 - 05"),
        (_seasons(24), "S2 - 05"),
        # season 1 stated, and only the second season has the number
        (_seasons(12, 12, absolute=True), "S1 - 17"),
    ],
    ids=["one-season", "no-absolutes", "other-season"],
)
def test_a_season_and_number_that_could_be_two_episodes_is_refused(episodes, number):
    ctx = _show("Sora no Uta", episodes, anime=True)
    verdict = _verdict(f"[GRP] Sora no Uta {number} [1080p][WEB-DL]", ctx)
    assert _outcome(verdict) == "no_episode"


@pytest.mark.parametrize(
    ("episodes", "number", "taken"),
    [
        # the scene's numbering says where the site's second season is
        (
            tuple(
                Episode(n, 1, n, n, scene_season=1 + (n > 12), scene_number=(n - 1) % 12 + 1)
                for n in range(1, 25)
            ),
            "S2 - 05",
            (17,),
        ),
        # no absolute numbers known: the stored season is the only reading
        (_seasons(12, 12), "S2 - 05", (205,)),
        # season 1 is shorter than the number, so only one reading has it
        (_seasons(12, 24, absolute=True), "S2 - 05", (205,)),
        # the season named has the number, whatever it also is counted through the show
        (_seasons(12, 24, absolute=True), "S2 - 13", (213,)),
        (_seasons(12, 24, absolute=True), "S2 - 24", (224,)),
        (_seasons(12, 24, absolute=True), "S2 - 12-13", (212, 213)),
    ],
    ids=["scene-season", "no-absolutes", "unequal-seasons", "13-of-24", "24-of-24", "range"],
)
def test_a_season_and_number_with_one_reading_is_taken(episodes, number, taken):
    ctx = _show("Sora no Uta", episodes, anime=True)
    verdict = _verdict(f"[GRP] Sora no Uta {number} [1080p][WEB-DL]", ctx)
    assert (_outcome(verdict), verdict.candidate.episode_ids) == ("ok", taken)


@pytest.mark.parametrize(
    ("title", "name", "outcome"),
    [
        ("Night Harbor", "Night.Harbor.S02.1080p.BluRay.Extras-GRP", "unfit"),
        ("Night Harbor", "Night.Harbor.S02.720p.BluRay.Featurettes-GRP", "unfit"),
        ("Night Harbor", "Night.Harbor.S02.1080p.BluRay+Extras-GRP", "ok"),
        ("Moon Tide", "[Group] Moon Tide S02 [BD 1080p][Extras]", "unfit"),
        ("Night Harbor", "Night.Harbor.S02E05.Pilot.HSBS.1080p", "unfit"),
        ("Night Harbor", "Night.Harbor.S02E05.Pilot.Half-SBS.1080p", "unfit"),
    ],
)
def test_a_season_or_episode_by_its_whole_name(title, name, outcome):
    assert _outcome(_verdict(name, _show(title, _seasons(8, 8), season=2))) == outcome


@pytest.mark.parametrize(
    ("title", "name", "anime", "held"),
    [
        ("Moon Tide", "[Group] Moon Tide - 05 - 100 Nights [1080p]", True, "5"),
        ("Moon Tide", "[Group] Moon Tide - 01-12 [1080p]", True, "1-12"),
        ("Moon Tide", "[Group] Moon Tide - 01 - 12 [1080p]", True, "1-12"),
        ("Moon Tide", "[Group] Moon Tide - 01 - 12 Batch [1080p]", True, "1-12"),
        ("Moon Tide", "[Group] Moon Tide S2 - 05 - 100 Nights [1080p]", True, "105"),
        ("Moon Tide", "Moon Tide S2 [05] [1080p]", True, "105"),
        ("Moon Tide", "Moon Tide S2 [05] [1080p]", False, "105"),
        ("Night Harbor", "Night.Harbor.S02.EP01-EP10.1080p", False, "101-110"),
        ("Night Harbor", "Night.Harbor.S02.EP01-10.1080p", False, "101-110"),
        ("Moon Tide", "[Group] Moon Tide EP01-EP10 [1080p]", True, "1-10"),
        # from episode 1, two numbers as long as each other are a range, whatever follows
        *(
            ("Moon Tide", f"[Group] Moon Tide - 01 - 12 {tags}", True, "1-12")
            for tags in (
                "BDRip 1080p",
                "WEBRip 1080p",
                "BDRemux 1080p",
                "v2 [1080p]",
                "REPACK [1080p]",
                "Uncensored [1080p]",
                "+ OVA [1080p]",
                "AV1 1080p",
                "NF 1080p",
                "{1080p}",
                "(1080p)",
                "END [1080p]",
                "BD [1080p]",
                "Dual Audio [1080p]",
                "Completed [1080p]",
                "Final [1080p]",
                "TV [1080p]",
                "Raw [1080p]",
                "+ OVAs [1080p]",
                "Multiple Subtitle [1080p]",
            )
        ),
        ("Moon Tide", "[Group] Moon Tide S2 - 01 - 12 1080p WEBRip", True, "101-112"),
        ("Moon Tide", "[Group]_Moon_Tide_-_01_-_12_HEVC", True, "1-12"),
        ("Moon Tide", "[Group] Moon Tide - 01 - 12-GRP", True, "1-12"),
        ("Moon Tide", "[Group] Moon Tide - 001 - 024 BDRip", True, "1-24"),
        ("Moon Tide", "[Group] Moon Tide - 13 - 24 WEBRip", True, "13-24"),
        ("Moon Tide", "[Group] Moon Tide - 99 - 100 [1080p]", True, "99-100"),
        # from a later episode, a range only when a bracket, a "+" or release tags come next
        *(
            ("Moon Tide", f"[Group] Moon Tide - 13 - 24 {tags}", True, "13-24")
            for tags in (
                "BDRip 1080p",
                "[1080p]",
                "+ OVA [1080p]",
                "v2 [1080p]",
                "Dual Audio [1080p]",
                "Batch [1080p]",
                "END",
                "x265 10bit",
                "WEB-DL H.264",
                "Multi-Subs [1080p]",
                "DD+5.1 [1080p]",
                "+OVA [1080p]",
                "FLAC 2.0",
                "AAC 2.0",
                "DDP 5.1",
                "H 264",
                "English Dub [1080p]",
                "Eng Subs [1080p]",
            )
        ),
        ("Moon Tide", "[Group] Moon Tide - 07 - 10 Years Later 1080p", True, "7"),
        ("Moon Tide", "[Group] Moon Tide - 05 - 12 Day Trip [1080p]", True, "5"),
        ("Moon Tide", "[Group] Moon Tide - 05 - 12 Web of Lies [1080p]", True, "5"),
        ("Moon Tide", "[Group] Moon Tide - 05 - 10 Proper Manners [1080p]", True, "5"),
        ("Moon Tide", "[Group] Moon Tide - 13 - 24 Revised [1080p]", True, "13"),
        ("Moon Tide", "[Group] Moon Tide - 05 - 10 French Dressing [1080p]", True, "5"),
        # a title, or a title's number
        ("Moon Tide", "[Group] Moon Tide - 11 - 511 Kinderheim [1080p]", True, "11"),
        ("Moon Tide", "[Group] Moon Tide - 05 - 12 Angry Days [1080p]", True, "5"),
        ("Moon Tide", "[Group] Moon Tide - 05 - 04 [1080p]", True, "5"),
        # a bracketed resolution is not an episode
        ("Night Harbor", "Night.Harbor.S01.[720].WEB-DL", False, "1-100"),
        ("Night Harbor", "Night.Harbor.S01.[576].WEB-DL", True, "1-100"),
        ("Moon Tide", "[Group] Moon Tide S2 [720]", True, "101-200"),
    ],
)
def test_how_many_episodes_a_name_holds(title, name, anime, held):
    """*held* is the ids of the first and last, of two seasons of 100: 105 is the second's fifth."""
    episodes = tuple(Episode(n, 1 + n // 101, (n - 1) % 100 + 1, absolute=n) for n in range(1, 201))
    ids = _candidate(name, _show(title, episodes, anime=anime)).episode_ids
    first, _, last = held.partition("-")
    assert ids == tuple(range(int(first), int(last or first) + 1))


@pytest.mark.parametrize(
    "name",
    [
        "[Group] Moon Tide S2 [480]",
        "[Group] Moon Tide S2 [576]",
        "Moon Tide S2 [720]",
        "[Group] Moon Tide S2 [1080]",
    ],
)
def test_a_bracketed_resolution_after_a_season_is_no_episode_number(name):
    series = _candidate(name, _show("Moon Tide", _seasons(8), anime=True)).parsed.series
    assert series is not None
    assert (series.episodes, series.absolute_episodes) == ((), ())


@pytest.mark.parametrize(
    ("name", "first", "last"),
    [
        ("[Group] Moon Tide (480-492) [BD 1080p]", 480, 492),
        ("[Group] Moon Tide (720-732) [BD 1080p]", 720, 732),
        ("[Group] Moon Tide [1080][1080p]", 1080, 1080),
    ],
)
def test_a_bracketed_number_with_no_season_is_the_episode(name, first, last):
    series = _candidate(name, _show("Moon Tide", _seasons(8), anime=True)).parsed.series
    assert series is not None
    assert series.absolute_episodes == tuple(range(first, last + 1))


# --- The indexer's id stands for the name -------------------------------------


@pytest.mark.parametrize(
    ("name", "outcome"),
    [
        ("Quiet.Orchard.Trailer.2021.1080p.WEB-DL-GRP", "unfit"),
        ("Quiet Orchard - Official Trailer (2021) 1080p WEB-DL", "unfit"),
        ("Quiet.Orchard.Extras.2021.1080p.BluRay-GRP", "unfit"),
        ("Quiet.Orchard.3D.2021.1080p.BluRay-GRP", "unfit"),
        ("The.Quiet.Orchard.Story.2021.1080p.BluRay-GRP", "ok"),
        ("Silent.Grove.2021.1080p.BluRay-GRP", "ok"),
    ],
)
def test_a_film_the_id_vouches_for_is_judged_by_what_follows_its_known_title(name, outcome):
    ctx = replace(_movie(), tmdb_id=55)
    verdict = evaluate(_candidate(name, ctx, tagged=55), ctx, blocklisted=False, free_bytes=None)
    assert _outcome(verdict) == outcome


@pytest.mark.parametrize("words", ["Extras", "Bonus", "Part.2"])
def test_a_season_the_id_vouches_for_is_judged_by_what_follows_its_known_title(words):
    ctx = replace(_show("Night Harbor", _seasons(8, 8), season=2), tvdb_id=55)
    name = f"Night.Harbor.{words}.S02.1080p.WEB-DL-GRP"
    verdict = evaluate(_candidate(name, ctx, tagged=55), ctx, blocklisted=False, free_bytes=None)
    # Nothing dates it, so the words after the title are another title's.
    assert _outcome(verdict) == "wrong_title"


# --- A tag at the end of a name with no release group -------------------------


@pytest.mark.parametrize(
    ("tags", "flags"),
    [
        ("H.265.HDR-DV", "dv hdr"),
        ("H.265.HDR10-DV", "dv hdr"),
        ("H.265.HDR10+-DV", "dv hdr"),
        ("HDR-DV x265", "dv hdr"),
        ("H.265.DV-HDR10", "dv hdr"),
        ("H.265.DoVi-HDR", "dv hdr"),
    ],
)
def test_a_picture_tag_is_not_read_as_the_release_group(tags, flags):
    ctx = _movie(dolby_vision_allowed=False)
    candidate = _candidate(f"Quiet.Orchard.2021.2160p.WEB-DL.{tags}", ctx)
    assert _read(candidate) == f"Quiet Orchard 2021 {flags}"
    assert candidate.parsed.release_group is None


@pytest.mark.parametrize("tag", ["Half-SBS", "H-SBS", "Full-SBS", "Half-OU", "3D-HSBS"])
def test_a_3d_tag_is_not_read_as_the_release_group(tag):
    assert _outcome(_verdict(f"Quiet.Orchard.2021.1080p.BluRay.{tag}", _movie())) == "unfit"


def test_a_season_that_says_it_includes_its_extras_is_taken():
    ctx = _show("Harbour Lights", _HARBOUR, season=2)
    name = "Harbour Lights Season 2 (Includes Extras) 1080p BluRay-GRP"
    assert _outcome(_verdict(name, ctx)) == "ok"


# --- The language of the file already there ----------------------------------


def _with_file(languages: list[str], original: str = "en") -> TitleContext:
    ctx = _movie(refuse_without_preferred_language=False)
    score = ctx.merged.language_score(languages, original)
    sound = ctx.merged.sound(languages, original)
    return replace(
        ctx,
        original_language=original,
        standings={7: Standing(q.WEBDL_720P, score=score, sound=sound)},
    )


@pytest.mark.parametrize(
    ("there", "original", "tags", "outcome"),
    [
        (["en"], "en", "FRENCH.1080p.BluRay", "not_an_upgrade,profile"),
        (["unknown"], "en", "GERMAN.1080p.BluRay", "not_an_upgrade,profile"),
        (["en"], "fr", "1080p.BluRay", "not_an_upgrade"),
        (["en"], "en", "1080p.BluRay", "ok"),
        (["en"], "en", "MULTi.1080p.BluRay", "ok"),
        (["en"], "fr", "ENG.1080p.BluRay", "ok"),
        (["de"], "en", "FRENCH.1080p.BluRay", "profile"),
    ],
)
def test_a_better_picture_never_costs_the_preferred_language(there, original, tags, outcome):
    verdict = _verdict(f"Quiet.Orchard.2021.{tags}-GRP", _with_file(there, original))
    assert _outcome(verdict) == outcome
    # a person who picks it may still have it
    picks = {RejectionKind.EXISTING_FILE, RejectionKind.GROUP}
    assert all(r.kind in picks for r in verdict.rejections)
