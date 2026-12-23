"""Quality profile: what a library accepts, where upgrading stops and how releases are scored.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
Profiles/Qualities/QualityProfile.cs, Copyright (c) Team Sonarr and Team Radarr, GPL-3.0.

A profile is one per library kind; a title may override single fields on top of it
(``merged``). Quality positions are tiers of the kind's ladder, so WEBRip and WEB-DL count as
the same step.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from typing import Any

from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.language import MULTI, UNKNOWN

PREFERRED_LANGUAGE_SCORE = 100
ORIGINAL_LANGUAGE_SCORE = 50
DOLBY_VISION_SCORE = 1


@dataclass(frozen=True)
class QualityProfile:
    kind: q.Kind
    min_quality: q.Quality
    max_quality: q.Quality
    #: Upgrading stops once a file reaches this quality.
    cutoff: q.Quality
    upgrades_allowed: bool = True
    #: Whether a proper or repack (a higher revision) replaces the same quality.
    upgrade_revisions: bool = True
    dolby_vision_allowed: bool = True
    preferred_language: str | None = None
    prefer_original_language: bool = False
    refuse_without_preferred_language: bool = False
    refused_terms: tuple[str, ...] = ()
    min_mb_per_minute: float | None = None
    max_mb_per_minute: float | None = None

    def __post_init__(self) -> None:
        low, mid, high = (
            self._ladder_rank(x) for x in (self.min_quality, self.cutoff, self.max_quality)
        )
        if not low <= mid <= high:
            raise ValueError("min <= cutoff <= max does not hold")

    def _ladder_rank(self, quality: q.Quality) -> int:
        rank = self.rank(quality)
        if quality == q.UNKNOWN:
            raise ValueError("min, cutoff and max cannot be Unknown")
        if rank is None:
            raise ValueError("min, cutoff and max must be qualities on the ladder")
        return rank

    def rank(self, quality: q.Quality) -> int | None:
        return q.rank(self.kind, quality)

    @property
    def cutoff_rank(self) -> int:
        return self._ladder_rank(self.cutoff)

    @property
    def min_rank(self) -> int:
        return self._ladder_rank(self.min_quality)

    def allows(self, quality: q.Quality) -> bool:
        rank = self.rank(quality)
        if rank is None:
            return False
        return self._ladder_rank(self.min_quality) <= rank <= self._ladder_rank(self.max_quality)

    def merged(self, override: Mapping[str, Any]) -> QualityProfile:
        """This profile with a per-title ``override`` laid over it.

        An absent key inherits; a key set to None clears an optional field; ``refused_terms`` are
        added to the library's. Raises ValueError for an unknown key, a None on a required field,
        or a result that is not a valid profile.
        """
        changes: dict[str, Any] = {}
        for key, value in override.items():
            if key not in _OVERRIDABLE:
                raise ValueError(f"unknown profile override field {key!r}")
            if value is None:
                if key not in _OPTIONAL:
                    raise ValueError(f"profile override cannot clear {key}")
            elif key == "refused_terms":
                if isinstance(value, str):
                    raise ValueError("refused_terms must be a list of terms, not one string")
                value = (*self.refused_terms, *(t for t in value if t not in self.refused_terms))
            changes[key] = value
        try:
            return replace(self, **changes)
        except ValueError as exc:
            raise ValueError(
                f"the profile override does not fit the library profile: {exc}"
            ) from exc

    def language_score(self, languages: list[str], original_language: str | None = None) -> int:
        score = 0
        if self.preferred_language is not None:
            has = _has_language(languages, self.preferred_language, original_language)
            score += {True: PREFERRED_LANGUAGE_SCORE, False: -PREFERRED_LANGUAGE_SCORE, None: 0}[
                has
            ]
        if (
            self.prefer_original_language
            and original_language is not None
            and _has_language(languages, original_language, original_language)
        ):
            score += ORIGINAL_LANGUAGE_SCORE
        return score

    def is_foreign(self, languages: list[str], original_language: str | None) -> bool:
        """Whether a release of these languages is known to hold neither the title's original one
        nor the preferred one, which is English where the rules name none."""
        if original_language is None:
            return False
        ours = next((same for same in _ALIKE if original_language in same), {original_language})
        wanted = {*ours, self.preferred_language or "en"}
        return not any(_has_language(languages, w, w if w in ours else None) for w in wanted)

    def leaves_open(self, languages: list[str], original_language: str | None = None) -> bool:
        """Whether a file of these languages may or may not hold the preferred one."""
        code = self.preferred_language
        if code is None:
            return False
        if MULTI in languages:
            return code not in languages and code != original_language
        return _has_language(languages, code, original_language) is None

    def ranking_score(
        self, languages: list[str], dolby_vision: bool, original_language: str | None = None
    ) -> int:
        """Ranks candidates against each other: language first, Dolby Vision as a tie-break.

        Never use it to decide whether a candidate replaces a file; ``language_score`` does that.
        """
        dv = DOLBY_VISION_SCORE if dolby_vision and self.dolby_vision_allowed else 0
        return self.language_score(languages, original_language) + dv

    def refusal(
        self,
        name: str,
        quality: q.Quality,
        *,
        languages: list[str],
        dolby_vision: bool,
        original_language: str | None = None,
        size_mb: float | None = None,
        runtime_minutes: float | None = None,
    ) -> tuple[str, str] | None:
        """The rule that will not take a release and why in words, or None when it will.

        The rule is ``lo``, ``hi``, ``dv``, ``terms``, ``language``, ``small`` or ``big``; it is
        ``never`` for a quality no setting of a profile can allow.
        """
        if quality.always_rejected:
            return "never", f"{quality} is never taken"
        if not self.allows(quality):
            rank = self.rank(quality)
            side = "hi" if rank is not None and rank > self._ladder_rank(self.max_quality) else "lo"
            return side, f"{quality} is outside the allowed qualities"
        if dolby_vision and not self.dolby_vision_allowed:
            return "dv", "Dolby Vision is not allowed"
        for term in self.refused_terms:
            # Posts join "remux" to the disc's name ("BDRemux"), where the word alone misses it.
            remux = term.lower() == "remux" and quality.modifier is q.Modifier.REMUX
            if remux or _term_regex(term).search(name):
                return "terms", f"contains the refused term {term!r}"
        if self.refuse_without_preferred_language:
            wanted = self.preferred_language
            if wanted is None and self.prefer_original_language and original_language is not None:
                # TMDB writes Cantonese as "cn"; release names give "yue".
                wanted = "yue" if original_language == "cn" else original_language
                original_language = wanted
            if wanted is not None and _has_language(languages, wanted, original_language) is False:
                return "language", f"not in {wanted}"
        if size_mb is not None and runtime_minutes:
            per_minute = size_mb / runtime_minutes
            if self.min_mb_per_minute is not None and per_minute < self.min_mb_per_minute:
                return "small", "smaller than the minimum size"
            if self.max_mb_per_minute is not None and per_minute > self.max_mb_per_minute:
                return "big", "larger than the maximum size"
        return None

    def rejection(
        self,
        name: str,
        quality: q.Quality,
        *,
        languages: list[str],
        dolby_vision: bool,
        original_language: str | None = None,
        size_mb: float | None = None,
        runtime_minutes: float | None = None,
    ) -> str | None:
        """Why this profile will not take a release, or None when it will."""
        refused = self.refusal(
            name,
            quality,
            languages=languages,
            dolby_vision=dolby_vision,
            original_language=original_language,
            size_mb=size_mb,
            runtime_minutes=runtime_minutes,
        )
        return None if refused is None else refused[1]


#: Codes a source and a release may give one language by: TMDB writes Cantonese as "cn".
_ALIKE = (frozenset({"cn", "yue", "zh"}), frozenset({"no", "nb", "nn"}))
#: Fields an override may clear with None.
_OPTIONAL = frozenset({"preferred_language", "min_mb_per_minute", "max_mb_per_minute"})
_OVERRIDABLE = frozenset(f.name for f in fields(QualityProfile) if f.name != "kind")


def validate_override(profile: QualityProfile, override: Mapping[str, Any]) -> None:
    """Raise ValueError when ``override`` cannot be laid over ``profile``."""
    profile.merged(override)


def _has_language(languages: list[str], code: str, original: str | None) -> bool | None:
    """Whether the release carries ``code`` audio; None when it does not say and cannot be inferred.

    An untagged release is in the title's original language. A multi-audio one holds what it names
    and the original; naming nothing but that, it may hold any other, though English is not
    taken for granted.
    """
    if code in languages:
        return True
    if MULTI in languages:
        if code == original:
            return True
        if set(languages) - {MULTI, UNKNOWN, original}:
            return None if original is None else False
        return None if code == "en" else True
    if UNKNOWN in languages:
        return None if original is None else original == code
    return False


def _term_regex(term: str) -> re.Pattern[str]:
    words = [re.escape(w) for w in term.split()]
    body = r"[\s._-]+".join(words) if words else r"(?!)"
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])", re.IGNORECASE)
