"""What a search asks next, where the first answers left something with no release to take.

First the next page of each query whose page was full, up to ``MAX_PAGES``; then, where a season
has more posts than those pages hold, some of its missing episodes each by itself; last the
title by its name alone, since an indexer asked by an id leaves out the posts that carry none, and
then by the other name releases likely carry.
An indexer gets at most ``MAX_MORE`` of these a search, and no more once one of them fails, is
refused or, for pages, brings nothing new. What has a release that may be another title's of the name
is asked for by the name at once, which finds the posts that say more: one query beyond the most, so
that it costs the episodes without a release none of theirs.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from mediaman.domain.engine.decide.types import Episode, TitleContext
from mediaman.domain.engine.indexers.search import (
    IndexerSlot,
    SearchCall,
    SearchRequest,
    SearchResult,
)
from mediaman.domain.engine.search.queries import (
    is_for,
    name_queries,
    other_name_queries,
    single_queries,
)

#: The most pages read of one query, the first included.
MAX_PAGES = 3
#: The most queries one indexer is sent beyond the first ones of a search.
MAX_MORE = 6
#: The same of one made again for what there is room for by now, which is asked for every way.
MORE_FOR_ROOM = 9


@dataclass(frozen=True)
class _Line:
    """One query on one indexer, as last answered."""

    request: SearchRequest
    next_offset: int | None
    by_id: bool
    pages: int = 1


class Further:
    """The follow-up queries of one search, from how its indexers answered it."""

    def __init__(
        self, ctx: TitleContext, calls: Sequence[SearchCall], first: SearchResult, *, turn: int,
        names: bool, other_names: bool, most: int = MAX_MORE,
    ) -> None:  # fmt: skip
        """*most* is how many queries an indexer gets beyond the first ones."""
        self._most = most
        self._ctx = ctx
        #: How many searches there were, so that each singles out other episodes.
        self._turn = turn
        self._slots: dict[int, IndexerSlot] = {}
        self._lines: dict[int, list[_Line]] = {}
        self._asked = [(slot.id, request) for request, slot in calls]
        self._first = len(self._asked)
        self._seen = {(h.indexer_id, h.item.guid) for h in first.hits}
        for (request, slot), outcome in zip(calls, first.outcomes, strict=True):
            if outcome.status == "ok":
                self._slots[slot.id] = slot
                self._lines.setdefault(slot.id, []).append(
                    _Line(request, outcome.next_offset, outcome.by_id)
                )
        #: The ways each indexer is still to be asked by a name alone, in turn.
        self._by_name = {
            slot_id: [
                *([name_queries] if names and any(n.by_id for n in lines) else []),
                *([other_name_queries] if other_names else []),
            ]
            for slot_id, lines in self._lines.items()
        }

    def calls(
        self, needed: Sequence[Episode], in_doubt: Sequence[Episode] = ()
    ) -> list[SearchCall]:
        """What to ask now for *needed*, the episodes still without a release (none for a film), and
        those with only one *in_doubt*; empty once there is nothing more to ask."""
        found: list[SearchCall] = []
        for slot_id, lines in self._lines.items():
            sent = sum(asked == slot_id for asked, _ in self._asked[self._first :])
            left = max(0, self._most + bool(in_doubt) - sent)
            for request in self._next(slot_id, lines, needed, in_doubt)[:left]:
                found.append((request, self._slots[slot_id]))
        return found

    def _next(
        self,
        slot_id: int,
        lines: list[_Line],
        needed: Sequence[Episode],
        in_doubt: Sequence[Episode],
    ) -> list[SearchRequest]:
        more = [n for n in lines if n.next_offset is not None and is_for(n.request, needed)]
        pages = [replace(n.request, offset=n.next_offset or 0) for n in more if n.pages < MAX_PAGES]
        if pages:
            return pages
        by_name = self._by_name.get(slot_id)
        named = by_name[0](self._ctx, [*needed, *in_doubt]) if by_name else []
        seasons = {n.request.season for n in more if n.request.episode is None}
        singles = single_queries(self._ctx, needed, self._turn, seasons)
        singles = [r for r in singles if (slot_id, r) not in self._asked]
        return [*named, *singles] if in_doubt else singles or named

    def heard(self, calls: Sequence[SearchCall], result: SearchResult) -> None:
        """Take in how the indexers answered *calls*, the latest ``calls`` gave."""
        fresh = {(h.indexer_id, h.item.guid) for h in result.hits} - self._seen
        self._seen |= fresh
        brought = {indexer_id for indexer_id, _ in fresh}
        for slot_id in {s.id for r, s in calls if r.ids is None and not r.offset}:
            self._by_name[slot_id] = self._by_name.get(slot_id, [])[1:]
        for (request, slot), outcome in zip(calls, result.outcomes, strict=True):
            self._asked.append((slot.id, request))
            lines = self._lines.get(slot.id)
            if lines is None:
                continue
            if outcome.status != "ok":
                del self._lines[slot.id]
                continue
            before = next(
                (n for n in lines if replace(n.request, offset=request.offset) == request), None
            )
            line = _Line(
                request,
                outcome.next_offset if slot.id in brought else None,
                outcome.by_id,
                before.pages + 1 if before else 1,
            )
            if before is None:
                lines.append(line)
            else:
                lines[lines.index(before)] = line
