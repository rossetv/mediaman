"""Putting releases in order, merging the same post from several indexers, and picking the set."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine.decide import rank as rank_module
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.rank import best_set, merge_twins, rank
from mediaman.domain.engine.decide.types import Candidate, Episode, TitleContext, Unit
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import QualityProfile
from mediaman.domain.engine.release.upgrade import Standing

MB = 1024 * 1024
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
POSTED = NOW - timedelta(hours=5)
PROFILE = QualityProfile(
    kind="tv", min_quality=q.HDTV_720P, max_quality=q.BLURAY_1080P, cutoff=q.WEBDL_1080P
)
EPISODES = tuple(Episode(100 + n, 1, n) for n in range(1, 5))
WANTED = frozenset(e.id for e in EPISODES)
EP = "Example.Show.S01E02.1080p.WEB-DL-GRP"


def _ctx(**changes) -> TitleContext:
    fields = {
        "unit": Unit("tv", 1, 1),
        "names": ("Example Show",),
        "profile": PROFILE,
        "merged": PROFILE,
        "episodes": EPISODES,
        "wanted": WANTED,
    }
    return TitleContext(**{**fields, **changes})


def _cand(
    name: str = EP,
    *,
    guid: str | None = None,
    indexer: int = 1,
    priority: int = 25,
    size: int = 2000 * MB,
    posted: datetime | None = POSTED,
    ctx: TitleContext | None = None,
) -> Candidate:
    item = NewznabItem(
        title=name,
        guid=guid or f"{indexer}-{name}",
        link="https://indexer.example.invalid/get/1",
        size=size,
        pubdate=posted,
        indexer_id=indexer,
        categories=(5040,),
        grabs=None,
        tvdbid=None,
        imdbid=None,
        tmdbid=None,
        tvmazeid=None,
    )
    return build_candidate(item, ctx or _ctx(), indexer_priority=priority)


def _order(candidates: list[Candidate], ctx: TitleContext | None = None) -> list[str]:
    return [c.name for c in rank(candidates, ctx or _ctx(), now=NOW)]


def test_better_quality_beats_everything_after_it() -> None:
    low = _cand("Example.Show.S01E02.720p.WEB-DL-GRP", priority=1, size=9000 * MB)
    high = _cand("Example.Show.S01E02.1080p.WEB-DL-GRP", priority=50, size=100 * MB)
    assert _order([low, high]) == [high.name, low.name]


def test_webrip_and_webdl_of_one_tier_fall_through_to_the_next_rule() -> None:
    webdl = _cand("Example.Show.S01E02.1080p.WEB-DL-GRP", priority=30)
    webrip = _cand("Example.Show.S01E02.1080p.WEBRip-GRP", priority=10)
    assert _order([webdl, webrip]) == [webrip.name, webdl.name]


def test_a_proper_beats_the_original_of_the_same_quality() -> None:
    original = _cand("Example.Show.S01E02.1080p.WEB-DL-GRP", priority=1)
    proper = _cand("Example.Show.S01E02.PROPER.1080p.WEB-DL-GRP", priority=50)
    assert _order([original, proper]) == [proper.name, original.name]


def test_the_preferred_language_beats_a_better_indexer_and_dolby_vision_breaks_a_tie() -> None:
    profile = QualityProfile(
        kind="tv",
        min_quality=q.HDTV_720P,
        max_quality=q.BLURAY_1080P,
        cutoff=q.WEBDL_1080P,
        preferred_language="de",
    )
    ctx = _ctx(profile=profile, merged=profile)
    english = _cand("Example.Show.S01E02.1080p.WEB-DL-GRP", priority=1, ctx=ctx)
    german = _cand("Example.Show.S01E02.German.1080p.WEB-DL-GRP", priority=50, ctx=ctx)
    assert _order([english, german], ctx) == [german.name, english.name]

    plain = _cand("Example.Show.S01E02.1080p.WEB-DL-GRP", priority=1)
    dv = _cand("Example.Show.S01E02.1080p.DV.HDR.WEB-DL-GRP", priority=50)
    assert dv.dolby_vision
    assert _order([plain, dv]) == [dv.name, plain.name]


def test_a_season_pack_outranks_a_single_episode_of_the_same_quality() -> None:
    single = _cand(EP, priority=1)
    pack = _cand("Example.Show.S01.1080p.WEB-DL-GRP", priority=50)
    assert pack.season_pack and len(pack.episode_ids) == 4
    assert _order([single, pack]) == [pack.name, single.name]


def test_a_standard_show_prefers_fewer_episodes_and_an_anime_more() -> None:
    one = _cand("Example.Show.S01E01.1080p.WEB-DL-GRP")
    two = _cand("Example.Show.S01E01E02.1080p.WEB-DL-GRP", guid="two")
    assert len(one.episode_ids) == 1 and len(two.episode_ids) == 2
    assert _order([two, one]) == [one.name, two.name]
    assert _order([one, two], _ctx(series_type="anime")) == [two.name, one.name]


def test_the_earlier_episode_comes_first() -> None:
    later = _cand("Example.Show.S01E03.1080p.WEB-DL-GRP", priority=1)
    earlier = _cand("Example.Show.S01E01.1080p.WEB-DL-GRP", priority=50)
    assert _order([later, earlier]) == [earlier.name, later.name]


def test_a_lower_indexer_priority_number_wins() -> None:
    a = _cand(guid="a", indexer=1, priority=40, size=3000 * MB)
    b = _cand(guid="b", indexer=2, priority=10, size=1000 * MB, posted=POSTED - timedelta(days=9))
    assert [c.guid for c in rank([a, b], _ctx(), now=NOW)] == ["b", "a"]


def test_a_newer_post_wins_by_age_bucket_and_a_small_gap_does_not() -> None:
    fresh = _cand(guid="fresh", indexer=1, size=1000 * MB, posted=NOW - timedelta(hours=2))
    stale = _cand(guid="stale", indexer=2, size=3000 * MB, posted=NOW - timedelta(days=20))
    assert [c.guid for c in rank([stale, fresh], _ctx(), now=NOW)] == ["fresh", "stale"]

    # five and six hours old share a bucket, so the larger one wins on size
    a = _cand(guid="a", indexer=1, size=1000 * MB, posted=NOW - timedelta(hours=5))
    b = _cand(guid="b", indexer=2, size=3000 * MB, posted=NOW - timedelta(hours=6))
    assert [c.guid for c in rank([a, b], _ctx(), now=NOW)] == ["b", "a"]


def test_age_falls_in_buckets_under_an_hour_a_day_a_week_then_by_log() -> None:
    def newer_wins(newer: timedelta, older: timedelta) -> bool:
        # the older one is the larger, so only the age bucket can put the newer one first
        a = _cand(guid="newer", indexer=1, size=1000 * MB, posted=NOW - newer)
        b = _cand(guid="older", indexer=2, size=3000 * MB, posted=NOW - older)
        return [c.guid for c in rank([b, a], _ctx(), now=NOW)] == ["newer", "older"]

    assert newer_wins(timedelta(minutes=30), timedelta(hours=3))
    assert newer_wins(timedelta(hours=23), timedelta(hours=25))
    assert newer_wins(timedelta(days=6), timedelta(days=8))
    assert newer_wins(timedelta(days=8), timedelta(days=40))
    # eight and twenty days share a log bucket, so the larger one wins on size
    assert not newer_wins(timedelta(days=8), timedelta(days=20))


def test_a_release_with_no_posting_time_ranks_as_the_oldest() -> None:
    unknown = _cand(guid="unknown", indexer=1, posted=None)
    old = _cand(guid="old", indexer=2, posted=NOW - timedelta(days=900))
    assert [c.guid for c in rank([unknown, old], _ctx(), now=NOW)] == ["old", "unknown"]


def test_the_larger_release_wins_when_all_else_is_equal() -> None:
    small = _cand(guid="small", indexer=1, size=1000 * MB)
    large = _cand(guid="large", indexer=2, size=1800 * MB)
    assert [c.guid for c in rank([small, large], _ctx(), now=NOW)] == ["large", "small"]


def test_twins_merge_into_the_best_indexer_with_the_others_as_fallbacks() -> None:
    worse = _cand(guid="w", indexer=2, priority=30, size=2000 * MB)
    better = _cand(
        EP.lower().replace(".", " "),
        guid="b",
        indexer=1,
        priority=5,
        size=2000 * MB + MB,
        posted=POSTED + timedelta(seconds=90),
    )
    [merged] = merge_twins([worse, better])
    assert (merged.indexer_id, merged.guid) == (1, "b")
    assert [(f.indexer_id, f.guid) for f in merged.fallbacks] == [(2, "w")]
    assert merged.fallbacks[0].fallbacks == ()


def test_a_merge_keeps_the_fallbacks_a_twin_already_had() -> None:
    third = _cand(guid="t", indexer=3, priority=40)
    carrying = _cand(guid="c", indexer=1, priority=20)
    carrying = Candidate(**{**carrying.__dict__, "fallbacks": (third,)})
    best = _cand(guid="b", indexer=2, priority=5)
    [merged] = merge_twins([carrying, best])
    assert [f.guid for f in merged.fallbacks] == ["c", "t"]


def test_the_same_item_seen_twice_is_not_its_own_fallback() -> None:
    [merged] = merge_twins([_cand(guid="a", indexer=1), _cand(guid="a", indexer=1)])
    assert merged.fallbacks == ()


def test_releases_that_differ_in_size_time_or_name_stay_apart() -> None:
    base = _cand(guid="base", indexer=1, size=2000 * MB)
    other_size = _cand(guid="size", indexer=2, size=2000 * MB + 3 * MB)  # 0.15%
    other_time = _cand(guid="time", indexer=3, posted=POSTED + timedelta(minutes=3))
    other_name = _cand("Example.Show.S01E02.1080p.WEB-DL-OTHER", guid="name", indexer=4)
    no_time = _cand(guid="none", indexer=5, posted=None)
    merged = merge_twins([base, other_size, other_time, other_name, no_time])
    assert [c.guid for c in merged] == ["base", "size", "time", "name", "none"]


def test_rank_merges_twins_before_ordering() -> None:
    a = _cand(guid="a", indexer=1, priority=20)
    b = _cand(guid="b", indexer=2, priority=10)
    ranked = rank([a, b], _ctx(), now=NOW)
    assert [c.guid for c in ranked] == ["b"] and [f.guid for f in ranked[0].fallbacks] == ["a"]


def _set(ranked: list[Candidate], ctx: TitleContext | None = None) -> list[str]:
    return [c.name for c in best_set(ranked, ctx or _ctx())]


def test_the_best_set_takes_the_pack_and_not_the_episodes_it_holds() -> None:
    pack = _cand("Example.Show.S01.1080p.WEB-DL-GRP")
    single = _cand("Example.Show.S01E02.1080p.WEB-DL-GRP")
    ranked = rank([single, pack], _ctx(), now=NOW)
    assert _set(ranked) == [pack.name]


def test_a_lower_quality_pack_does_not_displace_the_better_episodes_it_holds() -> None:
    pack = _cand("Example.Show.S01.480p.WEB-DL-GRP")
    singles = [_cand(f"Example.Show.S01E0{n}.1080p.WEB-DL-GRP") for n in range(1, 5)]
    ranked = rank([pack, *singles], _ctx(), now=NOW)
    assert ranked[-1].name == pack.name
    assert _set(ranked) == [s.name for s in singles]


def test_the_best_set_takes_episodes_that_do_not_overlap() -> None:
    e1 = _cand("Example.Show.S01E01.1080p.WEB-DL-GRP")
    e2 = _cand("Example.Show.S01E02.1080p.WEB-DL-GRP")
    e2_again = _cand("Example.Show.S01E02.720p.WEB-DL-OTHER", guid="again")
    multi = _cand("Example.Show.S01E02E03.1080p.WEB-DL-GRP", guid="multi")
    ctx = _ctx(standings={103: Standing(q.HDTV_720P)})
    assert _set([e1, e2, e2_again, multi], ctx) == [e1.name, e2.name]


def test_a_pack_a_person_chose_is_not_put_behind_the_single_episodes() -> None:
    there = {101: Standing(q.HDTV_720P)}
    pack = _cand("Example.Show.S01.1080p.WEB-DL-GRP", ctx=_ctx(standings=there))
    missing = replace(pack, episode_ids=(102, 103, 104))
    singles = [_cand(f"Example.Show.S01E0{n}.1080p.WEB-DL-GRP") for n in (2, 3, 4)]
    ctx = _ctx(standings=there, chosen=frozenset({(pack.indexer_id, pack.guid)}))
    assert _set([missing, *singles], ctx) == [pack.name]


def test_the_best_set_skips_what_holds_no_wanted_episode() -> None:
    ctx = _ctx(wanted=frozenset({102}))
    e1 = _cand("Example.Show.S01E01.1080p.WEB-DL-GRP")
    e2 = _cand("Example.Show.S01E02.1080p.WEB-DL-GRP")
    assert _set([e1, e2], ctx) == [e2.name]


def test_a_better_single_of_an_episode_there_does_not_push_out_the_pack_with_a_missing_one() -> (
    None
):
    ctx = _ctx(standings={n: Standing(q.HDTV_720P) for n in (101, 102, 103)})
    pack = _cand("Example.Show.S01.720p.WEB-DL-GRP", ctx=ctx)
    better = _cand("Example.Show.S01E01.1080p.WEB-DL-GRP", ctx=ctx)
    assert _set([better, pack], ctx) == [pack.name]


def test_a_single_of_one_missing_episode_does_not_put_another_out_of_reach() -> None:
    ctx = _ctx(standings={n: Standing(q.HDTV_720P) for n in (101, 102)})
    pack = _cand("Example.Show.S01.720p.WEB-DL-GRP", ctx=ctx)
    fourth = _cand("Example.Show.S01E04.1080p.WEB-DL-GRP", ctx=ctx)
    third = _cand("Example.Show.S01E03.720p.WEB-DL-GRP", ctx=ctx)
    assert _set([fourth, pack], ctx) == [pack.name]
    # With the other to be had on its own, the better singles still stand.
    assert _set([fourth, pack, third], ctx) == [fourth.name, third.name]


def test_a_movie_takes_the_best_one() -> None:
    ctx = _ctx(unit=Unit("movie", 7), episodes=(), wanted=frozenset({7}))
    first = _cand("The.Lord.of.Things.2014.1080p.BluRay-GRP", ctx=ctx)
    second = _cand("The.Lord.of.Things.2014.720p.BluRay-GRP", guid="x", ctx=ctx)
    assert _set([first, second], ctx) == [first.name]


def test_releases_of_different_names_are_never_compared_for_twins(monkeypatch) -> None:
    compared = []
    monkeypatch.setattr(rank_module, "_twins", lambda a, b: compared.append((a, b)))
    candidates = [_cand(f"Example.Show.S01E02.1080p.WEB-DL-G{n}", guid=str(n)) for n in range(20)]

    assert merge_twins(candidates) == candidates
    assert compared == []


# --- Language -------------------------------------------------------------


def _best_first(tags: list[str], original: str, size: str = "1080p", **rules) -> list[str]:
    """The tags of *tags* in the order their copies are taken, the first given the best indexer."""
    profile = PROFILE.merged(rules)
    ctx = _ctx(profile=profile, merged=profile, original_language=original)
    named = {f"Example.Show.S01E02.{t}{size}.WEB-DL-GRP": t for t in tags}
    copies = [_cand(name, priority=i + 1, ctx=ctx) for i, name in enumerate(named)]
    return [named[c.name] for c in rank(copies, ctx, now=NOW)]


def test_the_original_beats_a_dub_where_no_language_is_named() -> None:
    assert _best_first(["GERMAN.", ""], "en") == ["", "GERMAN."]


def test_the_named_language_beats_the_original_however_good_the_picture() -> None:
    profile = PROFILE.merged({"preferred_language": "en"})
    ctx = _ctx(profile=profile, merged=profile, original_language="ja")
    english = _cand("Example.Show.S01E02.ENGLISH.720p.WEB-DL-GRP", ctx=ctx)
    japanese = _cand("Example.Show.S01E02.1080p.WEB-DL-GRP", ctx=ctx)
    assert _order([japanese, english], ctx) == [english.name, japanese.name]


@pytest.mark.parametrize("original", ["fr", "ja"])
def test_with_both_asked_for_the_picture_decides_between_the_two(original) -> None:
    own = {"fr": "FRENCH.", "ja": "JAPANESE."}[original]
    profile = PROFILE.merged({"preferred_language": "en", "prefer_original_language": True})
    ctx = _ctx(profile=profile, merged=profile, original_language=original)
    for better, worse in ((own, "ENGLISH."), ("ENGLISH.", own)):
        high = _cand(f"Example.Show.S01E02.{better}1080p.WEB-DL-GRP", priority=50, ctx=ctx)
        low = _cand(f"Example.Show.S01E02.{worse}720p.WEB-DL-GRP", priority=1, ctx=ctx)
        assert _order([low, high], ctx) == [high.name, low.name]


@pytest.mark.parametrize("original", ["fr", "ja"])
def test_with_both_asked_for_a_copy_holding_both_goes_first_then_english(original) -> None:
    own = {"fr": "FRENCH.", "ja": "JAPANESE."}[original]
    both = f"{own}ENGLISH."
    order = _best_first(
        ["", "ENGLISH.", both],
        original,
        preferred_language="en",
        prefer_original_language=True,
    )
    assert order == [both, "ENGLISH.", ""]


@pytest.mark.parametrize("rules", [{}, {"preferred_language": "en"}], ids=["none", "english"])
def test_a_plain_copy_goes_before_a_multi_one(rules) -> None:
    assert _best_first(["MULTi.", ""], "en", **rules) == ["", "MULTi."]


def test_a_better_picture_goes_before_a_plain_copy() -> None:
    assert _best_first(["DV.HDR.MULTi.", ""], "en") == ["DV.HDR.MULTi.", ""]


def test_dolby_vision_breaks_no_tie_where_it_is_not_allowed() -> None:
    profile = PROFILE.merged({"dolby_vision_allowed": False})
    ctx = _ctx(profile=profile, merged=profile)
    plain = _cand("Example.Show.S01E02.1080p.WEB-DL-GRP", priority=1, ctx=ctx)
    dv = _cand("Example.Show.S01E02.1080p.DV.WEB-DL-GRP", priority=50, ctx=ctx)
    assert _order([dv, plain], ctx) == [plain.name, dv.name]


@pytest.mark.parametrize(
    ("poor", "size"),
    [("THIN", 250 * MB), ("VOSTFR", 2000 * MB)],
    ids=["thin", "french subtitles"],
)
def test_a_poor_copy_goes_after_a_plain_one_of_a_lower_quality(poor, size) -> None:
    ctx = _ctx(runtime_minutes=40)
    plain = _cand("Example.Show.S01E02.720p.WEB-DL-GRP", size=1000 * MB, ctx=ctx)
    other = _cand(f"Example.Show.S01E02.{poor}.1080p.WEB-DL-GRP", size=size, ctx=ctx)
    assert _order([other, plain], ctx) == [plain.name, other.name]


@pytest.mark.parametrize(
    ("tags", "before_plain"),
    [("DV.HDR.WEB-DL", True), ("DV.BluRay", True), ("DV.WEB-DL", False)],
    ids=["with hdr", "on a disc", "alone on the web"],
)
def test_dolby_vision_goes_first_only_with_a_picture_behind_it(tags, before_plain) -> None:
    plain = "BluRay" if "BluRay" in tags else "WEB-DL"
    dv = _cand(f"Example.Show.S01E02.1080p.{tags}-GRP", priority=50)
    # The better indexer would put the plain copy first where the picture did not tell.
    other = _cand(f"Example.Show.S01E02.1080p.{plain}-GRP", priority=1 if before_plain else 99)
    assert (_order([other, dv])[0] == dv.name) is before_plain


def test_a_raw_anime_copy_goes_after_a_subtitled_one_of_a_lower_quality() -> None:
    ctx = _ctx(series_type="anime", episodes=(Episode(102, 1, 2, absolute=2),))
    raw = _cand("[Someone-Raws] Example Show - 02 [1080p][WEB-DL]", ctx=ctx)
    subbed = _cand("[Someone] Example Show - 02 [720p][WEB-DL]", ctx=ctx)
    assert _order([raw, subbed], ctx) == [subbed.name, raw.name]


@pytest.mark.parametrize("prefer_original", [False, True], ids=["language", "language or original"])
def test_an_untagged_copy_goes_before_a_third_language_where_no_original_is_known(prefer_original):
    profile = PROFILE.merged(
        {"preferred_language": "fr", "prefer_original_language": prefer_original}
    )
    ctx = _ctx(profile=profile, merged=profile)
    plain = _cand("Example.Show.S01E02.720p.WEB-DL-GRP", ctx=ctx)
    german = _cand("Example.Show.S01E02.GERMAN.1080p.WEB-DL-GRP", posted=NOW, ctx=ctx)
    assert _order([german, plain], ctx) == [plain.name, german.name]


def test_dolby_vision_alone_replaces_a_dub_only_where_nothing_else_comes() -> None:
    ctx = _ctx(dubbed=frozenset({102}))
    alone = _cand("Example.Show.S01E02.2160p.DV.WEB-DL-GRP", ctx=ctx)
    plain = _cand("Example.Show.S01E02.720p.WEB-DL-GRP", ctx=ctx)
    wide = QualityProfile(
        kind="tv", min_quality=q.HDTV_720P, max_quality=q.BLURAY_2160P, cutoff=q.BLURAY_2160P
    )
    ctx = replace(ctx, profile=wide, merged=wide)

    assert _order([alone, plain], ctx) == [plain.name, alone.name]
    assert _order([alone, plain], replace(ctx, dubbed=frozenset())) == [alone.name, plain.name]


def test_hdr_counts_in_the_picture_without_dolby_vision() -> None:
    plain = _cand("Example.Show.S01E02.1080p.WEB-DL-GRP", priority=1)
    hdr = _cand("Example.Show.S01E02.MULTi.1080p.HDR.WEB-DL-GRP", priority=50)
    both = _cand("Example.Show.S01E02.1080p.DV.HDR.WEB-DL-GRP", priority=99)
    assert _order([plain, hdr, both]) == [both.name, hdr.name, plain.name]


def test_a_name_of_no_stated_quality_goes_behind_every_known_one() -> None:
    bare = _cand("Example.Show.S01E02-GRP", priority=1)
    # Small enough to be taken only where there is no other.
    thin = _cand("Example.Show.S01E02.720p.WEB-DL-GRP", priority=50, size=100 * MB)
    ctx = _ctx(runtime_minutes=40)

    assert _order([bare, thin], ctx) == [thin.name, bare.name]
