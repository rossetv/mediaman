"""Quality profiles as the engine stores them, read into ``QualityProfile``, and where a file
stands against one.

A profile row names its columns as the table does (``cutoff_quality``, ``min_mb_per_min``)
and holds qualities by name; a title's overrides are stored the same way. A file whose
quality is unknown, or names no quality on the ladder, counts as at the cutoff: it is never
upgraded, so an unreadable file is not downloaded again and again.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Mapping
from typing import Any

from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.language import MULTI, UNKNOWN
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.release.profile import QualityProfile
from mediaman.domain.engine.release.upgrade import Standing

logger = logging.getLogger(__name__)

#: A row as sqlite3 gives it, or as a dict.
Row = sqlite3.Row | Mapping[str, Any]

_QUALITIES: dict[str, q.Quality] = {
    quality.name.casefold(): quality
    for kind in ("tv", "movie")
    for tier in q.ladder(kind)
    for quality in tier
} | {q.BRDISK.name.casefold(): q.BRDISK, q.RAWHD.name.casefold(): q.RAWHD}

# Column name -> QualityProfile field name, where they differ.
_FIELDS = {
    "min_quality": "min_quality",
    "cutoff_quality": "cutoff",
    "max_quality": "max_quality",
    "upgrades_allowed": "upgrades_allowed",
    "upgrade_revisions": "upgrade_revisions",
    "dolby_vision_allowed": "dolby_vision_allowed",
    "preferred_language": "preferred_language",
    "prefer_original_language": "prefer_original_language",
    "refuse_without_preferred": "refuse_without_preferred_language",
    "refused_terms": "refused_terms",
    "min_mb_per_min": "min_mb_per_minute",
    "max_mb_per_min": "max_mb_per_minute",
}
_QUALITY_COLUMNS = frozenset({"min_quality", "cutoff_quality", "max_quality"})
_FLAG_COLUMNS = frozenset(
    {
        "upgrades_allowed", "upgrade_revisions", "dolby_vision_allowed",
        "prefer_original_language", "refuse_without_preferred",
    }
)  # fmt: skip


def quality_named(name: str | None) -> q.Quality:
    """The quality of that name, or Unknown for a name on no ladder."""
    if not name:
        return q.UNKNOWN
    return _QUALITIES.get(name.casefold(), q.UNKNOWN)


def _value(column: str, value: Any) -> Any:
    if value is None:
        return None
    if column in _QUALITY_COLUMNS:
        quality = quality_named(value)
        if quality == q.UNKNOWN:
            raise ValueError(f"unknown quality in {column}: {value!r}")
        return quality
    if column in _FLAG_COLUMNS:
        return bool(value)
    if column == "refused_terms":
        terms = json.loads(value) if isinstance(value, str) else value
        if not isinstance(terms, list) or not all(isinstance(t, str) for t in terms):
            raise ValueError(f"refused_terms must be a list of terms: {value!r}")
        return tuple(terms)
    return value


def profile_from_row(row: Row) -> QualityProfile:
    """A profile row, as engine_quality_profiles holds it; ValueError when it is not valid."""
    # A sqlite3.Row's ``in`` looks at its values, so the names are taken first.
    columns = set(row.keys())
    fields = {
        field: _value(column, row[column])
        for column, field in _FIELDS.items()
        if column in columns and row[column] is not None
    }
    return QualityProfile(kind=row["kind"], **fields)


def with_overrides(
    profile: QualityProfile, overrides: str | Mapping[str, Any] | None
) -> QualityProfile:
    """``profile`` with a title's stored overrides laid over it (named as the table's columns).

    Refused terms are added to the profile's; ValueError for an unknown column or a result that
    is not a valid profile.
    """
    changes = json.loads(overrides) if isinstance(overrides, str) else overrides
    if not changes:
        return profile
    if not isinstance(changes, Mapping):
        raise ValueError(f"profile overrides must be an object: {overrides!r}")
    unknown = set(changes) - set(_FIELDS)
    if unknown:
        raise ValueError(f"unknown profile override fields: {sorted(unknown)}")
    return profile.merged({_FIELDS[c]: _value(c, v) for c, v in changes.items()})


def base_and_merged(
    library_row: Row | None,
    own_row: Row | None,
    overrides: str | Mapping[str, Any] | None,
) -> tuple[QualityProfile, QualityProfile] | None:
    """The profile a title's releases are judged against, and the one it uses.

    The base is the library's profile (the title's own when the library has none); the merged
    one is the title's own profile, else the library's, with its overrides laid over. None when
    neither the title nor its library names a profile.
    """
    base_row = library_row if library_row is not None else own_row
    if base_row is None:
        return None
    base = profile_from_row(base_row)
    chosen = profile_from_row(own_row) if own_row is not None else base
    return base, with_overrides(chosen, overrides)


def file_quality(file_row: Row) -> q.Quality:
    """The quality a file row records; Unknown when it was not known or names none."""
    if not file_row["quality_known"]:
        return q.UNKNOWN
    return quality_named(file_row["quality_name"])


def _languages(file_row: Row, profile: QualityProfile, original: str | None) -> list[str]:
    """The file's languages as stored; where those do not say which they are, as the name of
    the release it came from reads now, if that says more."""
    stored: list[str] = json.loads(file_row["languages"] or "[]") or [UNKNOWN]
    name = file_row["release_title"]
    if name and (MULTI in stored or UNKNOWN in stored):
        parsed = parse_release(name, profile.kind)
        read = parsed.languages
        if parsed.bare_dub:
            # A file already here is not fetched again for a bare "Dubbed": whichever suits it.
            return min(stored, read, key=lambda held: profile.sound(held, original))
        if read != [UNKNOWN]:
            return read
    return stored


def file_standing(
    file_row: Row,
    profile: QualityProfile,
    original_language: str | None = None,
    *,
    titled: bool = False,
) -> Standing:
    """The file as ``is_upgrade`` compares it, scored with ``profile``'s language rules.

    *titled* says that the title of an episode in it has the word of a language."""
    languages = _languages(file_row, profile, original_language)
    sound = profile.file_sound(languages, original_language)
    language_open = profile.leaves_open(languages, original_language)
    # A home that names no language gives a file up only where its release's very name says a
    # foreign one: what is stored may be another program's guess.
    if sound and not (profile.preferred_language or profile.prefer_original_language):
        name = file_row["release_title"]
        said = parse_release(name, profile.kind).languages if name else [UNKNOWN]
        if not profile.is_foreign(said, original_language):
            sound = 0
        elif titled:
            # The word may be of the title: copies named after it are read alike, so compare
            # them by the picture only.
            language_open = True
    return Standing(
        quality=file_quality(file_row),
        revision=q.Revision(
            real=int(file_row["revision_real"]), version=int(file_row["revision_version"])
        ),
        score=profile.language_score(languages, original_language),
        sound=sound,
        third=profile.is_third(languages, original_language),
        release_group=file_row["release_group"],
        release_name=file_row["release_title"],
        language_open=language_open,
    )


def is_below_cutoff(profile: QualityProfile, quality: q.Quality) -> bool:
    """Whether a file of ``quality`` is still worth upgrading under ``profile``.

    With upgrades off the profile's minimum is the cutoff, as ``is_upgrade`` has it.
    """
    rank = profile.rank(quality)
    if quality == q.UNKNOWN or rank is None:
        return False
    return rank < (profile.cutoff_rank if profile.upgrades_allowed else profile.min_rank)


def below_cutoff(file_row: Row, profile_row: Mapping[str, Any] | None) -> bool:
    """For ``wanted.wanted_episodes`` and ``wanted_movies``: the file and its title's profile,
    overrides already applied. A title with no profile, or one that cannot be read, has nothing
    to upgrade toward."""
    if profile_row is None:
        return False
    try:
        profile = profile_from_row(profile_row)
    except (ValueError, TypeError, KeyError) as exc:
        logger.warning("profile %s cannot be read: %s", profile_row.get("id"), exc)
        return False
    return is_below_cutoff(profile, file_quality(file_row))
