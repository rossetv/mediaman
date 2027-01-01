"""What the page shows at its top, as its script says it with an ask that leaves that out: the
server cannot work it out again, since the page asks Plex."""

from __future__ import annotations

import re
from dataclasses import dataclass

from starlette.datastructures import QueryParams

# A library title's ref, or for one the library does not hold, its TMDB title's.
_REF_RE = re.compile(r"(movie|show|tmdb-movie|tmdb-tv)-[0-9]{1,18}")
# Above Up next's candidates (watch_progress) and their copies, with the lead.
_MOST = 500


@dataclass(frozen=True, slots=True)
class Shown:
    up_next: frozenset[str] = frozenset()
    #: What stands under "Just added", where nothing is in progress.
    arrived: frozenset[str] = frozenset()
    lead: frozenset[str] = frozenset()


def shown_by(query: QueryParams) -> Shown | None:
    """What *query* says the page shows; None when it says it badly."""
    said = {name: query.getlist(name) for name in ("up_next", "arrived", "lead")}
    refs = [ref for named in said.values() for ref in named]
    if len(refs) > _MOST or not all(_REF_RE.fullmatch(ref) for ref in refs):
        return None
    return Shown(**{name: frozenset(named) for name, named in said.items()})


__all__ = ["Shown", "shown_by"]
