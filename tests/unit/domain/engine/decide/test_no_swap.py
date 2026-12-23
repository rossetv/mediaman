"""No file is replaced by a copy the order of choice puts lower, so no two copies swap for ever."""

from __future__ import annotations

import json
from dataclasses import replace
from itertools import product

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
def test_no_file_is_replaced_by_a_copy_put_lower(asked, original) -> None:
    profile = _WIDE.merged(asked)
    ctx = _ctx(profile=profile, merged=profile, original_language=original, runtime_minutes=40)
    # A file may be one the home would not take now; only what it takes can replace it.
    ordered = rank(_copies(ctx), ctx, now=NOW)
    takeable = {
        c.name for c in ordered if evaluate(c, ctx, blocklisted=False, free_bytes=None).accepted
    }
    worse = []
    for i, there in enumerate(ordered):
        rows = [_on_disk(there)]
        if there.languages == ("unknown",):
            rows.append({**rows[0], "languages": "[]"})
        for row in rows:
            held = replace(ctx, standings={102: file_standing(row, profile, original)})
            worse += [
                (there.name, row["languages"], c.name)
                for c in ordered[i + 1 :]
                if c.name in takeable and not _upgrade(c, held, every=False)
            ]
    assert not worse, f"{len(worse)} pairs, of them {worse[:3]}"
