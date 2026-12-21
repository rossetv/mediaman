"""What a migration run did, as counts and plain-word lines. Names and counts only."""

from __future__ import annotations

# On screen, past this many lines of one sort the rest are counted, not listed.
_MAX_LINES = 200
_TITLE_KINDS = frozenset({"series", "movie"})


class MigrationReport:
    """Filled in by the adopters, printed by the command."""

    def __init__(self) -> None:
        self._counts: dict[str, dict[str, int]] = {}
        self._titles: list[str] = []
        self._unresolved: list[str] = []
        self._numbering: list[str] = []
        self._notes: list[str] = []

    def _bump(self, kind: str, outcome: str, count: int) -> None:
        self._counts.setdefault(kind, {"adopted": 0, "skipped": 0, "unresolved": 0})[outcome] += (
            count
        )

    def adopted(self, kind: str, count: int = 1) -> None:
        self._bump(kind, "adopted", count)

    def skipped(self, kind: str, count: int = 1) -> None:
        """Left out on purpose, or already there from an earlier run."""
        self._bump(kind, "skipped", count)

    def unresolved(self, kind: str, line: str) -> None:
        """One that could not be adopted; ``line`` says which and why, in plain words."""
        self._bump(kind, "unresolved", 1)
        (self._titles if kind in _TITLE_KINDS else self._unresolved).append(f"{kind}: {line}")

    def numbering_difference(self, line: str) -> None:
        self._numbering.append(line)

    def note(self, line: str) -> None:
        self._notes.append(line)

    def count(self, kind: str, outcome: str) -> int:
        return self._counts.get(kind, {}).get(outcome, 0)

    def totals(self) -> dict[str, dict[str, int]]:
        return {kind: dict(counts) for kind, counts in sorted(self._counts.items())}

    def lines(self, *, full: bool = False) -> list[str]:
        """The report's lines in plain words; on screen (not *full*) each list is cut at a
        length."""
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
            ("Other things not adopted as they were:", self._unresolved),
            ("Numbering differs from the other source:", self._numbering),
        ):
            if found:
                lines.append(heading)
                lines.extend(f"  {line}" for line in found[:limit])
                if limit is not None and len(found) > limit:
                    lines.append(f"  ... and {len(found) - limit} more")
        lines.extend(self._notes)
        return lines

    def render(self, *, full: bool = False) -> str:
        """The report in plain words, as ``lines`` gives it."""
        return "\n".join(self.lines(full=full))

    def to_dict(self, limit: int) -> dict[str, object]:
        """The report as data: the counts by kind, and each list cut at *limit* lines with
        its full length beside it."""
        found: dict[str, object] = {"counts": self.totals()}
        for name, kept in (
            ("titles", self._titles),
            ("unresolved", self._unresolved),
            ("numbering", self._numbering),
            ("notes", self._notes),
        ):
            found[name] = kept[:limit]
            found[f"{name}_total"] = len(kept)
        return found
