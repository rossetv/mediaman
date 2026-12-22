"""What a show's page says of each of its seasons."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from mediaman.shared.time import now_utc

Status = Literal[
    "held",
    "partly_held",
    "downloading",
    "needs_attention",
    "waiting_for_space",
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
    #: The numbers of the seasons that are wanted.
    wanted: frozenset[int]


def is_still_to_air(air_date: str | None) -> bool | None:
    """Whether what first airs on *air_date* ("2026-01-31") is still to air; None when unknown."""
    try:
        return date.fromisoformat(air_date or "") > now_utc().date()
    except ValueError:
        return None
