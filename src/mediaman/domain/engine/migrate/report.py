"""What a migration run did, as counts and plain-word notes."""

from __future__ import annotations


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
