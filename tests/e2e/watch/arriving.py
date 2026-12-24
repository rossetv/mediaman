"""Downloads as the tests put it: the rows the header's strip is answered with, all made up."""

from __future__ import annotations

from typing import Any

from playwright.sync_api import Error


def row(n: int, title: str, **more: Any) -> dict[str, Any]:
    return {
        "key": f"movie-{n}",
        "kind": "film",
        "title": title,
        "year": None,
        "href": f"/movie/{title.lower().replace(' ', '-')}-{n}",
        "poster_url": "",
        "mine": True,
        "who": [],
        "state": "downloading",
        "percent": 40,
        "left": 720,
        "size": None,
        "room_bytes": None,
        "why": "asked",
        "hand": False,
        "hand_broken": False,
        "none": "",
        "since": None,
        "next_look": None,
        "out": None,
        "season": None,
        "ready": 0,
        "of": 0,
        "seasons": [],
        "play": None,
        "press": "stop",
        "look": False,
        "copies": False,
        **more,
    }


#: More rows than a short window holds. Not waiting their turn, which would fold into one row.
MANY = [
    row(501, "Salt Lamp"),
    *(row(n, f"Copper Lane {n}", percent=0, left=None, state="getting") for n in range(502, 514)),
]


def stand_in(target: Any, rows: list[dict[str, Any]], **chip: Any) -> None:
    """Answer *target*'s strip, a page's or a context's, with *rows*, read anew at each ask, and
    *chip* over the app's own."""

    def answer(route: Any) -> None:
        try:
            body = route.fetch().json()
        except Error:
            return  # the page that asked has gone, and its answer with it
        body["rows"] = rows
        body["quiet"] = []
        body["chip"].update(chip)
        route.fulfill(json=body)

    target.route("**/api/downloads/strip*", answer)
