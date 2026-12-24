"""What a migration run did, as counts and plain-word notes."""

from __future__ import annotations

import re
from collections.abc import Collection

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
    """Filled in by the adopters."""

    def __init__(self) -> None:
        self._counts: dict[str, dict[str, int]] = {}
        self._notes: list[str] = []

    def _bump(self, kind: str, outcome: str, count: int) -> None:
        counts = self._counts.setdefault(kind, {"adopted": 0, "skipped": 0, "unresolved": 0})
        counts[outcome] += count

    def adopted(self, kind: str, count: int = 1) -> None:
        self._bump(kind, "adopted", count)

    def skipped(self, kind: str, count: int = 1) -> None:
        """Left out on purpose, or already there from an earlier run."""
        self._bump(kind, "skipped", count)

    def unresolved(self, kind: str, line: str) -> None:
        """One that could not be adopted; ``line`` says which and why, in plain words."""
        self._bump(kind, "unresolved", 1)

    def note(self, line: str) -> None:
        self._notes.append(line)

    def count(self, kind: str, outcome: str) -> int:
        return self._counts.get(kind, {}).get(outcome, 0)

    def totals(self) -> dict[str, dict[str, int]]:
        return {kind: dict(counts) for kind, counts in sorted(self._counts.items())}

    @property
    def notes(self) -> list[str]:
        return list(self._notes)
