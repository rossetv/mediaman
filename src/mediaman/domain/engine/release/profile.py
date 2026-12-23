"""Quality profile: what a library accepts, where upgrading stops and how releases are scored.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
Profiles/Qualities/QualityProfile.cs, Copyright (c) Team Sonarr and Team Radarr, GPL-3.0.

A profile is one per library kind; a title may override single fields on top of it
(``merged``). Quality positions are tiers of the kind's ladder, so WEBRip and WEB-DL count as
the same step.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, fields, replace
from typing import Any

from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.language import MULTI, UNKNOWN
from mediaman.domain.tv.cast.tracks import LANGUAGES

PREFERRED_LANGUAGE_SCORE = 100
ORIGINAL_LANGUAGE_SCORE = 50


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
        if original_language in _NO_ORIGINAL:
            return False
        ours = _alike(original_language)
        wanted = {*ours, self.preferred_language or "en"}
        return not any(_has_language(languages, w, w if w in ours else None) for w in wanted)

    def sound(self, languages: list[str], original_language: str | None) -> int:
        """How the audio of a release suits the home, best first: 0 holds what it asks for, 1
        the original where only another language is asked for, 2 neither.

        No language named asks for the original. A release naming none is taken to be in it,
        and no release is a 2 where the original is not known.
        """
        original = None if original_language in _NO_ORIGINAL else original_language
        ours = _alike(original)
        untagged = UNKNOWN in languages
        keeps = untagged or MULTI in languages or not ours.isdisjoint(languages)
        if self.preferred_language is None:
            return 0 if original is None or keeps else 2
        if self._holds(languages, self.preferred_language, original):
            return 0
        if original is None:
            return 0 if self.prefer_original_language and untagged else 1
        if not keeps:
            return 2
        return 0 if self.prefer_original_language else 1

    def file_sound(self, languages: list[str], original_language: str | None) -> int:
        """``sound`` of a file already there. A home that names no language keeps what it has:
        only a file ``is_foreign`` calls foreign is given up for its language."""
        named = self.preferred_language or self.prefer_original_language
        if not named and not self.is_foreign(languages, original_language):
            return 0
        return self.sound(languages, original_language)

    def is_third(self, languages: list[str], original_language: str | None) -> bool:
        """Whether a release is known to be in another language than the one asked for, where the
        original is not known and so cannot say: ``sound`` puts it level with an untagged one."""
        wish = self.preferred_language
        if wish is None or original_language not in _NO_ORIGINAL or UNKNOWN in languages:
            return False
        return not self._holds(languages, wish, None)

    def language_tie(self, languages: list[str], original_language: str | None) -> tuple[int, int]:
        """Orders releases that are otherwise as good as each other, smaller first.

        Where a language and the original are both asked for, one holding both, then by
        ``language_score``. Anywhere else one language before several.
        """
        wish = self.preferred_language
        original = None if original_language in _NO_ORIGINAL else original_language
        ours = _alike(original)
        if self.prefer_original_language and wish and original and wish not in ours:
            both = self._holds(languages, wish, original) and any(
                _has_language(languages, code, code) for code in ours
            )
            return int(not both), -self.language_score(languages, original)
        return int(MULTI in languages or len(languages) > 1), 0

    def _holds(self, languages: list[str], wish: str, original: str | None) -> bool:
        """``_has_language``, with a multi-audio release that may hold *wish* counted."""
        has = _has_language(languages, wish, wish if wish in _alike(original) else original)
        return has is True or (has is None and MULTI in languages)

    def leaves_open(self, languages: list[str], original_language: str | None = None) -> bool:
        """Whether a file of these languages may or may not hold the preferred one."""
        code = self.preferred_language
        if code is None:
            return False
        if MULTI in languages:
            return code not in languages and code != original_language
        return _has_language(languages, code, original_language) is None

    def refusals(
        self,
        name: str,
        quality: q.Quality,
        *,
        languages: list[str],
        dolby_vision: bool,
        original_language: str | None = None,
        size_mb: float | None = None,
        runtime_minutes: float | None = None,
    ) -> Iterator[tuple[str, str]]:
        """Every rule that will not take a release, each with why in words.

        The rule is ``lo``, ``hi``, ``dv``, ``terms``, ``language``, ``small`` or ``big``; it is
        ``never`` for a quality no setting of a profile can allow.
        """
        if quality.always_rejected:
            yield "never", "it is a raw Blu-ray or DVD disc"
        elif not self.allows(quality):
            rank = self.rank(quality)
            side = "hi" if rank is not None and rank > self._ladder_rank(self.max_quality) else "lo"
            if quality == q.UNKNOWN:
                yield side, "its name does not say the quality"
            elif quality.source in q.CINEMA_SOURCES:
                yield side, "it is a cinema recording"
            else:
                where = "above" if side == "hi" else "below"
                yield side, f"its picture is {where} what is allowed"
        if dolby_vision and not self.dolby_vision_allowed:
            yield "dv", "Dolby Vision is not allowed"
        for term in self.refused_terms:
            # Posts join "remux" to the disc's name ("BDRemux"), where the word alone misses it.
            remux = term.lower() == "remux" and quality.modifier is q.Modifier.REMUX
            if remux or _term_regex(term).search(name):
                yield "terms", f"it has the refused word “{term}”"
                break
        if self.refuse_without_preferred_language:
            wanted = self.preferred_language
            original = original_language
            if wanted is None and self.prefer_original_language and original is not None:
                # TMDB writes Cantonese as "cn"; release names give "yue".
                wanted = original = "yue" if original == "cn" else original
            if wanted is not None and _has_language(languages, wanted, original) is False:
                named = LANGUAGES.get(wanted)
                missing = f"no {named} sound" if named else "no sound in the language asked for"
                yield "language", f"it has {missing}"
        if size_mb is not None and runtime_minutes:
            per_minute = size_mb / runtime_minutes
            if self.min_mb_per_minute is not None and per_minute < self.min_mb_per_minute:
                yield "small", "smaller than the minimum size"
            if self.max_mb_per_minute is not None and per_minute > self.max_mb_per_minute:
                yield "big", "larger than the maximum size"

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
        """The first of ``refusals``, or None when the profile will take the release."""
        found = self.refusals(
            name,
            quality,
            languages=languages,
            dolby_vision=dolby_vision,
            original_language=original_language,
            size_mb=size_mb,
            runtime_minutes=runtime_minutes,
        )
        return next(found, None)


#: Codes a source and a release may give one language by: TMDB writes Cantonese as "cn".
_ALIKE = (frozenset({"cn", "yue", "zh"}), frozenset({"no", "nb", "nn"}))
#: What a source writes where a title has no original language, or none it knows.
_NO_ORIGINAL = (None, "xx", "zxx")
#: Fields an override may clear with None.
_OPTIONAL = frozenset({"preferred_language", "min_mb_per_minute", "max_mb_per_minute"})
_OVERRIDABLE = frozenset(f.name for f in fields(QualityProfile) if f.name != "kind")


def validate_override(profile: QualityProfile, override: Mapping[str, Any]) -> None:
    """Raise ValueError when ``override`` cannot be laid over ``profile``."""
    profile.merged(override)


def _alike(code: str | None) -> frozenset[str]:
    """The codes that stand for the language of *code*, none for None."""
    if code is None:
        return frozenset()
    return next((same for same in _ALIKE if code in same), frozenset({code}))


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
