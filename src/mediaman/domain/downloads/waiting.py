"""What a person waits for, a row a title, and what mediaman fetches by itself to take the place
of a file that plays.

Header, home row and panel say the very same of a title, so all three are told from these.
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

#: Where a title stands, in the order the list shows them.
WaitState = Literal[
    "placing", "downloading", "finding", "getting", "room", "waiting", "hold", "looking", "later"
]


class WaitSize(TypedDict):
    """Bytes."""

    done: int
    total: int


class WaitEpisode(TypedDict):
    season: int
    n: int
    name: str
    state: Literal["there", "arriving", "waiting", "missing"]
    play: str | None


class WaitRow(TypedDict):
    """A title somebody waits for. A viewer's has no size or room_bytes, names nobody else and
    offers no copies."""

    key: str
    kind: Literal["film", "show"]
    title: str
    year: int | None
    href: str
    poster_url: str
    mine: bool
    #: The others who asked, for an admin.
    who: list[str]
    state: WaitState
    percent: int
    #: Seconds until all of it that comes now is there; None where nothing tells.
    left: int | None
    size: WaitSize | None
    #: What still has to be freed for it.
    room_bytes: int | None
    why: Literal["asked", "new_ep", "person_copy"]
    hand: bool
    hand_broken: bool
    #: Of one being looked for: whether copies exist and none fits, or none is offered; "" while
    #: no search has ended.
    none: Literal["", "rules", "nothing"]
    since: str | None
    next_look: str | None
    #: The day it is out.
    out: str | None
    #: The one season it is of, else None; how many of its episodes play, of how many there
    #: should be by now.
    season: int | None
    ready: int
    of: int
    seasons: list[int]
    play: str | None
    #: Only while the panel is open.
    eps: NotRequired[list[WaitEpisode]]
    #: "" where it is too late to stop it.
    press: Literal["", "stop", "forget"]
    look: bool
    copies: bool


class QuietPart(TypedDict):
    season: int
    n: int
    name: str


class QuietCopy(TypedDict):
    """A copy mediaman fetches by itself; the file there plays meanwhile."""

    key: str
    title: str
    kind: Literal["film", "show"]
    parts: list[QuietPart]
    percent: int
    left: int | None
