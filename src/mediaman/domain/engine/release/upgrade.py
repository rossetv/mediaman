"""Whether a release should replace the file a title already has.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
DecisionEngine/Specifications/UpgradableSpecification.cs and UpgradeAllowedSpecification.cs,
Copyright (c) Team Sonarr and Team Radarr, GPL-3.0.

A wrong answer here loses or churns a good file, so the rules are narrow: a replacement is only
ever a strictly better quality below the cutoff, a higher revision (of the same quality once the
cutoff is met), or at equal quality and revision a better language score while the file is below
the cutoff or scores below zero, and only where the language also ranks better as releases are
ranked (``Standing.heard``). And a file in the preferred language is never traded for one
that is not, however good its picture; one that may be in it, never for one known not to be.
Nor is any file traded for a copy whose language suits the home less.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import PREFERRED_LANGUAGE_SCORE, QualityProfile


@dataclass(frozen=True)
class Standing:
    """What is compared between the file a title has and a release on offer."""

    quality: q.Quality
    revision: q.Revision = field(default_factory=q.Revision)
    #: ``QualityProfile.language_score`` of the release; Dolby Vision never counts here.
    score: int = 0
    release_group: str | None = None
    #: The name of the release a file came from, where it is known.
    release_name: str | None = None
    #: It may be another show's, or a person keeps it: only a person has it replaced.
    left_alone: bool = False
    #: How long it runs, in seconds, where that was read.
    length: float | None = None
    #: Its languages do not say whether it holds the preferred one.
    language_open: bool = False
    #: ``QualityProfile.sound`` of its languages, as releases are ranked by: smaller is better.
    sound: int = 0
    #: ``QualityProfile.is_third`` of them, which ranks releases of one ``sound``.
    third: bool = False
    #: The engine fetched it though its quality was not stated: one that states a quality may
    #: replace it.
    unknown_gives_way: bool = False

    @property
    def heard(self) -> tuple[int, bool]:
        """How its languages rank, smaller is better."""
        return self.sound, self.third


def gives_up_language(current: Standing, score: int) -> bool:
    """Whether the file holds the preferred language and a release of this language score does
    not, or the file may hold it and the release is known not to."""
    # Only a release known to hold the preferred language scores this high.
    return current.score >= PREFERRED_LANGUAGE_SCORE > score or (
        current.language_open and score < 0
    )


def is_upgrade(
    profile: QualityProfile,
    current: Standing | None,
    candidate: Standing,
    *,
    series_type: str = "standard",
) -> bool:
    """True when ``candidate`` should replace ``current``; the caller has checked it is acceptable."""
    if current is None:
        return True
    # A file off the ladder is never replaced; one of unknown quality only where the engine chose
    # it knowing that, and only by one of 720p or more, so never twice: it may well be a good copy,
    # which an SD one would not better.
    current_rank = profile.rank(current.quality)
    candidate_rank = profile.rank(candidate.quality)
    if current_rank is None or candidate_rank is None:
        return False
    if current.quality == q.UNKNOWN and not (
        current.unknown_gives_way
        and candidate.quality.resolution >= 720
        and profile.upgrades_allowed
    ):
        return False
    if gives_up_language(current, candidate.score) or candidate.heard > current.heard:
        return False
    # With upgrades off the profile's minimum is the cutoff: a file below it still climbs to it.
    cutoff_rank = profile.cutoff_rank if profile.upgrades_allowed else profile.min_rank
    below_cutoff = current_rank < cutoff_rank
    if candidate_rank != current_rank:
        return below_cutoff and candidate_rank > current_rank
    if candidate.revision != current.revision:
        return candidate.revision > current.revision and _revision_allowed(
            profile, current, candidate, series_type, below_cutoff
        )
    # Where the home names no language every score is 0, and a foreign file (sound 2) still goes.
    gains = candidate.score > current.score or (
        current.sound == 2 and candidate.score == current.score == 0
    )
    # Language alone never gives up a file that may hold the preferred one.
    if current.language_open or not gains or candidate.heard >= current.heard:
        return False
    # At the cutoff only a file that scores below zero (the wrong language) is worth replacing.
    return below_cutoff or (profile.upgrades_allowed and current.score < 0)


def _revision_allowed(
    profile: QualityProfile,
    current: Standing,
    candidate: Standing,
    series_type: str,
    below_cutoff: bool,
) -> bool:
    if not profile.upgrade_revisions:
        return False
    # Once the cutoff is met a proper must be of the very quality the file has: no WEB-DL proper
    # for a WEBRip file.
    if not below_cutoff and current.quality != candidate.quality:
        return False
    a, b = current.release_group, candidate.release_group
    same_group = a is not None and b is not None and a.lower() == b.lower()
    # A repack fixes the same group's release; an anime v2 may be another group's re-encode.
    if candidate.revision.is_repack or series_type == "anime":
        return same_group
    return True
