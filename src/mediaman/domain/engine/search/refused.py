"""The releases a person turned down for a title: none is taken for it again by itself, from any
indexer, until they allow it on the title's page.

They are kept on the blocklist, by name: the same post has another guid on another indexer, and
what searches saw of it there is soon forgotten. A download only stopped is not turned down.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.decide.rank import name_key
from mediaman.domain.engine.decide.types import Candidate, TitleContext
from mediaman.domain.engine.search import wishes

#: The blocklist's reason, as the title's page says it.
TURNED_DOWN = "Someone turned this copy down"
_BY_A_PERSON = (TURNED_DOWN, state.TRIED_ANOTHER, wishes.REFUSED)


@dataclass(frozen=True)
class Refusals:
    """What is refused for a title, read once for a whole pass of judging."""

    names: frozenset[str]
    bad: failures.BadUploads

    def hold(self, conn: sqlite3.Connection, ctx: TitleContext, candidate: Candidate) -> bool:
        """Whether *candidate* was turned down by a person or is blocklisted."""
        return name_key(candidate.name) in self.names or failures.is_blocked(
            conn, ctx, candidate, self.bad
        )


def names(conn: sqlite3.Connection, kind: str, title_id: int) -> frozenset[str]:
    """The names a person turned down for the title, as ``name_key`` gives them."""
    return frozenset(
        name_key(entry["release_title"])
        for entry in state.blocklist_of(conn, kind, title_id)
        if entry["reason"] in _BY_A_PERSON
    )


def of_title(conn: sqlite3.Connection, kind: str, title_id: int) -> Refusals:
    return Refusals(names(conn, kind, title_id), failures.bad_uploads(conn, kind, title_id))


def turn_down(conn: sqlite3.Connection, kind: str, title_id: int, name: str, now: str) -> None:
    """A person will not have the release *name* for the title. Said again, it adds nothing."""
    if name_key(name) not in names(conn, kind, title_id):
        state.add_blocklist(conn, kind, title_id, name, now, reason=TURNED_DOWN)
