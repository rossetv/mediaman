"""Downloads as the tests put it: the rows the header's strip is answered with, all made up."""

from __future__ import annotations

from typing import Any


def row(n: int, title: str, **more: Any) -> dict[str, Any]:
    return {
        "key": f"movie-{n}",
        "kind": "film",
        "title": title,
        "href": f"/movie/{title.lower().replace(' ', '-')}-{n}",
        "poster_url": "",
        "state": "downloading",
        "percent": 40,
        "minutes": 12,
        "season": None,
        "episodes": [],
        "copy": "",
        "who": [],
        "cancel": "stop",
        **more,
    }


#: More rows than a short window holds.
MANY = [
    row(501, "Salt Lamp"),
    *(row(n, f"Copper Lane {n}", percent=0, minutes=None, state="queued") for n in range(502, 514)),
]


def stand_in(target: Any, rows: list[dict[str, Any]], **chip: Any) -> None:
    """Answer *target*'s strip, a page's or a context's, with *rows*, read anew at each ask, and
    *chip* over the app's own."""

    def answer(route: Any) -> None:
        body = route.fetch().json()
        body["arriving"] = rows
        body["chip"].update(chip)
        route.fulfill(json=body)

    target.route("**/api/downloads/strip", answer)
