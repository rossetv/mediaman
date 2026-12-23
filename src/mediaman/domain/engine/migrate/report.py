"""What a migration run did, as counts and plain-word lines. Names and counts only."""

from __future__ import annotations

import re
from collections.abc import Collection

# On screen, past this many lines of one sort the rest are counted, not listed.
_MAX_LINES = 200
_TITLE_KINDS = frozenset({"series", "movie"})

# How the reasons for leaving a title out begin, by what they come to; the first that fits is it.
_CAUSES = {
    "no_tmdb": "no TMDB id, and no TMDB key|no TMDB key",
    "tmdb_away": "(?:no TMDB id; )?TMDB (?:could not|stopped|gave no answer)",
    "match": "no TMDB id|Plex has no TMDB id|TMDB has it no longer|TMDB's answer",
    "files": "its file|a file of it|none of its files|file |no file ",
}


def common_cause(reasons: Collection[str]) -> str | None:
    """What kept every one of *reasons*, or ``"<title>: <reason>"`` lines, out: ``match`` where
    it could not be matched in TMDB, ``no_tmdb`` where that is not connected, ``tmdb_away`` where
    it did not answer, ``files`` where its files could not be found or used; None where they
    differ or it was something else."""
    causes = {
        next((c for c, begins in _CAUSES.items() if re.search(f"(?:^|: )(?:{begins})", why)), None)
        for why in reasons
    }
    return causes.pop() if len(causes) == 1 else None


class MigrationReport:
    """Filled in by the adopters, printed by the command."""

    def __init__(self) -> None:
        self._counts: dict[str, dict[str, int]] = {}
        self._titles: list[str] = []
        self._unresolved: list[str] = []
        self._left_out: list[str] = []
        self._numbering: list[str] = []
        self._notes: list[str] = []

    def _bump(self, kind: str, outcome: str, count: int) -> None:
        counts = self._counts.setdefault(kind, {"adopted": 0, "skipped": 0, "unresolved": 0})
        counts[outcome] = counts.get(outcome, 0) + count

    def adopted(self, kind: str, count: int = 1) -> None:
        self._bump(kind, "adopted", count)

    def skipped(self, kind: str, count: int = 1) -> None:
        """Left out on purpose, or already there from an earlier run."""
        self._bump(kind, "skipped", count)

    def unresolved(self, kind: str, line: str, *, left_out: bool = False) -> None:
        """One that could not be adopted; ``line`` says which and why, in plain words.
        *left_out*: it never can be, and nothing anyone does here would change that."""
        self._bump(kind, "unresolved", 1)
        if left_out:
            self._bump(kind, "left out", 1)
            self._left_out.append(f"{kind}: {line}")
        else:
            (self._titles if kind in _TITLE_KINDS else self._unresolved).append(f"{kind}: {line}")

    def numbering_difference(self, line: str) -> None:
        self._numbering.append(line)

    def note(self, line: str) -> None:
        self._notes.append(line)

    def count(self, kind: str, outcome: str) -> int:
        return self._counts.get(kind, {}).get(outcome, 0)

    def totals(self) -> dict[str, dict[str, int]]:
        return {kind: dict(counts) for kind, counts in sorted(self._counts.items())}

    @property
    def notes(self) -> list[str]:
        return list(self._notes)

    def render(self, *, full: bool = False) -> str:
        """The report in plain words; on screen (not *full*) each list is cut at a length."""
        limit = None if full else _MAX_LINES
        lines: list[str] = []
        if self._counts:
            lines.append("Adopted, skipped and unresolved, by kind:")
            for kind, counts in sorted(self._counts.items()):
                lines.append(
                    f"  {kind}: {counts['adopted']} adopted, {counts['skipped']} skipped, "
                    f"{counts['unresolved']} unresolved"
                )
        else:
            lines.append("Nothing was adopted.")
        for heading, found in (
            ("Titles not adopted:", self._titles),
            ("Titles that cannot be adopted, needing nothing from you:", self._left_out),
            ("Other things not adopted as they were:", self._unresolved),
            ("Numbering differs from the other source:", self._numbering),
        ):
            if found:
                lines.append(heading)
                lines.extend(f"  {line}" for line in found[:limit])
                if limit is not None and len(found) > limit:
                    lines.append(f"  ... and {len(found) - limit} more")
        lines.extend(self._notes)
        return "\n".join(lines)
