"""Whether a release should replace the file a title already has.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
DecisionEngine/Specifications/UpgradableSpecification.cs and UpgradeAllowedSpecification.cs,
Copyright (c) Team Sonarr and Team Radarr, GPL-3.0.

A wrong answer here loses or churns a good file, so the rules are narrow: a replacement is only
ever a strictly better quality, a higher revision, or at equal quality and revision a better score;
and none once the file has reached the cutoff.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import QualityProfile


@dataclass(frozen=True)
class Standing:
    """What is compared between the file a title has and a release on offer."""

    quality: q.Quality
    revision: q.Revision = field(default_factory=q.Revision)
    #: ``QualityProfile.score`` of the release.
    score: int = 0
    release_group: str | None = None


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
    if not profile.upgrades_allowed:
        return False
    # A file of unknown quality, or one off the ladder, is never replaced.
    current_rank = profile.rank(current.quality)
    if current_rank is None or current.quality == q.UNKNOWN or current_rank >= profile.cutoff_rank:
        return False
    candidate_rank = profile.rank(candidate.quality)
    if candidate_rank is None:
        return False
    if candidate_rank != current_rank:
        return candidate_rank > current_rank
    if candidate.revision != current.revision:
        return candidate.revision > current.revision and _revision_allowed(
            profile, current, candidate, series_type
        )
    return candidate.score > current.score


def _revision_allowed(
    profile: QualityProfile, current: Standing, candidate: Standing, series_type: str
) -> bool:
    if not profile.upgrade_revisions:
        return False
    if series_type == "anime":
        # An anime v2 may be a different group's re-encode, not a fix of the same release.
        a, b = current.release_group, candidate.release_group
        return a is not None and b is not None and a.lower() == b.lower()
    return True
