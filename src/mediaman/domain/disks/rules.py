"""Which disks are preferred, how much room is kept ready, how a folder is named, when one is failing."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable
from datetime import datetime, timedelta
from typing import Protocol

_GB = 1024**3
# A disk this close to the fastest of its group is of much the same speed.
_SAME_SPEED = 0.75
# Between hard disks and solid state ones: of hard disks, the faster ones are to keep no room for
# new titles once all are full, as each title would move once more for it.
_FAST = 300_000_000
_ERRORS_WITHIN = timedelta(hours=24)


class Timed(Protocol):
    @property
    def speed(self) -> int | None: ...


def by_speed[D: Timed](disks: Iterable[D]) -> list[list[D]]:
    """Group *disks* of much the same speed, fastest first; a disk not yet measured is the slowest."""
    groups: list[list[D]] = []
    for disk in sorted(disks, key=lambda d: d.speed or 0, reverse=True):
        if groups and (disk.speed or 0) >= (groups[-1][0].speed or 0) * _SAME_SPEED:
            groups[-1].append(disk)
        else:
            groups.append([disk])
    return groups


def fast[D: Timed](disks: Iterable[D]) -> list[D]:
    """Return those of *disks* that keep room for new titles also once all are full, fastest first."""
    faster = by_speed(disks)[:-1]
    return [disk for group in faster if (group[0].speed or 0) >= _FAST for disk in group]


def ready_room(total: int) -> int:
    """Return the bytes to keep free on a fast disk, beyond the keep-free amount."""
    return min(max(total // 10, 50 * _GB), 200 * _GB, total // 4)


def slug(name: str, taken: Collection[str]) -> str:
    """Return *name* as plain ASCII words joined by ``-``, numbered if it is in *taken*."""
    letters = unicodedata.normalize("NFKD", name.casefold())
    plain = "".join(c for c in letters if not unicodedata.combining(c))
    base = "-".join(re.findall(r"[a-z0-9]+", plain)) or "disk"
    candidate, number = base, 1
    while candidate in taken:
        number += 1
        candidate = f"{base}-{number}"
    return candidate


def is_failing(errors: Iterable[datetime], now: datetime) -> bool:
    """Say whether two of a disk's *errors* fell within the last day."""
    return sum(now - at <= _ERRORS_WITHIN for at in errors) >= 2
