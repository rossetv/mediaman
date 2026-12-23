"""Of two copies, the one put first is never replaced by the other: a home that took the right one
does not fetch it again."""

from __future__ import annotations

import json
from dataclasses import replace
from itertools import combinations, product

import pytest

from mediaman.domain.engine.decide.profiles import file_standing
from mediaman.domain.engine.decide.rank import rank
from mediaman.domain.engine.decide.specs import _upgrade, evaluate
from mediaman.domain.engine.decide.types import Candidate, TitleContext
from mediaman.domain.engine.release import quality as q

from .test_rank import MB, NOW, PROFILE, _cand, _ctx

_WIDE = replace(PROFILE, cutoff=q.BLURAY_1080P)
_LANGUAGES = ("", "JAPANESE.", "ENGLISH.", "GERMAN.", "FRENCH.", "JAPANESE.GERMAN.", "MULTi.",
              "MULTi.GERMAN.")  # fmt: skip
_PICTURES = ("", "HDR.", "DV.HDR.", "DV.")
# 2000 MB for 40 minutes is a full copy at either size, 150 MB a very small one.
_COPIES = tuple(product(_LANGUAGES, _PICTURES, ("720p", "1080p"), (2000, 150)))


def _copies(ctx: TitleContext) -> list[Candidate]:
    return [
        _cand(f"Example.Show.S01E02.{lang}{pic}{res}.WEB-DL-G{n}", size=mb * MB, ctx=ctx)
        for n, (lang, pic, res, mb) in enumerate(_COPIES)
    ]


def _on_disk(c: Candidate) -> dict:
    return {
        "quality_known": 1,
        "quality_name": c.quality.name,
        "revision_version": 1,
        "revision_real": 0,
        "languages": json.dumps(list(c.languages)),
        "release_group": c.parsed.release_group,
        "release_title": c.name,
    }


@pytest.mark.parametrize("original", ["en", "ja", None], ids=["english", "japanese", "unknown"])
@pytest.mark.parametrize(
    "asked",
    [
        {},
        {"prefer_original_language": True},
        {"preferred_language": "en"},
        {"preferred_language": "de"},
        {"preferred_language": "de", "prefer_original_language": True},
    ],
    ids=["nothing", "original", "english", "german", "german or original"],
)
def test_the_copy_put_first_is_never_replaced_by_the_other(asked, original) -> None:
    profile = _WIDE.merged(asked)
    ctx = _ctx(profile=profile, merged=profile, original_language=original, runtime_minutes=40)
    takeable = [
        c for c in _copies(ctx) if evaluate(c, ctx, blocklisted=False, free_bytes=None).accepted
    ]
    ordered = rank(takeable, ctx, now=NOW)
    standings = [file_standing(_on_disk(c), profile, original) for c in ordered]
    swaps = [
        (ordered[i].name, ordered[j].name)
        for i, j in combinations(range(len(ordered)), 2)
        if _replaces(ordered[j], replace(ctx, standings={102: standings[i]}))
    ]
    assert not swaps, f"{len(swaps)} pairs, of them {swaps[:3]}"


def _replaces(other: Candidate, ctx: TitleContext) -> bool:
    return not _upgrade(other, ctx)
