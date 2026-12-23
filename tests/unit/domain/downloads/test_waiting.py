"""What a person waits for, as GET /api/downloads/strip tells it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, NotRequired, get_args, get_origin, get_type_hints, is_typeddict

from mediaman.domain.downloads import waiting

FIXTURE = Path(__file__).parents[2] / "web/js/downloads_rows.json"


def _fits(value, told, at: str) -> None:
    """Fail, naming *at*, unless *value* is exactly of the type *told*."""
    if get_origin(told) is NotRequired:
        _fits(value, get_args(told)[0], at)
    elif is_typeddict(told):
        # Read here: the class itself does not see NotRequired in a postponed annotation.
        hints = get_type_hints(told, include_extras=True)
        needed = {name for name, hint in hints.items() if get_origin(hint) is not NotRequired}
        assert needed <= value.keys() <= hints.keys(), f"{at}: {sorted(value)}"
        for name, got in value.items():
            _fits(got, hints[name], f"{at}.{name}")
    elif get_origin(told) is Literal:
        assert value in get_args(told), f"{at}: {value!r}"
    elif get_origin(told) is list:
        for n, got in enumerate(value):
            _fits(got, get_args(told)[0], f"{at}[{n}]")
    elif get_args(told):
        if value is not None:
            _fits(value, get_args(told)[0], at)
    else:
        assert type(value) is told, f"{at}: {value!r}"


def test_the_made_up_answers_hold_every_moment_in_the_shape_the_server_sends():
    moments = json.loads(FIXTURE.read_text())["moments"]

    assert len(moments) == 16
    for name, seen in moments.items():
        assert seen["member"].keys() == {"rows"}, name
        _fits(seen["admin"]["rows"], list[waiting.WaitRow], name)
        _fits(seen["admin"]["quiet"], list[waiting.QuietCopy], name)
        _fits(seen["member"]["rows"], list[waiting.WaitRow], name)
        for row in seen["member"]["rows"]:
            assert (row["who"], row["size"], row["room_bytes"], row["copies"]) == (
                [],
                None,
                None,
                False,
            ), name
