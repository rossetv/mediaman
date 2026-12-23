"""A few downloads of a title at a time: the rest stays waiting searches until there is room."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab.grabber import WaitingFull


class FewFirst(WaitingFull):
    """Enough of the title is being fetched: the rest waits its turn."""


def gate(
    unit: Unit, still_wanted: Callable[[sqlite3.Connection], bool], *, ahead: bool
) -> Callable[[sqlite3.Connection], bool]:
    """*still_wanted* of a grab, after a look at the title's others on their way, which stops none
    that goes *ahead*. Both are asked under the write lock the grab is stored with, so two threads
    cannot take the last place."""

    def look(conn: sqlite3.Connection) -> bool:
        if not ahead and (unit.kind, unit.title_id) in search_state.full_titles(conn):
            raise FewFirst("enough of the title is being fetched")
        return still_wanted(conn)

    return look
