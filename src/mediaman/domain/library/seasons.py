"""What a show's page says of each of its seasons."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from typing import Literal

from mediaman.shared.time import now_utc

Status = Literal[
    "held",
    "partly_held",
    "downloading",
    "needs_attention",
    "finding_copy",
    "queued",
    "asked",
    "not_asked",
    "not_out",
]


@dataclass(frozen=True, slots=True)
class SeasonState:
    status: Status
    #: What is missing of it is being fetched.
    asked: bool


@dataclass(frozen=True, slots=True)
class ShowSeasons:
    states: dict[int, SeasonState]
    #: Whether every season of the show could be read, so that one not in ``states`` is not listed.
    whole: bool
    #: The numbers of the seasons something is fetched of once the show is monitored, and
    #: whether it is.
    wanted: frozenset[int]
    monitored: bool

    def started_with(self, number: int) -> set[int]:
        """The other seasons that start being fetched when season *number* is added: nothing is
        of an unmonitored show, and adding one monitors the show."""
        return set() if self.monitored else set(self.wanted - {number})


def is_still_to_air(air_date: str | None) -> bool | None:
    """Whether what first airs on *air_date* ("2026-01-31") is still to air; None when unknown."""
    try:
        return date.fromisoformat(air_date or "") > now_utc().date()
    except ValueError:
        return None


def is_refused_start(
    started: Collection[int], refused: Collection[int], named: Collection[int], *, is_admin: bool
) -> bool:
    """Whether adding a season to an unmonitored show is refused for the other seasons *started*
    with it: for any in *refused*, and for any not *named* unless an admin asks."""
    return any(n in refused or (n not in named and not is_admin) for n in started)
